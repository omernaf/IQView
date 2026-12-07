import io
import os
import sys
import numpy as np

_DEBUG_ENABLED: bool = os.environ.get("IQVIEW_DEBUG", "").lower() in ("1", "true", "yes")
_DEBUG_OVERRIDE = None


def set_debug(enabled: bool = True) -> None:
    """Enable or disable global debug mode (explicitly overrides --debug / env)."""
    global _DEBUG_ENABLED, _DEBUG_OVERRIDE
    _DEBUG_ENABLED = bool(enabled)
    _DEBUG_OVERRIDE = bool(enabled)


def is_debug() -> bool:
    """Return True if debug mode is active via CLI flag, API call, or environment variable."""
    if _DEBUG_OVERRIDE is not None:
        return _DEBUG_OVERRIDE
    return _DEBUG_ENABLED or ("--debug" in sys.argv)


def debug_print(*args, **kwargs) -> None:
    """Always record to the in-app LogManager under stream='debug'/level='DEBUG',
    and also emit to the console stdout stream when debug mode is enabled."""
    sep = kwargs.get("sep", " ")
    if sep is None:
        sep = " "
    msg = sep.join(str(a) for a in args)
    try:
        from iqview.utils.log_manager import LogManager
        LogManager.get_instance().add_log(msg, stream="debug", level="DEBUG")
    except Exception:
        pass

    if is_debug():
        out_kwargs = dict(kwargs)
        if out_kwargs.get("file") is None:
            # Bypass StreamTee so we print to the console without creating a duplicate stdout/INFO entry
            stdout = sys.stdout
            if hasattr(stdout, "_orig"):
                if stdout._orig is None:
                    return
                out_kwargs["file"] = stdout._orig
        print(*args, **out_kwargs)


DTYPE_MAP = {
    'int16': np.int16,
    'float32': np.float32,
    'float64': np.float64,
    'complex64': np.complex64,
    'complex128': np.complex128,
    # np. prefixed aliases
    'np.int16': np.int16,
    'np.float32': np.float32,
    'np.float64': np.float64,
    'np.complex64': np.complex64,
    'np.complex128': np.complex128,
}

# Audio file extensions supported via soundfile (WAV, FLAC, OGG, AIFF, AU, W64,
# CAF, RF64, MAT-audio …) — mirrors the format coverage of MATLAB's audioread().
AUDIO_EXTENSIONS = {
    '.wav', '.flac', '.ogg', '.oga', '.aiff', '.aif', '.aifc',
    '.au',  '.snd',  '.w64', '.rf64', '.caf',  '.sd2',
}


class MatFileFormatError(ValueError):
    """
    Raised when a .mat file does not conform to the IQView expected format.
    The ``detail`` attribute holds additional diagnostic context shown to the user.
    """
    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.detail = detail


def detect_type_from_ext(path):
    """
    Detects the data type based on the file extension.
    Returns the string key (e.g. 'float32'), 'audio' for audio files,
    or None if unknown.
    """
    if not path:
        return None

    ext = os.path.splitext(path)[1].lower()

    # Audio files are handled by a dedicated loader, not raw binary
    if ext in AUDIO_EXTENSIONS:
        return 'audio'

    if ext in ('.r3f', '.mat'):
        return 'complex64'

    # Load mapping from settings manager dynamically
    from iqview.utils.settings_manager import SettingsManager
    sm = SettingsManager()
    mapping = sm.get("core/extension_mapping", {})

    return mapping.get(ext)


