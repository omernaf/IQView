"""iqview/dsp/burst_snr.py

Pure-DSP unbiased in-band burst SNR estimation.

Measures signal power inside a burst's exact time bounds ``[t0, t1]`` and exact
occupied frequency band ``[f_lo, f_hi]``, and estimates in-band noise power
primarily from guarded flanking time windows strictly outside the burst passed
through the **identical** narrowband channel filter so filter ENBW, colored
noise floors, and adjacent-frequency interferers cancel out exactly.

Falls back automatically to a local out-of-band Welch PSD noise estimate
integrated over the exact burst bandwidth ``B = f_hi - f_lo`` when the signal
is continuous in time (no quiet flanking time) or when no wideband recording is
available.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

import numpy as np
from scipy import fft as sp_fft
from scipy import special as sp_special


# Exact exponential-distribution constants for |n[k]|^2 ~ Exp(sigma^2)
_EXP_Q25 = float(-np.log(0.75))  # 0.2876820724517809
_EXP_U99 = float(-np.log(0.01))  # 4.605170185988091
_EXP_TRUNC99_FACTOR = float(
    (1.0 - (1.0 + _EXP_U99) * np.exp(-_EXP_U99)) / (1.0 - np.exp(-_EXP_U99))
)  # 0.95348283...
_LN2 = float(np.log(2.0))

# Safety cap on wideband extraction length per burst (~2M complex64 = 16 MB)
_MAX_CONTIGUOUS_SAMPLES = 2_000_000
_MAX_FLANK_SAMPLES = 500_000


def _ddc_exact_band(
    wideband_iq: np.ndarray,
    fs_in: float,
    fc_in: float,
    f_lo: float,
    f_hi: float,
) -> Tuple[np.ndarray, float, float]:
    """Mix ``(f_lo + f_hi)/2`` to DC and apply a sharp zero-phase LPF of exact width ``B = f_hi - f_lo``.

    Returns ``(filtered_iq, fs_out, enbw_ratio)`` where ``enbw_ratio = ENBW / B``
    (close to 1.0) relates filtered noise variance ``N_0 * ENBW`` to ideal brick-wall
    in-band noise ``N_0 * B``.
    """
    n = len(wideband_iq)
    if n < 4 or fs_in <= 0:
        return np.asarray(wideband_iq, dtype=np.complex64), max(float(fs_in), 1.0), 1.0

    bw = max(1.0, float(f_hi - f_lo))
    target_fc = 0.5 * (float(f_lo) + float(f_hi))
    f_offset = target_fc - float(fc_in)

    if abs(f_offset) > 1e-6:
        t_vec = np.arange(n, dtype=np.float64) / float(fs_in)
        shifted = wideband_iq.astype(np.complex128) * np.exp(-2j * np.pi * f_offset * t_vec)
    else:
        shifted = wideband_iq.astype(np.complex128, copy=False)

    # Full-band signal: no subband LPF needed
    if bw >= fs_in * 0.96:
        return shifted.astype(np.complex64, copy=False), float(fs_in), float(fs_in / bw)

    # Keep 2x oversampling relative to burst BW so the sharp filter transition skirt never aliases
    target_fs = min(float(fs_in), max(bw * 2.0, fs_in / max(1, n // 8)))
    duration = n / float(fs_in)
    out_len = min(n, max(8, int(round(duration * target_fs))))
    out_fs = out_len / duration if duration > 0 else target_fs

    X = sp_fft.fft(shifted)
    pos_count = (out_len + 1) // 2
    neg_count = out_len - pos_count
    idx_bins = np.concatenate([
        np.arange(0, pos_count, dtype=np.int64),
        np.arange(-neg_count, 0, dtype=np.int64),
    ]) % n

    bin_freqs = sp_fft.fftfreq(out_len, d=1.0 / out_fs)
    cutoff = bw * 0.5
    # 16th-order zero-phase Butterworth-like frequency mask (real, symmetric -> zero phase shift)
    ratio = np.abs(bin_freqs) / max(cutoff, 1e-9)
    # Clamp exponent argument to avoid overflow in float64
    H_lpf = 1.0 / (1.0 + np.minimum(ratio, 1e18) ** 16)
    enbw_hz = float(np.mean(H_lpf ** 2)) * out_fs
    enbw_ratio = max(enbw_hz / bw, 1e-6)

    scale = out_len / float(n)
    X_sub = X[idx_bins] * (H_lpf * scale)
    out_iq = sp_fft.ifft(X_sub, overwrite_x=True).astype(np.complex64, copy=False)
    return out_iq, float(out_fs), float(enbw_ratio)


def _robust_exp_noise_power(
    flank_arrays: list[np.ndarray],
) -> Optional[float]:
    """Unbiased 2-pass truncated-exponential noise variance estimator on flanking power arrays.

    Each input array contains instantaneous powers ``|x[k]|^2`` from a time region
    outside the target burst. For complex AWGN, ``|x[k]|^2 ~ Exp(sigma^2)``.

    Evaluating pre-burst and post-burst flanks separately in Pass 1 makes the
    estimator immune to another burst occupying one entire flank, and the Pass 2
    truncated-exponential mean eliminates both quantile variance and outlier bias.
    """
    valid = [np.asarray(a, dtype=np.float64) for a in flank_arrays if a is not None and len(a) >= 8]
    if not valid:
        return None

    inits = []
    for arr in valid:
        q25 = float(np.percentile(arr, 25.0))
        if np.isfinite(q25) and q25 > 0.0:
            inits.append(q25 / _EXP_Q25)
        else:
            med = float(np.median(arr))
            if np.isfinite(med) and med > 0.0:
                inits.append(med / _LN2)

    if not inits:
        return None

    # Use the quieter flank as initial reference so an adjacent burst on one side is ignored
    sigma2 = min(inits)
    combined = np.concatenate(valid) if len(valid) > 1 else valid[0]

    # Two self-consistent truncated-exponential refinement passes
    for _ in range(2):
        thresh = sigma2 * _EXP_U99
        is_noise = combined <= thresh
        if int(np.count_nonzero(is_noise)) >= 8:
            est = float(np.mean(combined[is_noise])) / _EXP_TRUNC99_FACTOR
            if np.isfinite(est) and est > 0.0:
                sigma2 = est
        else:
            break

    return max(float(sigma2), 1e-30)


def _welch_psd_w_per_hz(iq: np.ndarray, fs: float) -> Tuple[np.ndarray, np.ndarray, float]:
    """Compute Welch PSD in W/Hz (linear) with AGENTS.md window-energy normalization.

    Returns ``(freqs_rel, psd_w_hz, k_eff)`` where ``k_eff`` is the effective
    Gamma degrees of freedom for 50%-overlapped Hann segments.
    """
    n = len(iq)
    nfft = min(4096, max(64, 1 << int(np.ceil(np.log2(min(n * 2, 2048))))))
    if n <= nfft:
        win = np.hanning(n).astype(np.float64)
        win_norm = max(float(np.sum(win ** 2)), 1e-20)
        spec = (np.abs(sp_fft.fftshift(sp_fft.fft(iq * win, n=nfft))) ** 2) / (fs * win_norm)
        count = 1
    else:
        step = max(1, nfft // 2)
        seg_win = np.hanning(nfft).astype(np.float64)
        seg_norm = max(float(np.sum(seg_win ** 2)), 1e-20)
        acc = np.zeros(nfft, dtype=np.float64)
        count = 0
        for s0 in range(0, n - nfft + 1, step):
            seg = iq[s0 : s0 + nfft] * seg_win
            acc += (np.abs(sp_fft.fftshift(sp_fft.fft(seg, n=nfft))) ** 2) / (fs * seg_norm)
            count += 1
        spec = acc / max(1, count)

    if count <= 1:
        k_eff = 1.0
    else:
        rho = 1.0 / 36.0
        k_eff = count / (1.0 + 2.0 * ((count - 1.0) / count) * rho)

    freqs_rel = sp_fft.fftshift(sp_fft.fftfreq(nfft, d=1.0 / fs))
    return freqs_rel, spec, float(k_eff)


def _gamma_unbiased_noise_floor(bins: np.ndarray, k_eff: float) -> Optional[float]:
    """Unbiased 2-pass Gamma/chi2 noise floor estimator on linear PSD bins."""
    if bins is None or len(bins) < 8:
        return None
    finite = bins[np.isfinite(bins) & (bins >= 0.0)]
    if len(finite) < 8:
        return None

    c_25 = float(sp_special.gammaincinv(k_eff, 0.25) / k_eff)
    noise_init = max(float(np.percentile(finite, 25.0)) / max(c_25, 1e-12), 1e-30)

    u_99 = float(sp_special.gammaincinv(k_eff, 0.99) / k_eff)
    is_noise = finite <= (noise_init * u_99)
    if int(np.count_nonzero(is_noise)) >= max(8, len(finite) // 8):
        trunc_factor = float(sp_special.gammainc(k_eff + 1.0, k_eff * u_99) / 0.99)
        est = max(float(np.mean(finite[is_noise])) / max(trunc_factor, 1e-12), 1e-30)
        # Second refinement pass for tight convergence
        is_noise2 = finite <= (est * u_99)
        if int(np.count_nonzero(is_noise2)) >= max(8, len(finite) // 8):
            est = max(float(np.mean(finite[is_noise2])) / max(trunc_factor, 1e-12), 1e-30)
        return est

    c_125 = float(sp_special.gammaincinv(k_eff, 0.125) / k_eff)
    return max(float(np.percentile(finite, 12.5)) / max(c_125, 1e-12), 1e-30)


def _estimate_oob_noise_psd(
    wideband_burst_iq: np.ndarray,
    fs_rec: float,
    fc_rec: float,
    f_lo: float,
    f_hi: float,
) -> Optional[float]:
    """Estimate local out-of-band noise PSD N_0 (W/Hz) around ``[f_lo, f_hi]``.

    Restricts the search to the immediate frequency neighborhood around the burst
    while staying away from the outer 5% Nyquist edges of the capture so receiver
    anti-aliasing roll-off never biases the noise estimate downward.
    """
    if wideband_burst_iq is None or len(wideband_burst_iq) < 16 or fs_rec <= 0:
        return None

    freqs_rel, psd_w_hz, k_eff = _welch_psd_w_per_hz(wideband_burst_iq, fs_rec)
    freqs_abs = fc_rec + freqs_rel
    bw = max(1.0, float(f_hi - f_lo))
    df = fs_rec / len(freqs_rel)

    # Stay inside inner 90% of capture Nyquist to avoid receiver LPF skirt
    nyq_lo = fc_rec - 0.45 * fs_rec
    nyq_hi = fc_rec + 0.45 * fs_rec
    f_guard = max(0.25 * bw, 2.0 * df)
    # Local neighborhood up to 3x burst BW on each side (at least 10% of fs_rec)
    f_span = max(3.0 * bw, 0.10 * fs_rec)
    local_lo = max(nyq_lo, f_lo - f_guard - f_span)
    local_hi = min(nyq_hi, f_hi + f_guard + f_span)

    in_local = (freqs_abs >= local_lo) & (freqs_abs <= local_hi)
    outside_burst = (freqs_abs < (f_lo - f_guard)) | (freqs_abs > (f_hi + f_guard))
    oob_mask = in_local & outside_burst

    if int(np.count_nonzero(oob_mask)) < 8:
        # Widen to inner 90% of capture if immediate neighborhood had too few bins
        oob_mask = (freqs_abs >= nyq_lo) & (freqs_abs <= nyq_hi) & outside_burst
    if int(np.count_nonzero(oob_mask)) < 8:
        return None

    return _gamma_unbiased_noise_floor(psd_w_hz[oob_mask], k_eff)


def estimate_inband_burst_snr(
    t0: float,
    t1: float,
    f_lo: float,
    f_hi: float,
    info: Any = None,
    *,
    fallback_iq: Optional[np.ndarray] = None,
    fallback_fs: Optional[float] = None,
) -> Optional[Dict[str, float]]:
    """Measure true in-band SNR over exact burst bounds ``[t0, t1]`` × ``[f_lo, f_hi]``.

    Returns a dict with:
      - ``snr_db``       : true in-band ``10 * log10((P_burst - P_noise) / P_noise)``
      - ``peak_snr_db``  : peak in-band ``10 * log10((P_peak - P_noise) / P_noise)``
      - ``mean_pwr``     : in-band mean total power ``P_burst = S + N`` (linear)
      - ``peak_pwr``     : in-band peak instantaneous power (linear)
      - ``noise_pwr``    : in-band noise power ``N`` for exact band ``[f_lo, f_hi]`` (linear)
      - ``noise_psd``    : noise PSD ``N_0`` in W/Hz (linear)
      - ``papr_db``      : ``10 * log10(P_peak / P_burst)``
      - ``rms_dbfs``     : ``10 * log10(P_burst)``
      - ``method``       : ``"time_flanks"``, ``"freq_oob"``, or ``"fallback"``
    """
    t0, t1 = float(min(t0, t1)), float(max(t0, t1))
    f_lo, f_hi = float(min(f_lo, f_hi)), float(max(f_lo, f_hi))
    dur = t1 - t0
    bw = f_hi - f_lo
    if dur <= 0.0 or bw <= 0.0:
        return None

    fs_rec = float(getattr(info, "sample_rate", 0.0) or 0.0) if info is not None else 0.0
    fc_rec = float(getattr(info, "center_freq", 0.0) or 0.0) if info is not None else 0.0
    file_dur = float(getattr(info, "file_duration", 0.0) or 0.0) if info is not None else 0.0
    if file_dur <= 0.0 and info is not None:
        file_dur = max(t1, float(getattr(info, "t_end", t1) or t1))
    has_extract = info is not None and hasattr(info, "extract_iq") and fs_rec > 0.0

    # Clamp frequency band to capture Nyquist
    if fs_rec > 0.0:
        nyq_lo = fc_rec - 0.5 * fs_rec
        nyq_hi = fc_rec + 0.5 * fs_rec
        f_lo = max(nyq_lo, f_lo)
        f_hi = min(nyq_hi, f_hi)
        bw = f_hi - f_lo
        if bw <= 0.0:
            return None

    p_burst: Optional[float] = None
    p_peak: Optional[float] = None
    n_time: Optional[float] = None
    n_freq: Optional[float] = None
    enbw_ratio = 1.0

    if has_extract:
        # Guard gap avoids filter ringing & burst edge ramps leaking into noise flanks
        t_guard = min(max(0.05 * dur, 4.0 / max(bw, 1.0)), max(0.25 * dur, 0.002))
        max_flank_s = min(0.25, _MAX_FLANK_SAMPLES / fs_rec)
        t_flank = min(max(dur, 200.0 / max(bw, 1.0)), max_flank_s)

        pre_t0 = max(0.0, t0 - t_guard - t_flank)
        pre_t1 = max(0.0, t0 - t_guard)
        post_t0 = min(file_dur, t1 + t_guard)
        post_t1 = min(file_dur, t1 + t_guard + t_flank)

        ext_t0 = pre_t0 if (pre_t1 > pre_t0) else t0
        ext_t1 = post_t1 if (post_t1 > post_t0) else t1
        est_samples = int(round((ext_t1 - ext_t0) * fs_rec))

        wb_burst_for_oob: Optional[np.ndarray] = None

        if 8 <= est_samples <= _MAX_CONTIGUOUS_SAMPLES:
            # Single contiguous wideband read + single exact-band filter
            wb = info.extract_iq(ext_t0, ext_t1)
            if wb is not None and len(wb) >= 16:
                filt_iq, filt_fs, enbw_ratio = _ddc_exact_band(wb, fs_rec, fc_rec, f_lo, f_hi)
                n_filt = len(filt_iq)
                b_s0 = max(0, min(n_filt - 1, int(round((t0 - ext_t0) * filt_fs))))
                b_s1 = max(b_s0 + 1, min(n_filt, int(round((t1 - ext_t0) * filt_fs))))
                burst_seg = filt_iq[b_s0:b_s1]
                if len(burst_seg) >= 4:
                    burst_pwr = (burst_seg.real.astype(np.float64) ** 2) + (
                        burst_seg.imag.astype(np.float64) ** 2
                    )
                    p_burst = max(float(np.mean(burst_pwr)), 1e-30)
                    p_peak = max(float(np.max(burst_pwr)), 1e-30)

                # Trim outer FFT-edge samples to eliminate any circular boundary transient
                edge_trim = max(2, min(16, int(round(2.0 * filt_fs / max(bw, 1.0)))))
                flank_pwrs = []
                if pre_t1 > pre_t0:
                    p_s0 = min(n_filt, edge_trim)
                    p_s1 = max(p_s0, min(b_s0, int(round((pre_t1 - ext_t0) * filt_fs))))
                    if p_s1 - p_s0 >= 8:
                        seg_p = filt_iq[p_s0:p_s1]
                        flank_pwrs.append(
                            (seg_p.real.astype(np.float64) ** 2)
                            + (seg_p.imag.astype(np.float64) ** 2)
                        )
                if post_t1 > post_t0:
                    q_s0 = max(b_s1, min(n_filt, int(round((post_t0 - ext_t0) * filt_fs))))
                    q_s1 = max(q_s0, n_filt - edge_trim)
                    if q_s1 - q_s0 >= 8:
                        seg_q = filt_iq[q_s0:q_s1]
                        flank_pwrs.append(
                            (seg_q.real.astype(np.float64) ** 2)
                            + (seg_q.imag.astype(np.float64) ** 2)
                        )

                if flank_pwrs:
                    n_time = _robust_exp_noise_power(flank_pwrs)

                # Slice wideband burst for OOB fallback if needed
                wb_s0 = max(0, min(len(wb) - 1, int(round((t0 - ext_t0) * fs_rec))))
                wb_s1 = max(wb_s0 + 1, min(len(wb), int(round((t1 - ext_t0) * fs_rec))))
                if wb_s1 - wb_s0 >= 16:
                    wb_burst_for_oob = wb[wb_s0:wb_s1]
        else:
            # Very long burst: extract burst (capped) and flanks separately to bound RAM
            b_dur_cap = min(dur, _MAX_CONTIGUOUS_SAMPLES / fs_rec)
            wb_b = info.extract_iq(t0, t0 + b_dur_cap)
            if wb_b is not None and len(wb_b) >= 16:
                wb_burst_for_oob = wb_b
                filt_b, filt_fs, enbw_ratio = _ddc_exact_band(wb_b, fs_rec, fc_rec, f_lo, f_hi)
                edge_trim = max(0, min(len(filt_b) // 8, int(round(2.0 * filt_fs / max(bw, 1.0)))))
                core = filt_b[edge_trim : len(filt_b) - edge_trim] if len(filt_b) > 2 * edge_trim + 4 else filt_b
                burst_pwr = (core.real.astype(np.float64) ** 2) + (core.imag.astype(np.float64) ** 2)
                p_burst = max(float(np.mean(burst_pwr)), 1e-30)
                p_peak = max(float(np.max(burst_pwr)), 1e-30)

            flank_pwrs = []
            for ft0, ft1 in ((pre_t0, pre_t1), (post_t0, post_t1)):
                if ft1 - ft0 <= 0.0:
                    continue
                wb_f = info.extract_iq(ft0, ft1)
                if wb_f is None or len(wb_f) < 16:
                    continue
                filt_f, f_fs, _ = _ddc_exact_band(wb_f, fs_rec, fc_rec, f_lo, f_hi)
                et = max(2, min(len(filt_f) // 6, int(round(2.0 * f_fs / max(bw, 1.0)))))
                if len(filt_f) > 2 * et + 8:
                    core_f = filt_f[et : len(filt_f) - et]
                    flank_pwrs.append(
                        (core_f.real.astype(np.float64) ** 2)
                        + (core_f.imag.astype(np.float64) ** 2)
                    )
            if flank_pwrs:
                n_time = _robust_exp_noise_power(flank_pwrs)

        # Compute local out-of-band PSD fallback if time flanks are missing or appear occupied
        # (e.g. continuous 100%-duty-cycle signal or back-to-back burst train)
        need_oob = (n_time is None) or (p_burst is not None and n_time >= 0.5 * p_burst)
        if need_oob and wb_burst_for_oob is not None:
            n0_oob = _estimate_oob_noise_psd(wb_burst_for_oob, fs_rec, fc_rec, f_lo, f_hi)
            if n0_oob is not None and n0_oob > 0.0:
                # Match the filtered burst's exact ENBW so (P_burst - N) cancels identically
                n_freq = max(n0_oob * bw * enbw_ratio, 1e-30)

    # Fallback path when no wideband recording is available (e.g. standalone in-memory burst)
    if p_burst is None and fallback_iq is not None and len(fallback_iq) >= 8 and fallback_fs and fallback_fs > 0:
        fb_pwr = (fallback_iq.real.astype(np.float64) ** 2) + (fallback_iq.imag.astype(np.float64) ** 2)
        p_burst = max(float(np.mean(fb_pwr)), 1e-30)
        p_peak = max(float(np.max(fb_pwr)), 1e-30)
        freqs_rel, psd_w_hz, k_eff = _welch_psd_w_per_hz(fallback_iq, float(fallback_fs))
        n0_fb = _gamma_unbiased_noise_floor(psd_w_hz, k_eff)
        if n0_fb is not None:
            n_freq = max(n0_fb * min(bw, float(fallback_fs)), 1e-30)

    if p_burst is None or p_peak is None:
        return None

    # Select best noise estimate: prefer same-frequency time flanks for pulsed bursts
    # (exact even in colored noise or with adjacent-channel interferers); fall back to
    # local out-of-band PSD when time flanks are absent or contain a continuous signal.
    method = "fallback"
    if n_time is not None and (n_freq is None or n_time < 0.5 * p_burst):
        p_noise = n_time
        method = "time_flanks"
    elif n_freq is not None:
        if n_time is not None and n_time < n_freq:
            p_noise = n_time
            method = "time_flanks"
        else:
            p_noise = n_freq
            method = "freq_oob" if has_extract else "fallback"
    elif n_time is not None:
        p_noise = n_time
        method = "time_flanks"
    else:
        return None

    p_noise = max(float(p_noise), 1e-30)
    sig_pwr = max(p_burst - p_noise, 0.0)
    peak_sig_pwr = max(p_peak - p_noise, 0.0)

    snr_db = float(10.0 * np.log10(max(sig_pwr / p_noise, 1e-6)))
    peak_snr_db = float(10.0 * np.log10(max(peak_sig_pwr / p_noise, 1e-6)))
    papr_db = float(10.0 * np.log10(max(p_peak / max(p_burst, 1e-30), 1.0)))
    rms_dbfs = float(10.0 * np.log10(max(p_burst, 1e-30)))
    noise_psd = p_noise / max(bw * enbw_ratio, 1e-12)

    return {
        "snr_db": snr_db,
        "peak_snr_db": peak_snr_db,
        "mean_pwr": float(p_burst),
        "peak_pwr": float(p_peak),
        "noise_pwr": float(p_noise),
        "noise_psd": float(noise_psd),
        "papr_db": papr_db,
        "rms_dbfs": rms_dbfs,
        "method": method,
    }
