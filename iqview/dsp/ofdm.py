"""iqview/dsp/ofdm.py

Blind Cyclic-Prefix OFDM Detector, Synchronizer, Zadoff-Chu Equalizer & Demodulator.

Pure NumPy / SciPy — zero Qt dependencies. Follows IQView DSP invariants:
- Zero-phase FFT-domain DDC with raised-cosine transition band (no causal filtering).
- True PSD normalization offset for OBW / Welch spectral estimation.
- Cooperative cancellation checks via optional ``cancel()`` callback.
"""

from __future__ import annotations

import math
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

MODULATIONS: Tuple[str, ...] = ("BPSK", "QPSK", "8PSK", "16QAM", "64QAM", "256QAM")

_PHASE_ORDER: Dict[str, int] = {
    "BPSK": 2,
    "QPSK": 4,
    "8PSK": 8,
    "16QAM": 4,
    "64QAM": 4,
    "256QAM": 4,
}

# Minimum Euclidean spacing d_min of each unit-average-power constellation.
# Used to reject denser-grid Voronoi overfitting in Auto modulation classification
# (pure noise inside a K-QAM cell has RMS error ~d_min/sqrt(6) ≈ 0.408*d_min).
_CONSTELLATION_DMIN: Dict[str, float] = {
    "BPSK": 2.0,
    "QPSK": math.sqrt(2.0),
    "8PSK": 2.0 * math.sin(math.pi / 8.0),
    "16QAM": 2.0 / math.sqrt(10.0),
    "64QAM": 2.0 / math.sqrt(42.0),
    "256QAM": 2.0 / math.sqrt(170.0),
}

# Standard cyclic-prefix ratios (LTE normal/extended 72/1024 & 80/1024, Wi-Fi 1/4, DVB/5G 1/8..1/32)
_CP_RATIOS: Tuple[float, ...] = (
    72.0 / 1024.0,
    80.0 / 1024.0,
    0.25,
    0.125,
    1.0 / 16.0,
    1.0 / 32.0,
    1.0 / 12.0,
    1.0 / 6.0,
)

# Standard Zadoff-Chu lengths (LTE/NR PSS=63, PRACH=139/839)
_STANDARD_ZC_LENGTHS: Tuple[int, ...] = (63, 139, 839)


def _cancelled(cancel: Optional[Callable[[], bool]]) -> bool:
    return bool(cancel is not None and cancel())


def _pow2_at_least(n: int) -> int:
    n = max(1, int(n))
    return 1 << (n - 1).bit_length()


def nfft_above_carrier_count(n_carriers: int) -> int:
    """Smallest power of two strictly greater than ``n_carriers`` (2**ceil(log2(N+1)))."""
    n = max(1, int(n_carriers))
    return 1 << n.bit_length()


def _parabolic(y: np.ndarray, k: int) -> float:
    k = int(k)
    if k <= 0 or k >= len(y) - 1:
        return float(k)
    a, b, c = float(y[k - 1]), float(y[k]), float(y[k + 1])
    denom = a - 2.0 * b + c
    if not math.isfinite(denom) or abs(denom) < 1e-18:
        return float(k)
    delta = 0.5 * (a - c) / denom
    if not math.isfinite(delta):
        return float(k)
    return float(k) + float(np.clip(delta, -0.5, 0.5))


def _sliding_sum(z: np.ndarray, width: int) -> np.ndarray:
    width = int(width)
    z = np.asarray(z)
    if width <= 1 or z.size == 0:
        return z.copy()
    if width > z.size:
        return np.zeros(0, dtype=z.dtype)
    c = np.cumsum(z)
    out = c[width - 1 :].copy()
    out[1:] -= c[:-width]
    return out


def _is_prime(n: int) -> bool:
    if n < 2:
        return False
    if n % 2 == 0:
        return n == 2
    d = 3
    while d * d <= n:
        if n % d == 0:
            return False
        d += 2
    return True


# ---------------------------------------------------------------------------
# Stage 0: Zero-Phase FFT-Domain DDC & Resampling
# ---------------------------------------------------------------------------


