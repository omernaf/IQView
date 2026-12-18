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


# Canonical data type specifications (single source of truth for CLI, API,
# DSP readers, export, and the Settings File Types table).
TYPE_SPECS = {
    'complex64': {
        'component_dtype': np.float32,
        'is_complex': True,
        'category': 'Complex IQ',
        'description': 'Complex 32-bit float (GNU Radio, osmocom_fft)',
        'keywords': 'cf32 fc32 32fc cfile complex float32 gnuradio osmocom',
    },
    'complex128': {
        'component_dtype': np.float64,
        'is_complex': True,
        'category': 'Complex IQ',
        'description': 'Complex 64-bit float (double precision)',
        'keywords': 'cf64 fc64 64fc complex float64 double',
    },
    'cs32': {
        'component_dtype': np.int32,
        'is_complex': True,
        'category': 'Complex IQ',
        'description': 'Complex 32-bit signed int (SDRAngel)',
        'keywords': 'cs32 sc32 c32 ci32 int32 sdrangel complex signed',
    },
    'cs16': {
        'component_dtype': np.int16,
        'is_complex': True,
        'category': 'Complex IQ',
        'description': 'Complex 16-bit signed int (BladeRF, int16 IQ)',
        'keywords': 'cs16 sc16 c16 ci16 16tc 16sc int16 bladerf usrp complex signed',
    },
    'cs8': {
        'component_dtype': np.int8,
        'is_complex': True,
        'category': 'Complex IQ',
        'description': 'Complex 8-bit signed int (HackRF)',
        'keywords': 'cs8 sc8 c8 ci8 int8 hackrf complex signed',
    },
    'cu8': {
        'component_dtype': np.uint8,
        'is_complex': True,
        'category': 'Complex IQ',
        'description': 'Complex 8-bit unsigned int (RTL-SDR)',
        'keywords': 'cu8 uc8 uint8 rtlsdr rtl-sdr complex unsigned',
    },
    'float32': {
        'component_dtype': np.float32,
        'is_complex': False,
        'category': 'Real',
        'description': 'Real 32-bit float',
        'keywords': 'f32 rf32 32f float32 single real',
    },
    'float64': {
        'component_dtype': np.float64,
        'is_complex': False,
        'category': 'Real',
        'description': 'Real 64-bit float (MATLAB)',
        'keywords': 'f64 rf64 64f float64 double matlab real',
    },
    's16': {
        'component_dtype': np.int16,
        'is_complex': False,
        'category': 'Real',
        'description': 'Real 16-bit signed int',
        'keywords': 's16 ri16 i16 16t 16s int16 real signed pcm',
    },
    's8': {
        'component_dtype': np.int8,
        'is_complex': False,
        'category': 'Real',
        'description': 'Real 8-bit signed int',
        'keywords': 's8 ri8 i8 int8 real signed',
    },
    'u8': {
        'component_dtype': np.uint8,
        'is_complex': False,
        'category': 'Real',
        'description': 'Real 8-bit unsigned int',
        'keywords': 'u8 ru8 uint8 real unsigned',
    },
    'audio': {
        'component_dtype': np.float32,
        'is_complex': False,
        'category': 'Audio',
        'description': 'Audio file (mono real)',
        'keywords': 'audio aud wav flac ogg aiff pcm sound',
    },
    'caudio': {
        'component_dtype': np.float32,
        'is_complex': True,
        'category': 'Audio',
        'description': 'Audio file (interleaved IQ)',
        'keywords': 'caudio caud wav flac iq complex audio',
    },
    'sigmf': {
        'component_dtype': None,
        'is_complex': None,
        'category': 'Container / Hardware',
        'description': 'SigMF recording (metadata + data)',
        'keywords': 'sigmf sigmf-meta sigmf-data metadata container',
    },
    'mat': {
        'component_dtype': None,
        'is_complex': True,
        'category': 'Container / Hardware',
        'description': 'MATLAB / Keysight .mat recording',
        'keywords': 'mat matlab keysight container',
    },
    'r3f': {
        'component_dtype': None,
        'is_complex': True,
        'category': 'Container / Hardware',
        'description': 'Tektronix RSA .r3f recording',
        'keywords': 'r3f tektronix rsa signalvu hardware container',
    },
}

