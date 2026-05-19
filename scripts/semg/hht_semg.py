"""Hilbert-Huang Transform (HHT) applied to a simulated sEMG signal.

The Hilbert-Huang Transform combines Empirical Mode Decomposition (EMD) and
the Hilbert spectral analysis.  It is well suited to non-stationary and
non-linear signals such as the surface electromyogram (sEMG):

    1. EMD decomposes the signal into a finite set of Intrinsic Mode Functions
       (IMFs).  Each IMF is a narrow-band oscillation extracted from the data
       itself, with no a-priori basis.
    2. The Hilbert transform of every IMF gives an instantaneous amplitude
       (envelope) and an instantaneous frequency.  Stacking the IMFs produces
       a time-frequency-energy distribution (the Hilbert spectrum) and its
       time integral (the marginal spectrum).

This script

    * synthesises a realistic two-burst sEMG trace,
    * runs EMD + Hilbert analysis on it,
    * computes the Hilbert / marginal spectra,
    * compares the HHT result with a short-time Fourier spectrogram,
    * writes summary statistics and a multi-panel PNG figure to disk.

Run:    python3 scripts/semg/hht_semg.py
Output: scripts/semg/out/hht_semg.png and scripts/semg/out/hht_semg.txt
"""

from __future__ import annotations

import os
from dataclasses import dataclass

import numpy as np
from PyEMD import EMD
from scipy.signal import hilbert, spectrogram

import matplotlib

matplotlib.use("Agg")  # headless backend
import matplotlib.pyplot as plt


# ---------------------------------------------------------------------------
# 1. Simulated sEMG signal
# ---------------------------------------------------------------------------

@dataclass
class SimConfig:
    fs: float = 2000.0          # sampling rate (Hz) — typical for sEMG
    duration: float = 4.0       # seconds
    burst_windows: tuple = ((0.6, 1.4), (2.2, 3.2))  # contraction intervals
    burst_amplitudes: tuple = (1.0, 1.6)             # relative effort
    baseline_noise: float = 0.02                     # resting noise std
    powerline_hz: float = 50.0
    powerline_amp: float = 0.05
    seed: int = 7


def simulate_semg(cfg: SimConfig) -> tuple[np.ndarray, np.ndarray]:
    """Generate a synthetic sEMG signal with two muscle-contraction bursts.

    The model approximates sEMG as band-limited Gaussian noise (motor-unit
    action-potential summation) gated by a smooth envelope per contraction.
    A small powerline component and broadband baseline noise are added.
    """

    rng = np.random.default_rng(cfg.seed)
    n = int(cfg.duration * cfg.fs)
    t = np.arange(n) / cfg.fs

    # Broadband Gaussian noise shaped to the sEMG band (20–450 Hz) via FFT
    raw = rng.standard_normal(n)
    freqs = np.fft.rfftfreq(n, d=1.0 / cfg.fs)
    spectrum = np.fft.rfft(raw)
    band_mask = (freqs >= 20.0) & (freqs <= 450.0)
    spectrum *= band_mask
    semg_band = np.fft.irfft(spectrum, n=n)
    semg_band /= np.std(semg_band)

    # Smooth burst envelopes (raised cosine windows)
    envelope = np.zeros(n)
    for (t0, t1), amp in zip(cfg.burst_windows, cfg.burst_amplitudes):
        idx = (t >= t0) & (t <= t1)
        local_t = t[idx]
        win = 0.5 * (1.0 - np.cos(2.0 * np.pi * (local_t - t0) / (t1 - t0)))
        envelope[idx] = np.maximum(envelope[idx], amp * win)

    signal = envelope * semg_band

    # Baseline measurement noise + powerline interference
    signal += cfg.baseline_noise * rng.standard_normal(n)
    signal += cfg.powerline_amp * np.sin(2.0 * np.pi * cfg.powerline_hz * t)

    return t, signal


# ---------------------------------------------------------------------------
# 2. Hilbert-Huang Transform
# ---------------------------------------------------------------------------

def run_emd(signal: np.ndarray, max_imf: int = 8) -> np.ndarray:
    emd = EMD()
    imfs = emd.emd(signal, max_imf=max_imf)
    return imfs  # shape (n_imf, n_samples); last row is residue