def _ddc_fft(
    x: np.ndarray,
    fs: float,
    f_offset: float,
    keep_bw: float,
    oversample: float = 1.25,
) -> Tuple[np.ndarray, float]:
    """Zero-phase FFT-domain DDC with a soft raised-cosine transition edge.

    Mixes ``f_offset`` to DC, preserves ``±keep_bw/2`` flat with a raised-cosine
    roll-off up to ``±(keep_bw * oversample)/2``, and IFFTs at the reduced rate.
    Sample 0 remains aligned with sample 0 of ``x``.
    """
    x = np.asarray(x, dtype=np.complex128)
    n = int(x.size)
    fs = float(fs)
    if n < 8 or fs <= 0.0:
        return x.copy(), fs

    duration = n / fs
    f_offset = float(f_offset)
    if abs(f_offset) > 1e-6:
        t = np.arange(n, dtype=np.float64) / fs
        x = x * np.exp(-2j * np.pi * f_offset * t)

    keep_bw = float(np.clip(keep_bw, fs / max(n, 1), fs))
    target_fs = float(min(fs, max(keep_bw * float(oversample), keep_bw)))
    n_out = int(round(duration * target_fs))
    n_out = max(16, min(n, n_out))
    # Keep even length when convenient for symmetric FFT indexing
    if n_out > 16 and (n_out % 2 == 1) and n_out < n:
        n_out += 1

    if n_out == n and keep_bw >= 0.99 * fs:
        return x, fs

    spec = np.fft.fft(x)
    out = np.zeros(n_out, dtype=np.complex128)
    n_pos = min((n + 1) // 2, (n_out + 1) // 2)
    n_neg = min((n - 1) // 2, (n_out - 1) // 2)
    if n_pos > 0:
        out[:n_pos] = spec[:n_pos]
    if n_neg > 0:
        out[-n_neg:] = spec[-n_neg:]

    # Apply symmetric raised-cosine taper outside ±keep_bw/2 (zero-phase real mask)
    out_fs = n_out / duration
    if keep_bw < 0.98 * out_fs:
        freqs = np.abs(np.fft.fftfreq(n_out, d=1.0 / out_fs))
        f_pass = 0.5 * keep_bw
        f_stop = min(0.5 * out_fs, max(f_pass + 1e-9, 0.5 * (f_pass + 0.5 * out_fs) * 2.0 - f_pass))
        f_stop = min(0.5 * out_fs, max(f_pass * 1.15, f_pass + 0.25 * (0.5 * out_fs - f_pass)))
        if f_stop > f_pass:
            trans = (freqs > f_pass) & (freqs < f_stop)
            mask = np.ones(n_out, dtype=np.float64)
            mask[freqs >= f_stop] = 0.0
            if np.any(trans):
                u = (freqs[trans] - f_pass) / (f_stop - f_pass)
                mask[trans] = 0.5 * (1.0 + np.cos(np.pi * u))
            out *= mask

    y = np.fft.ifft(out) * (n_out / float(n))
    return y, float(out_fs)


def _resample_fft(y: np.ndarray, n_out: int) -> np.ndarray:
    """Zero-phase band-limited FFT resample; sample 0 stays sample 0."""
    y = np.asarray(y, dtype=np.complex128)
    n = int(y.size)
    n_out = int(n_out)
    if n_out == n or n < 8 or n_out < 8:
        return y.copy()
    spec = np.fft.fft(y)
    out = np.zeros(n_out, dtype=np.complex128)
    n_pos = min((n + 1) // 2, (n_out + 1) // 2)
    n_neg = min((n - 1) // 2, (n_out - 1) // 2)
    if n_pos > 0:
        out[:n_pos] = spec[:n_pos]
    if n_neg > 0:
        out[-n_neg:] = spec[-n_neg:]
    return np.fft.ifft(out) * (n_out / float(n))


# ---------------------------------------------------------------------------
# Stage 1: Useful Symbol Time Tu (CP Lag Autocorrelation + Continuous Refinement)
# ---------------------------------------------------------------------------


def _linear_autocorr(y: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute linear autocorrelation r[0..N-1], normalized rho[0..N-1], and power spectrum P."""
    n = int(len(y))
    m = 1 << (2 * n - 1).bit_length()
    spec = np.fft.fft(y, m)
    pwr_spec = (spec * np.conj(spec)).real
    r = np.fft.ifft(pwr_spec)[:n]
    r0 = max(float(abs(r[0])), 1e-30)
    overlap = np.arange(n, 0, -1, dtype=np.float64) / float(n)
    rho = np.abs(r) / (r0 * np.maximum(overlap, 1e-12))
    return r, rho, pwr_spec


def _refine_lag_continuous(r: np.ndarray, lag_int: int) -> float:
    """Sub-sample refinement of overlap-normalized autocorrelation peak |r(tau)|/(N-tau)."""
    n = len(r)
    k0 = int(lag_int)
    if k0 <= 2 or k0 >= n - 3:
        return float(k0)

    half = min(16, k0, n - 1 - k0)
    if half < 4:
        ov = np.maximum(n - np.arange(n, dtype=np.float64), 1.0)
        return _parabolic(np.abs(r) / ov, k0)

    ks = np.arange(k0 - half, k0 + half, dtype=np.float64)
    # Remove the downward linear overlap taper (N - L) so short bursts have zero lag bias
    seg = r[k0 - half : k0 + half].astype(np.complex128) / np.maximum(float(n) - ks, 1.0)
    w_len = len(seg)
    idx = np.arange(w_len, dtype=np.float64)
    edge = max(2, w_len // 5)
    win = np.ones(w_len, dtype=np.float64)
    win[:edge] = 0.5 * (1.0 - np.cos(np.pi * idx[:edge] / float(edge)))
    win[-edge:] = 0.5 * (1.0 - np.cos(np.pi * (w_len - 1 - idx[-edge:]) / float(edge)))
    seg_w = seg * win

    F = np.fft.fft(seg_w)
    freqs = np.fft.fftfreq(w_len) * 2.0 * np.pi

    def eval_mag(u: float) -> float:
        val = np.sum(F * np.exp(1j * freqs * u)) / float(w_len)
        return float(abs(val))

    a = float(half) - 1.0
    b = float(half) + 1.0
    gr = (math.sqrt(5.0) - 1.0) / 2.0
    c = b - gr * (b - a)
    d = a + gr * (b - a)
    fc_v = eval_mag(c)
    fd_v = eval_mag(d)
    for _ in range(28):
        if fc_v > fd_v:
            b, d, fd_v = d, c, fc_v
            c = b - gr * (b - a)
            fc_v = eval_mag(c)
        else:
            a, c, fc_v = c, d, fd_v
            d = a + gr * (b - a)
            fd_v = eval_mag(d)
    u_star = 0.5 * (a + b)
    return float(k0) + (u_star - float(half))


def _main_lobe_end(rho: np.ndarray) -> int:
    n = int(len(rho))
    if n < 4:
        return 1
    peak = float(rho[0]) if float(rho[0]) > 0.0 else float(np.max(rho[:3]))
    if peak <= 0.0:
        return 1
    k = 1
    while k < n - 1 and float(rho[k]) > 0.30 * peak:
        k += 1
    while k < n - 1 and float(rho[k + 1]) <= float(rho[k]):
        k += 1
    return int(min(k, n - 2))


def _autocorr_floor_lag(rho: np.ndarray, lo: int, med: float, rel: float) -> int:
    """Skip past the dense band-limit sidelobe comb immediately following the main lobe."""
    floor = float(rel) * float(med) if med > 0.0 else 0.0
    start = max(int(lo), 1)
    quiet = 8
    limit = min(len(rho) - quiet - 1, max(start + 1, 2048))
    k = start
    while k < limit:
        if float(np.max(rho[k : k + quiet])) < floor:
            return int(k)
        k += 1
    return int(start)


def _cp_metric(y: np.ndarray, nfft: int, ncp: int) -> Tuple[np.ndarray, np.ndarray]:
    """Normalized van de Beek / Schmidl-Cox CP correlation metric Gamma[n] in [0, 1]."""
    nfft = int(nfft)
    ncp = max(1, int(ncp))
    if len(y) <= nfft + ncp + 2:
        return np.zeros(0, dtype=np.float64), np.zeros(0, dtype=np.complex128)
    prod = y[:-nfft] * np.conj(y[nfft:])
    corr = _sliding_sum(prod, ncp)
    pwr = (y.real * y.real + y.imag * y.imag)
    e1 = _sliding_sum(pwr[:-nfft], ncp)
    e2 = _sliding_sum(pwr[nfft:], ncp)
    length = min(len(corr), len(e1), len(e2))
    if length < 4:
        return np.zeros(0, dtype=np.float64), np.zeros(0, dtype=np.complex128)
    corr = corr[:length]
    gamma = np.abs(corr) / np.sqrt(np.maximum(e1[:length] * e2[:length], 1e-30))
    return gamma.astype(np.float64, copy=False), corr


def _fold_peak_ratio(gamma: np.ndarray, ts: int) -> float:
    ts = int(ts)
    if ts < 8 or gamma.size < int(ts * 1.5):
        return 0.0
    idx = np.arange(gamma.size) % ts
    counts = np.bincount(idx, minlength=ts)
    sums = np.bincount(idx, weights=gamma, minlength=ts)
    fold = sums / np.maximum(counts, 1)
    med = float(np.median(fold))
    if med <= 1e-12:
        return 0.0
    return float(np.max(fold) / med)


def _energy_window(y: np.ndarray, max_len: int) -> np.ndarray:
    """Return a slice of ``y`` of length at most ``max_len`` centered on peak burst energy."""
    n = len(y)
    if n <= max_len or max_len < 64:
        return y
    block = max(64, n // 256)
    n_blk = n // block
    if n_blk < 2:
        return y[:max_len]
    p = y[: n_blk * block].reshape(n_blk, block)
    blk_e = np.mean(p.real * p.real + p.imag * p.imag, axis=1)
    peak_center = int((int(np.argmax(blk_e)) + 0.5) * block)
    lo = max(0, min(n - max_len, peak_center - max_len // 2))
    return y[lo : lo + max_len]


def _prefix_rank(y: np.ndarray, lag: float) -> float:
    """Rank how strongly ``lag`` behaves as a true useful-symbol length Tu."""
    lag_i = int(round(float(lag)))
    if lag_i < 16 or lag_i * 2 + 8 >= len(y):
        return 0.0
    y_win = _energy_window(y, max(16 * lag_i, 32768))
    if lag_i * 2 + 8 >= len(y_win):
        y_win = y
    best = 0.0
    for ratio in (72.0 / 1024.0, 80.0 / 1024.0, 0.25, 0.125, 1.0 / 16.0):
        ncp = int(np.clip(round(lag_i * ratio), 4, max(4, lag_i // 2)))
        gamma, _ = _cp_metric(y_win, lag_i, ncp)
        if gamma.size < lag_i + ncp:
            continue
        folded = _fold_peak_ratio(gamma, lag_i + ncp)
        if folded < 1.8:
            continue
        best = max(best, folded * float(np.percentile(gamma, 99.0)))
    return float(best)


def _estimate_tu_candidates(
    y: np.ndarray,
    r: np.ndarray,
    rho: np.ndarray,
    min_lag: int,
    max_lag: int,
    detect_threshold: float,
) -> Tuple[List[float], float, int, int]:
    """Find candidate useful-symbol lags Tu (in samples of y).

    Returns ``(candidates, median_rho, lo, hi)``.
    """
    lobe = _main_lobe_end(rho)
    lo = max(int(min_lag), int(lobe), 8)
    hi = min(int(max_lag), len(y) // 3, len(rho) - 2)
    if hi <= lo + 2:
        return [], 0.0, lo, hi

    med = float(np.median(rho[lo : hi + 1]))
    lo_clean = max(lo, _autocorr_floor_lag(rho, lo, med, detect_threshold))
    if hi <= lo_clean + 2:
        lo_clean = lo
    med = float(np.median(rho[lo_clean : hi + 1]))
    floor = float(detect_threshold) * med if med > 0.0 else 0.0

    seg = rho[lo_clean : hi + 1]
    is_pk = np.zeros(len(seg), dtype=bool)
    if len(seg) >= 3:
        is_pk[1:-1] = (seg[1:-1] >= seg[:-2]) & (seg[1:-1] > seg[2:]) & (seg[1:-1] >= floor)
    pk_idx = np.flatnonzero(is_pk)
    if pk_idx.size == 0:
        return [], med, lo_clean, hi

    order = pk_idx[np.argsort(seg[pk_idx])[::-1]]
    raw_chosen: List[float] = []
    for rel_i in order[:16]:
        idx = int(lo_clean + rel_i)
        frac = _refine_lag_continuous(r, idx)
        if any(abs(frac - prev) < 4.0 for prev in raw_chosen):
            continue
        raw_chosen.append(float(frac))
        if len(raw_chosen) >= 6:
            break

    if not raw_chosen:
        return [], med, lo_clean, hi

    # Also test lag / (1 + cp_ratio) in case the symbol-period repetition peak Ts = Tu + Tcp
    # is taller than the Tu peak (common with repeated pilots / ZC symbols).
    extra: List[float] = []
    for lag in raw_chosen[:4]:
        for ratio in (72.0 / 1024.0, 80.0 / 1024.0, 0.25, 0.125):
            tu_cand = float(lag) / (1.0 + ratio)
            if tu_cand < max(16.0, float(min_lag)) or tu_cand > float(hi):
                continue
            if any(abs(tu_cand - prev) < 5.0 for prev in raw_chosen):
                continue
            if any(abs(tu_cand - prev) < 5.0 for prev in extra):
                continue
            # Refine around nearest integer lag on r
            tu_ref = _refine_lag_continuous(r, int(round(tu_cand)))
            extra.append(float(tu_ref))

    pool = raw_chosen + extra
    scored = [(_prefix_rank(y, lag), float(lag)) for lag in pool]
    scored.sort(key=lambda item: item[0], reverse=True)

    ordered: List[float] = [lag for sc, lag in scored if sc >= 1.2]
    for lag in raw_chosen:
        if all(abs(lag - prev) >= 4.0 for prev in ordered):
            ordered.append(lag)
        if len(ordered) >= 6:
            break
    return ordered[:6], med, lo_clean, hi


# ---------------------------------------------------------------------------
# Stage 2: Resample to Symbol Grid + Fractional CFO
# ---------------------------------------------------------------------------


def _resample_to_symbol_grid(
    y: np.ndarray,
    fw: float,
    tu_samp: float,
) -> Optional[Tuple[np.ndarray, float, int, float]]:
    """Resample ``y`` so one useful symbol is ``Nfft_p = next_pow2(tu_samp)`` samples."""
    duration = len(y) / float(fw)
    if duration <= 0.0 or tu_samp < 8.0:
        return None
    tu_s = float(tu_samp) / float(fw)
    nfft_p = _pow2_at_least(max(32, int(round(tu_samp))))
    fr_target = float(nfft_p) / tu_s
    n_out = int(round(duration * fr_target))
    n_out = max(nfft_p * 3, min(n_out, max(len(y) * 6, nfft_p * 4)))
    y_r = _resample_fft(y, n_out)
    fr = float(n_out) / duration

    # One quick local polish on y_r around lag Nfft_p (overlap-normalized for zero bias)
    radius = max(3, int(0.01 * nfft_p))
    lags = np.arange(max(8, nfft_p - radius), min(len(y_r) - 8, nfft_p + radius) + 1)
    if lags.size >= 3:
        mags = np.array(
            [abs(np.vdot(y_r[L:], y_r[:-L])) / max(float(len(y_r) - L), 1.0) for L in lags],
            dtype=np.float64,
        )
        k = int(np.argmax(mags))
        lag_hat = _parabolic(mags, k) + float(lags[0])
        if abs(lag_hat - nfft_p) > 0.03 and abs(lag_hat - nfft_p) <= max(3.0, 0.012 * nfft_p):
            tu_s = float(lag_hat) / fr
            fr_target = float(nfft_p) / tu_s
            n_out2 = int(round(duration * fr_target))
            n_out2 = max(nfft_p * 3, min(n_out2, max(len(y) * 6, nfft_p * 4)))
            y_r = _resample_fft(y, n_out2)
            fr = float(n_out2) / duration

    return y_r, float(fr), int(nfft_p), float(nfft_p) / float(fr)


def _remove_fractional_cfo(y: np.ndarray, fs: float, nfft_p: int) -> Tuple[np.ndarray, float]:
    """Estimate and remove fractional CFO in (-Δf/2, Δf/2] from CP lag correlation phase."""
    if nfft_p <= 0 or nfft_p >= len(y):
        return y, 0.0
    z = complex(np.vdot(y[nfft_p:], y[:-nfft_p]))  # sum(y[:-L] * conj(y[L:]))
    tu = float(nfft_p) / float(fs)
    if tu <= 0.0 or abs(z) <= 1e-30:
        return y, 0.0
    cfo = -float(np.angle(z)) / (2.0 * math.pi * tu)
    t = np.arange(len(y), dtype=np.float64) / float(fs)
    return y * np.exp(-2j * np.pi * cfo * t), float(cfo)


# ---------------------------------------------------------------------------
# Stage 3 & 4: Ts / CP Length, Per-Symbol Timing (Variable CP), Burst Bounds
# ---------------------------------------------------------------------------


def _gamma_repetition_period(gamma: np.ndarray, nfft_p: int) -> Optional[Tuple[float, float]]:
    if gamma.size < nfft_p * 2 + 4:
        return None
    centered = gamma - float(np.median(gamma))
    n = int(centered.size)
    m = 1 << (2 * n - 1).bit_length()
    spec = np.fft.fft(centered, m)
    ac = np.fft.ifft(spec * np.conj(spec)).real[:n]
    if float(ac[0]) <= 1e-30:
        return None
    lo = int(nfft_p) + 2
    hi = min(n - 2, 2 * int(nfft_p))
    if hi <= lo + 3:
        return None
    seg = ac[lo : hi + 1]
    is_pk = np.zeros(len(seg), dtype=bool)
    is_pk[1:-1] = (seg[1:-1] >= seg[:-2]) & (seg[1:-1] > seg[2:]) & (seg[1:-1] > 0.0)
    idx = np.flatnonzero(is_pk)
    if idx.size == 0:
        return None
    best_rel = int(idx[int(np.argmax(seg[idx]))])
    best_k = lo + best_rel
    strength = float(ac[best_k] / ac[0])
    return _parabolic(ac, best_k), strength


def _estimate_ts_and_ncp(y_r: np.ndarray, nfft_p: int) -> Optional[Tuple[float, int]]:
    """Estimate mean symbol period ``Ts_samp`` and nominal CP length ``Ncp``."""
    if len(y_r) < nfft_p * 2 + 12:
        return None
    y_sub = _energy_window(y_r, max(24 * int(nfft_p), 49152))
    if len(y_sub) < nfft_p * 2 + 12:
        y_sub = y_r
    best: Optional[Tuple[float, float, int, float]] = None
    seen = set()
    for ratio in _CP_RATIOS:
        ncp = int(np.clip(round(nfft_p * ratio), 4, max(4, nfft_p // 2)))
        if ncp in seen:
            continue
        seen.add(ncp)
        gamma, _ = _cp_metric(y_sub, nfft_p, ncp)
        rep = _gamma_repetition_period(gamma, nfft_p)
        if rep is None:
            continue
        ts, strength = rep
        ncp_ts = int(round(ts - nfft_p))
        if ncp_ts < 4 or ncp_ts >= nfft_p:
            continue
        gmax = float(np.percentile(gamma, 99.5)) if gamma.size else 0.0
        score = float(strength * max(gmax, 0.0))
        if best is None or score > best[0]:
            best = (score, float(ts), int(ncp_ts), strength)
    if best is None or best[3] < 0.10 or best[0] < 0.06:
        return None
    return float(best[1]), int(best[2])


def _peak_or_plateau_center(gamma: np.ndarray, lo: int, hi: int) -> Tuple[float, float, float]:
    """Find refined peak/plateau center in ``gamma[lo:hi+1]``.

    Returns ``(center_idx, peak_val, plateau_width_samples)``.
    A longer-CP symbol produces a flat-top plateau in ``gamma``; its midpoint is returned
    along with its width so variable-CP symbols are tracked accurately.
    """
    lo = max(0, int(lo))
    hi = min(len(gamma) - 1, int(hi))
    if hi <= lo:
        return float(lo), float(gamma[lo] if len(gamma) else 0.0), 0.0
    seg = gamma[lo : hi + 1]
    k = int(np.argmax(seg))
    peak = float(seg[k])
    if peak <= 0.0:
        return float(lo + k), 0.0, 0.0

    # Check if top is a true flat plateau (>= 98.5% of peak spanning >= 3 samples — long-CP signature)
    top_mask = seg >= 0.985 * peak
    p_lo = k
    while p_lo > 0 and top_mask[p_lo - 1]:
        p_lo -= 1
    p_hi = k
    while p_hi < len(seg) - 1 and top_mask[p_hi + 1]:
        p_hi += 1
    plateau_w = float(p_hi - p_lo)
    if plateau_w >= 3.0:
        center = float(lo) + 0.5 * (float(p_lo) + float(p_hi))
    else:
        center = float(lo) + _parabolic(seg, k)
    return float(center), float(peak), plateau_w


def _locate_symbols(
    y_r: np.ndarray,
    gamma: np.ndarray,
    ts: float,
    nfft_p: int,
    ncp: int,
    cp_corr_threshold: float,
    extend_with_energy: bool,
) -> Optional[dict]:
    """Stage 3 & 4: Coarse grid, per-symbol variable-CP refinement, valid run & energy extension."""
    n = int(len(gamma))
    ts_i = int(round(ts))
    if ts_i < nfft_p + 4 or n < int(ts_i * 1.15):
        return None

    # Vectorized modulo fold via bincount (fast even on 1M+ samples)
    idx_mod = np.arange(n) % ts_i
    counts = np.bincount(idx_mod, minlength=ts_i)
    fold = np.bincount(idx_mod, weights=gamma, minlength=ts_i) / np.maximum(counts, 1)
    phi = int(np.argmax(fold))
    med_fold = float(np.median(fold))
    fold_ratio = float(fold[phi] / med_fold) if med_fold > 1e-12 else 0.0
    gmax = float(np.max(gamma)) if n else 0.0

    if fold_ratio < 1.8 and not (gmax >= 0.85 and fold_ratio >= 1.4):
        return None

    # Adaptive symbol gate: Stage 4.1 (protects short-CP noise floor without rejecting clean short CPs)
    short_floor = min(0.55, 1.5 / math.sqrt(max(float(ncp), 4.0)))
    gamma_thr = max(float(cp_corr_threshold), min(short_floor, 0.72 * gmax))

    # Build coarse slots covering [0, n)
    first_slot = float(phi)
    while first_slot - ts >= 0.0:
        first_slot -= ts
    n_coarse = int(math.floor((float(n - 1) - first_slot) / ts)) + 1
    if n_coarse < 2:
        return None
    coarse_preds = first_slot + np.arange(n_coarse, dtype=np.float64) * ts

    # Find strongest anchor slot, then walk forward AND backward predicting each slot
    # from the previous refined peak so variable-CP shifts accumulate cleanly!
    search_rad = max(4, min(int(ncp // 2) + 4, ts_i // 3))
    coarse_peaks = np.empty(n_coarse, dtype=np.float64)
    for idx_c, pred in enumerate(coarse_preds):
        _, pk, _ = _peak_or_plateau_center(gamma, int(round(pred)) - search_rad, int(round(pred)) + search_rad)
        coarse_peaks[idx_c] = pk
    anchor = int(np.argmax(coarse_peaks))

    starts = np.empty(n_coarse, dtype=np.float64)
    scores = np.empty(n_coarse, dtype=np.float64)
    widths = np.empty(n_coarse, dtype=np.float64)

    s_a, sc_a, w_a = _peak_or_plateau_center(
        gamma, int(round(coarse_preds[anchor])) - search_rad, int(round(coarse_preds[anchor])) + search_rad
    )
    starts[anchor], scores[anchor], widths[anchor] = s_a, sc_a, w_a

    # Walk forward
    prev = s_a
    for i in range(anchor + 1, n_coarse):
        pred = prev + ts
        if pred >= n - 1:
            starts[i], scores[i], widths[i] = pred, 0.0, 0.0
            prev = pred
            continue
        c_pos, c_sc, c_w = _peak_or_plateau_center(
            gamma, int(round(pred)) - search_rad, int(round(pred)) + search_rad
        )
        starts[i], scores[i], widths[i] = c_pos, c_sc, c_w
        prev = c_pos if c_sc >= gamma_thr else pred

    # Walk backward
    prev = s_a
    for i in range(anchor - 1, -1, -1):
        pred = prev - ts
        if pred < 0.0:
            starts[i], scores[i], widths[i] = pred, 0.0, 0.0
            prev = pred
            continue
        c_pos, c_sc, c_w = _peak_or_plateau_center(
            gamma, int(round(pred)) - search_rad, int(round(pred)) + search_rad
        )
        starts[i], scores[i], widths[i] = c_pos, c_sc, c_w
        prev = c_pos if c_sc >= gamma_thr else pred

    # Keep slots whose start + nfft_p + ncp/2 fits inside y_r
    valid_bounds = (starts >= 0.0) & (starts + float(nfft_p) <= float(len(y_r)))
    starts = starts[valid_bounds]
    scores = scores[valid_bounds]
    widths = widths[valid_bounds]
    if starts.size < 2:
        return None

    # Deduplicate any colliding slots
    keep_dedup = [0]
    for i in range(1, len(starts)):
        if starts[i] - starts[keep_dedup[-1]] < 0.5 * float(nfft_p):
            if scores[i] > scores[keep_dedup[-1]]:
                keep_dedup[-1] = i
        else:
            keep_dedup.append(i)
    starts = starts[keep_dedup]
    scores = scores[keep_dedup]
    widths = widths[keep_dedup]

    # Compute true per-slot signal energy on y_r (also guards ultra-quiet padded margins)
    slot_energy = np.empty(len(starts), dtype=np.float64)
    for i, s in enumerate(starts):
        a = int(max(0, round(s)))
        b = int(min(len(y_r), a + ts_i))
        slot_energy[i] = float(np.mean(np.abs(y_r[a:b]) ** 2)) if b > a else 0.0
    max_slot_e = float(np.max(slot_energy)) if slot_energy.size else 0.0

    # Stage 4.1: Valid symbol gate (CP peak + slot must carry real signal energy within 20 dB of peak)
    top_g = float(np.percentile(gamma, 99.0))
    eff_thr = max(gamma_thr, min(0.65, 0.50 * top_g))
    good = (scores >= eff_thr) & (slot_energy >= max_slot_e * 1e-2)
    if int(np.count_nonzero(good)) < 2:
        return None
    med_slot_e = float(np.median(slot_energy[good]))

    # Stage 4.2: Bridge up to 2 interior slots if their signal energy is within 6 dB of run median
    keep = good.copy()
    good_idx = np.flatnonzero(good)
    for a, b in zip(good_idx[:-1], good_idx[1:]):
        hole = int(b - a - 1)
        if 1 <= hole <= 2 and med_slot_e > 0.0:
            if np.all(slot_energy[a + 1 : b] >= med_slot_e * (10.0 ** (-6.0 / 10.0))):
                keep[a + 1 : b] = True

    # Longest contiguous run
    best_lo, best_hi = 0, 0
    i = 0
    while i < len(keep):
        if not keep[i]:
            i += 1
            continue
        j = i + 1
        while j < len(keep) and keep[j]:
            j += 1
        if j - i > best_hi - best_lo:
            best_lo, best_hi = i, j
        i = j

    if best_hi - best_lo < 2:
        return None

    run_starts = starts[best_lo:best_hi].copy()
    run_scores = scores[best_lo:best_hi].copy()
    run_widths = widths[best_lo:best_hi].copy()

    # Trim weak noise edge slots that barely passed threshold
    med_sc = float(np.median(run_scores))
    edge_sc = max(eff_thr, 0.65 * med_sc)
    lo_t, hi_t = 0, len(run_starts)
    while hi_t - lo_t > 2 and run_scores[lo_t] < edge_sc:
        lo_t += 1
    while hi_t - lo_t > 2 and run_scores[hi_t - 1] < edge_sc:
        hi_t -= 1
    run_starts = run_starts[lo_t:hi_t]
    run_scores = run_scores[lo_t:hi_t]
    run_widths = run_widths[lo_t:hi_t]

    # Stage 3.6: Final Ts linear fit + variable-CP detection (WITHOUT erasing per-symbol peaks!)
    n_sym = len(run_starts)
    sym_idx = np.arange(n_sym, dtype=np.float64)
    if n_sym >= 3:
        ts_fit, intercept_fit = np.polyfit(sym_idx, run_starts, 1, w=np.maximum(run_scores, 1e-6))
        if not math.isfinite(ts_fit) or abs(ts_fit - ts) > 0.08 * ts:
            ts_fit = float(np.median(np.diff(run_starts)))
            intercept_fit = float(run_starts[0])
    else:
        ts_fit = float(run_starts[1] - run_starts[0]) if n_sym == 2 else float(ts)
        intercept_fit = float(run_starts[0])

    # Detect variable-CP symbols via inter-symbol spacing & plateau width
    diffs = np.diff(run_starts)
    med_diff = float(np.median(diffs)) if diffs.size else ts_fit
    cp_normal = max(4.0, med_diff - float(nfft_p))
    long_cp_indices: List[int] = []
    if n_sym >= 3:
        med_w = float(np.median(run_widths))
        # A long-CP symbol of extra length Δ (e.g. LTE 160/144 -> Δ=16, DJI 80/72 -> Δ=8)
        # widens its CP plateau by +Δ and shifts its plateau center right by +Δ/2, so:
        #   - interior i: diffs[i-1] ≈ Ts + Δ/2 AND diffs[i] ≈ Ts + Δ/2 (sum ≈ 2*Ts + Δ)
        #   - first i=0:  diffs[0]   ≈ Ts + Δ/2 AND width wider by ~Δ
        #   - last i=-1:  diffs[-1]  ≈ Ts + Δ/2 AND width wider by ~Δ
        full_jump_thr = max(5.0, 0.075 * float(cp_normal))
        half_jump_thr = 0.5 * full_jump_thr
        width_thr = max(2.0, 0.04 * float(cp_normal))
        for i in range(n_sym):
            if i == 0:
                is_long = (
                    (diffs[0] - med_diff) > half_jump_thr
                    and (run_widths[0] - med_w) >= width_thr
                )
            elif i < n_sym - 1:
                d_prev = diffs[i - 1] - med_diff
                d_next = diffs[i] - med_diff
                is_long = (
                    (d_prev + d_next) > full_jump_thr
                    and d_prev > 0.25 * full_jump_thr
                    and d_next > 0.25 * full_jump_thr
                )
            else:
                is_long = (
                    (diffs[-1] - med_diff) > half_jump_thr
                    and (run_widths[i] - med_w) >= width_thr
                )
            if is_long:
                long_cp_indices.append(i)

    # Low-jitter grid smoothing:
    # - On uniform-CP bursts, snap all starts onto the exact weighted linear fit (eliminates ±2..4 sample CP jitter!).
    # - On variable-CP bursts, fit the clean normal-CP step inside each contiguous normal-CP sub-run while
    #   preserving the exact inter-run step jump at long-CP symbols!
    if n_sym >= 3:
        if not long_cp_indices:
            run_starts = intercept_fit + sym_idx * ts_fit
            diffs = np.diff(run_starts)
            med_diff = float(ts_fit)
            cp_normal = max(4.0, med_diff - float(nfft_p))
        else:
            # Estimate clean normal-CP period from non-long-CP consecutive pairs
            normal_diffs = [
                diffs[i] for i in range(len(diffs))
                if (i not in long_cp_indices) and (abs(diffs[i] - med_diff) <= max(3.5, 0.08 * cp_normal))
            ]
            ts_norm = float(np.median(normal_diffs)) if normal_diffs else med_diff
            cp_normal = max(4.0, ts_norm - float(nfft_p))
            # Smooth each contiguous run of normal symbols around ts_norm
            smoothed = run_starts.copy()
            seg_start = 0
            long_set = set(long_cp_indices)
            while seg_start < n_sym:
                if seg_start in long_set:
                    seg_start += 1
                    continue
                seg_end = seg_start + 1
                while seg_end < n_sym and (seg_end not in long_set):
                    seg_end += 1
                if seg_end - seg_start >= 2:
                    loc_i = np.arange(seg_end - seg_start, dtype=np.float64)
                    # Fit intercept with fixed clean normal step ts_norm
                    b0 = float(np.median(run_starts[seg_start:seg_end] - loc_i * ts_norm))
                    smoothed[seg_start:seg_end] = b0 + loc_i * ts_norm
                seg_start = seg_end
            run_starts = smoothed
            diffs = np.diff(run_starts)

    # Estimate per-symbol CP length for FFT window placement
    per_sym_ncp = np.full(n_sym, cp_normal, dtype=np.float64)
    for idx_l in long_cp_indices:
        if idx_l < n_sym - 1 and diffs[idx_l] > cp_normal + float(nfft_p):
            per_sym_ncp[idx_l] = max(cp_normal, diffs[idx_l] - float(nfft_p))
        elif idx_l == n_sym - 1 and diffs[-1] > cp_normal + float(nfft_p):
            per_sym_ncp[idx_l] = max(cp_normal, diffs[-1] - float(nfft_p))

    if long_cp_indices:
        shown_idx = ",".join(str(i) for i in long_cp_indices[:8])
        cp_pattern = f"variable (long CP at sym {shown_idx})"
    else:
        cp_pattern = "uniform"

    # Stage 4.3: Energy extension outward for non-CP preambles (e.g. Wi-Fi STF)
    bound_start = float(run_starts[0])
    bound_end = float(run_starts[-1] + float(nfft_p) + per_sym_ncp[-1])
    preamble_regions: List[Tuple[float, float]] = []

    if extend_with_energy and len(y_r) > ts_i * 2:
        # Estimate noise floor from quietest Ts-chunks across y_r
        chunk_len = max(16, int(round(ts_fit)))
        n_chunks = len(y_r) // chunk_len
        if n_chunks >= 4:
            chunks = y_r[: n_chunks * chunk_len].reshape(n_chunks, chunk_len)
            chunk_pwrs = np.mean(chunks.real ** 2 + chunks.imag ** 2, axis=1)
            noise_floor = float(np.percentile(chunk_pwrs, 10.0))
            if noise_floor > 0.0 and med_slot_e > noise_floor * 4.0:
                ext_thr = noise_floor * (10.0 ** (6.0 / 10.0))
                # Extend left
                cur = bound_start
                while cur - chunk_len >= 0.0:
                    a = int(round(cur - chunk_len))
                    b = int(round(cur))
                    p_chk = float(np.mean(np.abs(y_r[a:b]) ** 2)) if b > a else 0.0
                    if p_chk >= ext_thr:
                        preamble_regions.append((float(a), float(b)))
                        cur = float(a)
                    else:
                        break
                bound_start = cur
                # Extend right
                cur = bound_end
                while cur + chunk_len <= float(len(y_r)):
                    a = int(round(cur))
                    b = int(round(cur + chunk_len))
                    p_chk = float(np.mean(np.abs(y_r[a:b]) ** 2)) if b > a else 0.0
                    if p_chk >= ext_thr:
                        preamble_regions.append((float(a), float(b)))
                        cur = float(b)
                    else:
                        break
                bound_end = cur

    bound_start = float(np.clip(bound_start, 0.0, float(len(y_r))))
    bound_end = float(np.clip(bound_end, bound_start, float(len(y_r))))

    return {
        "starts": run_starts,
        "scores": run_scores,
        "per_sym_ncp": per_sym_ncp,
        "ts_samp": float(ts_fit),
        "ncp_nom": float(cp_normal),
        "cp_pattern": cp_pattern,
        "long_cp_indices": long_cp_indices,
        "fold_ratio": float(fold_ratio),
        "bound_start": bound_start,
        "bound_end": bound_end,
        "preamble_regions": preamble_regions,
    }


# ---------------------------------------------------------------------------
# Stage 5: Symbol FFTs, Active Carriers, OBW, Integer CFO Centering
# ---------------------------------------------------------------------------


def _extract_symbol_spectra(
    y_r: np.ndarray,
    starts: np.ndarray,
    per_sym_ncp: np.ndarray,
    nfft_p: int,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Extract FFT-shifted frequency-domain symbols with CP backoff & fractional shift correction."""
    signed = np.arange(nfft_p, dtype=np.float64) - (nfft_p // 2)
    rows: List[np.ndarray] = []
    used_starts: List[float] = []
    used_ncp: List[float] = []
    n = len(y_r)

    for s, ncp_i in zip(starts, per_sym_ncp):
        b = float(np.clip(ncp_i / 4.0, 1.0, 8.0))
        u = float(s) + float(ncp_i) - b
        i0 = int(round(u))
        if i0 < 0 or i0 + nfft_p > n:
            continue
        delta = float(u - i0)  # fractional residual in [-0.5, 0.5]
        spec = np.fft.fftshift(np.fft.fft(y_r[i0 : i0 + nfft_p]))
        spec = spec * np.exp(1j * 2.0 * np.pi * signed * (b + delta) / float(nfft_p))
        rows.append(spec)
        used_starts.append(float(s))
        used_ncp.append(float(ncp_i))

    if not rows:
        return (
            np.zeros((0, nfft_p), dtype=np.complex128),
            np.zeros(0, dtype=np.float64),
            np.zeros(0, dtype=np.float64),
        )
    return (
        np.vstack(rows),
        np.asarray(used_starts, dtype=np.float64),
        np.asarray(used_ncp, dtype=np.float64),
    )


def _occupied_bandwidth_welch(y: np.ndarray, fs: float, percent: float, delta_f: float) -> Optional[float]:
    """Compute OBW via Welch PSD with RBW <= delta_f / 2 and true PSD normalization."""
    n = int(len(y))
    if n < 32 or fs <= 0.0:
        return None
    min_nperseg = int(math.ceil(2.0 * fs / max(delta_f, 1.0)))
    nperseg = _pow2_at_least(max(64, min_nperseg))
    nperseg = min(nperseg, 1 << int(math.floor(math.log2(n))), 8192)
    if nperseg < 32:
        return None
    step = max(1, nperseg // 2)
    win = np.hanning(nperseg).astype(np.float64)
    psd_scale = float(fs) * float(np.sum(win * win))
    acc = np.zeros(nperseg, dtype=np.float64)
    count = 0
    for start in range(0, n - nperseg + 1, step):
        seg = y[start : start + nperseg] * win
        acc += np.abs(np.fft.fft(seg)) ** 2
        count += 1
    if count < 1:
        return None
    pxx = np.fft.fftshift(acc / (float(count) * max(psd_scale, 1e-30)))
    total = float(np.sum(pxx))
    if total <= 0.0 or not math.isfinite(total):
        return None
    cdf = np.cumsum(pxx) / total
    frac = float(np.clip(percent / 100.0, 0.50, 0.999))
    tail = 0.5 * (1.0 - frac)
    i0 = int(np.clip(np.searchsorted(cdf, tail), 0, nperseg - 1))
    i1 = int(np.clip(np.searchsorted(cdf, 1.0 - tail), i0, nperseg - 1))
    df_w = float(fs) / float(nperseg)
    return float((i1 - i0 + 1) * df_w)


def _detect_carrier_span(power: np.ndarray, min_carriers: int) -> Optional[dict]:
    """Identify active carriers, span [k_lo, k_hi], and interior nulls on fftshifted power."""
    n = int(power.size)
    if n < 8:
        return None
    pwr = np.maximum(np.asarray(power, dtype=np.float64), 0.0)
    noise = max(float(np.percentile(pwr, 10.0)), 1e-30)
    hi_bins = pwr[pwr >= float(np.percentile(pwr, 80.0))]
    if hi_bins.size < 4:
        return None
    plateau = float(np.median(hi_bins))
    if plateau <= 0.0 or not math.isfinite(plateau):
        return None
    contrast_db = float(10.0 * math.log10(max(plateau / noise, 1e-12)))
    if contrast_db < 4.0:
        return None

    # Midpoint in dB between noise and signal, clamped to stay within 8 dB of plateau
    # and at least 3 dB above noise (robust to oversampling roll-off shoulders).
    noise_db = 10.0 * math.log10(noise)
    plat_db = 10.0 * math.log10(plateau)
    mid_db = 0.5 * (noise_db + plat_db)
    edge_db = max(mid_db, plat_db - 8.0, noise_db + 3.0)
    core = np.flatnonzero(pwr >= (10.0 ** (edge_db / 10.0)))
    if core.size < max(4, int(min_carriers) // 2):
        return None

    k0, k1 = int(core[0]), int(core[-1])
    signed0, signed1 = k0 - n // 2, k1 - n // 2
    n_span = signed1 - signed0 + 1
    if n_span < max(4, int(min_carriers) // 2):
        return None

    # Interior nulls:
    #  1) Wide or deep nulls > 12 dB below global plateau (or <= noise + 3 dB), AND
    #  2) Sharp 1–2 carrier notches >= 6 dB below immediate neighbors (e.g. punctured DC carrier
    #     with -9..-10 dB transmitter LO leakage that would sit above a -12 dB global floor).
    null_thr = max(10.0 ** ((plat_db - 12.0) / 10.0), 10.0 ** ((noise_db + 3.0) / 10.0))
    span_mask = pwr[k0 : k1 + 1] >= null_thr
    # Outer edge carriers are active by definition
    span_mask[0] = True
    span_mask[-1] = True
    span_pwr_db = 10.0 * np.log10(np.maximum(pwr[k0 : k1 + 1], 1e-30))
    for j in range(1, n_span - 1):
        if not span_mask[j]:
            continue
        nb_idx = [q for q in (j - 2, j - 1, j + 1, j + 2) if 0 <= q < n_span and span_mask[q]]
        if len(nb_idx) >= 2:
            local_ref_db = float(np.median(span_pwr_db[nb_idx]))
            if span_pwr_db[j] < local_ref_db - 6.0:
                span_mask[j] = False
    n_active = int(np.count_nonzero(span_mask))
    if n_active < max(4, int(min_carriers) // 2) or n_active > int(0.96 * n):
        return None

    active_index = k0 + np.flatnonzero(span_mask)
    null_bins = [int(k0 + j - n // 2) for j in range(1, n_span - 1) if not span_mask[j]]
    return {
        "k_lo": int(signed0),
        "k_hi": int(signed1),
        "n_span": int(n_span),
        "n_active": int(n_active),
        "null_bins": null_bins,
        "span_mask": span_mask,
        "active_index": active_index.astype(np.int64),
        "contrast_db": contrast_db,
        "noise": noise,
        "signal": plateau,
    }


# ---------------------------------------------------------------------------
# Stage 6: Zadoff-Chu Symbol Detection & Parameter Estimation (Full & Sub-Band)
# ---------------------------------------------------------------------------


def _zc_seq(n_zc: int, u: int, m: np.ndarray, q: int = 0) -> np.ndarray:
    """Evaluate Zadoff-Chu sequence X_{N,u}[(m + q) mod N] for odd or even N."""
    n_zc = int(n_zc)
    u = int(u) % n_zc
    idx = (np.asarray(m, dtype=np.int64) + int(q)) % n_zc
    idx_f = idx.astype(np.float64)
    if n_zc % 2 == 1:
        phase = -np.pi * float(u) * idx_f * (idx_f + 1.0) / float(n_zc)
    else:
        phase = -np.pi * float(u) * idx_f * idx_f / float(n_zc)
    return np.exp(1j * phase)


def _symbol_zc_coherence_profile(
    row: np.ndarray,
    valid: np.ndarray,
    zc_coherence: float = 0.70,
) -> Tuple[np.ndarray, float, Tuple[int, int]]:
    """Compute local sliding-window 2nd-difference chirp coherence across one symbol's span.

    Returns ``(local_coh, peak_coh, (seg_a, seg_b))`` where ``[seg_a, seg_b)`` is the
    contiguous carrier segment (bridging isolated DC/null glitches) with highest ZC coherence.
    """
    L = int(row.size)
    if L < 12:
        return np.zeros(0, dtype=np.float64), 0.0, (0, 0)

    # 2nd difference on consecutive triples (k, k+1, k+2)
    triple_valid = valid[:-2] & valid[1:-1] & valid[2:]
    z = row[2:] * (np.conj(row[1:-1]) ** 2) * row[:-2]
    mag = np.abs(z)
    unit = np.where(triple_valid & (mag > 1e-18), z / np.maximum(mag, 1e-18), 0.0 + 0.0j)
    w_mask = (triple_valid & (mag > 1e-18)).astype(np.float64)

    win = min(16, max(8, L // 4))
    if unit.size < win:
        cnt = float(np.sum(w_mask))
        coh_val = float(abs(np.sum(unit)) / max(cnt, 1.0)) if cnt >= 8 else 0.0
        return np.full(max(1, unit.size), coh_val, dtype=np.float64), coh_val, (0, L)

    s_u = _sliding_sum(unit, win)
    s_w = _sliding_sum(w_mask, win)
    # Require at least 60% valid triples inside the window (tolerates punctured DC)
    local_coh = np.where(s_w >= max(6.0, 0.6 * win), np.abs(s_u) / np.maximum(s_w, 1.0), 0.0)
    peak_coh = float(np.max(local_coh)) if local_coh.size else 0.0
    if peak_coh <= 0.0:
        return local_coh, 0.0, (0, 0)

    # Expand from the peak using a generous floor and bridge isolated DC/spur dips
    # (a single corrupted carrier at DC can depress up to `win + 2` sliding windows)
    pk_i = int(np.argmax(local_coh))
    thr = max(0.55, min(float(zc_coherence) - 0.08, peak_coh * 0.78))
    max_bridge = win + 4
    a = pk_i
    while a > 0:
        if local_coh[a - 1] >= thr:
            a -= 1
        else:
            # Look ahead up to max_bridge windows to bridge a single DC/null glitch
            look = max(0, a - max_bridge)
            highs = np.flatnonzero(local_coh[look:a] >= thr)
            if highs.size > 0:
                a = look + int(highs[-1])
            else:
                break
    b = pk_i
    n_lc = len(local_coh)
    while b < n_lc - 1:
        if local_coh[b + 1] >= thr:
            b += 1
        else:
            look = min(n_lc, b + 1 + max_bridge)
            highs = np.flatnonzero(local_coh[b + 1 : look] >= thr)
            if highs.size > 0:
                b = b + 1 + int(highs[0])
            else:
                break
    # Map triple-window range [a, b] back to carrier indices [seg_a, seg_b)
    seg_a = max(0, a)
    seg_b = min(L, b + win + 2)

    # Trim edge bleed: sliding window extends ~win/2 beyond true ZC edges into adjacent data carriers.
    # Require 3 consecutive valid triples aligned within 45 deg of the core chirp phase to anchor each edge.
    core_lo = max(0, pk_i)
    core_hi = min(len(unit), pk_i + win)
    core_sum = np.sum(unit[core_lo:core_hi])
    if abs(core_sum) > 1e-12:
        ref_dir = core_sum / abs(core_sum)
        t_lo = max(0, seg_a)
        t_hi = min(len(unit) - 1, seg_b - 3)
        good_t = (w_mask > 0.5) & (np.real(unit * np.conj(ref_dir)) >= 0.72)
        # Walk inward from left until 3 consecutive valid triples match
        while t_lo + 2 <= t_hi:
            if good_t[t_lo] and good_t[t_lo + 1] and good_t[t_lo + 2]:
                break
            t_lo += 1
        # Walk inward from right until 3 consecutive valid triples match
        while t_hi - 2 >= t_lo:
            if good_t[t_hi] and good_t[t_hi - 1] and good_t[t_hi - 2]:
                break
            t_hi -= 1
        if t_hi - t_lo + 3 >= 12:
            seg_a = t_lo
            seg_b = min(L, t_hi + 3)

    return local_coh, peak_coh, (seg_a, seg_b)


def _estimate_chirp_rate_multilag(seg: np.ndarray, seg_valid: np.ndarray) -> Tuple[float, float]:
    """Coarse-to-fine multi-lag unwrapping for chirp rate ``c = u / N_zc mod 1`` in [0, 1).

    Uses lag-D second differences ``z_k^(D) = Y[k+2D] * conj(Y[k+D])^2 * Y[k]`` whose
    phase is ``-2π c D^2 (mod 2π)``. Precision improves as D^2.
    Returns ``(c_mod_1, lag1_coherence)``.
    """
    L = int(seg.size)
    # D = 1 initial estimate
    v1 = seg_valid[:-2] & seg_valid[1:-1] & seg_valid[2:]
    z1 = seg[2:] * (np.conj(seg[1:-1]) ** 2) * seg[:-2]
    m1 = np.abs(z1)
    good1 = v1 & (m1 > 1e-18)
    if int(np.count_nonzero(good1)) < 6:
        return 0.0, 0.0
    mean1 = np.mean(z1[good1] / m1[good1])
    coh1 = float(abs(mean1))
    # phase(z1) = -2*pi*c  =>  c = -angle(mean1) / (2*pi) mod 1
    c = (-float(np.angle(mean1)) / (2.0 * math.pi)) % 1.0

    # Refine with D = 2, 4, 8, ... up to L // 4
    D = 2
    while 2 * D < L and (L - 2 * D) >= 6:
        vD = seg_valid[: L - 2 * D] & seg_valid[D : L - D] & seg_valid[2 * D :]
        zD = seg[2 * D :] * (np.conj(seg[D : L - D]) ** 2) * seg[: L - 2 * D]
        mD = np.abs(zD)
        goodD = vD & (mD > 1e-18)
        if int(np.count_nonzero(goodD)) < 4:
            break
        meanD = np.mean(zD[goodD] / mD[goodD])
        if float(abs(meanD)) < 0.55:
            break
        # Measured phase is -2*pi*c*D^2 (mod 2*pi); unwrap relative to current c
        meas = -float(np.angle(meanD)) / (2.0 * math.pi)  # mod 1
        pred = c * float(D * D)
        diff = ((meas - pred + 0.5) % 1.0) - 0.5
        c = (c + diff / float(D * D)) % 1.0
        D *= 2

    return float(c), coh1


def _coherent_zc_fit(
    seg: np.ndarray,
    seg_valid: np.ndarray,
    n_zc: int,
    u: int,
    nfft_p: int,
    ncp_nom: float,
) -> Tuple[float, int, float]:
    """Score (n_zc, u) by coherent linear-phase match and resolve cyclic shift ``q``.

    Returns ``(fit_score, q_best, residual_slope_rad_per_bin)``.
    """
    L = int(seg.size)
    m = np.arange(L, dtype=np.int64)
    x0 = _zc_seq(n_zc, u, m, q=0)
    r = np.zeros(L, dtype=np.complex128)
    r[seg_valid] = seg[seg_valid] * np.conj(x0[seg_valid])
    denom = float(np.sum(np.abs(r[seg_valid])))
    if denom <= 1e-30:
        return 0.0, 0, 0.0

    # Zero-padded FFT finds global maximum over all linear phase slopes θ in O(L log L)
    n_zp = _pow2_at_least(max(512, L * 8))
    spec = np.fft.fft(r, n_zp)
    pk_bin = int(np.argmax(np.abs(spec)))
    fit_score = float(abs(spec[pk_bin]) / denom)

    # Exact linear phase slope s (rad/bin) of r[k] ≈ A * exp(j * s * k)
    # Note FFT evaluates sum r[k] exp(-j 2pi k pk_bin / n_zp), so peak at pk_bin means s = +2pi pk_bin / n_zp
    pk_ref = _parabolic(np.abs(spec), pk_bin)
    if pk_ref >= n_zp / 2.0:
        pk_ref -= float(n_zp)
    s_raw = 2.0 * math.pi * pk_ref / float(n_zp)  # rad/bin in [-pi, pi]

    # Resolve cyclic shift q:
    # X(m+q) = X(m) * exp(-j 2pi u q m / N) * exp(-j pi u q(q+1) / N)
    # Dividing Y by X(m+q) gives residual slope: s_res(q) = wrap(s_raw + 2pi u q / N).
    # First check q=0: if s_raw is already within a reasonable CP timing offset, prefer q=0
    # so small timing jitter never triggers a spurious cyclic shift!
    max_cp_slope = 2.0 * math.pi * max(12.0, float(ncp_nom)) / float(max(nfft_p, L))
    if abs(s_raw) <= max_cp_slope:
        q_best = 0
        s_best = s_raw
    else:
        qs = np.arange(n_zc, dtype=np.float64)
        s_all = ((s_raw + 2.0 * np.pi * float(u) * qs / float(n_zc) + np.pi) % (2.0 * np.pi)) - np.pi
        q_best = int(np.argmin(np.abs(s_all)))
        s_best = float(s_all[q_best])

    return float(fit_score), int(q_best), float(s_best)


def _detect_zc_symbols(
    Y_span: np.ndarray,
    span_valid: np.ndarray,
    k_lo: int,
    nfft_p: int,
    ncp_nom: float,
    zc_coherence: float,
) -> Tuple[List[dict], np.ndarray]:
    """Stage 6: Scan every symbol for full-band or sub-band Zadoff-Chu sequences.

    Returns ``(zc_entries, per_sym_peak_coherence)``.
    """
    n_sym, L = Y_span.shape
    sym_cohs = np.zeros(n_sym, dtype=np.float64)
    zc_entries: List[dict] = []

    if n_sym < 2 or L < 12:
        return zc_entries, sym_cohs

    # Multiple-testing guard: on wide bands (e.g. 1200 carriers), random 16-carrier windows
    # can hit ~0.71 by chance. Raise effective coherence floor slightly with log(L).
    eff_zc_coh = max(float(zc_coherence), min(0.84, float(zc_coherence) + 0.05 * math.log10(max(float(L) / 64.0, 1.0))))

    for si in range(n_sym):
        row = Y_span[si]
        _, pk_coh, (seg_a, seg_b) = _symbol_zc_coherence_profile(row, span_valid, zc_coherence=zc_coherence)
        sym_cohs[si] = pk_coh
        seg_len = seg_b - seg_a
        if pk_coh < eff_zc_coh or seg_len < 12:
            continue
        # Sub-band ZC inside a wide band must be at least 20 carriers (e.g. LTE PSS=62)
        if seg_len < int(0.5 * L) and seg_len < 20:
            continue

        seg = row[seg_a:seg_b]
        seg_v = span_valid[seg_a:seg_b]
        if int(np.count_nonzero(seg_v)) < 12:
            continue

        # Amplitude flatness check (CV < 0.38 rejects multi-ring QAM / narrowband spurs)
        mags = np.abs(seg[seg_v])
        mean_m = float(np.mean(mags))
        if mean_m <= 1e-18 or (float(np.std(mags)) / mean_m) > 0.38:
            continue

        # Multi-lag chirp rate estimation c = u / N_zc mod 1
        c, _ = _estimate_chirp_rate_multilag(seg, seg_v)
        # Reject trivial constant/linear-phase chirps (< 0.45 full quadratic cycle across segment)
        # Note: DJI u=600, N=601 has min(c, 1-c) = 1/601 => 1.0 full cycle, cleanly accepted!
        c_min = min(c, 1.0 - c)
        if c_min * float(seg_len) < 0.45:
            continue

        # Build candidate N_zc lengths: primes in [0.5*seg_len, 1.5*seg_len], seg_len±1,
        # exact full-span L (only if segment covers > 70% of L), and standard {63, 139, 839}
        cand_ns = set()
        lo_n = max(13, int(round(0.5 * seg_len)))
        hi_n = min(4096, int(round(1.5 * seg_len)) + 2)
        for cand_n in range(lo_n, hi_n + 1):
            if _is_prime(cand_n):
                cand_ns.add(cand_n)
        for cand_n in (seg_len - 1, seg_len, seg_len + 1):
            if cand_n >= 13:
                cand_ns.add(cand_n)
        if seg_len >= int(0.70 * L):
            for cand_n in (L - 1, L, L + 1):
                if cand_n >= 13:
                    cand_ns.add(cand_n)
        for std_n in _STANDARD_ZC_LENGTHS:
            if std_n <= max(int(round(1.5 * seg_len)), 64) and std_n >= int(0.5 * seg_len):
                cand_ns.add(std_n)

        # Rank by rational root mismatch |c * N - u|
        scored_nu: List[Tuple[float, int, int]] = []
        for n_zc in cand_ns:
            u = int(round(c * float(n_zc))) % n_zc
            if u == 0 or math.gcd(u, n_zc) != 1:
                continue
            err = abs(((c * float(n_zc) - float(u) + 0.5) % 1.0) - 0.5)
            # Slight tie-break bonus for prime N and exact match to seg_len
            pen = err + (0.0 if _is_prime(n_zc) else 0.004) + (0.0 if abs(n_zc - seg_len) <= 1 else 0.002)
            scored_nu.append((pen, n_zc, u))
        if not scored_nu:
            continue
        scored_nu.sort(key=lambda t: t[0])

        # Coherently validate top candidates (require higher fit on sub-band segments to reject random chirps)
        min_fit = 0.86 if seg_len < int(0.5 * L) else 0.78
        best_fit = None
        for _, n_zc, u in scored_nu[:10]:
            fit, q_best, s_res = _coherent_zc_fit(seg, seg_v, n_zc, u, nfft_p, ncp_nom)
            if fit < min_fit:
                continue
            # Score with tiny preference for prime & exact segment length on near-ties
            tie_bonus = (0.006 if _is_prime(n_zc) else 0.0) + (0.004 if abs(n_zc - seg_len) <= 1 else 0.0)
            rank_val = fit + tie_bonus
            if best_fit is None or rank_val > best_fit[0] or (
                abs(rank_val - best_fit[0]) < 1e-4 and n_zc < best_fit[2]
            ):
                best_fit = (rank_val, fit, n_zc, u, q_best, s_res)

        if best_fit is None:
            continue

        _, fit_score, n_zc, u, q_best, s_res = best_fit
        # Estimate fit SNR from residual
        m_seg = np.arange(seg_len, dtype=np.int64)
        x_ref = _zc_seq(n_zc, u, m_seg, q=q_best)
        # Estimate smooth channel on segment to compute residual SNR
        h_raw = np.zeros(seg_len, dtype=np.complex128)
        h_raw[seg_v] = seg[seg_v] / x_ref[seg_v]
        # Remove residual slope before computing residual variance
        h_flat = h_raw[seg_v] * np.exp(-1j * s_res * m_seg[seg_v])
        h_mean = np.mean(h_flat)
        res_pwr = float(np.mean(np.abs(h_flat - h_mean) ** 2))
        sig_pwr = max(float(abs(h_mean) ** 2), 1e-30)
        zc_snr_db = float(10.0 * math.log10(max(sig_pwr / max(res_pwr, 1e-12), 1e-6)))

        zc_entries.append({
            "index": int(si),
            "seg_a": int(seg_a),
            "seg_b": int(seg_b),
            "carriers": [int(k_lo + seg_a), int(k_lo + seg_b - 1)],
            "N_zc": int(n_zc),
            "u": int(u),
            "q": int(q_best),
            "coherence": float(pk_coh),
            "fit": float(fit_score),
            "snr_db": zc_snr_db,
            "slope": float(s_res),
            "x_ref": x_ref,
        })

    # If every single symbol looks like a ZC chirp, there are no data symbols to equalize
    if len(zc_entries) >= n_sym:
        return [], sym_cohs
    return zc_entries, sym_cohs


# ---------------------------------------------------------------------------
# Stage 7 & 8: Channel Equalization (ZC + Blind) & Per-Symbol DD Tracking
# ---------------------------------------------------------------------------


def _smooth_channel_with_slope(h_raw: np.ndarray, valid: np.ndarray, half_win: int = 2) -> np.ndarray:
    """Smooth a complex channel estimate along frequency without attenuating linear phase ramps."""
    L = int(h_raw.size)
    idx = np.arange(L, dtype=np.float64)
    v_pair = valid[:-1] & valid[1:]
    if np.any(v_pair):
        slope = float(np.angle(np.sum(h_raw[1:][v_pair] * np.conj(h_raw[:-1][v_pair]))))
    else:
        slope = 0.0
    derot = h_raw * np.exp(-1j * slope * idx)
    # Fill any isolated invalid bins (e.g. punctured DC) by linear interpolation of neighbors
    valid_idx = np.flatnonzero(valid)
    if valid_idx.size == 0:
        return np.ones(L, dtype=np.complex128)
    re_interp = np.interp(idx, valid_idx.astype(np.float64), derot.real[valid_idx])
    im_interp = np.interp(idx, valid_idx.astype(np.float64), derot.imag[valid_idx])
    filled = re_interp + 1j * im_interp

    w = 2 * half_win + 1
    if L >= w:
        kernel = np.ones(w, dtype=np.float64) / float(w)
        # Edge-padded convolution so outer carriers don't drop in amplitude
        padded = np.pad(filled, half_win, mode="edge")
        sm = np.convolve(padded, kernel, mode="valid")
    else:
        sm = filled
    return sm * np.exp(1j * slope * idx)


def _fft_symbol_timing_tau(
    z_row: np.ndarray,
    bins: np.ndarray,
    nfft_p: int,
    order: int,
    max_tau: float,
) -> Tuple[float, float]:
    """Fast O(L log L) optimal residual sample-timing offset τ for one symbol.

    Maximizes ``|mean((z_k/|z_k|)^M * exp(j 2pi k (M*tau/Nfft_p)))|`` via a single
    zero-padded FFT restricted to ``|tau| <= max_tau``.
    Returns ``(tau_samples, peak_coherence)``.
    """
    L = int(z_row.size)
    if L < 4 or max_tau <= 0.0:
        return 0.0, 0.0
    mag = np.abs(z_row)
    valid_cnt = int(np.count_nonzero(mag > 1e-12))
    if valid_cnt < 4:
        return 0.0, 0.0
    unit_m = np.where(mag > 1e-12, (z_row / np.maximum(mag, 1e-12)) ** int(order), 0.0 + 0.0j)
    b0 = int(bins[0])
    span_len = int(bins[-1] - b0) + 1
    grid = np.zeros(span_len, dtype=np.complex128)
    grid[bins - b0] = unit_m

    n_zp = _pow2_at_least(max(1024, span_len * 8))
    # IFFT computes (1/n_zp) * sum grid[m] exp(+j 2pi m r / n_zp)
    spec = np.fft.ifft(grid, n_zp) * float(n_zp)
    mags = np.abs(spec) / float(valid_cnt)

    max_r = int(min(n_zp // 2 - 1, math.ceil(float(max_tau) * float(order) * float(n_zp) / float(nfft_p))))
    if max_r < 1:
        return 0.0, 0.0
    pos_mags = mags[: max_r + 1]
    neg_mags = mags[n_zp - max_r :]
    win_mags = np.concatenate([neg_mags, pos_mags])
    k = int(np.argmax(win_mags))
    pk_coh = float(win_mags[k])
    k_ref = _parabolic(win_mags, k)
    r_signed = k_ref - float(max_r)
    tau = (r_signed / float(n_zp)) * (float(nfft_p) / float(order))
    return float(np.clip(tau, -max_tau, max_tau)), pk_coh


def _blind_channel_estimate(
    Y_act: np.ndarray,
    bins_act: np.ndarray,
    nfft_p: int,
    forced_mod: str,
) -> Tuple[np.ndarray, int]:
    """Stage 7b: Blind per-carrier M-th-power channel estimate with unwrapped phase across carriers.

    Measures per-carrier ``A_k = sum_i Y[i,k]^M / |Y[i,k]|^(M-2)`` across all symbols
    (removing only scalar inter-symbol CPE drift first), then unwraps ``angle(A_k)`` across
    frequency and divides by M. Preserves arbitrary smooth multipath phase with one global 2π/M ambiguity.
    """
    n_sym, n_act = Y_act.shape
    mag_rms = np.sqrt(np.mean(np.abs(Y_act) ** 2, axis=0))
    mag_rms = np.maximum(mag_rms, 1e-12)
    Y_norm = Y_act / mag_rms[None, :]

    # Determine M (2, 4, or 8) via per-carrier M-th-power coherence (channel-invariant!)
    forced_u = str(forced_mod).upper()
    if forced_u in _PHASE_ORDER:
        M = _PHASE_ORDER[forced_u]
    else:
        # Per-carrier coherence |mean_i (Y[i,k]/|Y[i,k]|)^M| is completely invariant to H[k]!
        U = Y_norm / np.maximum(np.abs(Y_norm), 1e-12)
        c2 = float(np.mean(np.abs(np.mean(U ** 2, axis=0))))
        c4 = float(np.mean(np.abs(np.mean(U ** 4, axis=0))))
        c8 = float(np.mean(np.abs(np.mean(U ** 8, axis=0))))
        # Noise floor of |mean of n_sym unit phasors| is ~sqrt(pi/4)/sqrt(n_sym)
        nf = 0.89 / math.sqrt(max(float(n_sym), 1.0))
        if c2 > max(0.50, nf * 2.2):
            M = 2
        elif c8 > max(0.28, nf * 1.5) and c8 > 1.5 * c4:
            M = 8
        elif c4 > max(0.18, nf * 1.15) or c4 >= c8 * 0.75:
            M = 4
        else:
            M = 8

    # On variable-CP bursts (e.g. LTE 160/144), different symbols can have distinct timing offsets
    # before equalization. Align per-symbol timing relative to median tau ONLY when each symbol's
    # M-th-power peak is statistically strong (high-SNR PSK), leaving QAM untouched.
    Y_acc = Y_norm
    sig_thr_b = max(0.45, 4.0 / math.sqrt(max(float(n_act), 1.0)))
    taus_b = np.zeros(n_sym, dtype=np.float64)
    strong_b = np.zeros(n_sym, dtype=bool)
    for si in range(n_sym):
        tau_i, pk_i = _fft_symbol_timing_tau(Y_norm[si], bins_act, nfft_p, M, max_tau=20.0)
        if pk_i >= sig_thr_b:
            taus_b[si] = tau_i
            strong_b[si] = True
    if int(np.count_nonzero(strong_b)) >= max(2, n_sym // 2):
        tau_med = float(np.median(taus_b[strong_b]))
        dtau = taus_b - tau_med
        if float(np.max(np.abs(dtau[strong_b]))) > 0.25:
            Y_acc = Y_norm.copy()
            for si in range(n_sym):
                if strong_b[si]:
                    Y_acc[si] *= np.exp(1j * 2.0 * np.pi * bins_act * dtau[si] / float(nfft_p))

    # Per-carrier M-th power: A_k = sum_i Y_acc[i, k]^M / |Y_acc[i, k]|^(M-2)
    mags_a = np.maximum(np.abs(Y_acc), 1e-12)
    A_k = np.sum((Y_acc ** M) / (mags_a ** max(0, M - 2)), axis=0)
    # Remove bulk linear phase slope BEFORE smoothing so rapid timing wraps don't attenuate A_k
    dk = np.diff(bins_act)
    adj = dk == 1
    if np.any(adj):
        slope_m = float(np.angle(np.sum(A_k[1:][adj] * np.conj(A_k[:-1][adj]))))
    else:
        slope_m = 0.0
    A_flat = A_k * np.exp(-1j * slope_m * bins_act)
    # Smooth A_flat across frequency before unwrapping: any physical CP-OFDM channel
    # has delay spread <= Ncp, so H[k] is smooth across several subcarriers; smoothing
    # suppresses 16/64/256-QAM per-carrier M-th-power variance and prevents 2pi/M slips.
    if n_act >= 9:
        w_sm = min(9, max(5, (n_act // 8) | 1))
        ker = np.hanning(w_sm + 2)[1:-1]
        ker /= np.sum(ker)
        pad_h = w_sm // 2
        A_flat = np.convolve(np.pad(A_flat, pad_h, mode="edge"), ker, mode="valid")
    elif n_act >= 5:
        A_flat = np.convolve(np.pad(A_flat, 1, mode="edge"), np.array([0.25, 0.5, 0.25]), mode="valid")
    phi_flat = np.unwrap(np.angle(A_flat))
    phi_k = (phi_flat + slope_m * bins_act) / float(M)

    # Lightly smooth RMS amplitude across frequency so finite-symbol QAM amplitude variance doesn't inflate EVM
    if n_act >= 5:
        mag_sm = np.convolve(np.pad(mag_rms, 2, mode="edge"), np.array([0.15, 0.20, 0.30, 0.20, 0.15]), mode="valid")
    else:
        mag_sm = mag_rms
    H_k = np.maximum(mag_sm, 1e-12) * np.exp(1j * phi_k)
    return H_k, M


def _build_zc_channel_grid(
    Y_span: np.ndarray,
    span_valid: np.ndarray,
    zc_entries: List[dict],
    data_indices: List[int],
    k_lo: int,
    nfft_p: int,
    forced_mod: str,
) -> np.ndarray:
    """Stage 7a: Build time-interpolated channel matrix ``H[sym, carrier]`` across active carriers.

    For sub-band ZC (e.g. LTE PSS), anchors the blind unwrapped channel phase curve onto
    the ZC segment's absolute phase & slope so outer carriers handle multipath AND keep
    absolute phase reference.
    """
    n_sym, L = Y_span.shape
    m_full = np.arange(L, dtype=np.float64)
    active_local = np.flatnonzero(span_valid)
    bins_act = (k_lo + active_local).astype(np.int64)

    # Pre-compute blind channel phase on active carriers ONLY if any ZC is sub-band
    is_subband = any((e["seg_b"] - e["seg_a"]) < int(0.85 * L) for e in zc_entries)
    blind_phase_full: Optional[np.ndarray] = None
    if is_subband and data_indices:
        Y_data_act = Y_span[np.asarray(data_indices, dtype=np.int64)][:, active_local]
        H_blind_act, _ = _blind_channel_estimate(Y_data_act, bins_act, nfft_p, forced_mod)
        blind_phase_act = np.unwrap(np.angle(H_blind_act))
        blind_phase_full = np.interp(m_full, active_local.astype(np.float64), blind_phase_act)

    # Estimate H[k] at each ZC symbol
    zc_channels: List[Tuple[int, np.ndarray]] = []
    for entry in sorted(zc_entries, key=lambda e: e["index"]):
        si = entry["index"]
        seg_a, seg_b = entry["seg_a"], entry["seg_b"]
        seg_v = span_valid[seg_a:seg_b]
        x_ref = entry["x_ref"]
        h_seg_raw = np.zeros(seg_b - seg_a, dtype=np.complex128)
        h_seg_raw[seg_v] = Y_span[si, seg_a:seg_b][seg_v] / x_ref[seg_v]
        h_seg = _smooth_channel_with_slope(h_seg_raw, seg_v, half_win=2)

        if seg_a == 0 and seg_b == L:
            h_full = h_seg
        else:
            # Extend sub-band ZC to all L carriers
            seg_m = np.arange(seg_a, seg_b, dtype=np.float64)
            seg_mag = float(np.median(np.abs(h_seg[seg_v])))
            seg_ph = np.unwrap(np.angle(h_seg))
            if blind_phase_full is not None:
                # Anchor blind unwrapped phase curve to ZC segment's exact constant phase offset ONLY
                # (never extrapolate a noisy local slope from a narrow 62-carrier sub-band out 20x to 1200 carriers!)
                a_off = float(np.angle(np.mean(np.exp(1j * (seg_ph[seg_v] - blind_phase_full[seg_a:seg_b][seg_v])))))
                full_ph = blind_phase_full + a_off
            else:
                b_sl, a_off = np.polyfit(seg_m[seg_v], seg_ph[seg_v], 1)
                full_ph = a_off + b_sl * m_full
            # Use RMS magnitude on outer carriers scaled to match ZC segment magnitude
            outer_rms = np.sqrt(np.mean(np.abs(Y_span[data_indices]) ** 2, axis=0)) if data_indices else np.full(L, seg_mag)
            seg_rms = float(np.median(outer_rms[seg_a:seg_b][seg_v])) if np.any(seg_v) else seg_mag
            scale_mag = seg_mag / max(seg_rms, 1e-12)
            h_full = (outer_rms * scale_mag) * np.exp(1j * full_ph)
            h_full[seg_a:seg_b] = h_seg

        zc_channels.append((si, h_full))

    # Interpolate H[si, k] linearly in time for every symbol
    H_grid = np.empty((n_sym, L), dtype=np.complex128)
    if len(zc_channels) == 1:
        H_grid[:] = zc_channels[0][1][None, :]
    else:
        zc_pos = [t[0] for t in zc_channels]
        zc_hs = [t[1] for t in zc_channels]
        for si in range(n_sym):
            if si <= zc_pos[0]:
                # Clamp magnitude, extrapolate small linear phase drift gently from first pair
                s0, s1 = zc_pos[0], zc_pos[1]
                H0, H1 = zc_hs[0], zc_hs[1]
                alpha = float(si - s0) / float(s1 - s0)
                # Clamp extrapolation distance to avoid blowing up far outside ZC bracket
                alpha_c = max(-2.5, alpha)
                dH = H1 * np.conj(H0)
                v_pair = span_valid[:-1] & span_valid[1:]
                ds = float(np.angle(np.sum(dH[1:][v_pair] * np.conj(dH[:-1][v_pair])))) if np.any(v_pair) else 0.0
                dc = float(np.angle(np.sum(dH[span_valid] * np.exp(-1j * ds * m_full[span_valid]))))
                H_grid[si] = H0 * np.exp(1j * alpha_c * (dc + ds * m_full))
            elif si >= zc_pos[-1]:
                s0, s1 = zc_pos[-2], zc_pos[-1]
                H0, H1 = zc_hs[-2], zc_hs[-1]
                alpha = float(si - s1) / float(s1 - s0)
                alpha_c = min(2.5, alpha)
                dH = H1 * np.conj(H0)
                v_pair = span_valid[:-1] & span_valid[1:]
                ds = float(np.angle(np.sum(dH[1:][v_pair] * np.conj(dH[:-1][v_pair])))) if np.any(v_pair) else 0.0
                dc = float(np.angle(np.sum(dH[span_valid] * np.exp(-1j * ds * m_full[span_valid]))))
                H_grid[si] = H1 * np.exp(1j * alpha_c * (dc + ds * m_full))
            else:
                # Find bracketing pair [s0, s1]
                j = 0
                while j < len(zc_pos) - 2 and zc_pos[j + 1] < si:
                    j += 1
                s0, s1 = zc_pos[j], zc_pos[j + 1]
                H0, H1 = zc_hs[j], zc_hs[j + 1]
                alpha = float(si - s0) / float(s1 - s0)
                dH = H1 * np.conj(H0)
                v_pair = span_valid[:-1] & span_valid[1:]
                ds = float(np.angle(np.sum(dH[1:][v_pair] * np.conj(dH[:-1][v_pair])))) if np.any(v_pair) else 0.0
                dc = float(np.angle(np.sum(dH[span_valid] * np.exp(-1j * ds * m_full[span_valid]))))
                mag_i = (1.0 - alpha) * np.abs(H0) + alpha * np.abs(H1)
                ph_i = np.angle(H0) + alpha * (dc + ds * m_full)
                H_grid[si] = mag_i * np.exp(1j * ph_i)

    return H_grid[:, active_local]


# ---------------------------------------------------------------------------
# Stage 9: Constellations, Classification, EVM, MER, Vectorized Gray Demap
# ---------------------------------------------------------------------------


def _pam_levels(bits_per_axis: int) -> np.ndarray:
    n = 1 << int(bits_per_axis)
    return np.arange(-(n - 1), n, 2, dtype=np.float64)


def constellation_points(modulation: str) -> np.ndarray:
    """Unit-average-power constellation points for BPSK, QPSK, 8PSK, 16/64/256-QAM."""
    name = str(modulation).upper()
    if name == "BPSK":
        return np.array([-1.0 + 0.0j, 1.0 + 0.0j], dtype=np.complex128)
    if name == "8PSK":
        k = np.arange(8, dtype=np.float64)
        return np.exp(1j * 2.0 * np.pi * k / 8.0)
    bits_axis = {"QPSK": 1, "16QAM": 2, "64QAM": 3, "256QAM": 4}[name]
    lev = _pam_levels(bits_axis)
    scale = math.sqrt(2.0 * float(np.mean(lev ** 2)))
    ii, qq = np.meshgrid(lev, lev, indexing="xy")
    return ((ii + 1j * qq).ravel() / scale).astype(np.complex128)


_QAM_SCALE = {
    4: math.sqrt(2.0),          # QPSK: levels [-1, +1]
    16: math.sqrt(10.0),        # 16QAM: levels [-3, -1, 1, 3]
    64: math.sqrt(42.0),        # 64QAM: levels [-7..+7]
    256: math.sqrt(170.0),      # 256QAM: levels [-15..+15]
}


def _slice_nearest(symbols: np.ndarray, points: np.ndarray) -> np.ndarray:
    """Exact O(N) closed-form hard slicer for BPSK/QPSK/8PSK/16/64/256-QAM."""
    z = np.asarray(symbols, dtype=np.complex128)
    m = int(points.size)
    if m == 2:
        return np.where(z.real >= 0.0, 1.0, -1.0).astype(np.complex128)
    if m == 4:
        inv_s = 1.0 / _QAM_SCALE[4]
        return (np.where(z.real >= 0.0, inv_s, -inv_s) + 1j * np.where(z.imag >= 0.0, inv_s, -inv_s))
    if m == 8:
        idx = np.rint(np.angle(z) * (4.0 / math.pi)).astype(np.int64) & 7
        return points[idx]
    if m in _QAM_SCALE:
        scale = _QAM_SCALE[m]
        L = int(round(math.sqrt(m)))
        lim = float(L - 1)
        re = np.clip(np.rint((z.real * scale + lim) * 0.5) * 2.0 - lim, -lim, lim) / scale
        im = np.clip(np.rint((z.imag * scale + lim) * 0.5) * 2.0 - lim, -lim, lim) / scale
        return re + 1j * im
    # Generic fallback
    flat = z.ravel()
    n = flat.size
    out = np.empty(n, dtype=np.complex128)
    chunk = 8192
    for i in range(0, n, chunk):
        seg = flat[i : i + chunk]
        d2 = (seg.real[:, None] - points.real[None, :]) ** 2 + (seg.imag[:, None] - points.imag[None, :]) ** 2
        out[i : i + chunk] = points[np.argmin(d2, axis=1)]
    return out.reshape(z.shape)


def _evm_pct(symbols: np.ndarray, decided: np.ndarray) -> float:
    err = float(np.mean(np.abs(symbols - decided) ** 2))
    ref = float(np.mean(np.abs(decided) ** 2))
    if ref <= 1e-30:
        return 100.0
    return float(100.0 * math.sqrt(err / ref))


def _gaussian_ll(symbols: np.ndarray, points: np.ndarray, sigma2_init: float) -> float:
    """Gaussian-mixture log-likelihood with 4-step EM variance estimation.

    Uses separable 1D PAM likelihoods for square QAM (O(sqrt(M)) instead of O(M)) and
    evaluates on up to 4096 evenly-strided REs for speed with sub-millinat accuracy.
    """
    flat = np.asarray(symbols, dtype=np.complex128).ravel()
    n = flat.size
    if n == 0:
        return -1e30

    if n > 4096:
        stride = max(1, n // 4096)
        sub = flat[::stride]
    else:
        sub = flat
    n_sub = sub.size
    m = int(points.size)

    sigma2 = max(float(sigma2_init), 0.04)
    if m in _QAM_SCALE:
        # Separable 1D PAM levels on I and Q axes: O(sqrt(M)) per axis instead of O(M)!
        scale_q = _QAM_SCALE[m]
        L = int(round(math.sqrt(m)))
        lev = np.arange(-(L - 1), L, 2, dtype=np.float64) / scale_q
        dx2 = (sub.real[:, None] - lev[None, :]) ** 2
        dy2 = (sub.imag[:, None] - lev[None, :]) ** 2
        for _ in range(4):
            sc = max(sigma2, 1e-6)
            lx = -dx2 / sc
            lx -= np.max(lx, axis=1, keepdims=True)
            wx = np.exp(lx)
            wx /= np.maximum(np.sum(wx, axis=1, keepdims=True), 1e-30)
            ly = -dy2 / sc
            ly -= np.max(ly, axis=1, keepdims=True)
            wy = np.exp(ly)
            wy /= np.maximum(np.sum(wy, axis=1, keepdims=True), 1e-30)
            sigma2 = max(float(np.mean(np.sum(wx * dx2, axis=1) + np.sum(wy * dy2, axis=1))), 1e-6)
        sc = max(sigma2, 1e-6)
        mx = -dx2 / sc
        px = np.max(mx, axis=1, keepdims=True)
        ll_x = px.ravel() + np.log(np.mean(np.exp(mx - px), axis=1) + 1e-30)
        my = -dy2 / sc
        py = np.max(my, axis=1, keepdims=True)
        ll_y = py.ravel() + np.log(np.mean(np.exp(my - py), axis=1) + 1e-30)
        mean_ll = float(np.mean(ll_x + ll_y)) - math.log(math.pi * sc)
        return float(mean_ll * n)

    d2_sub = (sub.real[:, None] - points.real[None, :]) ** 2 + (sub.imag[:, None] - points.imag[None, :]) ** 2
    for _ in range(4):
        sc = max(sigma2, 1e-6)
        log_w = -d2_sub / sc
        log_w -= np.max(log_w, axis=1, keepdims=True)
        w = np.exp(log_w)
        w /= np.maximum(np.sum(w, axis=1, keepdims=True), 1e-30)
        sigma2 = max(float(np.mean(np.sum(w * d2_sub, axis=1))), 1e-6)

    sc = max(sigma2, 1e-6)
    metric = -d2_sub / sc
    peak = np.max(metric, axis=1, keepdims=True)
    mean_ll = float(np.mean(peak.ravel() + np.log(np.mean(np.exp(metric - peak), axis=1) + 1e-30))) - math.log(math.pi * sc)
    return float(mean_ll * n)


def _global_rotation(symbols: np.ndarray, points: np.ndarray, order: int) -> np.ndarray:
    meas = np.mean(np.asarray(symbols, dtype=np.complex128) ** int(order))
    targ = np.mean(np.asarray(points, dtype=np.complex128) ** int(order))
    if abs(meas) < 1e-12 or abs(targ) < 1e-8:
        return symbols
    delta = float(np.angle(targ * np.conj(meas)))
    return symbols * np.exp(1j * delta / float(order))


def demap_symbols(symbols: np.ndarray, modulation: str) -> str:
    """Fast vectorized Gray demapping matching ``ofdm_plugin_plan.md`` Stage 9.5.

    - BPSK: sign of I (- -> '0', + -> '1').
    - 8PSK: Gray code on phase index ``round(angle * 8 / (2*pi)) mod 8`` (MSB first).
    - Square QAM (QPSK/16/64/256QAM): I half-bits first, then Q half-bits, each PAM
      axis Gray-coded MSB first with levels in ascending order.
    """
    name = str(modulation).upper()
    z = np.asarray(symbols, dtype=np.complex128).ravel()
    if z.size == 0:
        return ""

    if name == "BPSK":
        bits = (z.real >= 0.0).astype(np.uint8)
        return (bits + ord("0")).tobytes().decode("ascii")

    if name == "8PSK":
        idx = np.rint(np.angle(z) * (8.0 / (2.0 * np.pi))).astype(np.int64) % 8
        gray = idx ^ (idx >> 1)
        lut = np.array([f"{g:03b}" for g in range(8)])
        return "".join(lut[gray].tolist())

    bits_axis = {"QPSK": 1, "16QAM": 2, "64QAM": 3, "256QAM": 4}[name]
    n_lev = 1 << bits_axis
    lev = _pam_levels(bits_axis)
    scale = math.sqrt(2.0 * float(np.mean(lev ** 2)))
    # Uniform spacing of 2 between levels [-(n_lev-1) .. +(n_lev-1)]
    i_idx = np.clip(np.rint((z.real * scale + (n_lev - 1)) * 0.5).astype(np.int64), 0, n_lev - 1)
    q_idx = np.clip(np.rint((z.imag * scale + (n_lev - 1)) * 0.5).astype(np.int64), 0, n_lev - 1)
    i_gray = i_idx ^ (i_idx >> 1)
    q_gray = q_idx ^ (q_idx >> 1)

    # Combine I bits (high) and Q bits (low) into a single lookup index
    comb = (i_gray << bits_axis) | q_gray
    total_b = 2 * bits_axis
    lut = np.array([f"{v:0{total_b}b}" for v in range(1 << total_b)])
    return "".join(lut[comb].tolist())


def _dd_track_and_refine(
    Z_in: np.ndarray,
    bins_act: np.ndarray,
    nfft_p: int,
    mod_name: str,
    preserve_abs_phase: bool,
    max_tau: float,
    refine_per_carrier: bool = False,
) -> Tuple[np.ndarray, np.ndarray]:
    """Stage 8: Per-symbol fast timing-slope + DD CPE/slope tracking (and optional per-carrier refinement).

    NOTE: ``refine_per_carrier`` MUST be False during modulation classification so dense
    constellations (64QAM/256QAM) cannot overfit per-carrier noise and beat simpler modulations.
    """
    n_sym, n_act = Z_in.shape
    pts = constellation_points(mod_name)
    M = _PHASE_ORDER[mod_name]
    Z = Z_in.copy()

    # Step 8a: Fast per-symbol FFT timing-slope alignment — ONLY apply when the M-th-power
    # peak is statistically significant AND strictly improves symbol constellation fit
    # (handles large variable-CP jumps without ever degrading already-aligned QAM symbols).
    sig_thr = max(0.35, 3.8 / math.sqrt(max(float(n_act), 1.0)))
    for si in range(n_sym):
        tau, pk_coh = _fft_symbol_timing_tau(Z[si], bins_act, nfft_p, M, max_tau=max_tau)
        if pk_coh >= sig_thr and abs(tau) > 0.10:
            z_cur = Z[si]
            z_cand = z_cur * np.exp(1j * 2.0 * np.pi * bins_act * tau / float(nfft_p))
            if not preserve_abs_phase:
                # Compare best-rotation error so a global phase offset doesn't mask a genuine tau fix
                z_cur_r = _global_rotation(z_cur[None, :], pts, M)[0]
                z_cand_r = _global_rotation(z_cand[None, :], pts, M)[0]
            else:
                z_cur_r, z_cand_r = z_cur, z_cand
            err_cur = float(np.mean(np.abs(z_cur_r - _slice_nearest(z_cur_r, pts)) ** 2))
            err_cand = float(np.mean(np.abs(z_cand_r - _slice_nearest(z_cand_r, pts)) ** 2))
            if err_cand < err_cur * 0.95:
                Z[si] = z_cand

    if not preserve_abs_phase:
        Z = _global_rotation(Z, pts, M)

    # Step 8b: 2 iterations of decision-directed per-symbol (alpha_i, beta_i)
    # Use weighted linear least-squares on unwrapped residual phase (variance O(1/L^3)),
    # NOT lag-1 differences (variance O(1/L), which blows up on wide 200..1200 carrier bands!).
    max_cpe = (math.pi / float(M)) * 0.85 if preserve_abs_phase else math.pi
    bins_f = bins_act.astype(np.float64)
    for _ in range(2):
        for si in range(n_sym):
            z = Z[si]
            d = _slice_nearest(z, pts)
            cur_err = float(np.mean(np.abs(z - d) ** 2))
            e = z * np.conj(d)
            w = np.abs(e)
            w_sum = float(np.sum(w))
            if w_sum <= 1e-18:
                continue
            alpha0 = float(np.angle(np.sum(e)))
            # Small residual phase around alpha0 in (-pi, pi]
            phi_res = np.angle(e * np.exp(-1j * alpha0))
            k_bar = float(np.sum(w * bins_f) / w_sum)
            dk_c = bins_f - k_bar
            denom_k = float(np.sum(w * dk_c * dk_c))
            beta = float(np.sum(w * dk_c * phi_res) / denom_k) if denom_k > 1e-12 else 0.0
            # Re-evaluate total alpha at bins_f = 0 after removing beta
            alpha = float(np.angle(np.sum(e * np.exp(-1j * beta * bins_f))))
            if preserve_abs_phase:
                alpha = float(np.clip(alpha, -max_cpe, max_cpe))
            z_new = z * np.exp(-1j * (alpha + beta * bins_f))
            d_new = _slice_nearest(z_new, pts)
            new_err = float(np.mean(np.abs(z_new - d_new) ** 2))
            if new_err < cur_err:
                Z[si] = z_new

    # Step 8c: Optional 1-pass per-carrier DD refinement (ONLY after modulation is chosen)
    if refine_per_carrier and n_sym >= 6:
        D = _slice_nearest(Z, pts)
        h_err = np.mean(Z * np.conj(D), axis=0) / np.maximum(np.mean(np.abs(D) ** 2, axis=0), 1e-12)
        mag_e = np.clip(np.abs(h_err), 0.7, 1.4)
        h_ref = mag_e * np.exp(1j * np.angle(h_err))
        Z = Z / h_ref[None, :]

    # Re-normalize & 2-iter LS scalar gain re-fit (Stage 9.1)
    pwr = float(np.mean(np.abs(Z) ** 2))
    if pwr > 1e-30:
        Z = Z / math.sqrt(pwr)
    for _ in range(2):
        D = _slice_nearest(Z, pts)
        denom = float(np.sum(np.abs(D) ** 2))
        if denom > 1e-30:
            gain = float(np.real(np.sum(Z * np.conj(D))) / denom)
            if 0.5 <= gain <= 2.0:
                Z = Z / gain

    D_final = _slice_nearest(Z, pts)
    sym_evms = np.array([_evm_pct(Z[i], D_final[i]) for i in range(n_sym)], dtype=np.float64)
    return Z, sym_evms


def _equalize_and_demodulate(
    Y_span: np.ndarray,
    span_valid: np.ndarray,
    k_lo: int,
    nfft_p: int,
    ncp_nom: float,
    zc_entries: List[dict],
    modulation: str,
    max_evm_pct: float,
) -> dict:
    """Stages 7, 8, 9: Channel equalization (ZC or blind), DD tracking, mod classification & demap."""
    n_sym, L = Y_span.shape
    zc_idx_set = {e["index"] for e in zc_entries}
    data_indices = [i for i in range(n_sym) if i not in zc_idx_set]
    active_local = np.flatnonzero(span_valid)
    bins_act = (k_lo + active_local).astype(np.int64)

    if not data_indices or active_local.size < 4:
        return {
            "modulation": None,
            "symbol_modulations": ["ZC" if i in zc_idx_set else None for i in range(n_sym)],
            "evm_pct": None,
            "mer_db": None,
            "phase_ref": "none",
            "phase_ambiguity_deg": 0.0,
            "demod_status": "no data symbols",
            "bits": None,
            "bits_per_symbol_row": 0,
            "symbol_bits_per_row": [],
            "constellation": None,
            "constellation_groups": [],
            "zc_raw_constellation": None,
            "sym_evms": np.full(n_sym, np.nan, dtype=np.float64),
            "n_data_symbols": 0,
        }

    Y_data_act = Y_span[np.asarray(data_indices, dtype=np.int64)][:, active_local]
    max_tau = float(np.clip(max(8.0, float(ncp_nom) * 0.5), 6.0, 36.0))

    # Build ZC equalized REs if ZC found, AND blind equalized REs
    use_zc = bool(zc_entries)
    zc_raw_const = None
    if use_zc:
        H_zc_act = _build_zc_channel_grid(
            Y_span, span_valid, zc_entries, data_indices, k_lo, nfft_p, modulation
        )
        H_data = H_zc_act[np.asarray(data_indices, dtype=np.int64)]
        mag_floor = max(float(np.median(np.abs(H_data))) * 0.15, 1e-12)
        H_safe = np.maximum(np.abs(H_data), mag_floor) * np.exp(1j * np.angle(H_data))
        Z_base = Y_data_act / H_safe
        pwr = float(np.mean(np.abs(Z_base) ** 2))
        if pwr > 1e-30:
            Z_base = Z_base / math.sqrt(pwr)
        # Raw (un-equalized) first ZC symbol normalized for debug scatter
        e0 = zc_entries[0]
        raw_zc = Y_span[e0["index"], e0["seg_a"] : e0["seg_b"]][span_valid[e0["seg_a"] : e0["seg_b"]]]
        r_pwr = float(np.mean(np.abs(raw_zc) ** 2))
        if r_pwr > 1e-30:
            zc_raw_const = raw_zc / math.sqrt(r_pwr)
    else:
        H_blind, _ = _blind_channel_estimate(Y_data_act, bins_act, nfft_p, modulation)
        Z_base = Y_data_act / H_blind[None, :]
        pwr = float(np.mean(np.abs(Z_base) ** 2))
        if pwr > 1e-30:
            Z_base = Z_base / math.sqrt(pwr)

    # Stage 9: Candidate modulation classification via Gaussian-mixture log-likelihood
    # with Voronoi identifiability gating (prevents dense QAM grids from winning on low-SNR noise).
    # For long bursts (>28 data symbols), classify on 28 evenly-strided symbols first, then run
    # full-burst DD tracking once on the winning modulation (~5x faster on 140-sym LTE frames).
    forced = str(modulation).upper()
    candidates = [forced] if forced in _PHASE_ORDER else list(MODULATIONS)

    use_cls_sub = (len(candidates) > 1 and Z_base.shape[0] > 28)
    Z_cls = Z_base[np.linspace(0, Z_base.shape[0] - 1, 28, dtype=np.int64)] if use_cls_sub else Z_base

    scored_cands: List[Tuple[bool, float, float, str, Optional[np.ndarray], Optional[np.ndarray]]] = []
    for cand in candidates:
        Z_try, sym_evms_try = _dd_track_and_refine(
            Z_cls, bins_act, nfft_p, cand, preserve_abs_phase=use_zc, max_tau=max_tau,
            refine_per_carrier=False,
        )
        pts = constellation_points(cand)
        decided = _slice_nearest(Z_try, pts)
        err = float(np.mean(np.abs(Z_try - decided) ** 2))
        ll = _gaussian_ll(Z_try, pts, max(err, 1e-8))
        evm = _evm_pct(Z_try, decided)
        # Candidate is physically identifiable only if RMS error sits well inside its Voronoi radius.
        # BPSK/QPSK remain eligible at low SNR (e.g. 5–10 dB) so dense QAM grids cannot win on noise.
        identifiable = (cand in ("BPSK", "QPSK")) or ((evm / 100.0) < (0.32 * _CONSTELLATION_DMIN[cand]))
        scored_cands.append((
            identifiable, ll, evm, cand,
            None if use_cls_sub else Z_try,
            None if use_cls_sub else sym_evms_try,
        ))

    pool = [c for c in scored_cands if c[0]] or scored_cands
    pool.sort(key=lambda c: (c[1], -c[2]), reverse=True)
    _, best_ll, best_evm, best_name, best_Z, best_sym_evms = pool[0]
    if best_Z is None or best_sym_evms is None:
        best_Z, best_sym_evms = _dd_track_and_refine(
            Z_base, bins_act, nfft_p, best_name, preserve_abs_phase=use_zc, max_tau=max_tau,
            refine_per_carrier=False,
        )
        pts_w = constellation_points(best_name)
        dec_w = _slice_nearest(best_Z, pts_w)
        best_evm = _evm_pct(best_Z, dec_w)
        best_ll = _gaussian_ll(best_Z, pts_w, max(float(np.mean(np.abs(best_Z - dec_w) ** 2)), 1e-8))

    # If ZC path somehow produced much worse EVM than blind, gracefully verify blind fallback
    phase_ref = "zadoff-chu" if use_zc else "blind"
    phase_amb = 0.0 if use_zc else (360.0 / float(_PHASE_ORDER[best_name]))
    Z_src_for_mixed = Z_base
    if use_zc and best_evm > float(max_evm_pct):
        H_blind, _ = _blind_channel_estimate(Y_data_act, bins_act, nfft_p, modulation)
        Z_b0 = Y_data_act / H_blind[None, :]
        p_b = float(np.mean(np.abs(Z_b0) ** 2))
        if p_b > 1e-30:
            Z_b0 = Z_b0 / math.sqrt(p_b)
        blind_cands: List[Tuple[bool, float, float, str, np.ndarray, np.ndarray]] = []
        for cand in candidates:
            Z_try, sym_evms_try = _dd_track_and_refine(
                Z_b0, bins_act, nfft_p, cand, preserve_abs_phase=False, max_tau=max_tau,
                refine_per_carrier=False,
            )
            pts = constellation_points(cand)
            decided = _slice_nearest(Z_try, pts)
            err = float(np.mean(np.abs(Z_try - decided) ** 2))
            ll = _gaussian_ll(Z_try, pts, max(err, 1e-8))
            evm = _evm_pct(Z_try, decided)
            ident_b = (cand in ("BPSK", "QPSK")) or ((evm / 100.0) < (0.32 * _CONSTELLATION_DMIN[cand]))
            blind_cands.append((ident_b, ll, evm, cand, Z_try, sym_evms_try))
        b_pool = [c for c in blind_cands if c[0]] or blind_cands
        b_pool.sort(key=lambda c: (c[1], -c[2]), reverse=True)
        _, b_ll, b_evm, b_name, b_Z, b_sym_evms = b_pool[0]
        if b_evm + 3.0 < best_evm and b_ll > best_ll:
            best_ll = b_ll
            best_name = b_name
            best_Z = b_Z
            best_evm = b_evm
            best_sym_evms = b_sym_evms
            phase_ref = "blind"
            phase_amb = 360.0 / float(_PHASE_ORDER[best_name])
            Z_src_for_mixed = Z_b0

    bps_table = {"BPSK": 1, "QPSK": 2, "8PSK": 3, "16QAM": 4, "64QAM": 6, "256QAM": 8}
    n_data = len(data_indices)
    n_act = int(active_local.size)
    row_mods: List[str] = [best_name] * n_data
    is_mixed = False

    # Stage 9.2b: Per-symbol (changing) modulation order detection in Auto mode.
    # Handles bursts whose modulation changes symbol-to-symbol (e.g. DJI 128-FFT uplink
    # QPSK + 16QAM, Wi-Fi BPSK SIGNAL + QAM DATA, LTE PBCH QPSK + PDSCH 64QAM).
    # Fast guard skips clean uniform BPSK/QPSK bursts at zero cost while still checking
    # denser modulations (8PSK/16/64/256QAM) that could mask embedded lower-order symbols.
    sym_med = float(np.median(best_sym_evms)) if best_sym_evms.size > 0 else best_evm
    sym_max = float(np.max(best_sym_evms)) if best_sym_evms.size > 0 else best_evm
    needs_per_sym = (
        (best_evm > 8.0)
        or (sym_max > max(12.0, 1.6 * sym_med))
        or (
            best_name not in ("BPSK", "QPSK")
            and ((best_evm > 5.0) or (sym_max > max(9.0, 1.45 * sym_med)))
        )
    )
    if forced not in _PHASE_ORDER and n_data >= 2 and n_act >= 16 and needs_per_sym:
        preserve_abs = (phase_ref == "zadoff-chu")
        cand_row_mods: List[str] = []
        cand_row_Z: List[np.ndarray] = []
        cand_row_D: List[np.ndarray] = []
        cand_row_evms = np.zeros(n_data, dtype=np.float64)
        total_ll_unif = 0.0
        total_ll_mix = 0.0
        ll_margin = max(8.0, 0.15 * float(n_act))
        sub_margin = max(12.0, 0.35 * float(n_act))

        for si in range(n_data):
            if n_data > 32 and best_name in ("BPSK", "QPSK") and float(best_sym_evms[si]) < 8.0:
                pts_u = constellation_points(best_name)
                z_u = best_Z[si]
                d_u = _slice_nearest(z_u, pts_u)
                cand_row_mods.append(best_name)
                cand_row_Z.append(z_u)
                cand_row_D.append(d_u)
                cand_row_evms[si] = float(best_sym_evms[si])
                continue

            z_raw = Z_src_for_mixed[si : si + 1]
            p_r = float(np.mean(np.abs(z_raw) ** 2))
            z_norm = (z_raw / math.sqrt(p_r)) if p_r > 1e-30 else z_raw

            # Baseline uniform modulation on this row
            z_u_arr, evm_u_arr = _dd_track_and_refine(
                z_norm, bins_act, nfft_p, best_name,
                preserve_abs_phase=preserve_abs, max_tau=max_tau, refine_per_carrier=False,
            )
            pts_u = constellation_points(best_name)
            d_u_arr = _slice_nearest(z_u_arr, pts_u)
            err_u = float(np.mean(np.abs(z_u_arr - d_u_arr) ** 2))
            ll_u = _gaussian_ll(z_u_arr, pts_u, max(err_u, 1e-8))
            evm_u = float(evm_u_arr[0])
            total_ll_unif += ll_u

            best_alt = None
            for cand in MODULATIONS:
                if cand == best_name:
                    continue
                z_c_arr, evm_c_arr = _dd_track_and_refine(
                    z_norm, bins_act, nfft_p, cand,
                    preserve_abs_phase=preserve_abs, max_tau=max_tau, refine_per_carrier=False,
                )
                pts_c = constellation_points(cand)
                d_c_arr = _slice_nearest(z_c_arr, pts_c)
                err_c = float(np.mean(np.abs(z_c_arr - d_c_arr) ** 2))
                ll_c = _gaussian_ll(z_c_arr, pts_c, max(err_c, 1e-8))
                evm_c = float(evm_c_arr[0])
                ident_c = (cand in ("BPSK", "QPSK")) or ((evm_c / 100.0) < (0.32 * _CONSTELLATION_DMIN[cand]))
                if not ident_c:
                    continue
                # Require clear log-likelihood AND EVM evidence (or strong subset LL evidence for lower-order mod)
                std_win = (ll_c > ll_u + ll_margin) and (evm_c < evm_u * 0.75)
                sub_win = (
                    (bps_table[cand] < bps_table[best_name])
                    and (ll_c > ll_u + sub_margin)
                    and (evm_c <= evm_u + 2.0)
                )
                if std_win or sub_win:
                    if best_alt is None or ll_c > best_alt[0]:
                        best_alt = (ll_c, evm_c, cand, z_c_arr[0], d_c_arr[0])

            if best_alt is not None:
                ll_w, evm_w, mod_w, z_w, d_w = best_alt
                cand_row_mods.append(mod_w)
                cand_row_Z.append(z_w)
                cand_row_D.append(d_w)
                cand_row_evms[si] = evm_w
                total_ll_mix += ll_w
            else:
                cand_row_mods.append(best_name)
                cand_row_Z.append(z_u_arr[0])
                cand_row_D.append(d_u_arr[0])
                cand_row_evms[si] = evm_u
                total_ll_mix += ll_u

        if len(set(cand_row_mods)) > 1:
            Z_mix = np.vstack(cand_row_Z)
            D_mix = np.vstack(cand_row_D)
            evm_mix = _evm_pct(Z_mix, D_mix)
            if (evm_mix < best_evm - 1.5) or (
                total_ll_mix > total_ll_unif + max(12.0, 0.25 * float(n_act))
                and evm_mix <= best_evm + 1.0
            ):
                is_mixed = True
                row_mods = cand_row_mods
                best_Z = Z_mix
                decided_mixed = D_mix
                best_evm = evm_mix
                best_sym_evms = cand_row_evms

    # Apply 1-pass per-carrier DD channel refinement ONLY on uniform bursts
    if not is_mixed and len(data_indices) >= 6 and best_evm < 22.0:
        Z_ref, sym_evms_ref = _dd_track_and_refine(
            best_Z, bins_act, nfft_p, best_name, preserve_abs_phase=(phase_ref == "zadoff-chu"),
            max_tau=max_tau * 0.25, refine_per_carrier=True,
        )
        pts_check = constellation_points(best_name)
        evm_ref = _evm_pct(Z_ref, _slice_nearest(Z_ref, pts_check))
        if evm_ref < best_evm:
            best_Z = Z_ref
            best_evm = evm_ref
            best_sym_evms = sym_evms_ref

    if is_mixed:
        unique_mods: List[str] = []
        for m in row_mods:
            if m not in unique_mods:
                unique_mods.append(m)
        mod_label = "+".join(unique_mods)
        evm_final = float(_evm_pct(best_Z, decided_mixed))
        mer_db = float(-20.0 * math.log10(max(evm_final / 100.0, 1e-6)))
        status = "ok" if evm_final <= float(max_evm_pct) else "EVM too high"
        if status == "ok":
            bits = "".join(demap_symbols(decided_mixed[si], row_mods[si]) for si in range(n_data))
        else:
            bits = None
        sym_bits_list = [int(n_act * bps_table[m]) for m in row_mods]
        bits_per_row = int(round(float(np.mean(sym_bits_list)))) if sym_bits_list else 0
        if phase_ref != "zadoff-chu":
            phase_amb = float(max(360.0 / float(_PHASE_ORDER[m]) for m in unique_mods))
        constellation_groups = []
        for m in unique_mods:
            idxs = [si for si, rm in enumerate(row_mods) if rm == m]
            Z_grp = best_Z[idxs]
            D_grp = decided_mixed[idxs]
            constellation_groups.append({
                "modulation": m,
                "n_symbols": len(idxs),
                "evm_pct": float(_evm_pct(Z_grp, D_grp)),
                "samples": Z_grp.ravel(),
            })
    else:
        mod_label = best_name
        pts_final = constellation_points(best_name)
        decided_final = _slice_nearest(best_Z, pts_final)
        evm_final = _evm_pct(best_Z, decided_final)
        mer_db = float(-20.0 * math.log10(max(evm_final / 100.0, 1e-6)))
        status = "ok" if evm_final <= float(max_evm_pct) else "EVM too high"
        bits = demap_symbols(decided_final, best_name) if status == "ok" else None
        bits_per_row = int(n_act * bps_table[best_name])
        sym_bits_list = [bits_per_row] * n_data
        constellation_groups = [{
            "modulation": best_name,
            "n_symbols": n_data,
            "evm_pct": float(evm_final),
            "samples": best_Z.ravel(),
        }]

    full_sym_evms = np.full(n_sym, np.nan, dtype=np.float64)
    symbol_modulations: List[Optional[str]] = ["ZC" if i in zc_idx_set else None for i in range(n_sym)]
    for loc_i, sym_i in enumerate(data_indices):
        full_sym_evms[sym_i] = best_sym_evms[loc_i]
        symbol_modulations[sym_i] = row_mods[loc_i]

    return {
        "modulation": mod_label,
        "symbol_modulations": symbol_modulations,
        "evm_pct": float(evm_final),
        "mer_db": mer_db,
        "phase_ref": phase_ref,
        "phase_ambiguity_deg": float(phase_amb),
        "demod_status": status,
        "bits": bits,
        "bits_per_symbol_row": bits_per_row,
        "symbol_bits_per_row": sym_bits_list,
        "constellation": best_Z.ravel(),
        "constellation_groups": constellation_groups,
        "zc_raw_constellation": zc_raw_const,
        "sym_evms": full_sym_evms,
        "n_data_symbols": len(data_indices),
    }


# ---------------------------------------------------------------------------
# Main Entry Point: synchronize_ofdm
# ---------------------------------------------------------------------------


def _fail(reason: str) -> dict:
    return {"detected": False, "reason": str(reason)}


def synchronize_ofdm(
    samples: np.ndarray,
    fs: float,
    t0: float,
    fc: float,
    f_lo_search: float,
    f_hi_search: float,
    params: Optional[dict] = None,
    cancel: Optional[Callable[[], bool]] = None,
    want_debug: bool = False,
) -> dict:
    """Full 10-stage blind CP-OFDM synchronization, ZC/blind equalization, and demapping.

    Parameters
    ----------
    samples : np.ndarray
        Wideband baseband IQ slice starting at absolute time ``t0``, centered at ``fc``.
    fs : float
        Sample rate of ``samples`` in Hz.
    t0 : float
        Absolute start time of ``samples[0]`` in seconds.
    fc : float
        Center frequency of ``samples`` in Hz.
    f_lo_search, f_hi_search : float
        Search frequency band in absolute Hz (already widened by search margin).
    params : dict, optional
        Algorithm parameters matching ``PLUGIN_PARAMS``.
    cancel : callable, optional
        Zero-arg callable returning True when user cancels execution.
    want_debug : bool
        If True, populate debug plot arrays for all 4 Section-4 debug plots.
    """
    params = params or {}
    min_carriers = max(4, int(params.get("min_carriers", 16)))
    max_fft = max(min_carriers + 1, int(params.get("max_fft", 8192)))
    detect_threshold = float(params.get("detect_threshold", 3.0))
    cp_corr_threshold = float(params.get("cp_corr_threshold", 0.30))
    extend_with_energy = bool(params.get("extend_with_energy", True))
    obw_percent = float(np.clip(params.get("obw_percent", 99.0), 50.0, 99.9))
    zc_search = bool(params.get("zc_search", True))
    zc_coherence = float(np.clip(params.get("zc_coherence", 0.70), 0.3, 0.99))
    modulation = str(params.get("modulation", "Auto"))
    max_evm_pct = float(params.get("max_evm_pct", 30.0))

    x = np.asarray(samples, dtype=np.complex128)
    fs = float(fs)
    if x.size < 64 or fs <= 0.0:
        return _fail("too few samples")
    if _cancelled(cancel):
        return _fail("cancelled")

    f_lo_s = float(min(f_lo_search, f_hi_search))
    f_hi_s = float(max(f_lo_search, f_hi_search))
    bw_search = f_hi_s - f_lo_s
    if bw_search <= 0.0:
        return _fail("empty frequency band")
    f_box_center = 0.5 * (f_lo_s + f_hi_s)

    # --- Stage 0: Zero-phase FFT DDC with raised-cosine transition ---
    y, fw = _ddc_fft(x, fs, f_box_center - float(fc), bw_search, oversample=1.25)
    if len(y) < 64 or fw <= 0.0:
        return _fail("band extraction failed")
    t_y0 = float(t0)

    # --- Stage 1: Tu from lag autocorrelation ---
    if _cancelled(cancel):
        return _fail("cancelled")
    r_ac, rho_ac, _ = _linear_autocorr(y)
    min_lag = max(8, int(round(min_carriers * fw / max(bw_search, 1.0))))
    max_lag = min(len(y) // 3, int(round(max_fft * fw / max(bw_search, 1.0))))
    if max_lag <= min_lag + 4:
        return _fail("window too short for OFDM symbol")

    tu_candidates, rho_med, lag_lo, lag_hi = _estimate_tu_candidates(
        y, r_ac, rho_ac, min_lag, max_lag, detect_threshold
    )
    if not tu_candidates:
        return _fail("no OFDM signature (CP lag peak below threshold)")

    # --- Stage 2 & 3 & 4: Try ranked Tu candidates until a valid symbol grid & carrier plateau locks ---
    locked = None
    tu_used_samp = None
    for guess in tu_candidates:
        if _cancelled(cancel):
            return _fail("cancelled")
        grid_res = _resample_to_symbol_grid(y, fw, guess)
        if grid_res is None:
            continue
        y_r, fr, nfft_p, tu_s = grid_res
        y_r, cfo_frac = _remove_fractional_cfo(y_r, fr, nfft_p)

        per_res = _estimate_ts_and_ncp(y_r, nfft_p)
        if per_res is None:
            continue
        ts_samp, ncp_int = per_res
        if ncp_int < max(4, int(round(0.02 * float(nfft_p)))):
            continue

        gamma, prod = _cp_metric(y_r, nfft_p, ncp_int)
        loc = _locate_symbols(
            y_r, gamma, ts_samp, nfft_p, ncp_int, cp_corr_threshold, extend_with_energy
        )
        if loc is None:
            continue

        # Refine fractional CFO using only the locked CP peaks (avoids noise dilution)
        if prod.size > 0:
            p_idx = np.clip(np.rint(loc["starts"]).astype(np.int64), 0, len(prod) - 1)
            mean_phasor = np.mean(prod[p_idx])
            if abs(mean_phasor) > 1e-18:
                cfo_res = -float(np.angle(mean_phasor)) * fr / (2.0 * math.pi * float(nfft_p))
                if abs(cfo_res) > 0.25:
                    t_r = np.arange(len(y_r), dtype=np.float64) / fr
                    y_r = y_r * np.exp(-2j * np.pi * cfo_res * t_r)
                    cfo_frac += cfo_res
                    gamma, prod = _cp_metric(y_r, nfft_p, ncp_int)

        # Verify carrier plateau exists
        spec_try, used_starts, used_ncp = _extract_symbol_spectra(
            y_r, loc["starts"], loc["per_sym_ncp"], nfft_p
        )
        if spec_try.shape[0] < 2:
            continue
        pwr_try = np.mean(np.abs(spec_try) ** 2, axis=0)
        span_try = _detect_carrier_span(pwr_try, min_carriers)
        if span_try is None:
            continue

        locked = (y_r, fr, nfft_p, tu_s, cfo_frac, ncp_int, gamma, loc, spec_try, used_starts, used_ncp, pwr_try, span_try)
        tu_used_samp = guess
        break

    if locked is None:
        return _fail("no OFDM symbol grid / carrier plateau found")

    (
        y_r, fr, nfft_p, tu_s, cfo_frac, ncp_int,
        gamma, loc, spectra, used_starts, used_ncp, power, span,
    ) = locked

    if _cancelled(cancel):
        return _fail("cancelled")

    delta_f = float(fr) / float(nfft_p)

    # --- Stage 5: Integer CFO centering (eliminates k_ref phase walk across variable-CP symbols!) ---
    k_lo_raw = int(span["k_lo"])
    k_hi_raw = int(span["k_hi"])
    mid_bin = 0.5 * (k_lo_raw + k_hi_raw)
    # If there is a single central null (DC null), lock integer CFO directly onto it
    central_nulls = [b for b in span["null_bins"] if abs(b - mid_bin) <= 2.0]
    k_ref = int(central_nulls[0]) if len(central_nulls) == 1 else int(round(mid_bin))

    f_dc_shifted = f_box_center + cfo_frac
    if k_ref != 0:
        t_r = np.arange(len(y_r), dtype=np.float64) / fr
        y_r = y_r * np.exp(-2j * np.pi * (float(k_ref) * delta_f) * t_r)
        f_dc_shifted += float(k_ref) * delta_f
        spectra, used_starts, used_ncp = _extract_symbol_spectra(y_r, used_starts, used_ncp, nfft_p)
        if spectra.shape[0] < 2:
            return _fail("symbols lost after integer CFO centering")
        power = np.mean(np.abs(spectra) ** 2, axis=0)
        span = _detect_carrier_span(power, min_carriers)
        if span is None:
            return _fail("carrier span lost after integer CFO centering")

    k_lo = int(span["k_lo"])
    k_hi = int(span["k_hi"])
    n_span = int(span["n_span"])
    span_mask = span["span_mask"]
    null_bins = list(span["null_bins"])

    # OBW cross-check on time-trimmed burst
    i_lo_y = int(max(0, math.floor(loc["bound_start"])))
    i_hi_y = int(min(len(y_r), math.ceil(loc["bound_end"])))
    obw_hz = _occupied_bandwidth_welch(y_r[i_lo_y:i_hi_y], fr, obw_percent, delta_f)
    if obw_hz is None:
        obw_hz = float(n_span) * delta_f

    n_active = int(span["n_active"])
    nfft_nom = nfft_above_carrier_count(n_span)
    tcp_s = float(loc["ncp_nom"]) / fr
    ts_s = float(loc["ts_samp"]) / fr
    ncp_nfft = int(round(tcp_s * float(nfft_nom) * delta_f))
    fs_nominal_hz = float(nfft_nom) * delta_f

    # Frequency bounds sit half a subcarrier outside the outer active carriers
    f_lo = float(np.clip(f_dc_shifted + (float(k_lo) - 0.5) * delta_f, f_lo_s, f_hi_s))
    f_hi = float(np.clip(f_dc_shifted + (float(k_hi) + 0.5) * delta_f, f_lo_s, f_hi_s))
    if f_hi - f_lo < delta_f:
        return _fail("frequency bounds collapsed")

    # Time bounds from extended burst edges
    t_start = float(np.clip(t_y0 + loc["bound_start"] / fr, t_y0, t_y0 + len(y_r) / fr))
    t_end = float(np.clip(t_y0 + loc["bound_end"] / fr, t_start, t_y0 + len(y_r) / fr))
    t_syms = [float(t_y0 + float(s) / fr) for s in used_starts]

    # --- Stage 6: Zadoff-Chu symbol detection ---
    idx0 = k_lo + (nfft_p // 2)
    idx1 = k_hi + (nfft_p // 2)
    Y_span = spectra[:, idx0 : idx1 + 1]
    zc_entries: List[dict] = []
    sym_zc_cohs = np.zeros(Y_span.shape[0], dtype=np.float64)
    if zc_search and not _cancelled(cancel):
        zc_entries, sym_zc_cohs = _detect_zc_symbols(
            Y_span, span_mask, k_lo, nfft_p, loc["ncp_nom"], zc_coherence
        )

    # --- Stages 7, 8, 9: Equalization, Tracking & Demapping ---
    if _cancelled(cancel):
        return _fail("cancelled")
    demod = _equalize_and_demodulate(
        Y_span, span_mask, k_lo, nfft_p, loc["ncp_nom"], zc_entries, modulation, max_evm_pct
    )

    # --- Stage 10: Baseband IQ crop centered on the new Rect ---
    i0_x = int(np.clip(round((t_start - float(t0)) * fs), 0, max(0, len(x) - 1)))
    i1_x = int(np.clip(round((t_end - float(t0)) * fs), i0_x + 1, len(x)))
    f_center_new = 0.5 * (f_lo + f_hi)
    bw_new = max(f_hi - f_lo, delta_f)
    iq_out, iq_fs = _ddc_fft(x[i0_x:i1_x], fs, f_center_new - float(fc), bw_new, oversample=1.0)

    # Clean serializable ZC metadata list
    zc_meta = [
        {
            "index": int(e["index"]),
            "N_zc": int(e["N_zc"]),
            "u": int(e["u"]),
            "q": int(e["q"]),
            "carriers": list(e["carriers"]),
            "coherence": round(float(e["coherence"]), 4),
            "fit": round(float(e["fit"]), 4),
        }
        for e in zc_entries
    ]

    # --- Optional Debug Data (all 4 Section-4 plots + constellations) ---
    debug = None
    if want_debug:
        # 1. Lag correlation trace (in µs)
        lag_end = min(len(rho_ac), max(lag_hi + 16, int(round(tu_used_samp * 1.6))))
        lag_stride = max(1, lag_end // 4000)
        lag_us = (np.arange(0, lag_end, lag_stride, dtype=np.float64) / fw) * 1e6
        rho_plot = rho_ac[:lag_end:lag_stride]

        # 2. CP Sync trace (time in ms, Gamma[n] + normalized |y|, shaded CP/useful/ZC/preamble)
        g_stride = max(1, len(gamma) // 6000)
        t_gamma_ms = (t_y0 + np.arange(0, len(gamma), g_stride, dtype=np.float64) / fr) * 1e3
        gamma_plot = gamma[::g_stride]
        ymag = np.abs(y_r[: len(gamma) : g_stride])
        ymag_norm = ymag / max(float(np.percentile(ymag, 99.0)), 1e-12) if ymag.size else ymag

        zc_set = {e["index"] for e in zc_entries}
        cp_regions = []
        for a_p, b_p in loc["preamble_regions"]:
            cp_regions.append({
                "x_start": (t_y0 + a_p / fr) * 1e3,
                "x_end": (t_y0 + b_p / fr) * 1e3,
                "color": "#888888",
                "alpha": 0.18,
                "label": "Preamble",
            })
        for si, (s_i, ncp_i) in enumerate(zip(used_starts, used_ncp)):
            if si >= 200:
                break
            ts0_ms = (t_y0 + float(s_i) / fr) * 1e3
            tcp_ms = (t_y0 + float(s_i + ncp_i) / fr) * 1e3
            tu_ms = (t_y0 + float(s_i + ncp_i + nfft_p) / fr) * 1e3
            cp_regions.append({
                "x_start": ts0_ms,
                "x_end": tcp_ms,
                "color": "#ff9800",
                "alpha": 0.22,
                "label": "CP",
            })
            if si in zc_set:
                cp_regions.append({
                    "x_start": tcp_ms,
                    "x_end": tu_ms,
                    "color": "#e040fb",
                    "alpha": 0.24,
                    "label": "ZC",
                })
            else:
                cp_regions.append({
                    "x_start": tcp_ms,
                    "x_end": tu_ms,
                    "color": "#0072BD",
                    "alpha": 0.12,
                    "label": "Symbol",
                })

        # 3. Carrier power (dB) vs offset (kHz) with active span (green), nulls (red), ZC sub-band (magenta)
        signed_k = np.arange(nfft_p, dtype=np.float64) - (nfft_p // 2)
        freq_khz = (signed_k * delta_f) * 1e-3
        pwr_db = 10.0 * np.log10(np.maximum(power, 1e-30))
        carrier_regions = [{
            "x_start": (float(k_lo) - 0.5) * delta_f * 1e-3,
            "x_end": (float(k_hi) + 0.5) * delta_f * 1e-3,
            "color": "#00c853",
            "alpha": 0.14,
            "label": "Active span",
        }]
        for nb in null_bins[:24]:
            carrier_regions.append({
                "x_start": (float(nb) - 0.5) * delta_f * 1e-3,
                "x_end": (float(nb) + 0.5) * delta_f * 1e-3,
                "color": "#ff4444",
                "alpha": 0.30,
                "label": "Null",
            })
        if zc_entries:
            e0 = zc_entries[0]
            carrier_regions.append({
                "x_start": (float(e0["carriers"][0]) - 0.5) * delta_f * 1e-3,
                "x_end": (float(e0["carriers"][1]) + 0.5) * delta_f * 1e-3,
                "color": "#e040fb",
                "alpha": 0.18,
                "label": "ZC band",
            })

        # 4. Per-symbol ZC coherence, Gamma peak, and EVM
        sym_scores = loc["scores"][: len(used_starts)]
        debug = {
            "lag_us": lag_us,
            "rho": rho_plot,
            "tu_us": tu_s * 1e6,
            "tu_res_us": (1.0 / fw) * 1e6,
            "t_gamma_ms": t_gamma_ms,
            "gamma": gamma_plot,
            "ymag_norm": ymag_norm,
            "cp_regions": cp_regions,
            "freq_khz": freq_khz,
            "power_db": pwr_db,
            "carrier_regions": carrier_regions,
            "sym_idx": np.arange(len(used_starts), dtype=np.float64),
            "sym_zc_cohs": sym_zc_cohs,
            "sym_gamma": sym_scores,
            "sym_evms": demod["sym_evms"],
            "zc_threshold": float(zc_coherence),
            "constellation": demod["constellation"],
            "constellation_groups": demod["constellation_groups"],
            "zc_raw_constellation": demod["zc_raw_constellation"],
            "modulation": demod["modulation"],
            "symbol_modulations": demod["symbol_modulations"],
            "evm_pct": demod["evm_pct"],
        }

    return {
        "detected": True,
        "reason": "ok",
        "t_start": t_start,
        "t_end": t_end,
        "f_lo": f_lo,
        "f_hi": f_hi,
        "iq": iq_out.astype(np.complex64, copy=False),
        "fs": float(iq_fs),
        "tu_us": float(tu_s * 1e6),
        "tcp_us": float(tcp_s * 1e6),
        "ts_us": float(ts_s * 1e6),
        "cp_ratio": float(tcp_s / tu_s) if tu_s > 0.0 else 0.0,
        "cp_pattern": str(loc["cp_pattern"]),
        "subcarrier_spacing_hz": float(delta_f),
        "nfft": int(nfft_nom),
        "ncp_nfft": int(ncp_nfft),
        "fs_nominal_hz": float(fs_nominal_hz),
        "n_symbols": int(len(used_starts)),
        "n_data_symbols": int(demod["n_data_symbols"]),
        "symbol_starts_s": t_syms,
        "n_active_carriers": int(n_active),
        "n_span_carriers": int(n_span),
        "null_carriers": [int(b) for b in null_bins],
        "obw_hz": float(obw_hz),
        "fc_hz": float(f_center_new),
        "cfo_frac_hz": float(cfo_frac),
        "cfo_int_carriers": int(k_ref),
        "cp_corr_peak": float(np.max(loc["scores"])) if len(loc["scores"]) else 0.0,
        "snr_est_db": float(span["contrast_db"]),
        "zc_symbols": zc_meta,
        "phase_ref": str(demod["phase_ref"]),
        "phase_ambiguity_deg": float(demod["phase_ambiguity_deg"]),
        "modulation": demod["modulation"],
        "symbol_modulations": list(demod["symbol_modulations"]),
        "evm_pct": demod["evm_pct"],
        "mer_db": demod["mer_db"],
        "demod_status": str(demod["demod_status"]),
        "bits": demod["bits"],
        "bits_per_symbol_row": int(demod["bits_per_symbol_row"]),
        "symbol_bits_per_row": list(demod["symbol_bits_per_row"]),
        "debug": debug,
    }
