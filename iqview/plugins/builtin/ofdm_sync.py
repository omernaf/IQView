"""Blind cyclic-prefix OFDM synchronization and QAM/PSK demap.

Pure NumPy. No Qt. The detector plugin in ``ofdm_detector.py`` is the only caller.

The fit is deliberately standard-agnostic: one useful-symbol length from the
cyclic-prefix lag, one symbol period, and one occupied carrier span. Phase is
aligned with an M-th-power estimate, so a single global rotation remains
(180° for BPSK, 90° for QPSK and square QAM).
"""

from __future__ import annotations

from typing import Callable, List, Optional, Tuple

import numpy as np


MODULATIONS: Tuple[str, ...] = ("BPSK", "QPSK", "16QAM", "64QAM", "256QAM")

# M-th power used to strip data phase. BPSK locks at 2; the rest at 4.
_PHASE_ORDER = {
    "BPSK": 2,
    "QPSK": 4,
    "16QAM": 4,
    "64QAM": 4,
    "256QAM": 4,
}


def _cancelled(cancel: Optional[Callable[[], bool]]) -> bool:
    return bool(cancel is not None and cancel())


def _pow2_at_least(n: int) -> int:
    n = max(1, int(n))
    return 1 << (int(n) - 1).bit_length()


def nfft_above_carrier_count(n_carriers: int) -> int:
    """Smallest power of two strictly above ``n_carriers``.

    ``1 << n.bit_length()`` equals ``2**ceil(log2(n + 1))`` for n >= 1.
    52 and 53 become 64. 1200 becomes 2048.
    """
    n = max(1, int(n_carriers))
    return 1 << int(n).bit_length()


def _parabolic(y: np.ndarray, k: int) -> float:
    """Sub-sample peak location. ``k`` is an integer index into ``y``."""
    k = int(k)
    if k <= 0 or k >= len(y) - 1:
        return float(k)
    a = float(y[k - 1])
    b = float(y[k])
    c = float(y[k + 1])
    denom = a - 2.0 * b + c
    if not np.isfinite(denom) or abs(denom) < 1e-18:
        return float(k)
    delta = 0.5 * (a - c) / denom
    if not np.isfinite(delta):
        return float(k)
    return float(k) + float(np.clip(delta, -0.6, 0.6))


def _sliding_sum(z: np.ndarray, width: int) -> np.ndarray:
    width = int(width)
    if width <= 1:
        return np.asarray(z)
    c = np.cumsum(z)
    out = c[width - 1 :].copy()
    out[1:] -= c[: -width]
    return out