def detect_params_from_filename(filename):
    """
    Auto-detect sample rate (fs) and center frequency (fc) from a filename.
    Returns:
        dict: {'fs': float or None, 'fc': float or None}
    """
    import re
    if not filename:
        return {'fs': None, 'fc': None}

    # Helper to parse multipliers
    def parse_value(val_str, multiplier_str):
        val = float(val_str)
        mult = multiplier_str.upper() if multiplier_str else ""
        if 'G' in mult: val *= 1e9
        elif 'M' in mult: val *= 1e6
        elif 'K' in mult: val *= 1e3
        return val

    # Common separators between the keyword and the number
    sep = r'[-_=]*'
    # For fc/freq/center, consume at most one '-' separator so a following '-'
    # (e.g. fc_-10MHz, fc=-10MHz, fc--10MHz) is preserved as a negative sign.
    fc_sep = r'(?:[_=]+|-)?'

    # Start and end boundaries to replace \b
    # Numbers should not be preceded by other letters/digits/dots
    sb = r'(?<![a-zA-Z0-9.])'
    # Units/numbers should not be immediately followed by another letter or digit
    # (prevents regex backtracking from truncating '1000foo' to '100')
    eb = r'(?![a-zA-Z0-9])'

    # Unit suffix: allows optional space/underscore before an explicit Hz/sps unit (e.g. "10.5_MHz",
    # "10_Msps") OR optional spaces before a bare SI prefix ("10M", "500k").
    unit_suffix = r'(?:[\s_]*([kKmMgG]?)(sps|hz)|\s*([kKmMgG])?())'

    # Matches: "fs_10M", "fs_10.5_MHz", "rate=500k", "sr-2.4G", "samp2m"
    fs_pattern = sb + r'(?:fs|sr|rate|samp)' + sep + r'(\d+(?:\.\d+)?)' + unit_suffix + eb

    # Matches: "fc_915M", "fc_915_MHz", "freq=433k", "center-2.4G", "fc_-10MHz", "fc=-10MHz", "fc--10MHz"
    fc_pattern = sb + r'(?:fc|freq|center)' + fc_sep + r'(-?\d+(?:\.\d+)?)' + unit_suffix + eb

    # Matches: "10Msps", "500ksps", "10_Msps"
    sps_pattern = sb + r'(\d+(?:\.\d+)?)[\s_]*([kKmMgG]?)sps' + eb

    # Matches: "915MHz", "2.4GHz", "915_MHz", "_-10MHz", "--10MHz", "-10MHz"
    hz_pattern = r'((?:(?<=^)|(?<=[_=\s-]))-\d+(?:\.\d+)?|' + sb + r'\d+(?:\.\d+)?)[\s_]*([kKmMgG]?)hz' + eb

    def _extract_unit_match(m):
        mult = m.group(2) if m.group(3) else (m.group(4) or "")
        has_unit = bool(m.group(3) or m.group(4))
        return parse_value(m.group(1), mult), has_unit

    fs = None
    fc = None

    basename = os.path.basename(filename)

    # Priority for fs (must always be strictly positive > 0):
    #   1. Explicit fs/sr/rate/samp keyword WITH an explicit unit/multiplier (e.g. fs_10.5_MHz, rate=500k)
    #   2. Explicit sps unit anywhere in filename (e.g. 10Msps, 500_ksps)
    #   3. Unitless fs/sr/rate/samp keyword (e.g. fs_2000000)
    match_fs = None
    unitless_fs_match = None
    unitless_fs_val = None
    for m in re.finditer(fs_pattern, basename, re.IGNORECASE):
        val, has_unit = _extract_unit_match(m)
        if val <= 0:
            continue
        if has_unit:
            fs = val
            match_fs = m
            break
        if unitless_fs_match is None:
            unitless_fs_match = m
            unitless_fs_val = val

    if fs is None:
        for m in re.finditer(sps_pattern, basename, re.IGNORECASE):
            val = parse_value(m.group(1), m.group(2))
            if val > 0:
                fs = val
                match_fs = m
                break

    if fs is None and unitless_fs_match is not None:
        fs = unitless_fs_val
        match_fs = unitless_fs_match

    # Try to find explicit fc
    match_fc = re.search(fc_pattern, basename, re.IGNORECASE)
    if match_fc:
        fc, _ = _extract_unit_match(match_fc)

    # Inspect remaining standalone Hz values when either fs or fc is still missing
    if fs is None or fc is None:
        hz_values = []
        for m in re.finditer(hz_pattern, basename, re.IGNORECASE):
            if match_fs and m.start() >= match_fs.start() and m.end() <= match_fs.end():
                continue
            if match_fc and m.start() >= match_fc.start() and m.end() <= match_fc.end():
                continue
            hz_values.append(parse_value(m.group(1), m.group(2)))

        if hz_values:
            if fs is None and fc is None:
                if len(hz_values) == 1:
                    # Single standalone Hz value -> sample rate if positive, else fc
                    if hz_values[0] > 0:
                        fs = hz_values[0]
                    else:
                        fc = hz_values[0]
                else:
                    # Multiple standalone Hz values (e.g. capture_2.4GHz_10MHz.cf32):
                    # assign the larger/non-positive frequency to fc and smaller positive to fs.
                    v1, v2 = hz_values[0], hz_values[1]
                    if v1 <= 0:
                        fc = v1
                        fs = v2 if v2 > 0 else None
                    elif v2 <= 0:
                        fc = v2
                        fs = v1
                    elif v1 >= v2:
                        fc, fs = v1, v2
                    else:
                        fs, fc = v1, v2
            elif fs is None:
                for val in hz_values:
                    if val > 0:
                        fs = val
                        break
            elif fc is None:
                fc = hz_values[0]

    return {'fs': fs, 'fc': fc}


