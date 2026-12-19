import numpy as np

def preprocess_chunk(data_array, window, fft_size):
    """
    De-interleaves I and Q to complex numbers and applies window.
    Vectorized version.
    """
    # De-interleave using slicing: [real, imag, real, imag, ...]
    complex_data = data_array[0::2] + 1j * data_array[1::2]
    
    # Apply window
    return complex_data * window

def compute_psd_norm_db(window, sample_rate):
    """
    Computes the 10*log10(fs * sum(w^2)) normalization offset (in dB)
    to convert raw FFT magnitude (20*log10|X|) into Power Spectral Density (dB/Hz).
    """
    s2 = float(np.sum(np.asarray(window, dtype=np.float64) ** 2))
    fs = max(float(sample_rate), 1e-12)
    return np.float32(10.0 * np.log10(max(fs * s2, 1e-30)))

def postprocess_fft(fft_result, fft_size, psd_norm_db=0.0):
    """
    Applies fftshift and computes log magnitude in dB (or PSD in dB/Hz if psd_norm_db is provided).
    Vectorized version.
    """
    # Use NumPy's vectorized fftshift and magnitude calculation
    shifted = np.fft.fftshift(fft_result)
    mag = np.abs(shifted)
    
    # Clip to epsilon to avoid log10(0)
    epsilon = np.float32(1e-12)
    mag = np.maximum(mag, epsilon)
    
    # Convert to dB / dB/Hz
    return 20.0 * np.log10(mag) - np.float32(psd_norm_db)

from scipy import signal

_SCIPY_WINDOW_ALIASES = {
    "hanning": "hann",
    "rectangular": "boxcar",
    "rect": "boxcar",
}


def _normalize_scipy_window(window_name):
    """Map UI display window names (e.g. 'Hanning', 'Rectangular') to SciPy window names."""
    if isinstance(window_name, str):
        key = window_name.strip().lower()
        return _SCIPY_WINDOW_ALIASES.get(key, key)
    return window_name


def _sanitize_filter_params(filter_type, order, rp, rs, filter_taps, fir_window, kwargs):
    """Validate and normalize filter design parameters so invalid UI inputs never crash SciPy."""
    filter_type = kwargs.get('filter_type', filter_type)
    raw_order = kwargs.get('filter_order', order)
    raw_rp = kwargs.get('filter_ripple', rp)
    raw_rs = kwargs.get('filter_stopband', rs)
    raw_taps = kwargs.get('filter_taps', filter_taps)
    fir_window = kwargs.get('fir_window', fir_window)

    try:
        order_i = int(raw_order)
    except (TypeError, ValueError):
        order_i = 8
    order_i = max(1, min(order_i, 32))

    try:
        rp_f = float(raw_rp)
        if not np.isfinite(rp_f) or rp_f <= 0.0:
            rp_f = 0.1
    except (TypeError, ValueError):
        rp_f = 0.1
    rp_f = max(1e-4, rp_f)

    try:
        rs_f = float(raw_rs)
        if not np.isfinite(rs_f) or rs_f <= 0.0:
            rs_f = 60.0
    except (TypeError, ValueError):
        rs_f = 60.0
    if rs_f <= rp_f:
        rs_f = rp_f + 10.0

    try:
        taps_i = int(raw_taps)
    except (TypeError, ValueError):
        taps_i = 101
    taps_i = max(3, taps_i)

    ft_str = str(filter_type or "Elliptic").strip()
    ft_low = ft_str.lower()
    is_fir = ft_low == "fir" or ft_low.startswith("fir ") or ft_low.startswith("fir(")
    return ft_str, order_i, rp_f, rs_f, taps_i, fir_window, is_fir