def hilbert_spectrum(
    imfs: np.ndarray,
    fs: float,
    n_freq_bins: int = 256,
    f_max: float | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return time, frequency grid, Hilbert spectrum, marginal spectrum, IMF energies.

    Hilbert spectrum H(t, f) is the time–frequency distribution of squared
    amplitude.  The marginal spectrum is its integral over time.
    """

    n_imf, n = imfs.shape
    # Drop the residue from spectral analysis — it carries the trend, not oscillations.
    osc = imfs[:-1] if n_imf > 1 else imfs

    analytic = hilbert(osc, axis=1)
    amp = np.abs(analytic)
    phase = np.unwrap(np.angle(analytic), axis=1)
    inst_freq = np.gradient(phase, axis=1) * fs / (2.0 * np.pi)
    inst_freq = np.clip(inst_freq, 0.0, fs / 2.0)

    if f_max is None:
        f_max = min(500.0, fs / 2.0)
    f_edges = np.linspace(0.0, f_max, n_freq_bins + 1)
    f_centers = 0.5 * (f_edges[:-1] + f_edges[1:])

    H = np.zeros((n_freq_bins, n))
    for k in range(osc.shape[0]):
        bins = np.digitize(inst_freq[k], f_edges) - 1
        valid = (bins >= 0) & (bins < n_freq_bins)
        rows = bins[valid]
        cols = np.nonzero(valid)[0]
        np.add.at(H, (rows, cols), amp[k, valid] ** 2)

    t = np.arange(n) / fs
    marginal = H.sum(axis=1) / fs        # ∫ H dt
    imf_energy = (osc ** 2).sum(axis=1)  # per-IMF total energy

    return t, f_centers, H, marginal, imf_energy


# ---------------------------------------------------------------------------
# 3. Plotting
# ---------------------------------------------------------------------------

def plot_results(
    t: np.ndarray,
    signal: np.ndarray,
    imfs: np.ndarray,
    f_centers: np.ndarray,
    H: np.ndarray,
    marginal: np.ndarray,
    fs: float,
    out_path: str,
) -> None:
    n_imf = imfs.shape[0]

    fig = plt.figure(figsize=(13, 10))
    gs = fig.add_gridspec(4, 2, height_ratios=[1.0, 1.6, 1.4, 1.4], hspace=0.55, wspace=0.25)

    # (a) Raw signal
    ax0 = fig.add_subplot(gs[0, :])
    ax0.plot(t, signal, color="#222", linewidth=0.6)
    ax0.set_title("Simulated sEMG signal")
    ax0.set_xlabel("Time [s]")
    ax0.set_ylabel("Amplitude")
    ax0.margins(x=0)

    # (b) IMFs
    ax_imf = fig.add_subplot(gs[1, :])
    offsets = np.arange(n_imf) * 1.0
    scales = np.maximum(np.max(np.abs(imfs), axis=1), 1e-9)
    for k in range(n_imf):
        label = "residue" if k == n_imf - 1 else f"IMF{k + 1}"
        ax_imf.plot(t, imfs[k] / scales[k] * 0.45 - offsets[k], linewidth=0.6)
        ax_imf.text(t[-1] * 1.005, -offsets[k], label, va="center", fontsize=8)
    ax_imf.set_yticks([])
    ax_imf.set_xlabel("Time [s]")
    ax_imf.set_title("EMD: Intrinsic Mode Functions (normalised)")
    ax_imf.margins(x=0)

    # (c) Hilbert spectrum (log scale for dynamic range)
    ax_h = fig.add_subplot(gs[2, 0])
    H_disp = np.log10(H + H.max() * 1e-4 + 1e-12)
    im = ax_h.imshow(
        H_disp,
        origin="lower",
        aspect="auto",
        extent=[t[0], t[-1], f_centers[0], f_centers[-1]],
        cmap="magma",
    )
    ax_h.set_title("Hilbert spectrum  log10|H(t,f)|²")
    ax_h.set_xlabel("Time [s]")
    ax_h.set_ylabel("Frequency [Hz]")
    fig.colorbar(im, ax=ax_h, shrink=0.85)

    # (d) STFT spectrogram for comparison
    ax_s = fig.add_subplot(gs[2, 1])
    f_stft, t_stft, Sxx = spectrogram(
        signal, fs=fs, nperseg=256, noverlap=192, scaling="spectrum", mode="magnitude"
    )
    mask = f_stft <= f_centers[-1]
    im2 = ax_s.pcolormesh(
        t_stft,
        f_stft[mask],
        np.log10(Sxx[mask] + 1e-6),
        shading="auto",
        cmap="magma",
    )
    ax_s.set_title("STFT spectrogram (for comparison)")
    ax_s.set_xlabel("Time [s]")
    ax_s.set_ylabel("Frequency [Hz]")
    fig.colorbar(im2, ax=ax_s, shrink=0.85)

    # (e) Marginal Hilbert spectrum
    ax_m = fig.add_subplot(gs[3, 0])
    ax_m.plot(f_centers, marginal, color="#b8002a")
    ax_m.set_title("Marginal Hilbert spectrum")
    ax_m.set_xlabel("Frequency [Hz]")
    ax_m.set_ylabel("Energy density")
    ax_m.margins(x=0)

    # (f) Per-IMF energy
    ax_e = fig.add_subplot(gs[3, 1])
    energies = (imfs ** 2).sum(axis=1)
    labels = [f"IMF{k + 1}" for k in range(n_imf - 1)] + ["res"]
    ax_e.bar(labels, energies, color="#2a6fb8")
    ax_e.set_title("Energy distribution across IMFs")
    ax_e.set_ylabel("Σ x²(t)")
    ax_e.tick_params(axis="x", rotation=30)

    fig.suptitle("Hilbert-Huang Transform on simulated sEMG", fontsize=13)
    fig.savefig(out_path, dpi=140, bbox_inches="tight")
    plt.close(fig)


# ---------------------------------------------------------------------------
# 4. Reporting
# ---------------------------------------------------------------------------

def imf_band_summary(
    imfs: np.ndarray, fs: float
) -> list[tuple[int, float, float, float]]:
    """For each oscillatory IMF return (index, mean_freq, freq_std, energy)."""

    out: list[tuple[int, float, float, float]] = []
    for k in range(imfs.shape[0] - 1):  # skip residue
        analytic = hilbert(imfs[k])
        amp = np.abs(analytic)
        phase = np.unwrap(np.angle(analytic))
        inst_freq = np.gradient(phase) * fs / (2.0 * np.pi)
        inst_freq = np.clip(inst_freq, 0.0, fs / 2.0)
        weights = amp ** 2
        if weights.sum() <= 0:
            mean_f = float("nan")
            std_f = float("nan")
        else:
            mean_f = float(np.average(inst_freq, weights=weights))
            std_f = float(np.sqrt(np.average((inst_freq - mean_f) ** 2, weights=weights)))
        energy = float((imfs[k] ** 2).sum())
        out.append((k + 1, mean_f, std_f, energy))
    return out


def main() -> None:
    out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")
    os.makedirs(out_dir, exist_ok=True)

    cfg = SimConfig()
    t, signal = simulate_semg(cfg)

    imfs = run_emd(signal, max_imf=8)
    n_imf = imfs.shape[0]

    t_h, f_centers, H, marginal, imf_energy = hilbert_spectrum(
        imfs, fs=cfg.fs, n_freq_bins=256, f_max=500.0
    )

    fig_path = os.path.join(out_dir, "hht_semg.png")
    txt_path = os.path.join(out_dir, "hht_semg.txt")

    plot_results(t, signal, imfs, f_centers, H, marginal, cfg.fs, fig_path)

    band_summary = imf_band_summary(imfs, cfg.fs)
    peak_f = float(f_centers[int(np.argmax(marginal))])

    with open(txt_path, "w") as fh:
        fh.write("Hilbert-Huang Transform — simulated sEMG\n")
        fh.write("=" * 50 + "\n")
        fh.write(f"Sampling rate         : {cfg.fs:g} Hz\n")
        fh.write(f"Duration              : {cfg.duration:g} s\n")
        fh.write(f"Burst windows (s)     : {cfg.burst_windows}\n")
        fh.write(f"Number of IMFs        : {n_imf - 1} oscillatory + 1 residue\n")
        fh.write(f"Marginal peak freq    : {peak_f:.1f} Hz\n\n")
        fh.write("Per-IMF instantaneous-frequency statistics\n")
        fh.write("-" * 50 + "\n")
        fh.write(f"{'IMF':<6}{'mean f [Hz]':>14}{'std f [Hz]':>14}{'energy':>14}\n")
        for idx, mean_f, std_f, energy in band_summary:
            fh.write(f"{idx:<6}{mean_f:>14.2f}{std_f:>14.2f}{energy:>14.3f}\n")

    print(f"figure : {fig_path}")
    print(f"report : {txt_path}")
    print(f"IMFs   : {n_imf - 1} oscillatory + residue, marginal peak ≈ {peak_f:.1f} Hz")


if __name__ == "__main__":
    main()