RAW_BINARY_TYPES = [
    'complex64', 'complex128', 'cs32', 'cs16', 'cs8', 'cu8',
    'float32', 'float64', 's16', 's8', 'u8',
]

FILE_TYPE_CHOICES = list(TYPE_SPECS.keys())

TYPE_CATEGORIES = [
    'All Categories',
    'Complex IQ',
    'Real',
    'Container / Hardware',
    'Audio',
]

TYPE_ALIASES = {
    # Complex float
    'complex64': 'complex64', 'np.complex64': 'complex64',
    'cf32': 'complex64', 'fc32': 'complex64', '32fc': 'complex64', 'cfile': 'complex64',
    'complex128': 'complex128', 'np.complex128': 'complex128',
    'cf64': 'complex128', 'fc64': 'complex128', '64fc': 'complex128',
    # Complex integer
    'cs32': 'cs32', 'sc32': 'cs32', 'c32': 'cs32', 'ci32': 'cs32',
    'int32': 'cs32', 'np.int32': 'cs32',
    'cs16': 'cs16', 'sc16': 'cs16', 'c16': 'cs16', 'ci16': 'cs16',
    '16tc': 'cs16', '16sc': 'cs16', 'int16': 'cs16', 'np.int16': 'cs16',
    'cs8': 'cs8', 'sc8': 'cs8', 'c8': 'cs8', 'ci8': 'cs8',
    'int8': 'cs8', 'np.int8': 'cs8',
    'cu8': 'cu8', 'uc8': 'cu8', 'uint8': 'cu8', 'np.uint8': 'cu8',
    # Real float
    'float32': 'float32', 'np.float32': 'float32', 'f32': 'float32', 'rf32': 'float32', '32f': 'float32',
    'float64': 'float64', 'np.float64': 'float64', 'f64': 'float64', 'rf64': 'float64', '64f': 'float64',
    # Real integer
    's16': 's16', 'ri16': 's16', 'i16': 's16', '16t': 's16', '16s': 's16',
    'real_int16': 's16', 'int16_real': 's16',
    's8': 's8', 'ri8': 's8', 'i8': 's8', 'real_int8': 's8', 'int8_real': 's8',
    'u8': 'u8', 'ru8': 'u8', 'real_uint8': 'u8', 'uint8_real': 'u8',
    # Audio & container formats
    'audio': 'audio', 'aud': 'audio',
    'caudio': 'caudio', 'caud': 'caudio',
    'sigmf': 'sigmf', 'sigmf-meta': 'sigmf', 'sigmf-data': 'sigmf',
    'mat': 'mat',
    'r3f': 'r3f',
}

# Backwards-compatible map of raw binary type names -> NumPy dtype
DTYPE_MAP = {
    'complex64': np.complex64, 'np.complex64': np.complex64,
    'cf32': np.complex64, 'fc32': np.complex64, '32fc': np.complex64, 'cfile': np.complex64,
    'complex128': np.complex128, 'np.complex128': np.complex128,
    'cf64': np.complex128, 'fc64': np.complex128, '64fc': np.complex128,
    'cs32': np.int32, 'sc32': np.int32, 'c32': np.int32, 'ci32': np.int32,
    'int32': np.int32, 'np.int32': np.int32,
    'cs16': np.int16, 'sc16': np.int16, 'c16': np.int16, 'ci16': np.int16,
    '16tc': np.int16, '16sc': np.int16, 'int16': np.int16, 'np.int16': np.int16,
    'cs8': np.int8, 'sc8': np.int8, 'c8': np.int8, 'ci8': np.int8,
    'int8': np.int8, 'np.int8': np.int8,
    'cu8': np.uint8, 'uc8': np.uint8, 'uint8': np.uint8, 'np.uint8': np.uint8,
    'float32': np.float32, 'np.float32': np.float32, 'f32': np.float32, 'rf32': np.float32, '32f': np.float32,
    'float64': np.float64, 'np.float64': np.float64, 'f64': np.float64, 'rf64': np.float64, '64f': np.float64,
    's16': np.int16, 'ri16': np.int16, 'i16': np.int16, '16t': np.int16, '16s': np.int16,
    'real_int16': np.int16, 'int16_real': np.int16,
    's8': np.int8, 'ri8': np.int8, 'i8': np.int8, 'real_int8': np.int8, 'int8_real': np.int8,
    'u8': np.uint8, 'ru8': np.uint8, 'real_uint8': np.uint8, 'uint8_real': np.uint8,
}


