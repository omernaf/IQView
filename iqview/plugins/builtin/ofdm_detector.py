"""iqview/plugins/builtin/ofdm_detector.py

Built-in IQView Plugin: OFDM Detector.

The user draws a Rect around a suspect burst. The plugin fits that box to the
OFDM symbols in time (cyclic-prefix lag) and to the occupied carriers in
frequency, then writes metadata["bits"] when the constellation is clean enough.
"""

from __future__ import annotations

import copy
import importlib.util
import os
import sys

import numpy as np

from iqview import PluginResult
from iqview.overlays import Rect
from iqview.plugins.format_utils import format_hover_bits


def _import_synchronize():
    """Import the sync helper when this file is loaded as a plugin.

    The app imports every built-in with ``spec_from_file_location`` under a
    throwaway module name. A relative import then has no parent package.
    """
    pkg_name = "iqview.plugins.builtin.ofdm_sync"
    existing = sys.modules.get(pkg_name)
    if existing is not None and hasattr(existing, "synchronize_ofdm") and hasattr(existing, "discover_ofdm_bursts"):
        return existing
    path = os.path.normpath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "ofdm_sync.py")
    )
    spec = importlib.util.spec_from_file_location(pkg_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load OFDM sync helper from {path}")
    module = importlib.util.module_from_spec(spec)
    module.__package__ = "iqview.plugins.builtin"
    sys.modules[pkg_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(pkg_name, None)
        raise
    return module


_sync_module = _import_synchronize()
synchronize_ofdm = _sync_module.synchronize_ofdm
discover_ofdm_bursts = _sync_module.discover_ofdm_bursts


PLUGIN_NAME = "OFDM Detector"
PLUGIN_DESCRIPTION = (
    "Fits a Rect to an OFDM burst using the cyclic prefix, then demaps "
    "the QAM or PSK constellation when the error is low enough."
)
PLUGIN_CATEGORY = "Demodulation"
PLUGIN_NEEDS_WIDEBAND_IQ = False

PLUGIN_DOC = """# OFDM Detector

Fits every `Rect` in the active scope onto an OFDM burst, then optionally writes a bitstream.

Draw the box around the suspect. The plugin reads a little outside the box (`search_margin_pct`), estimates the useful symbol time from the cyclic-prefix lag, and counts symbols from the repeating cyclic prefix. Carrier spacing is `1 / Tu`. Occupied bandwidth is the cross-check. The frequency edges sit half a subcarrier outside the outer occupied carriers.

The lag search scores a short normal prefix of about 7% (72 samples on a 1024-point FFT, and the slightly longer 80-sample symbol) along with 1/4, 1/8, 1/16, and 1/32. Those are ratios. At 50 Msps the same 15 kHz symbol is about 3333 samples with a 234-sample prefix, and `Nfft` is still 1024 when about 600 carriers are occupied.

`Nfft` is the next power of two strictly above the occupied carrier count (52 or 53 carriers → 64, 1200 → 2048). That value is reported. Demodulation stays on the FFT grid that made one useful symbol an integer number of samples.

Each symbol is timed from its own cyclic-prefix peak. A short prefix is a wide correlation bump, so a single straight line through every symbol leaves a residual delay. When the burst also contains constant-amplitude chirp symbols (Zadoff-Chu), those symbols are left out of the constellation fit and used as the channel estimate and the absolute phase. Each data symbol then gets its own residual delay. `zc_count` and `zc_roots` record the chirps. A burst with no chirp symbol keeps the blind M-th-power path.

A short capture is also scored directly on the prefix metric. The tallest autocorrelation peak on a narrow, lower-SNR packet is often not the useful-symbol lag.

A wide box is split into narrower bands when the full box does not lock, so a narrower, lower-SNR OFDM packet is not buried in the rest of the band. The active view is scanned the same way when it is short enough to read, and each extra burst is added as its own rectangle.

### Bits

Written only when EVM is at or under **Max EVM**. Order is symbol 0, then symbol 1, and inside a symbol the carriers run from low frequency to high. Interior nulls are skipped. Unknown pilots are demapped as data.

Square QAM writes the I-axis Gray bits first, MSB first, levels from low to high, then the Q-axis Gray bits. BPSK writes 0 when I is negative.

Phase comes from a blind M-th-power estimate. One global rotation remains: 180° for BPSK, 90° for QPSK and square QAM. `phase_ambiguity_deg` records it. A later CRC can fail until that rotation is removed.

### Debug plots

**Debug plots** opens one **OFDM Debug** tab (CP metric with each symbol shaded, and mean carrier power) plus a constellation of the equalized resource elements for the first three bursts that sync.
"""

PLUGIN_PARAMS = {
    "search_margin_pct": {
        "type": "float",
        "default": 15.0,
        "min": 0.0,
        "max": 50.0,
        "label": "Search Margin (%)",
        "tooltip": "Extra time and frequency read around each box, as a percent of the box, on every side.",
    },
    "min_carriers": {
        "type": "int",
        "default": 8,
        "min": 4,
        "max": 256,
        "label": "Min Carriers",
        "tooltip": "Shortest useful symbol the lag search will accept, in subcarriers across the search band.",
    },
    "max_fft": {
        "type": "int",
        "default": 8192,
        "min": 32,
        "max": 65536,
        "label": "Max FFT",
        "tooltip": "Longest useful symbol the lag search will accept, in samples of the search band.",
    },
    "detect_threshold": {
        "type": "float",
        "default": 2.5,
        "min": 1.5,
        "max": 40.0,
        "label": "CP Lag Threshold",
        "tooltip": "Autocorrelation peak must exceed the median lag by this factor. A 1/4 prefix is well above 4. A short 7% prefix (72 on 1024) is often only a few times the median.",
    },
    "cp_corr_threshold": {
        "type": "float",
        "default": 0.25,
        "min": 0.05,
        "max": 0.95,
        "label": "Symbol Metric",
        "tooltip": "Normalized cyclic-prefix metric required to keep a symbol.",
    },
    "obw_percent": {
        "type": "float",
        "default": 99.0,
        "min": 50.0,
        "max": 99.9,
        "label": "OBW Percent",
        "tooltip": "Percent of power used for the occupied-bandwidth cross-check.",
    },
    "modulation": {
        "type": "choice",
        "default": "Auto",
        "choices": ["Auto", "BPSK", "QPSK", "16QAM", "64QAM", "256QAM"],
        "label": "Modulation",
        "tooltip": "Constellation used for the bitstream. Auto picks the best Gaussian fit.",
    },
    "max_evm_pct": {
        "type": "float",
        "default": 30.0,
        "min": 1.0,
        "max": 100.0,
        "label": "Max EVM (%)",
        "tooltip": "Bits are written only when the constellation error is at or under this percent.",
    },
    "max_hover_bits": {
        "type": "int",
        "default": 64,
        "min": 8,
        "max": 4096,
        "label": "Max Bits Shown in Tooltip",
        "tooltip": "Maximum number of bits displayed in the hover tooltip. The full string stays in metadata.",
    },
    "debug_plots": {
        "type": "bool",
        "default": False,
        "label": "Debug Plots",
        "tooltip": "Open the CP-sync and carrier plots, plus a constellation, for up to three synced bursts.",
    },
}


_OFDM_LINE_PREFIXES = ("OFDM:", "Bits:", "Hex:")


def _bits_to_hex(bits_str: str) -> str:
    n = len(bits_str)
    if n <= 0:
        return ""
    pad = (4 - (n % 4)) % 4
    padded = bits_str + ("0" * pad)
    return "".join(
        f"{int(padded[i : i + 4], 2):X}" for i in range(0, len(padded), 4)
    )


def _candidate_rects(info):
    t0 = float(info.t_start)
    t1 = float(info.t_end)
    f0 = float(info.f_start)
    f1 = float(info.f_end)
    found = []
    for overlay in info.overlays:
        if overlay._shape_name() != "RECT":
            continue
        if overlay.duration <= 0.0 or overlay.bandwidth <= 0.0:
            continue
        if overlay.t_end < t0 or overlay.t_start > t1:
            continue
        if overlay.f_end < f0 or overlay.f_start > f1:
            continue
        found.append(overlay)
    return found


def _summary_line(sync: dict) -> str:
    nfft = int(sync["nfft"])
    n_sym = int(sync["n_symbols"])
    delta = float(sync["subcarrier_spacing_hz"])
    mod = sync.get("modulation") or ""
    evm = sync.get("evm_pct")
    parts = [f"OFDM: {nfft}-FFT", f"{n_sym} sym", f"Δf {delta:,.1f} Hz"]
    if mod:
        parts.append(str(mod))
    if evm is not None:
        parts.append(f"EVM {float(evm):.1f}%")
    status = str(sync.get("demod_status") or "")
    if status and status != "ok":
        parts.append(status)
    zc_count = int(sync.get("zc_count") or 0)
    if zc_count:
        roots = sync.get("zc_roots") or []
        root_txt = ",".join(str(int(v)) for v in roots[:4])
        parts.append(f"ZC {zc_count}" + (f" ({root_txt})" if root_txt else ""))
    return " | ".join(parts)


def _label(sync: dict) -> str:
    nfft = int(sync["nfft"])
    n_sym = int(sync["n_symbols"])
    mod = sync.get("modulation")
    if sync.get("bits") and mod:
        return f"OFDM {nfft}-FFT {mod} {n_sym}sym"
    return f"OFDM {nfft}-FFT {n_sym}sym"


def _metadata(previous: dict, sync: dict) -> dict:
    meta = copy.deepcopy(previous or {})
    for key in ("bits", "hex", "num_bits"):
        meta.pop(key, None)
    meta.update({
        "ofdm_detected": True,
        "tu_s": float(sync["tu_s"]),
        "tcp_s": float(sync["tcp_s"]),
        "ts_s": float(sync["ts_s"]),
        "cp_ratio": float(sync["cp_ratio"]),
        "n_symbols": int(sync["n_symbols"]),
        "symbol_starts_s": [float(v) for v in sync["symbol_starts_s"]],
        "subcarrier_spacing_hz": float(sync["subcarrier_spacing_hz"]),
        "n_active_carriers": int(sync["n_active_carriers"]),
        "n_span_carriers": int(sync["n_span_carriers"]),
        "null_bins": [int(v) for v in sync["null_bins"]],
        "nfft": int(sync["nfft"]),
        "ncp_nfft": int(sync["ncp_nfft"]),
        "obw_hz": float(sync["obw_hz"]),
        "obw_percent": float(sync.get("obw_percent", meta.get("obw_percent", 0.0)) or 0.0),
        "fc_hz": float(sync["fc_hz"]),
        "cfo_hz": float(sync["cfo_hz"]),
        "cp_corr_peak": float(sync["cp_corr_peak"]),
        "snr_est_db": float(sync["snr_est_db"]),
        "modulation": sync.get("modulation"),
        "evm_pct": None if sync.get("evm_pct") is None else float(sync["evm_pct"]),
        "phase_ref": str(sync.get("phase_ref") or "blind"),
        "phase_ambiguity_deg": float(sync["phase_ambiguity_deg"]),
        "demod_status": str(sync["demod_status"]),
        "zc_count": int(sync.get("zc_count") or 0),
        "zc_roots": [int(v) for v in (sync.get("zc_roots") or [])],
        "zc_symbol_index": [int(v) for v in (sync.get("zc_symbol_index") or [])],
        "zc_corr": float(sync.get("zc_corr") or 0.0),
    })
    bits = sync.get("bits")
    if bits:
        meta["bits"] = str(bits)
        meta["hex"] = _bits_to_hex(str(bits))
        meta["num_bits"] = int(len(bits))
    return meta


def _hover(previous: str, sync: dict, max_hover_bits: int) -> str:
    raw = previous or ""
    kept = [
        line for line in raw.splitlines()
        if not line.strip().startswith(_OFDM_LINE_PREFIXES)
    ]
    # format_hover_bits also strips Bits/Hex. Drop them here so a stale
    # OFDM summary cannot sit above a new one.
    text = "\n".join(kept).strip()
    text = (text + "\n" + _summary_line(sync)).strip() if text else _summary_line(sync)
    bits = sync.get("bits")
    if not bits:
        return text
    return format_hover_bits(text, bits, hex_str=_bits_to_hex(str(bits)), max_hover_bits=max_hover_bits)


def _add_debug(result: PluginResult, index: int, sync: dict) -> None:
    debug = sync.get("debug") or {}
    gamma = debug.get("gamma")
    t_gamma = debug.get("t_gamma")
    if gamma is not None and t_gamma is not None and len(gamma) > 1:
        result.add_plot(
            title=f"B#{index} CP Sync",
            y={"CP metric": np.asarray(gamma, dtype=np.float64)},
            x=np.asarray(t_gamma, dtype=np.float64),
            x_label="Time",
            x_units="s",
            y_label="CP metric",
            primary_mode="TIME",
            regions=list(debug.get("regions") or []),
        )
    freq = debug.get("freq_hz")
    power_db = debug.get("power_db")
    if freq is not None and power_db is not None and len(freq) > 1:
        span = [{
            "x_start": float(debug.get("span_f0", 0.0)),
            "x_end": float(debug.get("span_f1", 0.0)),
            "color": "#00c853",
            "alpha": 0.16,
            "label": "Occupied span",
        }]
        result.add_plot(
            title=f"B#{index} Carriers",
            y={"Carrier power": np.asarray(power_db, dtype=np.float64)},
            x=np.asarray(freq, dtype=np.float64),
            x_label="Frequency",
            x_units="Hz",
            y_label="Power (dB)",
            primary_mode="FREQ",
            regions=span,
        )
    const = debug.get("constellation")
    if const is not None and len(const) > 0:
        mod = debug.get("modulation") or sync.get("modulation") or "QAM"
        evm = debug.get("evm_pct")
        evm_txt = f" EVM {float(evm):.1f}%" if evm is not None else ""
        # The constellation view starts at 1 sample per point, so each
        # equalized resource element is drawn directly.
        points = np.asarray(const)
        if points.size > 20000:
            stride = int(np.ceil(points.size / 20000.0))
            points = points[::stride]
        result.open_constellation(
            points.astype(np.complex64, copy=False),
            fs=1.0,
            title=f"OFDM B#{index} {mod}{evm_txt}",
        )


def _remember(found: list, sync: dict) -> None:
    found.append({
        "t_start": float(sync["t_start"]),
        "t_end": float(sync["t_end"]),
        "f_lo": float(sync["f_lo"]),
        "f_hi": float(sync["f_hi"]),
    })


def _add_burst(result: PluginResult, sync: dict, obw_percent: float, max_hover_bits: int) -> None:
    sync = dict(sync)
    sync["obw_percent"] = obw_percent
    meta = _metadata({}, sync)
    hover = _hover("", sync, max_hover_bits)
    rect = Rect(
        float(sync["t_start"]),
        float(sync["f_lo"]),
        float(sync["t_end"]),
        float(sync["f_hi"]),
        color="#00c853",
        display_str=_label(sync),
        hover_str=hover,
        locked=False,
        metadata=meta,
        iq=sync.get("iq"),
        fs=float(sync["fs"]) if sync.get("fs") is not None else None,
    )
    result.add(rect)


def run(samples: np.ndarray, info) -> PluginResult:
    result = PluginResult()
    params = info.params
    margin_pct = float(np.clip(params.get("search_margin_pct", 15.0), 0.0, 50.0))
    max_hover_bits = max(8, int(params.get("max_hover_bits", 64)))
    debug_plots = bool(params.get("debug_plots", False))
    obw_percent = float(np.clip(params.get("obw_percent", 99.0), 50.0, 99.9))
    sync_params = {
        "min_carriers": int(params.get("min_carriers", 8)),
        "max_fft": int(params.get("max_fft", 8192)),
        "detect_threshold": float(params.get("detect_threshold", 2.5)),
        "cp_corr_threshold": float(params.get("cp_corr_threshold", 0.25)),
        "obw_percent": obw_percent,
        "modulation": str(params.get("modulation", "Auto")),
        "max_evm_pct": float(params.get("max_evm_pct", 30.0)),
    }

    candidates = _candidate_rects(info)
    fs = float(info.sample_rate)
    fc = float(info.center_freq)
    file_dur = float(getattr(info, "file_duration", 0.0) or 0.0)
    nyq_lo = fc - 0.5 * fs
    nyq_hi = fc + 0.5 * fs
    margin = margin_pct / 100.0

    n_sync = 0
    n_bits = 0
    n_debug = 0
    total = len(candidates)
    locked_boxes: list = []

    for index, overlay in enumerate(candidates):
        if info.is_cancelled():
            break
        info.progress(
            int((index / max(1, total)) * 95),
            f"OFDM sync {index + 1}/{total}…",
        )

        t_a = float(overlay.t_start)
        t_b = float(overlay.t_end)
        f_a = float(overlay.f_start)
        f_b = float(overlay.f_end)
        dt = (t_b - t_a) * margin
        df = (f_b - f_a) * margin
        t_read0 = max(0.0, t_a - dt)
        t_read1 = t_b + dt
        if file_dur > 0.0:
            t_read1 = min(file_dur, t_read1)
        f_read0 = max(nyq_lo, f_a - df)
        f_read1 = min(nyq_hi, f_b + df)
        if t_read1 <= t_read0 or f_read1 <= f_read0:
            result.log(f"Rect {index + 1}: search window is empty.")
            continue

        wide = info.extract_iq(t_read0, t_read1)
        if wide is None or len(wide) < 64:
            result.log(f"Rect {index + 1}: could not read IQ for the search window.")
            continue

        want_debug = bool(debug_plots and n_debug < 3)
        sync = synchronize_ofdm(
            wide,
            fs,
            t_read0,
            fc,
            f_read0,
            f_read1,
            params=sync_params,
            cancel=info.is_cancelled,
            want_debug=want_debug,
        )
        if not sync.get("detected"):
            result.log(f"Rect {index + 1}: {sync.get('reason', 'not OFDM')}.")
            continue

        sync["obw_percent"] = obw_percent
        new_meta = _metadata(getattr(overlay, "metadata", {}) or {}, sync)
        hover = _hover(getattr(overlay, "hover_str", "") or "", sync, max_hover_bits)
        points = [
            (float(sync["t_start"]), float(sync["f_lo"])),
            (float(sync["t_end"]), float(sync["f_hi"])),
        ]
        result.update(
            overlay.id,
            points=points,
            iq=sync["iq"],
            fs=float(sync["fs"]),
            metadata=new_meta,
            display_str=_label(sync),
            hover_str=hover,
        )
        _remember(locked_boxes, sync)
        n_sync += 1
        if sync.get("bits"):
            n_bits += 1
        result.log(
            f"Rect {index + 1}: {_label(sync)} | {_summary_line(sync)}"
        )
        if want_debug and sync.get("debug"):
            _add_debug(result, index + 1, sync)
            n_debug += 1

    # Packets the user did not box: scan the active view when it is short
    # enough to read. A long recording stays rectangle-driven.
    n_extra = 0
    scope_samples = int(max(0.0, float(info.t_end) - float(info.t_start)) * fs)
    if not info.is_cancelled() and 256 <= scope_samples <= 1_500_000:
        info.progress(96, "Looking for more OFDM…")
        view = info.extract_iq(float(info.t_start), float(info.t_end))
        if view is not None and len(view) >= 256:
            extra = discover_ofdm_bursts(
                view,
                fs,
                float(info.t_start),
                fc,
                float(info.f_start),
                float(info.f_end),
                params=sync_params,
                cancel=info.is_cancelled,
                skip=locked_boxes,
            )
            for sync in extra:
                if info.is_cancelled():
                    break
                _add_burst(result, sync, obw_percent, max_hover_bits)
                _remember(locked_boxes, sync)
                n_extra += 1
                n_sync += 1
                if sync.get("bits"):
                    n_bits += 1
                result.log(f"Extra burst: {_label(sync)} | {_summary_line(sync)}")

    if n_debug:
        result.set_plot_tab_title("OFDM Debug")

    result.log(
        f"OFDM sync locked {n_sync} burst(s)"
        f" ({n_extra} outside the drawn box); bits on {n_bits}."
    )
    if n_sync == 0 and not info.is_cancelled():
        result.warning(
            "No OFDM cyclic-prefix signature in the selected view.\n\n"
            "Widen the box so it covers the whole burst, or lower the CP lag threshold.",
            title="OFDM Detector",
        )
    info.progress(100, "Done")
    return result