def design_filter(fs, f_min, f_max, filter_type="Elliptic", order=8, rp=0.1, rs=60.0, filter_taps=101, fir_window="hamming", **kwargs):
    """
    Designs a baseband filter representing the target band.
    Returns (filter_data, f_center, is_fir) where filter_data is either SOS or FIR taps.
    """
    try:
        fs = float(fs)
        f_min = float(f_min)
        f_max = float(f_max)
    except (TypeError, ValueError):
        return None, 0.0, False
    if not (np.isfinite(fs) and np.isfinite(f_min) and np.isfinite(f_max)) or fs <= 0.0 or f_min >= f_max:
        return None, 0.0, False

    filter_type, order, rp, rs, filter_taps, fir_window, is_fir = _sanitize_filter_params(
        filter_type, order, rp, rs, filter_taps, fir_window, kwargs
    )

    f_center = (f_min + f_max) / 2.0
    bandwidth = f_max - f_min
    
    nyquist = fs / 2.0
    cutoff = (bandwidth / 2.0) / nyquist
    cutoff = max(0.0001, min(cutoff, 0.9999))
    
    if filter_type == "Butterworth":
        filter_data = signal.butter(order, cutoff, btype='low', output='sos')
    elif filter_type == "Chebyshev I":
        filter_data = signal.cheby1(order, rp, cutoff, btype='low', output='sos')
    elif filter_type == "Chebyshev II":
        filter_data = signal.cheby2(order, rs, cutoff, btype='low', output='sos')
    elif filter_type == "Bessel":
        b_norm = kwargs.get('filter_bessel_norm', kwargs.get('bessel_norm', 'phase'))
        filter_data = signal.bessel(order, cutoff, btype='low', output='sos', norm=b_norm)
    elif is_fir:
        numtaps = filter_taps
        fir_win = _normalize_scipy_window(fir_window)
        # Design a REAL low-pass FIR filter
        filter_data = signal.firwin(numtaps, cutoff, window=fir_win)
    else: # Default: Elliptic
        filter_data = signal.ellip(order, rp, rs, cutoff, btype='low', output='sos')
        
    return filter_data, f_center, is_fir

def _apply_zero_phase(filter_data, is_fir, x):
    """Apply zero-phase forward-backward filtering, retrying with reduced padlen on short arrays."""
    try:
        if is_fir:
            return signal.filtfilt(filter_data, [1.0], x)
        return signal.sosfiltfilt(filter_data, x)
    except ValueError:
        padlen = max(0, len(x) - 1)
        padtype = "odd" if padlen > 0 else None
        if is_fir:
            return signal.filtfilt(filter_data, [1.0], x, padtype=padtype, padlen=padlen)
        return signal.sosfiltfilt(filter_data, x, padtype=padtype, padlen=padlen)


def _design_real_filter(fs, f_min, f_max, filter_type="Elliptic", order=8, rp=0.1, rs=60.0, filter_taps=101, fir_window="hamming", **kwargs):
    """Design a symmetric real-valued zero-phase filter for real-valued inputs."""
    filter_type, order, rp, rs, filter_taps, fir_window, is_fir = _sanitize_filter_params(
        filter_type, order, rp, rs, filter_taps, fir_window, kwargs
    )

    nyquist = fs / 2.0

    if f_min <= 0.0 <= f_max:
        f_hi = max(abs(f_min), abs(f_max))
        if f_hi >= nyquist * 0.9999:
            return "passthrough", False
        btype = "low"
        wn = max(0.0001, min(f_hi / nyquist, 0.9999))
        pass_zero = True
    else:
        f_lo = min(abs(f_min), abs(f_max))
        f_hi = max(abs(f_min), abs(f_max))
        wn_lo = max(0.0001, min(f_lo / nyquist, 0.9998))
        if f_hi >= nyquist * 0.9999:
            btype = "high"
            wn = wn_lo
            pass_zero = False
        else:
            btype = "bandpass"
            wn_hi = max(wn_lo + 1e-5, min(f_hi / nyquist, 0.9999))
            wn = [wn_lo, wn_hi]
            pass_zero = False

    if is_fir:
        numtaps = int(filter_taps)
        if btype == "high" and numtaps % 2 == 0:
            numtaps += 1
        fir_win = _normalize_scipy_window(fir_window)
        return signal.firwin(numtaps, wn, window=fir_win, pass_zero=pass_zero), True

    if filter_type == "Butterworth":
        return signal.butter(order, wn, btype=btype, output='sos'), False
    elif filter_type == "Chebyshev I":
        return signal.cheby1(order, rp, wn, btype=btype, output='sos'), False
    elif filter_type == "Chebyshev II":
        return signal.cheby2(order, rs, wn, btype=btype, output='sos'), False
    elif filter_type == "Bessel":
        b_norm = kwargs.get('filter_bessel_norm', kwargs.get('bessel_norm', 'phase'))
        return signal.bessel(order, wn, btype=btype, output='sos', norm=b_norm), False
    else:
        return signal.ellip(order, rp, rs, wn, btype=btype, output='sos'), False


