from dataclasses import dataclass
from typing import Optional, Tuple, Union
import numpy as np
from scipy.signal import hilbert, butter, sosfiltfilt, medfilt, fftconvolve
from scipy.ndimage import median_filter


@dataclass
class RegionStatsResult:
    """Structured result of 1D region statistics calculation (Time or Frequency domain)."""
    b1: float
    b2: float
    p_max: float
    p_min: float
    p_mean: float
    p_median: float
    p_10: float
    p_90: float
    p_diff: float
    total_power: Optional[float]
    idx_max: int
    idx_min: int
    x_max: float
    x_min: float
    unit_str: str
    diff_unit_str: str
    int_unit_str: str
    is_psd: bool
    is_db: bool


def compute_instantaneous_frequency(
    samples: np.ndarray,
    sample_rate: float,
    median_filter_len: int = 1,
) -> np.ndarray:
    """Compute instantaneous frequency (Hz) of a complex or real signal segment.

    For real-valued signals (negligible imaginary component), converts to an
    analytic signal via the Hilbert transform and applies a wide DC-blocking
    Butterworth HPF before phase differentiation.
    """
    if samples is None or len(samples) == 0:
        return np.array([], dtype=np.float64)

    is_real_signal = (
        not np.any(np.iscomplex(samples))
        or np.max(np.abs(samples.imag)) < 1e-9 * (np.max(np.abs(samples.real)) + 1e-30)
    )

    if is_real_signal:
        real_part = samples.real.astype(np.float64)
        try:
            if len(real_part) > 9:
                analytic = hilbert(real_part)
                try:
                    sos = butter(2, 0.005, btype='high', output='sos')
                    analytic = sosfiltfilt(sos, analytic.real) + 1j * sosfiltfilt(sos, analytic.imag)
                except ValueError:
                    analytic = analytic - np.mean(analytic)
                samples = analytic
            elif len(real_part) >= 2:
                # For short real arrays (<=9 samples) where sosfiltfilt's default padlen=9
                # would fail, remove DC mean first and preserve the Hilbert analytic signal.
                samples = hilbert(real_part - np.mean(real_part))
        except Exception:
            pass

    if len(samples) < 2:
        return np.zeros(len(samples), dtype=np.float64)

    dphi = np.diff(np.angle(samples))
    wrapped_dphi = (dphi + np.pi) % (2 * np.pi) - np.pi
    freq = wrapped_dphi / (2 * np.pi) * sample_rate

    filter_len = int(median_filter_len)
    if filter_len > 1 and len(freq) >= 3:
        if filter_len % 2 == 0:
            filter_len += 1
        max_odd = len(freq) if (len(freq) % 2 == 1) else (len(freq) - 1)
        filter_len = min(filter_len, max_odd)
        if filter_len >= 3:
            try:
                freq = median_filter(freq, size=filter_len, mode='nearest')
            except Exception:
                pass

    if len(freq) > 0:
        freq = np.concatenate(([freq[0]], freq))
    return freq


def compute_time_domain_trace(
    samples: np.ndarray,
    mode_name: str,
    sample_rate: float = 1.0,
    median_filter_len: int = 7,
) -> Tuple[np.ndarray, str]:
    """Compute a 1D Time Domain trace and its Y-axis label from complex IQ samples."""
    if mode_name == "Real":
        return samples.real, "Real"
    elif mode_name == "Real [dB]":
        data = np.abs(samples.real).copy()
        data[data < 1e-12] = 1e-12
        return 20 * np.log10(data), "Real [dB]"
    elif mode_name == "Imaginary":
        return samples.imag, "Imaginary"
    elif mode_name == "Imaginary [dB]":
        data = np.abs(samples.imag).copy()
        data[data < 1e-12] = 1e-12
        return 20 * np.log10(data), "Imaginary [dB]"
    elif mode_name == "magnitude":
        return np.abs(samples), "magnitude"
    elif mode_name == "magnitude [dB]":
        data = np.abs(samples).copy()
        data[data < 1e-12] = 1e-12
        return 20 * np.log10(data), "magnitude [dB]"
    elif mode_name == "magnitude^2":
        return np.abs(samples) ** 2, "magnitude^2"
    elif mode_name == "magnitude^2 [dB]":
        data = (np.abs(samples) ** 2).copy()
        data[data < 1e-18] = 1e-18
        return 10 * np.log10(data), "magnitude^2 [dB]"
    elif mode_name == "instant frequency":
        freq = compute_instantaneous_frequency(samples, sample_rate, median_filter_len)
        return freq, "instant frequency"
    elif mode_name == "Phase":
        return np.angle(samples), "Phase"
    elif mode_name == "Unwrapped phase":
        return np.unwrap(np.angle(samples)), "Unwrapped phase"
    else:
        return np.abs(samples), "magnitude"