# ── .mat format description shown in error messages ──────────────────────────

_MAT_FORMAT_EXAMPLE = """\
Expected MATLAB struct saved with save() or from Keysight / R&S instruments:

  Y            - 1-D complex IQ samples  (e.g. complex double or single)
  XDelta       - scalar, sample interval in seconds  (1 / sample_rate)
  InputCenter  - scalar, centre frequency in Hz

Example (MATLAB / Octave):

  Y           = <your complex IQ vector>;
  XDelta      = 1 / 10e6;          % 10 MHz sample rate
  InputCenter = 2.4e9;             % 2.4 GHz centre frequency
  save('recording.mat', 'Y', 'XDelta', 'InputCenter');

Variables found in this file: {found}
"""


def load_mat_file(path):
    """
    Loads a .mat file containing Y, XDelta, and InputCenter fields.

    Returns:
        tuple: (data_bytes, type_str, fs, fc, is_complex)

    Raises:
        MatFileFormatError: if the file is missing required fields, cannot be
            read as a MATLAB file, or has invalid values (e.g. XDelta == 0).
    """
    import scipy.io

    # ── Try to open as a MATLAB file ─────────────────────────────────────────
    try:
        data = scipy.io.loadmat(path)
    except Exception as exc:
        raise MatFileFormatError(
            f"Could not read '{os.path.basename(path)}' as a MATLAB .mat file.",
            detail=(
                f"scipy.io.loadmat raised:\n  {exc}\n\n"
                "Make sure the file is a valid MATLAB .mat file (v4 / v5 / v7 format; "
                "MATLAB v7.3 HDF5 files are not directly supported — re-save with save(..., '-v7'))."
            ),
        ) from exc

    # ── Check required variables ──────────────────────────────────────────────
    required = {'Y', 'XDelta', 'InputCenter'}
    # loadmat injects meta-keys starting with '__'; filter those out for display
    found = sorted(k for k in data.keys() if not k.startswith('__'))
    missing = required - set(found)

    if missing:
        example = _MAT_FORMAT_EXAMPLE.format(found=found if found else '(none)')
        raise MatFileFormatError(
            f"Missing required variable(s) in '{os.path.basename(path)}': "
            f"{', '.join(sorted(missing))}.",
            detail=example,
        )

    # ── Extract and validate ──────────────────────────────────────────────────
    try:
        y = np.asarray(data['Y']).flatten()
        if y.size == 0 or not np.issubdtype(y.dtype, np.number):
            raise ValueError(f"Variable 'Y' must be a non-empty numeric array (got dtype={y.dtype}, size={y.size}).")
        x_delta = float(data['XDelta'].item()) if hasattr(data['XDelta'], 'item') else float(data['XDelta'])
        input_center = float(data['InputCenter'].item()) if hasattr(data['InputCenter'], 'item') else float(data['InputCenter'])
        # Normalisation: samples = Y * sqrt(10)
        samples = (y * np.sqrt(10)).astype(np.complex64)
    except Exception as exc:
        example = _MAT_FORMAT_EXAMPLE.format(found=found)
        raise MatFileFormatError(
            f"Could not read variables from '{os.path.basename(path)}'.",
            detail=f"Error: {exc}\n\n{example}",
        ) from exc

    if not np.isfinite(x_delta) or x_delta <= 0:
        raise MatFileFormatError(
            f"Invalid XDelta ({x_delta}) in '{os.path.basename(path)}' — cannot compute sample rate.",
            detail="XDelta must be a finite positive scalar equal to 1 / sample_rate.",
        )

    if not np.isfinite(input_center):
        raise MatFileFormatError(
            f"Invalid InputCenter ({input_center}) in '{os.path.basename(path)}'.",
            detail="InputCenter must be a finite scalar center frequency in Hz.",
        )

    # ── Build output ──────────────────────────────────────────────────────────
    fs = 1.0 / x_delta
    fc = input_center

    print(f"Successfully loaded .mat file: {len(samples):,} samples, "
          f"Fs={fs/1e6:g} MHz, Fc={fc/1e6:g} MHz")
    return samples.tobytes(), 'complex64', fs, fc, True