def _mix_crop(
    x: np.ndarray,
    fs: float,
    f_offset: float,
    bandwidth: float,
) -> Tuple[np.ndarray, float]:
    """Mix ``f_offset`` to DC and keep a flat brick-wall of ``bandwidth`` Hz.

    Zero-phase: the crop is a symmetric FFT keep, not a causal filter.
    Sample 0 stays aligned with sample 0 of ``x``. The returned rate is
    ``n_out / duration``, which matches the kept bandwidth up to rounding.
    """
    x = np.asarray(x, dtype=np.complex128)
    n = int(x.size)
    fs = float(fs)
    if n < 8 or fs <= 0.0:
        return x.astype(np.complex64, copy=False), float(fs)

    bandwidth = float(min(max(bandwidth, fs / n), fs))
    if abs(f_offset) > 1e-6:
        t = np.arange(n, dtype=np.float64) / fs
        x = x * np.exp(-2j * np.pi * float(f_offset) * t)

    duration = n / fs
    n_out = int(round(duration * bandwidth))
    n_out = max(8, min(n, n_out))
    if n_out == n and abs(f_offset) <= 1e-6:
        return x.astype(np.complex64), fs

    spec = np.fft.fft(x)
    out = np.zeros(n_out, dtype=np.complex128)
    n_pos = min((n + 1) // 2, (n_out + 1) // 2)
    n_neg = min(n // 2, n_out // 2)
    # Exclude the Nyquist bin from the negative copy (it sits at spec[n//2]).
    n_neg = min((n - 1) // 2, (n_out - 1) // 2)
    if n_pos > 0:
        out[:n_pos] = spec[:n_pos]
    if n_neg > 0:
        out[-n_neg:] = spec[-n_neg:]
    y = np.fft.ifft(out) * (n_out / float(n))
    out_fs = (n_out / duration) if duration > 0.0 else bandwidth
    return y, float(out_fs)


def _resample_fft(y: np.ndarray, n_out: int) -> np.ndarray:
    """Band-limited zero-phase resample. Sample 0 stays sample 0."""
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


def _autocorr_mag(y: np.ndarray) -> np.ndarray:
    """Magnitude of the linear autocorrelation, normalized by the overlap length."""
    n = int(len(y))
    nfft = 1 << (2 * n - 1).bit_length()
    spec = np.fft.fft(y, nfft)
    r = np.fft.ifft(spec * np.conj(spec))
    mag = np.abs(r[:n])
    overlap = np.arange(n, 0, -1, dtype=np.float64)
    return mag / np.maximum(overlap, 1.0)


def _corr(y: np.ndarray, lag: int) -> complex:
    lag = int(lag)
    if lag <= 0 or lag >= len(y):
        return 0j
    return complex(np.vdot(y[lag:], y[:-lag]))


def _main_lobe_end(rho: np.ndarray) -> int:
    """First lag after the band-limited autocorrelation main lobe."""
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


def _local_peaks(rho: np.ndarray, lo: int, hi: int, rel: float) -> List[Tuple[float, int]]:
    lo = max(1, int(lo))
    hi = min(int(hi), len(rho) - 2)
    if hi <= lo + 2:
        return []
    seg = rho[lo : hi + 1]
    med = float(np.median(seg))
    floor = rel * med if med > 0.0 else 0.0
    found: List[Tuple[float, int]] = []
    for i in range(1, len(seg) - 1):
        v = float(seg[i])
        if v >= float(seg[i - 1]) and v > float(seg[i + 1]) and v >= floor:
            found.append((v, lo + i))
    found.sort(key=lambda item: item[0], reverse=True)
    return found


def _fractional_lag(y: np.ndarray, center: int, radius: int) -> Optional[float]:
    lo = max(8, int(center) - int(radius))
    hi = min(len(y) - 8, int(center) + int(radius))
    if hi <= lo:
        return None
    mags = np.empty(hi - lo + 1, dtype=np.float64)
    for i, lag in enumerate(range(lo, hi + 1)):
        mags[i] = abs(_corr(y, lag))
    k = int(np.argmax(mags))
    return _parabolic(mags, k) + float(lo)


def _lock_tu(
    y0: np.ndarray,
    fs0: float,
    tu_samp: float,
) -> Optional[Tuple[np.ndarray, float, int, float]]:
    """Resample so one useful symbol is ``Nfft_p`` samples.

    Returns ``(y, fs, nfft_p, tu_seconds)``.
    """
    duration = len(y0) / float(fs0)
    if duration <= 0.0:
        return None
    tu = float(tu_samp) / float(fs0)
    if tu <= 0.0:
        return None
    nfft_p = _pow2_at_least(max(16, int(round(tu_samp))))
    y = y0
    fr = float(fs0)
    for attempt in range(3):
        fr_target = nfft_p / tu
        n_out = max(nfft_p * 4, int(round(duration * fr_target)))
        # Keep the resample from inventing a huge array on a bad lag.
        n_out = int(min(n_out, max(len(y0) * 8, nfft_p * 4)))
        y = _resample_fft(y0, n_out)
        fr = n_out / duration
        # A wide search walks off the candidate onto the symbol-period peak,
        # which is only ~7% longer for a short prefix and often taller.
        # This pass only polishes the lag it was given.
        radius = max(4, int(0.012 * nfft_p)) if attempt == 0 else 4
        lag_hat = _fractional_lag(y, nfft_p, radius)
        if lag_hat is None or lag_hat < 8.0:
            return None
        if abs(lag_hat - nfft_p) > max(3.0, 0.012 * float(nfft_p)):
            break
        tu = float(lag_hat) / fr
        if abs(lag_hat - nfft_p) < 0.08:
            break
    return y, float(fr), int(nfft_p), float(tu)


# Lengths scored both as a raw lag and as "this peak might be Tu+Tcp".
# 72/1024 and 80/1024 are the normal and long 15 kHz prefixes (10 MHz LTE
# numerology, and the same ratios at any capture rate).
_CP_RATIOS = (
    72.0 / 1024.0,
    80.0 / 1024.0,
    0.25,
    0.125,
    1.0 / 16.0,
    1.0 / 32.0,
    1.0 / 12.0,
    1.0 / 6.0,
)


def _autocorr_floor_lag(
    rho: np.ndarray,
    lo: int,
    med: float,
    rel: float,
) -> int:
    """First lag after the dense band-limit sidelobe comb.

    A wide burst keeps a local maximum every few samples well past the main
    lobe, and those peaks are taller than a short cyclic prefix. They used to
    fill the candidate list. The comb is gone at the first stretch of lags
    that all sit under the peak threshold. An isolated prefix lag is after that.
    """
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


def _fold_peak_ratio(gamma: np.ndarray, ts: int) -> float:
    """Peak/median of the CP metric folded at one symbol period."""
    ts = int(ts)
    if ts < 8 or gamma.size < ts * 3:
        return 0.0
    fold = np.bincount(np.arange(gamma.size) % ts, weights=gamma, minlength=ts)
    med = float(np.median(fold))
    if med <= 0.0:
        return 0.0
    return float(np.max(fold) / med)


def _prefix_rank(y: np.ndarray, lag: float) -> float:
    """How much ``lag`` behaves like a useful-symbol length.

    A symbol-period peak (Tu+Tcp) correlates one symbol later, not across the
    prefix, so its folded metric stays flat. The useful-symbol lag does not.
    """
    lag_i = int(round(float(lag)))
    if lag_i < 16 or lag_i * 3 >= len(y):
        return 0.0
    best = 0.0
    for ratio in (72.0 / 1024.0, 80.0 / 1024.0, 0.25, 0.125, 1.0 / 16.0):
        ncp = int(np.clip(round(lag_i * ratio), 4, max(4, lag_i // 2)))
        gamma, _prod = _cp_metric(y, lag_i, ncp)
        folded = _fold_peak_ratio(gamma, lag_i + ncp)
        if folded < 2.2 or gamma.size == 0:
            continue
        best = max(best, folded * float(np.percentile(gamma, 99.0)))
    return float(best)


def _estimate_tu_candidates(
    y: np.ndarray,
    min_lag: int,
    max_lag: int,
    rel_threshold: float,
) -> List[float]:
    rho = _autocorr_mag(y)
    lobe = _main_lobe_end(rho)
    lo = max(int(min_lag), int(lobe), 8)
    hi = min(int(max_lag), len(y) // 3, len(rho) - 2)
    if hi <= lo + 2:
        return []
    med = float(np.median(rho[lo:hi]))
    lo = max(lo, _autocorr_floor_lag(rho, lo, med, rel_threshold))
    if hi <= lo + 2:
        return []
    peaks = _local_peaks(rho, lo, hi, rel_threshold)
    if not peaks:
        return []
    chosen: List[float] = []
    for _mag, idx in peaks[:12]:
        frac = _parabolic(rho, idx)
        if any(abs(frac - prev) < 4.0 for prev in chosen):
            continue
        chosen.append(float(frac))
        if len(chosen) >= 6:
            break
    if not chosen:
        return []
    # A peak at the symbol period is often taller than the prefix lag. Try
    # the matching useful-symbol lag (period / (1+cp)) as well.
    extra: List[float] = []
    for lag in chosen:
        for ratio in (72.0 / 1024.0, 80.0 / 1024.0, 0.25, 0.125):
            tu = float(lag) / (1.0 + ratio)
            if tu < max(32.0, float(min_lag)) or tu > float(max_lag):
                continue
            if any(abs(tu - prev) < 6.0 for prev in chosen):
                continue
            if any(abs(tu - prev) < 6.0 for prev in extra):
                continue
            extra.append(float(tu))
    pool = chosen + extra
    scored = [(_prefix_rank(y, lag), float(lag)) for lag in pool]
    scored.sort(key=lambda item: item[0], reverse=True)
    if scored[0][0] < 1.5:
        return chosen[:4]
    # Keep a few raw peaks behind the ranked ones so an unusual prefix ratio
    # can still fall through to the full grid search.
    ordered = [lag for _score, lag in scored if _score >= 1.5]
    for lag in chosen:
        if all(abs(lag - prev) >= 4.0 for prev in ordered):
            ordered.append(lag)
        if len(ordered) >= 6:
            break
    return ordered[:6]


def _gamma_repetition(gamma: np.ndarray, nfft: int) -> Optional[Tuple[float, float]]:
    """Fractional symbol period from the CP metric, and its normalized peak."""
    if gamma.size < nfft * 2 + 4:
        return None
    centered = gamma - float(np.median(gamma))
    n = int(centered.size)
    nfft_ac = 1 << (2 * n - 1).bit_length()
    spec = np.fft.fft(centered, nfft_ac)
    ac = np.real(np.fft.ifft(spec * np.conj(spec)))
    ac = ac[:n]
    if float(ac[0]) <= 0.0:
        return None
    lo = int(nfft) + 1
    hi = min(n - 2, 2 * int(nfft))
    if hi <= lo + 4:
        return None
    # The left edge of this window is large whenever the metric is smooth.
    # Only a local maximum is a symbol period.
    best_k = None
    best_v = 0.0
    for k in range(lo + 1, hi):
        v = float(ac[k])
        if v >= float(ac[k - 1]) and v > float(ac[k + 1]) and v > best_v:
            best_v = v
            best_k = k
    if best_k is None:
        return None
    strength = float(ac[best_k] / ac[0])
    if strength <= 0.0:
        return None
    return _parabolic(ac, best_k), strength


def _estimate_symbol_period(
    y: np.ndarray,
    nfft: int,
) -> Optional[Tuple[float, int]]:
    """Return ``(Ts_samples, Ncp)``.

    The CP length is unknown, so a few standard ratios are scored by how
    periodic the van-de-Beek metric is. The winning ratio's repetition lag
    is the symbol period.
    """
    if len(y) < nfft * 3 + 8:
        return None
    best: Optional[Tuple[float, float, int, float]] = None
    seen = set()
    for ratio in _CP_RATIOS:
        ncp = int(np.clip(round(nfft * ratio), 4, max(4, nfft // 2)))
        if ncp in seen:
            continue
        seen.add(ncp)
        gamma, _prod = _cp_metric(y, nfft, ncp)
        found = _gamma_repetition(gamma, nfft)
        if found is None:
            continue
        ts, strength = found
        ncp_ts = int(round(ts - nfft))
        if ncp_ts < 4 or ncp_ts >= nfft:
            continue
        gmax = float(np.max(gamma)) if gamma.size else 0.0
        # A matching CP length makes the metric both tall and periodic.
        score = float(strength * max(gmax, 0.0))
        if best is None or score > best[0]:
            best = (score, float(ts), int(ncp_ts), strength)
    if best is None or best[3] < 0.12 or best[0] < 0.08:
        return None
    return float(best[1]), int(best[2])


def _cp_metric(
    y: np.ndarray,
    nfft: int,
    ncp: int,
) -> Tuple[np.ndarray, np.ndarray]:
    prod = y[:-nfft] * np.conj(y[nfft:])
    corr = _sliding_sum(prod, ncp)
    e1 = _sliding_sum(np.abs(y) ** 2, ncp)
    e2 = _sliding_sum(np.abs(y[nfft:]) ** 2, ncp)
    length = int(corr.size)
    if length < 4:
        return np.zeros(0, dtype=np.float64), np.zeros(0, dtype=np.complex128)
    e1 = e1[:length]
    e2 = e2[:length]
    gamma = np.abs(corr) / np.sqrt(np.maximum(e1 * e2, 1e-30))
    return gamma.astype(np.float64, copy=False), corr


def _peak_center(gamma: np.ndarray, lo: int, hi: int) -> Tuple[float, float]:
    lo = max(0, int(lo))
    hi = min(len(gamma) - 1, int(hi))
    if hi <= lo:
        return float(lo), float(gamma[lo] if len(gamma) else 0.0)
    seg = gamma[lo : hi + 1]
    k = int(np.argmax(seg))
    peak = float(seg[k])
    if peak <= 0.0:
        return float(lo + k), 0.0
    mask = seg >= (0.72 * peak)
    idx = np.arange(lo, hi + 1, dtype=np.float64)
    weights = seg[mask]
    center = float(np.sum(idx[mask] * weights) / np.sum(weights))
    return center, peak


def _symbol_starts(
    gamma: np.ndarray,
    ts: float,
    nfft: int,
    ncp: int,
    threshold: float,
) -> Optional[Tuple[np.ndarray, np.ndarray, float]]:
    """Locate CP starts. Returns starts, scores, and the fold peak/median ratio."""
    n = int(len(gamma))
    ts_i = int(round(ts))
    if ts_i < nfft + 4 or n < ts_i * 2:
        return None
    fold = np.zeros(ts_i, dtype=np.float64)
    for i in range(n):
        fold[i % ts_i] += float(gamma[i])
    phi = int(np.argmax(fold))
    med = float(np.median(fold))
    ratio = float(fold[phi] / med) if med > 0.0 else 0.0
    if ratio < 2.2:
        return None

    limit = n - 2
    n_slots = int((limit - phi) / float(ts))
    if n_slots < 2:
        return None
    preds = float(phi) + np.arange(n_slots, dtype=np.float64) * float(ts)
    radius = min(int(ncp) + 4, max(2, ts_i // 2 - 2))
    found_pos: List[float] = []
    found_score: List[float] = []
    for pred in preds:
        if pred < 0.0 or pred >= limit:
            continue
        pos, score = _peak_center(gamma, int(round(pred)) - radius, int(round(pred)) + radius)
        if found_pos and pos < found_pos[-1] + 0.45 * nfft:
            if score > found_score[-1]:
                found_pos[-1] = pos
                found_score[-1] = score
            continue
        found_pos.append(float(pos))
        found_score.append(float(score))
    if len(found_pos) < 3:
        return None

    starts = np.asarray(found_pos, dtype=np.float64)
    scores = np.asarray(found_score, dtype=np.float64)
    # Noise still moves the metric. Real CP peaks sit near the top of the
    # distribution, so the keep-threshold rises with that top when the
    # user's floor would also accept the noise.
    top = float(np.percentile(gamma, 99.0))
    adaptive = max(float(threshold), min(0.75, 0.62 * top))
    good = scores >= adaptive
    if int(np.count_nonzero(good)) < 3:
        return None

    # Bridge up to two weak slots when those slots still carry burst energy.
    energies = np.empty(len(starts), dtype=np.float64)
    y_len_proxy = n
    for i, s in enumerate(starts):
        a = int(max(0, round(s)))
        b = int(min(y_len_proxy, a + ts_i))
        energies[i] = float(scores[i])
        if b > a:
            energies[i] = float(np.mean(gamma[a:b]))
    med_e = float(np.median(energies[good])) if np.any(good) else 0.0
    keep = good.copy()
    idx = np.flatnonzero(good)
    for a, b in zip(idx[:-1], idx[1:]):
        hole = int(b - a - 1)
        if 1 <= hole <= 2 and med_e > 0.0:
            if np.all(energies[a + 1 : b] >= med_e * 10 ** (-6.0 / 10.0)):
                keep[a + 1 : b] = True

    best_lo, best_hi = 0, 0
    i = 0
    n_keep = len(keep)
    while i < n_keep:
        if not keep[i]:
            i += 1
            continue
        j = i + 1
        while j < n_keep and keep[j]:
            j += 1
        if j - i > best_hi - best_lo:
            best_lo, best_hi = i, j
        i = j
    if best_hi - best_lo < 3:
        return None
    # Drop a weak symbol stuck on either end of the run. A noise slot that
    # just cleared the gate should not move the rectangle.
    med_score = float(np.median(scores[best_lo:best_hi]))
    edge = 0.8 * med_score
    while best_hi - best_lo > 3 and float(scores[best_lo]) < edge:
        best_lo += 1
    while best_hi - best_lo > 3 and float(scores[best_hi - 1]) < edge:
        best_hi -= 1
    if best_hi - best_lo < 3:
        return None
    snapped = _snap_symbol_grid(
        starts[best_lo:best_hi],
        scores[best_lo:best_hi],
        float(ts),
        gamma,
    )
    if snapped is None:
        return starts[best_lo:best_hi], scores[best_lo:best_hi], ratio
    return snapped[0], snapped[1], ratio


def _snap_symbol_grid(
    starts: np.ndarray,
    scores: np.ndarray,
    ts: float,
    gamma: np.ndarray,
) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    """Replace jittered CP peaks with one constant-period grid.

    A few samples of wander is still inside the guard when the peak is right,
    but it is a different cyclic shift on every symbol and the outer carriers
    spin. Outliers are dropped; the period is re-fit from the inliers.
    """
    pos = np.asarray(starts, dtype=np.float64)
    weight = np.maximum(np.asarray(scores, dtype=np.float64), 1e-6)
    if pos.size < 3 or ts <= 1.0:
        return None

    def _offset(p: np.ndarray, w: np.ndarray) -> float:
        acc = np.sum(w * np.exp(2j * np.pi * p / float(ts)))
        if abs(acc) <= 0.0:
            return float(p[0] % ts)
        return float(ts * np.angle(acc) / (2.0 * np.pi)) % float(ts)

    off = _offset(pos, weight)
    resid = pos - off - ts * np.round((pos - off) / ts)
    inlier = np.abs(resid) <= (0.25 * ts)
    if int(np.count_nonzero(inlier)) < 3:
        inlier[:] = True
    pos_i = pos[inlier]
    w_i = weight[inlier]
    off = _offset(pos_i, w_i)
    idx = np.round((pos_i - off) / ts)
    if np.unique(idx).size >= 2:
        slope, intercept = np.polyfit(idx, pos_i, 1, w=w_i)
    else:
        slope, intercept = float(ts), float(off)
    if not np.isfinite(slope) or slope < 0.5 * ts or slope > 1.5 * ts:
        slope, intercept = float(ts), float(off)
    i0 = int(np.min(idx))
    i1 = int(np.max(idx))
    grid = intercept + np.arange(i0, i1 + 1, dtype=np.float64) * float(slope)
    n = int(len(gamma))
    keep = (grid >= 0.0) & (grid <= float(n - 2))
    grid = grid[keep]
    if grid.size < 3:
        return None
    # The first line follows the coarse centroids. A narrow argmax around it
    # tracks the real prefix peak, and a second fit removes the period bias
    # that would otherwise walk the FFT window along the burst.
    refined = _refine_cp_grid(grid, gamma, radius=5)
    if refined is not None:
        grid = refined
    gi = np.clip(np.rint(grid).astype(int), 0, n - 1)
    gs = np.asarray(gamma[gi], dtype=np.float64)
    med = float(np.median(gs))
    edge = 0.8 * med
    lo, hi = 0, int(grid.size)
    while hi - lo > 3 and float(gs[lo]) < edge:
        lo += 1
    while hi - lo > 3 and float(gs[hi - 1]) < edge:
        hi -= 1
    if hi - lo < 3:
        return None
    return grid[lo:hi], gs[lo:hi]


def _refine_cp_grid(
    grid: np.ndarray,
    gamma: np.ndarray,
    radius: int,
) -> Optional[np.ndarray]:
    """Re-fit the symbol period from the local CP peak around each grid point."""
    n = int(len(gamma))
    peaks: List[float] = []
    weights: List[float] = []
    rad = max(2, int(radius))
    for s in np.asarray(grid, dtype=np.float64):
        lo = int(max(0, round(float(s)) - rad))
        hi = int(min(n - 1, round(float(s)) + rad))
        if hi - lo < 2:
            continue
        seg = gamma[lo : hi + 1]
        k = int(np.argmax(seg))
        delta = 0.0
        if 0 < k < int(seg.size) - 1:
            left, mid, right = float(seg[k - 1]), float(seg[k]), float(seg[k + 1])
            denom = left - 2.0 * mid + right
            if abs(denom) > 1e-12:
                delta = float(np.clip(0.5 * (left - right) / denom, -0.5, 0.5))
        peaks.append(float(lo + k) + delta)
        weights.append(float(seg[k]))
    if len(peaks) < 3:
        return None
    idx = np.arange(len(peaks), dtype=np.float64)
    pos = np.asarray(peaks, dtype=np.float64)
    w = np.maximum(np.asarray(weights, dtype=np.float64), 1e-6)
    slope, intercept = np.polyfit(idx, pos, 1, w=w)
    base = float(grid[1] - grid[0]) if len(grid) > 1 else slope
    if not np.isfinite(slope) or abs(slope - base) > max(1.0, 0.02 * abs(base)):
        return None
    return intercept + idx * float(slope)


def _remove_cfo(y: np.ndarray, fs: float, lag: int) -> Tuple[np.ndarray, float]:
    z = _corr(y, lag)
    tu = float(lag) / float(fs)
    if tu <= 0.0 or abs(z) <= 0.0:
        return y, 0.0
    cfo = -float(np.angle(z)) / (2.0 * np.pi * tu)
    t = np.arange(len(y), dtype=np.float64) / float(fs)
    return y * np.exp(-2j * np.pi * cfo * t), float(cfo)


def _symbol_spectra(
    y: np.ndarray,
    starts: np.ndarray,
    nfft: int,
    ncp: int,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """FFT each symbol. Rows that do not fit are dropped.

    The third array is the sample index where each FFT window starts.
    """
    backoff = int(np.clip(ncp // 4, 1, 8))
    signed = np.arange(nfft, dtype=np.float64) - (nfft // 2)
    rows: List[np.ndarray] = []
    used: List[float] = []
    origins: List[int] = []
    n = len(y)
    for s in starts:
        u = float(s) + float(ncp - backoff)
        i0 = int(np.floor(u))
        frac = float(u - i0)
        if i0 < 0 or i0 + nfft > n:
            continue
        spec = np.fft.fftshift(np.fft.fft(y[i0 : i0 + nfft]))
        # `backoff` samples of the window sit in the prefix, a cyclic shift.
        # `frac` is the leftover after the integer sample index.
        delay = float(frac + backoff)
        spec = spec * np.exp(1j * 2.0 * np.pi * signed * delay / float(nfft))
        rows.append(spec)
        used.append(float(s))
        origins.append(int(i0))
    if not rows:
        return (
            np.zeros((0, nfft), dtype=np.complex128),
            np.zeros(0, dtype=np.float64),
            np.zeros(0, dtype=np.int64),
        )
    return (
        np.vstack(rows),
        np.asarray(used, dtype=np.float64),
        np.asarray(origins, dtype=np.int64),
    )


def _occupied_width(y: np.ndarray, fs: float, percent: float) -> Optional[float]:
    n = int(len(y))
    if n < 32 or fs <= 0.0:
        return None
    nperseg = 1 << int(np.floor(np.log2(max(32, min(n, 4096)))))
    nperseg = int(min(nperseg, n))
    if nperseg < 32:
        return None
    step = max(1, nperseg // 2)
    # Periodic Hann, density scaling. Width only; the absolute level is unused.
    i = np.arange(nperseg, dtype=np.float64)
    window = 0.5 - 0.5 * np.cos(2.0 * np.pi * i / float(nperseg))
    scale = float(fs) * float(np.sum(window * window))
    acc = np.zeros(nperseg, dtype=np.float64)
    count = 0
    last = n - nperseg
    start = 0
    while start <= last:
        seg = np.asarray(y[start : start + nperseg], dtype=np.complex128) * window
        acc += np.abs(np.fft.fft(seg)) ** 2
        count += 1
        if start == last:
            break
        nxt = start + step
        if nxt >= last:
            nxt = last
        if nxt <= start:
            break
        start = nxt
    if count < 1:
        return None
    pxx = np.fft.fftshift(acc / (float(count) * max(scale, 1e-30)))
    total = float(np.sum(pxx))
    if total <= 0.0 or not np.isfinite(total):
        return None
    cdf = np.cumsum(pxx) / total
    frac = float(np.clip(percent / 100.0, 0.50, 0.999))
    tail = 0.5 * (1.0 - frac)
    i0 = int(np.clip(np.searchsorted(cdf, tail), 0, nperseg - 1))
    i1 = int(np.clip(np.searchsorted(cdf, 1.0 - tail), i0, nperseg - 1))
    df = float(fs) / float(nperseg)
    return float((i1 - i0 + 1) * df)


def _carrier_span(
    power: np.ndarray,
    min_carriers: int,
) -> Optional[dict]:
    """Occupied bins on one fftshifted power vector."""
    n = int(power.size)
    if n < 8:
        return None
    pwr = np.maximum(np.asarray(power, dtype=np.float64), 0.0)
    noise = float(np.percentile(pwr, 10.0))
    if not np.isfinite(noise) or noise <= 0.0:
        noise = 1e-30
    # The occupied carriers form a flat plateau. Transition bins and the
    # resample shoulders sit well below that plateau, so the edge is the
    # outermost bin within 8 dB of it rather than a midpoint above the noise.
    hi = pwr[pwr >= float(np.percentile(pwr, 80.0))]
    if hi.size < 4:
        return None
    plateau = float(np.median(hi))
    if plateau <= 0.0 or not np.isfinite(plateau):
        return None
    contrast_db = float(10.0 * np.log10(max(plateau / noise, 1e-12)))
    if contrast_db < 8.0:
        return None
    core_thr = max(plateau * 10.0 ** (-0.8), noise * 10.0 ** 0.6)
    core = np.flatnonzero(pwr >= core_thr)
    if core.size < max(4, int(min_carriers) // 2):
        return None
    k0 = int(core[0])
    k1 = int(core[-1])
    signed0 = k0 - n // 2
    signed1 = k1 - n // 2
    n_span = signed1 - signed0 + 1
    if n_span < max(4, int(min_carriers) // 2):
        return None
    null_thr = plateau * 10.0 ** (-1.2)
    active = np.zeros(n, dtype=bool)
    active[k0 : k1 + 1] = pwr[k0 : k1 + 1] >= null_thr
    n_active = int(np.count_nonzero(active))
    if n_active < max(4, int(min_carriers) // 2):
        return None
    if n_active > int(0.92 * n):
        return None
    nulls = [
        int(b - n // 2)
        for b in range(k0 + 1, k1)
        if not active[b]
    ]
    return {
        "k_lo": signed0,
        "k_hi": signed1,
        "n_span": int(n_span),
        "n_active": n_active,
        "null_bins": nulls,
        "active_index": np.flatnonzero(active),
        "contrast_db": contrast_db,
        "noise": noise,
        "signal": plateau,
        "power": pwr,
    }


def pam_levels(bits_per_axis: int) -> np.ndarray:
    n = 1 << int(bits_per_axis)
    return np.arange(-(n - 1), n, 2, dtype=np.float64)


def constellation_points(modulation: str) -> np.ndarray:
    """Unit-average-power points for one of the supported constellations."""
    name = str(modulation).upper()
    if name == "BPSK":
        return np.asarray([-1.0 + 0j, 1.0 + 0j], dtype=np.complex128)
    bits_axis = {"QPSK": 1, "16QAM": 2, "64QAM": 3, "256QAM": 4}[name]
    lev = pam_levels(bits_axis)
    scale = np.sqrt(2.0 * float(np.mean(lev ** 2)))
    ii, qq = np.meshgrid(lev, lev, indexing="xy")
    pts = (ii + 1j * qq).ravel() / scale
    return np.asarray(pts, dtype=np.complex128)


def _gray_bits(index: int, n_bits: int) -> List[int]:
    g = int(index) ^ (int(index) >> 1)
    return [(g >> b) & 1 for b in range(n_bits - 1, -1, -1)]


def demap_symbols(symbols: np.ndarray, modulation: str) -> str:
    """Gray-demap unit-power resource elements in the order they are given.

    Square QAM writes the I-axis Gray bits first (MSB first, levels low to
    high), then the Q-axis Gray bits. BPSK writes 0 when I is negative.
    """
    name = str(modulation).upper()
    z = np.asarray(symbols, dtype=np.complex128).ravel()
    bits: List[str] = []
    if name == "BPSK":
        for val in z:
            bits.append("0" if float(np.real(val)) < 0.0 else "1")
        return "".join(bits)
    bits_axis = {"QPSK": 1, "16QAM": 2, "64QAM": 3, "256QAM": 4}[name]
    lev = pam_levels(bits_axis)
    scale = np.sqrt(2.0 * float(np.mean(lev ** 2)))
    for val in z:
        i_idx = int(np.argmin(np.abs(float(np.real(val)) * scale - lev)))
        q_idx = int(np.argmin(np.abs(float(np.imag(val)) * scale - lev)))
        for b in _gray_bits(i_idx, bits_axis):
            bits.append("1" if b else "0")
        for b in _gray_bits(q_idx, bits_axis):
            bits.append("1" if b else "0")
    return "".join(bits)


def _slice_nearest(symbols: np.ndarray, points: np.ndarray) -> np.ndarray:
    flat = np.asarray(symbols, dtype=np.complex128).ravel()
    d2 = np.abs(flat[:, None] - points[None, :]) ** 2
    idx = np.argmin(d2, axis=1)
    return points[idx].reshape(np.asarray(symbols).shape)


def _evm_pct(symbols: np.ndarray, decided: np.ndarray) -> float:
    err = float(np.mean(np.abs(symbols - decided) ** 2))
    ref = float(np.mean(np.abs(decided) ** 2))
    if ref <= 0.0:
        return 100.0
    return float(100.0 * np.sqrt(err / ref))


def _log_likelihood(symbols: np.ndarray, points: np.ndarray, sigma2: float) -> float:
    flat = np.asarray(symbols, dtype=np.complex128).ravel()
    if flat.size == 0:
        return -1e30
    d2 = np.abs(flat[:, None] - points[None, :]) ** 2
    scale = max(float(sigma2), 1e-8)
    metric = -d2 / scale
    peak = np.max(metric, axis=1, keepdims=True)
    log_mean = peak.ravel() + np.log(np.mean(np.exp(metric - peak), axis=1) + 1e-30)
    return float(np.sum(log_mean))


def _apply_delay(
    symbols: np.ndarray,
    bins: np.ndarray,
    nfft: int,
    tau: np.ndarray,
) -> np.ndarray:
    phase = np.exp(1j * 2.0 * np.pi * bins[None, :] * tau[:, None] / float(nfft))
    return symbols * phase


def _delay_coherence(symbols: np.ndarray, order: int) -> float:
    return float(np.abs(np.mean(np.asarray(symbols, dtype=np.complex128) ** int(order))))


def _fit_symbol_delay(
    symbols: np.ndarray,
    bins: np.ndarray,
    nfft: int,
    order: int,
) -> np.ndarray:
    """Sample delay of each symbol, constant plus a slow linear walk.

    The score is the M-th-power coherence after the ramp is removed. One
    number per symbol from the adjacent-bin slope is too noisy for square
    QAM; the average over the burst is not.
    """
    nsym = int(symbols.shape[0])
    midx = np.arange(nsym, dtype=np.float64)
    midx -= float(np.mean(midx))
    bins = np.asarray(bins, dtype=np.float64)

    def score(tau_row: np.ndarray) -> float:
        return _delay_coherence(_apply_delay(symbols, bins, nfft, tau_row), order)

    best_s = -1.0
    best_a = 0.0
    best_b = 0.0
    for a in np.linspace(-5.0, 5.0, 41):
        s = score(np.full(nsym, a, dtype=np.float64))
        if s > best_s:
            best_s, best_a = s, float(a)
    a0 = best_a
    for a in np.linspace(a0 - 0.35, a0 + 0.35, 15):
        for b in np.linspace(-0.08, 0.08, 17):
            s = score(a + b * midx)
            if s > best_s:
                best_s, best_a, best_b = s, float(a), float(b)
    return best_a + best_b * midx


def _align_carrier_phase(
    symbols: np.ndarray,
    bins: np.ndarray,
    nfft: int,
    order: int,
) -> np.ndarray:
    """Remove the delay across carriers. A common rotation stays."""
    if symbols.shape[0] == 0 or symbols.shape[1] == 0:
        return symbols
    tau = _fit_symbol_delay(symbols, bins, nfft, order)
    return _apply_delay(symbols, bins, nfft, tau)


def _global_rotation(symbols: np.ndarray, points: np.ndarray, order: int) -> np.ndarray:
    measured_z = np.mean(np.asarray(symbols, dtype=np.complex128) ** int(order))
    target_z = np.mean(np.asarray(points, dtype=np.complex128) ** int(order))
    if abs(measured_z) < 1e-12 or abs(target_z) < 1e-8:
        return symbols
    delta = float(np.angle(target_z * np.conj(measured_z)))
    return symbols * np.exp(1j * delta / float(order))


def _equalize_and_demap(
    spectra: np.ndarray,
    active_index: np.ndarray,
    nfft: int,
    modulation: str,
    max_evm_pct: float,
    _snr_db: float,
) -> dict:
    signed = active_index.astype(np.int64) - (nfft // 2)
    order = np.argsort(signed)
    bins = signed[order]
    cols = active_index[order]
    raw = np.asarray(spectra[:, cols], dtype=np.complex128)
    rms = np.sqrt(np.mean(np.abs(raw) ** 2, axis=0))
    symbols = raw / np.maximum(rms, 1e-12)[None, :]

    # Pick M from the data when modulation is automatic. A forced choice
    # still uses that constellation's order so the grid matches the slicer.
    forced = str(modulation).upper()
    if forced in _PHASE_ORDER:
        phase_order = _PHASE_ORDER[forced]
    else:
        best_m, best_coh = 4, -1.0
        unit = symbols / np.maximum(np.abs(symbols), 1e-12)
        for m in (2, 4):
            coh = float(np.abs(np.mean(unit ** m)))
            if coh > best_coh:
                best_m, best_coh = m, coh
        phase_order = best_m

    # Delay slope from the order the data actually supports. Each candidate
    # then takes its own global rotation, so BPSK is not left on a QPSK angle.
    aligned = {
        phase_order: _align_carrier_phase(symbols, bins, nfft, phase_order),
    }

    if forced in _PHASE_ORDER:
        names = [forced]
    else:
        names = list(MODULATIONS)

    best_name = names[0]
    best_ll = -1e300
    best_syms = symbols
    best_evm = 100.0
    for name in names:
        order = _PHASE_ORDER[name]
        if order not in aligned:
            aligned[order] = _align_carrier_phase(symbols, bins, nfft, order)
        pts = constellation_points(name)
        # One rotation for the whole burst. A per-symbol 4th-power tweak spins
        # square QAM: the prefix-fraction phase walk is already removed, and
        # what is left is the global 2π/M ambiguity.
        trial = _global_rotation(aligned[order], pts, order)
        decided = _slice_nearest(trial, pts)
        err = float(np.mean(np.abs(trial - decided) ** 2))
        # Sigma is this candidate's own residual. A fixed SNR from the FFT
        # contrast is far too small and always prefers the finest QAM grid.
        sigma2 = max(err, 1e-8)
        nobs = int(trial.size)
        ll = _log_likelihood(trial, pts, sigma2) - nobs * float(np.log(np.pi * sigma2))
        evm = _evm_pct(trial, decided)
        if ll > best_ll + 1e-6 or (abs(ll - best_ll) <= 1e-6 and evm < best_evm):
            best_ll = ll
            best_name = name
            best_syms = trial
            best_evm = evm

    points = constellation_points(best_name)
    decided = _slice_nearest(best_syms, points)
    evm = _evm_pct(best_syms, decided)
    ambiguity = 360.0 / float(_PHASE_ORDER[best_name])
    status = "ok" if evm <= float(max_evm_pct) else "EVM too high"
    bits = demap_symbols(decided, best_name) if status == "ok" else None
    return {
        "modulation": best_name,
        "evm_pct": float(evm),
        "phase_ambiguity_deg": float(ambiguity),
        "demod_status": status,
        "bits": bits,
        "constellation": np.asarray(best_syms, dtype=np.complex128).ravel(),
        "carrier_bins": bins.astype(int),
    }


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
    """Fit one widened capture slice.

    ``samples`` are file-rate baseband IQ starting at absolute time ``t0``,
    centered on ``fc``. The search band is absolute Hz. Fitted edges stay
    inside that band and inside the extracted time.
    """
    params = params or {}
    min_carriers = max(4, int(params.get("min_carriers", 8)))
    max_fft = max(min_carriers + 1, int(params.get("max_fft", 8192)))
    detect_threshold = float(params.get("detect_threshold", 2.5))
    cp_threshold = float(params.get("cp_corr_threshold", 0.25))
    obw_percent = float(np.clip(params.get("obw_percent", 99.0), 50.0, 99.9))
    modulation = str(params.get("modulation", "Auto"))
    max_evm = float(params.get("max_evm_pct", 30.0))

    x = np.asarray(samples, dtype=np.complex128)
    fs = float(fs)
    if x.size < 64 or fs <= 0.0:
        return _fail("too few samples")
    if _cancelled(cancel):
        return _fail("cancelled")

    f_lo_s = float(min(f_lo_search, f_hi_search))
    f_hi_s = float(max(f_lo_search, f_hi_search))
    bw = f_hi_s - f_lo_s
    if bw <= 0.0:
        return _fail("empty band")
    f_mid = 0.5 * (f_lo_s + f_hi_s)
    y, fw = _mix_crop(x, fs, f_mid - float(fc), bw)
    if len(y) < 64 or fw <= 0.0:
        return _fail("band crop failed")
    f_dc = float(f_mid)
    t_origin = float(t0)

    min_lag = max(8, int(round(min_carriers * fw / max(bw, 1.0))))
    max_lag = min(len(y) // 3, int(round(max_fft * fw / max(bw, 1.0))))
    if max_lag <= min_lag + 8:
        return _fail("search band too short for a symbol")

    # A short prefix (1/8, 1/16) peaks only a few times above the median lag,
    # and noise can do the same. Candidates stay easy to enter. The repeating
    # prefix grid below is what rejects noise.
    candidates = _estimate_tu_candidates(y, min_lag, max_lag, detect_threshold)
    if not candidates:
        return _fail("no cyclic-prefix lag")

    locked = None
    tu_guess_used = None
    for guess in candidates:
        if _cancelled(cancel):
            return _fail("cancelled")
        trial = _lock_tu(y, fw, guess)
        if trial is None:
            continue
        y_l, fr, nfft_p, tu_s = trial
        y_l, cfo = _remove_cfo(y_l, fr, nfft_p)
        period = _estimate_symbol_period(y_l, nfft_p)
        if period is None:
            continue
        ts_samp, ncp = period
        gamma, prod = _cp_metric(y_l, nfft_p, ncp)
        located = _symbol_starts(gamma, ts_samp, nfft_p, ncp, cp_threshold)
        if located is None:
            continue
        locked = (y_l, fr, nfft_p, tu_s, cfo, ts_samp, ncp, gamma, prod, located)
        tu_guess_used = guess
        break
    if locked is None:
        return _fail("no OFDM symbol grid")

    y_l, fr, nfft_p, tu_s, cfo, ts_samp, ncp, gamma, prod, located = locked
    starts, scores, fold_ratio = located
    f_dc += float(cfo)

    # One residual CFO pass from the CP metric at the locked starts.
    if prod.size:
        phasors = []
        for s in starts:
            i = int(round(s))
            if 0 <= i < len(prod):
                phasors.append(prod[i])
        if phasors:
            cfo2 = -float(np.angle(np.mean(phasors))) * fr / (2.0 * np.pi * float(nfft_p))
            if abs(cfo2) > 0.5:
                t = np.arange(len(y_l), dtype=np.float64) / fr
                y_l = y_l * np.exp(-2j * np.pi * cfo2 * t)
                f_dc += float(cfo2)
                cfo += float(cfo2)
                gamma, prod = _cp_metric(y_l, nfft_p, ncp)

    delta_f = float(fr) / float(nfft_p)
    spectra, used_starts, window_i0 = _symbol_spectra(y_l, starts, nfft_p, ncp)
    if spectra.shape[0] < 3:
        return _fail("symbols fell outside the capture")
    if _cancelled(cancel):
        return _fail("cancelled")

    power = np.mean(np.abs(spectra) ** 2, axis=0)
    span = _carrier_span(power, min_carriers)
    if span is None:
        return _fail("no occupied carriers")

    # Trim the burst to the symbols we actually transformed, then measure OBW.
    i_lo = int(max(0, np.floor(np.min(used_starts))))
    spacing = float(np.median(np.diff(used_starts))) if len(used_starts) > 1 else float(ts_samp)
    i_hi = int(min(len(y_l), np.ceil(np.max(used_starts) + spacing)))
    obw = _occupied_width(y_l[i_lo:i_hi], fr, obw_percent)
    obw_hz = float(obw) if obw is not None else float(span["n_span"] * delta_f)
    n_obw = max(1, int(round(obw_hz / max(delta_f, 1e-12))))
    n_span = int(span["n_span"])
    disagree = abs(n_span - n_obw) > max(2.0, 0.15 * n_span)
    confident = span["contrast_db"] >= 8.0 and span["n_active"] >= min_carriers
    k_lo = int(span["k_lo"])
    k_hi = int(span["k_hi"])
    active_index = span["active_index"]
    null_bins = list(span["null_bins"])
    if disagree and not confident:
        # OBW fallback: a window of n_obw bins on the power centroid.
        signed_axis = np.arange(nfft_p, dtype=np.float64) - (nfft_p // 2)
        centroid = float(np.sum(signed_axis * power) / max(float(np.sum(power)), 1e-30))
        half = n_obw // 2
        k_lo = int(round(centroid)) - half
        k_hi = k_lo + n_obw - 1
        k_lo = max(k_lo, -nfft_p // 2)
        k_hi = min(k_hi, nfft_p // 2 - 1)
        idx0 = k_lo + nfft_p // 2
        idx1 = k_hi + nfft_p // 2
        active_index = np.arange(idx0, idx1 + 1, dtype=np.int64)
        thr = max(span["noise"] * 2.0, 0.0)
        keep = power[active_index] >= thr
        if int(np.count_nonzero(keep)) >= 4:
            active_index = active_index[keep]
        null_bins = [
            int(b)
            for b in range(k_lo + 1, k_hi)
            if (b + nfft_p // 2) not in set(active_index.tolist())
        ]
        n_span = int(k_hi - k_lo + 1)

    n_active = int(active_index.size)
    n_carriers_for_nfft = int(k_hi - k_lo + 1)
    nfft_nom = nfft_above_carrier_count(n_carriers_for_nfft)
    ncp_nom = int(round(float(ncp) / float(nfft_p) * float(nfft_nom)))

    # Time bounds: first CP start through the end of the last symbol.
    t_start = t_origin + float(used_starts[0]) / fr
    t_end = t_origin + float(used_starts[-1] + spacing) / fr
    t_hi_cap = t_origin + len(y_l) / fr
    t_start = float(np.clip(t_start, t_origin, t_hi_cap))
    t_end = float(np.clip(t_end, t_start, t_hi_cap))

    f_lo = f_dc + (float(k_lo) - 0.5) * delta_f
    f_hi = f_dc + (float(k_hi) + 0.5) * delta_f
    f_lo = float(np.clip(f_lo, f_lo_s, f_hi_s))
    f_hi = float(np.clip(f_hi, f_lo_s, f_hi_s))
    if f_hi - f_lo < delta_f:
        return _fail("frequency fit collapsed")

    # An integer bin of leftover CFO is invisible to the prefix correlator
    # (a whole number of cycles per useful symbol). It still walks the common
    # phase by that many bins times the prefix fraction on every symbol, which
    # is exactly the 90° QAM ambiguity when the prefix is 1/4. Referencing the
    # phase to the middle of the occupied span removes the walk and leaves one
    # global rotation.
    k_ref = int(round(0.5 * (float(k_lo) + float(k_hi))))
    if k_ref != 0 and window_i0.size:
        walk = np.exp(-2j * np.pi * float(k_ref) * window_i0.astype(np.float64) / float(nfft_p))
        spectra = spectra * walk[:, None]

    snr_db = float(span["contrast_db"])
    demod = _equalize_and_demap(
        spectra,
        active_index,
        nfft_p,
        modulation,
        max_evm,
        snr_db,
    )

    # Cached baseband of the fitted rectangle, from the original file-rate slice.
    i0 = int(np.clip(round((t_start - t_origin) * fs), 0, len(x) - 1))
    i1 = int(np.clip(round((t_end - t_origin) * fs), i0 + 1, len(x)))
    f_box = 0.5 * (f_lo + f_hi)
    iq, iq_fs = _mix_crop(x[i0:i1], fs, f_box - float(fc), max(f_hi - f_lo, delta_f))

    symbol_times = [float(t_origin + float(s) / fr) for s in used_starts]
    tcp_s = float(ncp) / fr
    ts_s = float(spacing) / fr
    cp_peak = float(np.max(scores)) if len(scores) else 0.0

    debug = None
    if want_debug:
        stride = max(1, int(len(gamma) // 8000))
        t_gamma = t_origin + (np.arange(0, len(gamma), stride, dtype=np.float64) / fr)
        g_plot = gamma[::stride]
        regions = []
        shown = 0
        for s in used_starts:
            if shown >= 200:
                break
            ts0 = t_origin + float(s) / fr
            tcp_end = ts0 + tcp_s
            tu_end = ts0 + tcp_s + tu_s
            regions.append({
                "x_start": ts0,
                "x_end": tcp_end,
                "color": "#ff9800",
                "alpha": 0.20,
                "label": "CP",
            })
            regions.append({
                "x_start": tcp_end,
                "x_end": tu_end,
                "color": "#0072BD",
                "alpha": 0.12,
                "label": "Symbol",
            })
            shown += 1
        if len(used_starts) > 200:
            regions.append({
                "x_start": t_origin + float(used_starts[200]) / fr,
                "x_end": t_end,
                "color": "#888888",
                "alpha": 0.12,
                "label": "More symbols",
            })
        signed_axis = np.arange(nfft_p, dtype=np.float64) - (nfft_p // 2)
        freq_hz = signed_axis * delta_f
        power_db = 10.0 * np.log10(np.maximum(power, 1e-30))
        debug = {
            "t_gamma": t_gamma,
            "gamma": np.asarray(g_plot, dtype=np.float64),
            "regions": regions,
            "freq_hz": freq_hz,
            "power_db": power_db,
            "span_f0": (float(k_lo) - 0.5) * delta_f,
            "span_f1": (float(k_hi) + 0.5) * delta_f,
            "constellation": demod.get("constellation"),
            "modulation": demod.get("modulation"),
            "evm_pct": demod.get("evm_pct"),
            "tu_guess_samp": tu_guess_used,
            "fold_ratio": fold_ratio,
        }

    return {
        "detected": True,
        "reason": "ok",
        "t_start": t_start,
        "t_end": t_end,
        "f_lo": float(f_lo),
        "f_hi": float(f_hi),
        "iq": np.asarray(iq, dtype=np.complex64),
        "fs": float(iq_fs),
        "tu_s": float(tu_s),
        "tcp_s": tcp_s,
        "ts_s": ts_s,
        "cp_ratio": float(tcp_s / tu_s) if tu_s > 0.0 else 0.0,
        "n_symbols": int(len(used_starts)),
        "symbol_starts_s": symbol_times,
        "subcarrier_spacing_hz": float(delta_f),
        "n_active_carriers": int(n_active),
        "n_span_carriers": int(n_carriers_for_nfft),
        "null_bins": [int(b) for b in null_bins],
        "nfft": int(nfft_nom),
        "ncp_nfft": int(ncp_nom),
        "obw_hz": float(obw_hz),
        "fc_hz": float(f_box),
        "cfo_hz": float(cfo),
        "cp_corr_peak": cp_peak,
        "snr_est_db": snr_db,
        "modulation": demod["modulation"],
        "evm_pct": float(demod["evm_pct"]),
        "phase_ref": "blind",
        "phase_ambiguity_deg": float(demod["phase_ambiguity_deg"]),
        "demod_status": demod["demod_status"],
        "bits": demod["bits"],
        "debug": debug,
    }