def apply_signal_operator(
    samples: np.ndarray,
    sample_rate: float,
    operator_name: str = "Normal",
    median_filter_len: int = 7,
) -> np.ndarray:
    """Apply a non-linear preprocessing operator to IQ samples for Frequency Domain analysis."""
    if samples is None or len(samples) == 0:
        return np.array([], dtype=np.complex64)

    if operator_name == "2nd Power":
        arr = samples.astype(np.complex128 if np.iscomplexobj(samples) else np.float64, copy=False)
        return arr ** 2
    elif operator_name == "4th Power":
        arr = samples.astype(np.complex128 if np.iscomplexobj(samples) else np.float64, copy=False)
        return arr ** 4
    elif operator_name == "Absolute Value":
        return np.abs(samples)
    elif operator_name in ("FM Demod", "2nd Power FM"):
        freq = compute_instantaneous_frequency(samples, sample_rate, median_filter_len)
        if operator_name == "2nd Power FM":
            return freq ** 2
        return freq
    elif operator_name == "Delay & Multiply":
        arr = samples.astype(np.complex128 if np.iscomplexobj(samples) else np.float64, copy=False)
        if len(arr) > 1:
            res = arr[1:] * np.conj(arr[:-1])
            return np.concatenate(([res[0]], res))
        return np.zeros(len(arr), dtype=arr.dtype)
    return samples


def resolve_operator_center_freq(center_freq: float, operator_name: str = "Normal") -> float:
    """Return the effective center frequency after applying `operator_name`."""
    if operator_name in ("Absolute Value", "FM Demod", "2nd Power FM", "Delay & Multiply"):
        return 0.0
    elif operator_name == "2nd Power":
        return 2.0 * center_freq
    elif operator_name == "4th Power":
        return 4.0 * center_freq
    return center_freq


def compute_frequency_domain_fft(
    samples: np.ndarray,
    sample_rate: float,
    center_freq: float = 0.0,
    operator_name: str = "Normal",
) -> Tuple[np.ndarray, np.ndarray]:
    """Compute normalized FFT and shifted frequency axis for a preprocessed sample segment."""
    n = len(samples)
    if n == 0:
        return np.array([], dtype=np.complex64), np.array([], dtype=np.float64)

    window = np.ones(n)
    fft_res = np.fft.fft(samples * window) / n
    fft_data = np.fft.fftshift(fft_res)

    cf = resolve_operator_center_freq(center_freq, operator_name)
    fft_freq_axis = np.fft.fftshift(np.fft.fftfreq(n, 1.0 / sample_rate)) + cf
    return fft_data, fft_freq_axis


def compute_frequency_domain_trace(
    fft_data: np.ndarray,
    mode_name: str,
) -> Tuple[np.ndarray, str]:
    """Compute a 1D Frequency Domain trace and its Y-axis label from complex FFT data."""
    if mode_name == "magnitude":
        return np.abs(fft_data), "magnitude"
    elif mode_name in ("magnitude [dBFS]", "magnitude [dB]"):
        data = np.abs(fft_data).copy()
        data[data < 1e-15] = 1e-15
        return 20 * np.log10(data), "magnitude [dBFS]"
    elif mode_name == "magnitude^2":
        return np.abs(fft_data) ** 2, "magnitude^2"
    elif mode_name == "real":
        return fft_data.real, "real"
    elif mode_name in ("real [dBFS]", "real [dB]"):
        data = np.abs(fft_data.real).copy()
        data[data < 1e-15] = 1e-15
        return 20 * np.log10(data), "real [dBFS]"
    elif mode_name == "imag":
        return fft_data.imag, "imag"
    elif mode_name in ("imag [dBFS]", "imag [dB]"):
        data = np.abs(fft_data.imag).copy()
        data[data < 1e-15] = 1e-15
        return 20 * np.log10(data), "imag [dBFS]"
    elif mode_name == "phase":
        return np.angle(fft_data), "phase"
    elif mode_name == "unwrapped phase":
        return np.unwrap(np.angle(fft_data)), "unwrapped phase"
    else:
        return np.abs(fft_data), "magnitude"