def canonicalize_type_str(type_str):
    """Return the canonical IQView type key for *type_str* (or None if unknown)."""
    if not type_str:
        return None
    return TYPE_ALIASES.get(str(type_str).strip().lower())


def resolve_binary_type(type_str):
    """
    Resolve a raw binary type name or alias to ``(component_dtype, is_complex, canonical_name)``.

    ``component_dtype`` is the NumPy scalar dtype of each individual component
    (e.g. ``np.float32`` for ``complex64`` and ``float32``, ``np.int16`` for both
    ``cs16`` and ``s16``, ``np.uint8`` for both ``cu8`` and ``u8``).

    Raises ``KeyError`` if *type_str* is not a raw binary sample type.
    """
    canon = canonicalize_type_str(type_str)
    if canon is None or canon not in RAW_BINARY_TYPES:
        raise KeyError(f"Unsupported raw binary data type: {type_str!r}")
    spec = TYPE_SPECS[canon]
    return spec['component_dtype'], bool(spec['is_complex']), canon


def normalize_raw_samples(raw_array, dtype, target_float=np.float32):
    """
    Convert raw numeric samples read from disk/buffer into normalized floating-point
    values in ``[-1.0, 1.0]`` (for integer formats) or native-endian floats.

    Works uniformly for both little-endian and big-endian NumPy dtypes
    (including SigMF ``_le`` / ``_be`` variants).
    """
    dt = np.dtype(dtype)
    kind = dt.kind
    itemsize = dt.itemsize

    if kind == 'f':
        return raw_array.astype(target_float, copy=False)

    if kind == 'i':
        if itemsize == 1:
            return raw_array.astype(target_float) / target_float(128.0)
        if itemsize == 2:
            return raw_array.astype(target_float) / target_float(32768.0)
        if itemsize == 4:
            scaled = raw_array.astype(np.float64) / 2147483648.0
            return scaled.astype(target_float, copy=False)
        if itemsize == 8:
            scaled = raw_array.astype(np.float64) / 9223372036854775808.0
            return scaled.astype(target_float, copy=False)

    if kind == 'u':
        if itemsize == 1:
            # RTL-SDR / standard unsigned 8-bit centered around 127.5
            return (raw_array.astype(target_float) - target_float(127.5)) / target_float(127.5)
        if itemsize == 2:
            scaled = (raw_array.astype(np.float64) - 32767.5) / 32767.5
            return scaled.astype(target_float, copy=False)
        if itemsize == 4:
            scaled = (raw_array.astype(np.float64) - 2147483647.5) / 2147483647.5
            return scaled.astype(target_float, copy=False)
        if itemsize == 8:
            scaled = (raw_array.astype(np.float64) - 9223372036854775807.5) / 9223372036854775807.5
            return scaled.astype(target_float, copy=False)

    return raw_array.astype(target_float, copy=False)


# Audio file extensions supported via soundfile (WAV, FLAC, OGG, AIFF, AU, W64,
# CAF, RF64, MAT-audio …) — mirrors the format coverage of MATLAB's audioread().
AUDIO_EXTENSIONS = {
    '.wav', '.flac', '.ogg', '.oga', '.aiff', '.aif', '.aifc',
    '.au',  '.snd',  '.w64', '.rf64', '.caf',  '.sd2',
}

SIGMF_EXTENSIONS = {'.sigmf-meta', '.sigmf-data'}


class MatFileFormatError(ValueError):
    """
    Raised when a .mat file does not conform to the IQView expected format.
    The ``detail`` attribute holds additional diagnostic context shown to the user.
    """
    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.detail = detail


class SigMFFileFormatError(ValueError):
    """
    Raised when a SigMF recording (.sigmf-meta / .sigmf-data) is missing its
    companion file, has malformed JSON, or uses an unsupported core:datatype.
    """
    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.detail = detail