def load_audio_file(path, complex_iq=False):
    """
    Loads an audio file and returns it as IQ-compatible float32 samples.

    Supported formats (via soundfile): WAV, FLAC, OGG/Vorbis, AIFF, AU, W64,
    RF64, CAF, SD2 — equivalent coverage to MATLAB's audioread().
    Falls back to scipy.io.wavfile for plain PCM WAV if soundfile is not
    installed (no-dependency fallback).

    Normal mode (complex_iq=False):
        Multi-channel audio is averaged to a single mono channel.
        All integer sample types are normalised to float32 in [-1.0, 1.0].

    Complex IQ mode (complex_iq=True, -t caud):
        Multi-channel audio is first mixed down to mono (same as normal mode).
        The flat mono sample array is then treated as interleaved IQ:
          I (real) = mono[0::2]  (even-indexed samples)
          Q (imag) = mono[1::2]  (odd-indexed samples)
        Each consecutive pair becomes one complex64 sample, so the output
        contains half as many samples as the mono array.

    Returns:
        tuple: (data_bytes, type_str, fs, fc, is_complex)
               data_bytes — raw bytes of float32 (normal) or complex64 (IQ) samples
               type_str   — 'float32' or 'complex64'
               fs         — sample rate in Hz (from the file header)
               fc         — always 0.0 (no carrier info in audio files)
               is_complex — False (normal) or True (complex IQ mode)
        On error returns (None, error_str, None, None, None).
    """
    is_stream = isinstance(path, (bytes, bytearray)) or hasattr(path, "read")
    ext = "" if is_stream else os.path.splitext(path)[1].lower()
    src = io.BytesIO(path) if isinstance(path, (bytes, bytearray)) else path

    try:
        # ── Primary path: soundfile handles WAV + FLAC + OGG + AIFF + … ──────
        try:
            import soundfile as sf
            data, fs = sf.read(src, dtype='float32', always_2d=True)
            # soundfile already normalises integers to [-1.0, 1.0] when
            # dtype='float32' is requested — no further scaling needed.
        except ImportError:
            # ── Fallback: scipy.io.wavfile for plain PCM WAV only ────────────
            if not is_stream and ext != '.wav':
                raise RuntimeError(
                    f"soundfile is not installed. Only .wav files are supported "
                    f"without it. Install it with: pip install soundfile"
                )
            from scipy.io import wavfile
            if hasattr(src, "seek"):
                src.seek(0)
            fs, raw = wavfile.read(src)
            # Normalise integer dtypes to float32 [-1.0, 1.0]
            if raw.dtype == np.int16:
                data = raw.astype(np.float32) / 32768.0
            elif raw.dtype == np.int32:
                data = raw.astype(np.float32) / 2147483648.0
            elif raw.dtype == np.uint8:
                data = (raw.astype(np.float32) - 128.0) / 128.0
            else:
                data = raw.astype(np.float32)
            if data.ndim == 1:
                data = data[:, np.newaxis]  # make always_2d consistent

        # data is (n_samples, n_channels) at this point
        n_ch = data.shape[1] if data.ndim > 1 else 1

        if complex_iq:
            # ── Complex IQ mode: mix to mono first, then deinterleave ────────
            if data.ndim > 1 and n_ch > 1:
                mono = data.mean(axis=1).astype(np.float32)
            else:
                mono = data[:, 0].astype(np.float32) if data.ndim > 1 else data.astype(np.float32)
            # Deinterleave: even indices = I, odd indices = Q
            i_samples = mono[0::2]
            q_samples = mono[1::2]
            # Trim to equal length in case of odd total sample count
            n = min(len(i_samples), len(q_samples))
            samples = (i_samples[:n] + 1j * q_samples[:n]).astype(np.complex64)
            print(f"Successfully loaded complex audio IQ file: {len(samples):,} IQ samples, "
                  f"Fs={fs/1e3:g} kHz, {n_ch} ch(s) mixed to mono then deinterleaved")
            return samples.tobytes(), 'complex64', float(fs), 0.0, True
        else:
            # ── Normal mode: mix down to mono ────────────────────────────────
            if data.ndim > 1 and n_ch > 1:
                samples = data.mean(axis=1).astype(np.float32)
            else:
                samples = data[:, 0].astype(np.float32) if data.ndim > 1 else data.astype(np.float32)
            print(f"Successfully loaded audio file: {len(samples):,} samples, "
                  f"Fs={fs/1e3:g} kHz, {n_ch} channel(s) averaged to mono")
            return samples.tobytes(), 'float32', float(fs), 0.0, False

    except Exception as e:
        print(f"Error loading audio file '{path}': {e}")
        return None, str(e), None, None, None