def compute_region_statistics(
    x_axis: np.ndarray,
    y_data: np.ndarray,
    r_min: float,
    r_max: float,
    y_label_text: str,
    is_freq_domain: bool = False,
) -> Optional[RegionStatsResult]:
    """Compute Min, Max, Mean, Median, 10th/90th Percentiles, and Integrated Power over [r_min, r_max]."""
    if len(y_data) == 0 or len(x_axis) == 0:
        return None
    if not (np.isfinite(r_min) and np.isfinite(r_max)):
        return None

    b1, b2 = sorted([float(r_min), float(r_max)])

    i_min = int(np.searchsorted(x_axis, b1, side='left'))
    i_max = int(np.searchsorted(x_axis, b2, side='right'))

    if is_freq_domain:
        i_min = max(0, i_min)
        i_max = min(len(x_axis), i_max)
    else:
        i_min = max(0, min(len(x_axis) - 1, i_min))
        i_max = max(0, min(len(x_axis), i_max))

    if i_min >= i_max:
        return None

    raw_slice = np.asarray(y_data[i_min:i_max])
    if len(raw_slice) == 0:
        return None

    finite_mask = np.isfinite(raw_slice)
    if not np.any(finite_mask):
        return None
    valid_offsets = np.flatnonzero(finite_mask)
    slice_data = raw_slice[valid_offsets]

    p_max = float(np.max(slice_data))
    p_min = float(np.min(slice_data))
    p_median = float(np.median(slice_data))
    p_10_val, p_90_val = np.percentile(slice_data, [10, 90])
    p_10 = float(p_10_val)
    p_90 = float(p_90_val)
    p_diff = p_90 - p_10

    idx_max = int(i_min + valid_offsets[int(np.argmax(slice_data))])
    idx_min = int(i_min + valid_offsets[int(np.argmin(slice_data))])
    x_max = float(x_axis[idx_max])
    x_min = float(x_axis[idx_min])

    y_lower = y_label_text.lower()
    is_psd = ("psd" in y_lower or "db/hz" in y_lower)
    is_db = ("db" in y_lower)

    unit_str = ""
    if is_freq_domain and "dBFS" in y_label_text:
        unit_str = "dBFS"
    elif is_freq_domain and ("dB/Hz" in y_label_text or "dB / Hz" in y_label_text):
        unit_str = "dB/Hz"
    elif "[dB]" in y_label_text or "dB" in y_label_text:
        unit_str = "dB"
    elif "rad" in y_lower or "phase" in y_lower:
        unit_str = "rad"
    elif not is_freq_domain and ("hz" in y_lower or "instant frequency" in y_lower or "inst. freq" in y_lower):
        unit_str = "Hz"
    elif "magnitude^2" in y_lower:
        unit_str = "Linear²"
    elif "magnitude" in y_lower or "real" in y_lower or "imag" in y_lower:
        unit_str = "Linear"

    int_unit_str = "dB" if (is_db or is_psd) else unit_str
    diff_unit_str = "dB" if (is_db or is_psd) else unit_str

    def _logsumexp_db(db_vals: np.ndarray, scale: float = 10.0) -> Tuple[float, float]:
        """Compute exact (mean_db, sum_db) in linear domain via log-sum-exp without epsilon bias."""
        arr = np.asarray(db_vals, dtype=np.float64)
        m = float(np.max(arr))
        shifted = np.power(10.0, (arr - m) / scale)
        mean_db = m + scale * float(np.log10(max(float(np.mean(shifted)), 1e-300)))
        sum_db = m + scale * float(np.log10(max(float(np.sum(shifted)), 1e-300)))
        return mean_db, sum_db

    total_power: Optional[float] = None
    if is_freq_domain:
        if is_psd:
            df = abs(float(x_axis[1] - x_axis[0])) if len(x_axis) > 1 else 1.0
            p_mean, sum_db = _logsumexp_db(slice_data, scale=10.0)
            total_power = sum_db + 10.0 * float(np.log10(max(df, 1e-30)))
        elif is_db:
            p_mean, total_power = _logsumexp_db(slice_data, scale=10.0)
        else:
            p_mean = float(np.mean(slice_data))
            if "magnitude^2" in y_lower:
                total_power = float(np.sum(slice_data))
            elif "magnitude" in y_lower:
                total_power = float(np.sum(slice_data ** 2))
                int_unit_str = "Linear²"
            else:
                total_power = float(np.sum(slice_data))
    else:
        if "[dB]" in y_label_text:
            factor = 10.0 if "magnitude^2" in y_lower else 20.0
            p_mean, _ = _logsumexp_db(slice_data, scale=factor)
        else:
            p_mean = float(np.mean(slice_data))

    return RegionStatsResult(
        b1=b1,
        b2=b2,
        p_max=p_max,
        p_min=p_min,
        p_mean=p_mean,
        p_median=p_median,
        p_10=p_10,
        p_90=p_90,
        p_diff=p_diff,
        total_power=total_power,
        idx_max=idx_max,
        idx_min=idx_min,
        x_max=x_max,
        x_min=x_min,
        unit_str=unit_str,
        diff_unit_str=diff_unit_str,
        int_unit_str=int_unit_str,
        is_psd=is_psd,
        is_db=is_db,
    )