def detect_type_from_ext(path):
    """
    Detects the canonical data type based on the file extension.
    Checks user-configured extension mappings first, then built-in container
    and audio fallbacks. Returns a canonical type key (e.g. 'complex64',
    'cu8', 's16', 'audio', 'sigmf', 'mat', 'r3f') or None if unknown.
    """
    if not path:
        return None

    ext = os.path.splitext(path)[1].lower()

    # Load mapping from settings manager dynamically so user overrides take priority
    from iqview.utils.settings_manager import SettingsManager
    sm = SettingsManager()
    mapping = sm.get("core/extension_mapping", {})
    if isinstance(mapping, dict) and ext in mapping:
        mapped = mapping[ext]
        return canonicalize_type_str(mapped) or mapped

    if ext in SIGMF_EXTENSIONS:
        return 'sigmf'
    if ext == '.mat':
        return 'mat'
    if ext == '.r3f':
        return 'r3f'
    if ext in AUDIO_EXTENSIONS:
        return 'audio'

    return None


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


def parse_sigmf_datatype(datatype_str: str):
    """
    Parse a SigMF ``core:datatype`` string (e.g. ``'cf32_le'``, ``'ci16_le'``,
    ``'ci8'``, ``'cu8'``, ``'rf64_be'``) into ``(component_dtype, is_complex)``.

    Raises ``SigMFFileFormatError`` on invalid or unsupported datatype strings.
    """
    import re
    if not isinstance(datatype_str, str) or not datatype_str.strip():
        raise SigMFFileFormatError(
            "SigMF metadata is missing required 'global.core:datatype' field.",
            detail="Expected a standard SigMF datatype such as 'cf32_le', 'ci16_le', 'ci8', 'cu8', 'rf32_le', etc."
        )
    dt_clean = datatype_str.strip().lower()
    m = re.match(r'^([cr])([fiu])(8|16|32|64)(?:_(le|be))?$', dt_clean)
    if not m:
        raise SigMFFileFormatError(
            f"Unsupported SigMF core:datatype '{datatype_str}'.",
            detail=(
                "IQView supports standard SigMF numeric datatypes matching "
                "<c|r><f|i|u><8|16|32|64>[_<le|be>] "
                "(e.g. cf32_le, cf64_le, ci32_le, ci16_le, ci8, cu8, rf32_le, rf64_le, ri16_le, ri8, ru8)."
            )
        )
    comp_flag, kind_flag, bits_str, endian_flag = m.groups()
    bits = int(bits_str)
    if kind_flag == 'f' and bits not in (32, 64):
        raise SigMFFileFormatError(
            f"Unsupported floating-point bit width in SigMF datatype '{datatype_str}'.",
            detail="Floating-point SigMF datatypes must be 32-bit or 64-bit (e.g. cf32_le, cf64_le, rf32_le, rf64_le)."
        )
    is_complex = (comp_flag == 'c')
    if bits == 8:
        endian_prefix = '|'
    elif endian_flag == 'be':
        endian_prefix = '>'
    else:
        endian_prefix = '<'
    component_dtype = np.dtype(f'{endian_prefix}{kind_flag}{bits // 8}')
    return component_dtype, is_complex