class R3FFileFormatError(ValueError):
    """
    Raised when a Tektronix .r3f file does not conform to the expected format.
    The ``detail`` attribute holds additional diagnostic context shown to the user.
    """
    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.detail = detail


def load_r3f_file(path):
    """
    Loads a Tektronix SignalVu-PC / RSA .r3f file, performs Digital Down-Conversion (DDC)
    and decimation to baseband complex IQ samples, and extracts Fs and Fc.

    Returns:
        tuple: (data_bytes, type_str, fs, fc, is_complex)
               data_bytes — raw bytes of complex64 samples (interleaved float32 I/Q)
               type_str   — 'complex64'
               fs         — complex sample rate in Hz (Fs_real / 2)
               fc         — center frequency in Hz (from header)
               is_complex — True

    Raises:
        R3FFileFormatError: if the file is invalid, too short, or corrupted.
    """
    import struct
    from scipy import signal as sp_signal

    if not os.path.isfile(path):
        raise R3FFileFormatError(f"File not found: '{path}'")

    file_size = os.path.getsize(path)
    RSA_HEADER_BYTES = 16384  # 2^14 bytes header frame

    if file_size < RSA_HEADER_BYTES:
        raise R3FFileFormatError(
            f"File '{os.path.basename(path)}' is too small to be a valid Tektronix .r3f file.",
            detail=f"File size is {file_size:,} bytes (minimum is {RSA_HEADER_BYTES:,} bytes for header frame)."
        )

    try:
        with open(path, 'rb') as f:
            # ── 1. Read & Validate Header Frame (Block 0: 0..16383) ─────────
            header_bytes = f.read(RSA_HEADER_BYTES)

            # Tektronix RSA magic string at offset 0 (e.g. "Tektronix RSA300 Data File")
            magic = header_bytes[:13]
            if magic != b"Tektronix RSA":
                raise R3FFileFormatError(
                    f"File '{os.path.basename(path)}' is not a valid Tektronix .r3f file.",
                    detail="Missing expected 'Tektronix RSA' file header identifier at byte offset 0."
                )

            # Endianness check at offset 512 (uint32: 0x12345678 LE or 0x78563412 BE)
            endian_chk = struct.unpack_from('<I', header_bytes, 512)[0]
            if endian_chk == 0x12345678:
                endian_prefix = '<'
            elif endian_chk == 0x78563412:
                endian_prefix = '>'
            else:
                raise R3FFileFormatError(
                    f"File '{os.path.basename(path)}' has an invalid Tektronix .r3f endianness marker.",
                    detail=f"Expected 0x12345678 or 0x78563412 at offset 512, got 0x{endian_chk:08X}."
                )

            # Instrument state at offset 1024 (1 KB)
            # Offset 1032: Center Frequency Fc (double)
            fc = struct.unpack_from(f'{endian_prefix}d', header_bytes, 1032)[0]

            # Data format at offset 2048 (2 KB)
            # Offset 2056: Frame size in bytes (int32, default 16384)
            # Offset 2064: Sample payload size in bytes (int32, default 16356)
            # Offset 2076: Fc_IF (double)
            # Offset 2084: Fs_real (double)
            hdr_frame_size = struct.unpack_from(f'{endian_prefix}i', header_bytes, 2056)[0]
            hdr_sample_size = struct.unpack_from(f'{endian_prefix}i', header_bytes, 2064)[0]
            fc_if, fs_real = struct.unpack_from(f'{endian_prefix}dd', header_bytes, 2076)

            # Signal path at offset 3072 (3 KB)
            # Offset 3072: Sample_Gain_Scaling_Factor (double)
            gain_factor = struct.unpack_from(f'{endian_prefix}d', header_bytes, 3072)[0]

            # Fallbacks for zero / nan / invalid header values
            if not np.isfinite(fc):
                fc = 0.0
            if not np.isfinite(fc_if):
                fc_if = 28e6
            if not np.isfinite(fs_real) or fs_real <= 0:
                fs_real = 112e6
            if not np.isfinite(gain_factor) or gain_factor == 0:
                gain_factor = 1.0 / 32768.0

            # Resolve frame geometry from header with safe Tektronix defaults
            frame_bytes = hdr_frame_size if (64 <= hdr_frame_size <= max(RSA_HEADER_BYTES, file_size)) else 16384
            sample_bytes = hdr_sample_size if (2 <= hdr_sample_size <= frame_bytes and hdr_sample_size % 2 == 0) else (frame_bytes - 28)
            real_samples_per_block = sample_bytes // 2

            num_data_blocks = (file_size - RSA_HEADER_BYTES) // frame_bytes
            if num_data_blocks <= 0:
                raise R3FFileFormatError(
                    f"File '{os.path.basename(path)}' contains only header information and no data frames.",
                    detail=f"At least one data block ({frame_bytes:,} bytes) after the header is required."
                )

            # ── 2. Read Data Blocks ──────────────────────────────────────────
            raw_data_bytes = f.read(num_data_blocks * frame_bytes)

        # Reshape all data blocks into 2D array (num_data_blocks, frame_bytes)
        # Then extract sample payload as int16 (num_data_blocks, real_samples_per_block)
        byte_array = np.frombuffer(raw_data_bytes[:num_data_blocks * frame_bytes], dtype=np.uint8)
        blocks = byte_array.reshape(num_data_blocks, frame_bytes)
        data_int16 = blocks[:, :real_samples_per_block * 2].view(np.dtype(f'{endian_prefix}i2'))

        # ── 3. Vectorized Digital Down-Conversion (DDC) & Anti-Alias Decimation ──
        k = np.arange(real_samples_per_block, dtype=np.float64)
        ddc_block = np.exp(-1j * (2.0 * np.pi * fc_if / fs_real) * k).astype(np.complex64)

        idx = np.arange(num_data_blocks, dtype=np.float64)
        block_phases = np.exp(-1j * (2.0 * np.pi * fc_if / fs_real * real_samples_per_block) * idx).astype(np.complex64)

        shifted = ((data_int16.astype(np.float32) * ddc_block[None, :]) * block_phases[:, None]).ravel()

        # Polyphase anti-alias FIR decimation by 2 (unity DC gain, >70 dB image rejection)
        decimated = sp_signal.resample_poly(shifted, up=1, down=2).astype(np.complex64)

        # Apply voltage gain factor
        if gain_factor != 1.0:
            decimated *= np.float32(gain_factor)

        complex_samples = np.ascontiguousarray(decimated, dtype=np.complex64)
        complex_fs = fs_real / 2.0

    except R3FFileFormatError:
        raise
    except Exception as exc:
        raise R3FFileFormatError(
            f"Error decoding Tektronix .r3f file '{os.path.basename(path)}': {exc}",
            detail=str(exc)
        ) from exc

    print(f"Successfully loaded Tektronix .r3f file: {len(complex_samples):,} IQ samples, "
          f"Fs={complex_fs/1e6:g} MHz (real ADC Fs={fs_real/1e6:g} MHz), Fc={fc/1e6:g} MHz, "
          f"Fc_IF={fc_if/1e6:g} MHz")

    return complex_samples.tobytes(), 'complex64', float(complex_fs), float(fc), True