def apply_filter(data, fs, f_min, f_max, filter_type="Elliptic", order=8, rp=0.1, rs=60.0, filter_taps=101, fir_window="hamming", mode='bpf', **kwargs):
    """
    Applies a sharp Band-Pass or Band-Stop filter to IQ or real-valued data.

    For complex IQ inputs, uses Shift-to-Baseband -> Zero-Phase Low-Pass Filter -> Shift-Back-Up
    to support asymmetric passbands.
    For real-valued inputs (``not np.iscomplexobj(data)``), applies a symmetric real zero-phase
    filter preserving both conjugate frequency mirrors, real dtype, and full signal amplitude.

    Zero-phase filtering (sosfiltfilt / filtfilt) is used so that:
      - There is no group delay: filtered output is perfectly time-aligned with input.
      - There is no phase distortion: every frequency component is preserved in phase.
    This makes BSF = (Original - BPF_result) exact: the target band is cleanly cancelled
    rather than leaving residuals from a misaligned or phase-distorted causal BPF.
    """
    if data is None or len(data) == 0:
        return data
    try:
        fs = float(fs)
        f_min = float(f_min)
        f_max = float(f_max)
    except (TypeError, ValueError):
        return data
    if not (np.isfinite(fs) and np.isfinite(f_min) and np.isfinite(f_max)) or fs <= 0.0 or f_min >= f_max:
        return data

    # Real-valued inputs: keep output strictly real and preserve both ±f conjugate mirrors
    if not np.iscomplexobj(data):
        real_filt, is_fir = _design_real_filter(
            fs, f_min, f_max, filter_type, order, rp, rs, filter_taps, fir_window, **kwargs
        )
        x_real = np.asarray(data, dtype=np.float64)
        if isinstance(real_filt, str) and real_filt == "passthrough":
            bpf_real = x_real.copy()
        else:
            bpf_real = _apply_zero_phase(real_filt, is_fir, x_real)
        out = (x_real - bpf_real) if mode == 'bsf' else bpf_real
        if np.issubdtype(np.asarray(data).dtype, np.floating):
            return out.astype(np.asarray(data).dtype, copy=False)
        return out

    filter_data, f_center, is_fir = design_filter(fs, f_min, f_max, filter_type, order, rp, rs, filter_taps, fir_window, **kwargs)
    if filter_data is None:
        return data
        
    # 1. Shift target band to 0 Hz
    t = np.arange(len(data)) / fs
    shift_vector = np.exp(-2j * np.pi * f_center * t)
    data_shifted = data * shift_vector
    
    # 2. Apply zero-phase Low-Pass Filter
    data_filtered = _apply_zero_phase(filter_data, is_fir, data_shifted)

    # 3. Shift back to original frequency band
    #    Zero-phase filtering has no delay, so a simple conjugate reversal is exact.
    shift_back = np.conj(shift_vector)
    bpf_result = data_filtered * shift_back

    if mode == 'bsf':
        # BSF = Original - BPF  (exact: both signals have identical time alignment and phase)
        return data - bpf_result
    else:
        return bpf_result

def apply_bpf(data, fs, f_min, f_max, filter_type="Elliptic", order=8, rp=0.1, rs=60.0, filter_taps=101, fir_window="hamming", **kwargs):
    """Backwards compatibility wrapper for apply_filter(mode='bpf')."""
    return apply_filter(data, fs, f_min, f_max, filter_type, order, rp, rs, filter_taps, fir_window, mode='bpf', **kwargs)

def compute_psd(samples, fs=1.0, method='Welch', **kwargs):
    """
    Computes the Power Spectrum Density (PSD) of the samples.
    Methods supported: 'Periodogram' and 'Welch'.
    Returns (freqs, psd)
    NOTE: If fs=1.0 (default), returns normalized density.
    """
    if len(samples) == 0:
        return np.array([]), np.array([])

    detrend = kwargs.get('detrend', False)

    if method == 'Welch':
        # Welch's method: Overlapping segments and averaging
        # Default nperseg to 1024 or len(samples) if shorter
        nperseg = max(1, min(int(kwargs.get('nperseg', 1024)), len(samples)))
        nfft = max(nperseg, int(kwargs.get('nfft', nperseg)))
        freqs, psd = signal.welch(
            samples, fs, 
            window=_normalize_scipy_window(kwargs.get('window_type', 'hann')),
            nperseg=nperseg,
            nfft=nfft,
            detrend=detrend,
            scaling='density',
            return_onesided=False
        )
        # Shift to center DC
        freqs = np.fft.fftshift(freqs)
        psd = np.fft.fftshift(psd)
    else:
        # Periodogram method: Basic FFT-based estimate
        nfft = max(len(samples), int(kwargs.get('nfft', len(samples))))
        freqs, psd = signal.periodogram(
            samples, fs, 
            window=_normalize_scipy_window(kwargs.get('window_type', 'boxcar')),
            nfft=nfft,
            detrend=detrend,
            scaling='density',
            return_onesided=False
        )
        # Shift to center DC
        freqs = np.fft.fftshift(freqs)
        psd = np.fft.fftshift(psd)
        
    return freqs, psd