def load_sigmf_file(path: str):
    """
    Resolve and parse a SigMF recording given either its ``.sigmf-meta`` or
    ``.sigmf-data`` file path.

    Streams directly from the ``.sigmf-data`` file on disk (zero full-file RAM
    copy), so multi-GB SigMF captures work seamlessly with lazy rendering.

    Returns:
        tuple: ``(data_path, component_dtype, display_type_str, fs, fc, is_complex, meta)``
            - ``data_path`` (str): normalized absolute path to the binary ``.sigmf-data`` file
            - ``component_dtype`` (np.dtype): component NumPy dtype (with endianness)
            - ``display_type_str`` (str): e.g. ``'sigmf (cf32_le)'``
            - ``fs`` (float | None): sample rate from ``global.core:sample_rate`` (or filename)
            - ``fc`` (float | None): center freq from ``captures[0].core:frequency`` (or filename)
            - ``is_complex`` (bool): True for complex IQ, False for real
            - ``meta`` (dict): parsed JSON metadata dictionary

    Raises:
        SigMFFileFormatError: if the metadata/data file is missing, unreadable,
            or contains invalid fields.
    """
    import json

    norm_path = os.path.normpath(os.path.abspath(path))
    stem, ext = os.path.splitext(norm_path)
    ext_lower = ext.lower()

    if ext_lower == '.sigmf-meta':
        meta_path = norm_path
        default_data_path = stem + '.sigmf-data'
    elif ext_lower == '.sigmf-data':
        meta_path = stem + '.sigmf-meta'
        default_data_path = norm_path
    else:
        # Allow explicit -t sigmf on an arbitrary path with companion .sigmf-meta
        meta_path = stem + '.sigmf-meta'
        default_data_path = norm_path

    if not os.path.isfile(meta_path):
        raise SigMFFileFormatError(
            f"SigMF metadata file not found: '{os.path.basename(meta_path)}'.",
            detail=(
                f"Expected metadata file at:\n  {meta_path}\n\n"
                "A SigMF recording requires a matching .sigmf-meta JSON file alongside .sigmf-data.\n"
                "If you want to open a raw binary file without metadata, pass an explicit data type "
                "(e.g. -t complex64, -t cs16, -t cu8)."
            )
        )

    try:
        with open(meta_path, 'r', encoding='utf-8') as f:
            meta = json.load(f)
    except Exception as exc:
        raise SigMFFileFormatError(
            f"Could not parse SigMF metadata file '{os.path.basename(meta_path)}'.",
            detail=f"JSON parse error:\n  {exc}"
        ) from exc

    if not isinstance(meta, dict):
        raise SigMFFileFormatError(
            f"Invalid SigMF metadata in '{os.path.basename(meta_path)}'.",
            detail="Top-level SigMF metadata must be a JSON object with a 'global' section."
        )

    global_meta = meta.get('global')
    if not isinstance(global_meta, dict):
        raise SigMFFileFormatError(
            f"Missing 'global' object in SigMF metadata '{os.path.basename(meta_path)}'.",
            detail="SigMF metadata requires a top-level 'global' object containing 'core:datatype'."
        )

    datatype_str = global_meta.get('core:datatype')
    component_dtype, is_complex = parse_sigmf_datatype(datatype_str)

    # Resolve companion data path (honor optional core:dataset if provided)
    dataset_override = global_meta.get('core:dataset')
    if ext_lower == '.sigmf-data':
        data_path = norm_path
    elif isinstance(dataset_override, str) and dataset_override.strip():
        cand = dataset_override.strip()
        if not os.path.isabs(cand):
            cand = os.path.join(os.path.dirname(meta_path), cand)
        data_path = os.path.normpath(os.path.abspath(cand))
    else:
        data_path = os.path.normpath(os.path.abspath(default_data_path))

    if not os.path.isfile(data_path):
        raise SigMFFileFormatError(
            f"SigMF data file not found: '{os.path.basename(data_path)}'.",
            detail=(
                f"Metadata file '{os.path.basename(meta_path)}' references data file:\n  {data_path}\n\n"
                "Ensure the matching .sigmf-data file is present in the same directory."
            )
        )

    # Extract sample rate and center frequency
    fs = None
    raw_fs = global_meta.get('core:sample_rate')
    if raw_fs is not None:
        try:
            fs_val = float(raw_fs)
            if np.isfinite(fs_val) and fs_val > 0:
                fs = fs_val
        except (TypeError, ValueError):
            pass

    fc = None
    captures = meta.get('captures')
    if isinstance(captures, list) and captures:
        first_cap = captures[0]
        if isinstance(first_cap, dict) and first_cap.get('core:frequency') is not None:
            try:
                fc_val = float(first_cap['core:frequency'])
                if np.isfinite(fc_val):
                    fc = fc_val
            except (TypeError, ValueError):
                pass

    # Fallback to filename heuristics for any missing fs/fc
    if fs is None or fc is None:
        fn_params = detect_params_from_filename(data_path)
        if fs is None and fn_params.get('fs') is not None:
            fs = fn_params['fs']
        if fc is None and fn_params.get('fc') is not None:
            fc = fn_params['fc']

    display_type = f"sigmf ({datatype_str.strip()})"
    fs_str = f"{fs / 1e6:g} MHz" if fs is not None else "default"
    fc_str = f"{fc / 1e6:g} MHz" if fc is not None else "default"
    print(f"Successfully loaded SigMF recording '{os.path.basename(data_path)}': "
          f"datatype={datatype_str.strip()}, Fs={fs_str}, Fc={fc_str}")

    return data_path, component_dtype, display_type, fs, fc, is_complex, meta