def normalized_correlation(
    A: np.ndarray,
    B: np.ndarray,
    m: Optional[np.ndarray] = None,
    return_swapped: bool = False,
) -> Union[Tuple[np.ndarray, np.ndarray], Tuple[np.ndarray, np.ndarray, bool]]:
    """Compute normalized cross-correlation between vectors A and B.

    If B appears completely in A (or vice versa), the correlation value in the
    beginning of the overlapping range is normalized to 1.0 (with phase matching
    carrier phase offset for complex signals).

    Matches the MATLAB implementation:
        function [r, lags] = normalized_correlation(A, B, m)

    Parameters:
        A: 1D array (real or complex).
        B: 1D array (real or complex).
        m: Optional weighting vector (defaults to ones of length of shorter vector).
        return_swapped: If True, also returns a boolean indicating whether inputs
            were swapped so B is the shorter vector.

    Returns:
        r: Normalized correlation values (complex if inputs are complex).
        lags: Integer lag index vector (-(len(B_shorter) - 1) to len(A_longer) - 1).
        swapped: (optional) True if B was longer than A and vectors were swapped.
    """
    A_vec = np.asarray(A).ravel()
    B_vec = np.asarray(B).ravel()

    if len(A_vec) == 0 or len(B_vec) == 0:
        empty = np.array([], dtype=np.complex128 if np.iscomplexobj(A_vec) or np.iscomplexobj(B_vec) else np.float64)
        lags_empty = np.array([], dtype=int)
        return (empty, lags_empty, False) if return_swapped else (empty, lags_empty)

    # make sure B is the shorter vector
    swapped = False
    if len(B_vec) > len(A_vec):
        A_vec, B_vec = B_vec, A_vec
        swapped = True

    n_a = len(A_vec)
    n_b = len(B_vec)

    if m is None:
        m_vec = np.ones(n_b, dtype=np.float64)
    else:
        m_vec = np.asarray(m).ravel()
        if len(m_vec) != n_b:
            raise ValueError(f"Weight vector m length ({len(m_vec)}) must match shorter vector ({n_b})")

    # compute regular cross-correlation: [r, lags] = xcorr(A, B.*m)
    b_weighted = B_vec * m_vec
    r = fftconvolve(A_vec, b_weighted[::-1].conj(), mode="full")
    lags = np.arange(-(n_b - 1), n_a)

    # compute energy of shorter vector B: E_B = sum(abs(B).^2 .* m)
    e_b = float(np.sum(np.abs(B_vec) ** 2 * m_vec))

    # compute partial energy of longer vector A: E_A = xcorr(abs(A).^2, m)
    # Since xcorr(X, Y) = fftconvolve(X, Y[::-1].conj()), with X = |A|^2 and Y = m:
    e_a = fftconvolve(np.abs(A_vec) ** 2, m_vec[::-1].conj(), mode="full")
    e_a = np.real(e_a)

    # divide values by square-root of energies multiplication: r = r ./ sqrt(E_A .* E_B)
    denom = np.sqrt(np.maximum(e_a * e_b, 0.0))
    with np.errstate(divide="ignore", invalid="ignore"):
        r = r / denom

    # make sure irrelevant indices are set to zero
    r[np.isinf(r)] = 0.0
    r[np.isnan(r)] = 0.0
    r[e_a < 0.0] = 0.0
    if e_b <= 0.0:
        r[:] = 0.0

    mag_r = np.abs(r)
    locs_to_fix = (mag_r > 1.0) & (mag_r < (1.0 + 1e-6))
    r[locs_to_fix] = r[locs_to_fix] / mag_r[locs_to_fix]
    r[np.abs(r) > 1.0] = 0.0

    if return_swapped:
        return r, lags, swapped
    return r, lags
