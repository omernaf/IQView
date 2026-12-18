"""iqview/plugins/builtin/ofdm_detector.py

Built-in IQView Plugin: OFDM Detector & Synchronizer.

Processes every Rect in the active scope in place: estimates useful symbol time (Tu),
cyclic prefix length (including variable-CP patterns such as LTE 160/144 and DJI 80/72),
active subcarrier grid, Nfft, and Zadoff-Chu (ZC) pilot symbols for absolute phase
equalization, then classifies modulation and Gray-demaps bits when EVM passes the gate.
"""

from __future__ import annotations

import copy
from typing import List

import numpy as np

from iqview import PluginResult
from iqview.dsp.ofdm import synchronize_ofdm
from iqview.plugins.format_utils import format_hover_bits

PLUGIN_NAME = "OFDM Detector"
PLUGIN_DESCRIPTION = (
    "Blind CP-OFDM synchronizer, Zadoff-Chu/blind equalizer, and QAM/PSK demodulator "
    "(snaps Rect overlays in place)."
)
PLUGIN_CATEGORY = "Demodulation"
PLUGIN_NEEDS_WIDEBAND_IQ = False

PLUGIN_DOC = """# OFDM Detector

Blindly synchronizes, equalizes, and demodulates every `Rect` overlay in the active scope, resizing each box in place to the fitted OFDM burst bounds.

### Algorithm
1. **Zero-phase FFT DDC**: Widens each box by `search_margin_pct`, mixes to baseband, and extracts with a raised-cosine transition band.
2. **Useful Symbol Time (`Tu`)**: Computes linear lag autocorrelation via FFT, skips the main-lobe sidelobe comb, ranks candidate lags (including symbol-period `Tu + Tcp` demapping) by CP periodicity, and refines `Tu` continuously.
3. **Symbol Grid & Variable CP**: Resamples onto the provisional `Nfft_p` grid, removes fractional CFO from CP correlation phase, estimates `Ts` / `Ncp`, and refines each symbol individually (preserving LTE/DJI variable-CP patterns). Optionally extends time bounds outward for non-CP preambles (`extend_with_energy`).
4. **Carriers, Integer CFO & Numerology**: Extracts per-symbol FFTs with CP backoff, centers integer CFO in the time domain (removing inter-symbol phase walk), detects active carriers and interior nulls, computes Welch OBW, and reports `Nfft = 2^ceil(log2(N_span + 1))`.
5. **Zadoff-Chu (ZC) Equalization / Blind Fallback**: Searches each symbol's local sliding 2nd-difference chirp coherence to detect full-band or sub-band ZC symbols (including punctured DC). When found, ZC symbols provide time-interpolated channel estimation and **absolute phase alignment** (`phase_ref = "zadoff-chu"`, `0°` ambiguity). Otherwise falls back to unwrapped per-carrier M-th-power blind equalization (`phase_ref = "blind"`, `360°/M` global ambiguity).
6. **Per-Symbol Tracking & Demapping**: Runs fast FFT timing-slope alignment + decision-directed CPE/slope tracking and per-carrier DD refinement, classifies modulation via Gaussian-mixture log-likelihood (`BPSK`, `QPSK`, `8PSK`, `16QAM`, `64QAM`, `256QAM`) with automatic **per-symbol (mixed) modulation detection** in `Auto` mode (e.g. `QPSK+16QAM` within one burst), and writes Gray-demapped bits when `EVM <= max_evm_pct`.

### Bit Mapping Conventions
- **Order**: Data symbols sequentially (ZC symbols and interior nulls excluded), carriers from low to high frequency within each symbol. Unknown scattered pilots are demapped as data.
- **Square QAM (`QPSK`, `16QAM`, `64QAM`, `256QAM`)**: I half-bits first, then Q half-bits; each PAM axis Gray-coded MSB first with levels in ascending order.
- **BPSK**: Sign of I (`-` → `0`, `+` → `1`).
- **8PSK**: 3-bit Gray code on phase index `round(angle * 8 / 2π) mod 8`.

### Debug Plots
When **Debug Plots** is enabled, opens an **OFDM Debug** tab (for up to the first 3 synced boxes) containing:
- `B#n Lag Corr` — normalized lag autocorrelation vs. lag (µs)
- `B#n CP Sync` — CP metric `Γ[n]` and `|y|` with shaded CP (orange), useful symbols (blue), ZC symbols (magenta), and energy-extended preambles (grey)
- `B#n Carriers` — mean carrier power (dB) with active span (green), nulls (red), and ZC sub-band (magenta)
- `B#n ZC / Sym` — per-symbol ZC coherence, CP peak `Γ`, and EVM (%)
- Plus native Constellation scatter tab(s) for equalized data REs and raw ZC symbols.
"""

PLUGIN_PARAMS = {
    "search_margin_pct": {
        "type": "float",
        "default": 10.0,
        "min": 0.0,
        "max": 50.0,
        "label": "Search Margin (%)",
        "tooltip": "Extra time and frequency margin read around each Rect on every side.",
    },
    "min_carriers": {
        "type": "int",
        "default": 16,
        "min": 4,
        "max": 256,
        "label": "Min Carriers",
        "tooltip": "Lower bound for the useful-symbol lag search (rules out short preamble echoes).",
    },
    "max_fft": {
        "type": "int",
        "default": 8192,
        "min": 32,
        "max": 65536,
        "label": "Max FFT",
        "tooltip": "Upper bound for the useful-symbol lag search.",
    },
    "detect_threshold": {
        "type": "float",
        "default": 3.0,
        "min": 1.5,
        "max": 40.0,
        "label": "CP Lag Threshold",
        "tooltip": "Minimum autocorrelation peak / median ratio. Lower to ~2.5 for short 7% CPs.",
    },
    "cp_corr_threshold": {
        "type": "float",
        "default": 0.30,
        "min": 0.05,
        "max": 0.95,
        "label": "CP Corr Threshold",
        "tooltip": "Minimum normalized CP metric Γ required to count a valid OFDM symbol.",
    },
    "extend_with_energy": {
        "type": "bool",
        "default": True,
        "label": "Extend Bounds with Energy",
        "tooltip": "Extend Rect time bounds outward to include non-CP preambles (e.g. Wi-Fi STF).",
    },
    "obw_percent": {
        "type": "float",
        "default": 99.0,
        "min": 50.0,
        "max": 99.9,
        "label": "OBW Percent (%)",
        "tooltip": "Occupied bandwidth percentage reported via Welch PSD.",
    },
    "zc_search": {
        "type": "bool",
        "default": True,
        "label": "Search Zadoff-Chu Symbols",
        "tooltip": "Detect full-band or sub-band Zadoff-Chu symbols for absolute phase & channel estimation.",
    },
    "zc_coherence": {
        "type": "float",
        "default": 0.70,
        "min": 0.30,
        "max": 0.99,
        "label": "ZC Coherence Threshold",
        "tooltip": "Minimum local 2nd-difference chirp coherence to flag a Zadoff-Chu segment.",
    },
    "modulation": {
        "type": "choice",
        "default": "Auto",
        "choices": ["Auto", "BPSK", "QPSK", "8PSK", "16QAM", "64QAM", "256QAM"],
        "label": "Modulation",
        "tooltip": "Auto classifies via Gaussian-mixture log-likelihood, or force a specific constellation.",
    },
    "max_evm_pct": {
        "type": "float",
        "default": 30.0,
        "min": 1.0,
        "max": 100.0,
        "label": "Max EVM (%)",
        "tooltip": "Write demodulated bits only when EVM is at or below this threshold.",
    },
    "max_hover_bits": {
        "type": "int",
        "default": 64,
        "min": 8,
        "max": 4096,
        "label": "Max Hover Bits",
        "tooltip": "Maximum number of bits shown in the overlay hover tooltip (full string stays in metadata).",
    },
    "debug_plots": {
        "type": "bool",
        "default": False,
        "label": "Debug Plots",
        "tooltip": "Open OFDM Debug plots (Lag Corr, CP Sync, Carriers, ZC/Sym) and Constellation scatter for up to 3 bursts.",
    },
}

_OFDM_LINE_PREFIXES = ("OFDM:", "Bits:", "Hex:")


def _bits_to_hex(bits_str: str) -> str:
    n = len(bits_str)
    if n <= 0:
        return ""
    pad = (4 - (n % 4)) % 4
    padded = bits_str + ("0" * pad)
    return "".join(f"{int(padded[i : i + 4], 2):X}" for i in range(0, len(padded), 4))


def _candidate_rects(info) -> List:
    t0, t1 = float(info.t_start), float(info.t_end)
    f0, f1 = float(info.f_start), float(info.f_end)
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


def _fmt_df(delta_hz: float) -> str:
    if abs(delta_hz) >= 1e3:
        return f"{delta_hz / 1e3:.1f}k"
    return f"{delta_hz:.1f}Hz"


def _label(sync: dict) -> str:
    nfft = int(sync["nfft"])
    ncp = int(sync["ncp_nfft"])
    df_str = _fmt_df(float(sync["subcarrier_spacing_hz"]))
    n_sym = int(sync["n_symbols"])
    parts = [f"OFDM {nfft}/{ncp}", f"Δf={df_str}", f"{n_sym}sym"]
    mod = sync.get("modulation")
    if mod:
        parts.append(str(mod))
    zc_syms = sync.get("zc_symbols") or []
    if zc_syms:
        roots = ",".join(str(int(z["u"])) for z in zc_syms[:4])
        parts.append(f"ZC(u={roots})")
    return " ".join(parts)


def _summary_line(sync: dict) -> str:
    nfft = int(sync["nfft"])
    ncp = int(sync["ncp_nfft"])
    n_sym = int(sync["n_symbols"])
    delta = float(sync["subcarrier_spacing_hz"])
    parts = [f"OFDM: {nfft}/{ncp}", f"{n_sym} sym", f"Δf {delta:,.1f} Hz"]
    mod = sync.get("modulation")
    if mod:
        sym_mods = [m for m in (sync.get("symbol_modulations") or []) if m and m != "ZC"]
        if "+" in str(mod) and sym_mods:
            counts = {}
            for m in sym_mods:
                counts[m] = counts.get(m, 0) + 1
            detail = ", ".join(f"{cnt}×{m}" for m, cnt in counts.items())
            parts.append(f"{mod} ({detail})")
        else:
            parts.append(str(mod))
    evm = sync.get("evm_pct")
    if evm is not None:
        parts.append(f"EVM {float(evm):.1f}%")
    mer = sync.get("mer_db")
    if mer is not None:
        parts.append(f"MER {float(mer):.1f} dB")
    status = str(sync.get("demod_status") or "")
    if status and status != "ok":
        parts.append(status)
    zc_syms = sync.get("zc_symbols") or []
    if zc_syms:
        roots = ",".join(str(int(z["u"])) for z in zc_syms[:4])
        parts.append(f"ZC({roots})")
    return " | ".join(parts)


def _metadata(previous: dict, sync: dict) -> dict:
    meta = copy.deepcopy(previous or {})
    for key in ("bits", "hex", "num_bits"):
        meta.pop(key, None)

    meta.update({
        "ofdm_detected": True,
        "tu_us": round(float(sync["tu_us"]), 4),
        "tcp_us": round(float(sync["tcp_us"]), 4),
        "ts_us": round(float(sync["ts_us"]), 4),
        "cp_ratio": round(float(sync["cp_ratio"]), 5),
        "cp_pattern": str(sync["cp_pattern"]),
        "subcarrier_spacing_hz": round(float(sync["subcarrier_spacing_hz"]), 3),
        "nfft": int(sync["nfft"]),
        "ncp_nfft": int(sync["ncp_nfft"]),
        "fs_nominal_hz": round(float(sync["fs_nominal_hz"]), 2),
        "n_symbols": int(sync["n_symbols"]),
        "n_data_symbols": int(sync["n_data_symbols"]),
        "n_active_carriers": int(sync["n_active_carriers"]),
        "n_span_carriers": int(sync["n_span_carriers"]),
        "null_carriers": [int(b) for b in sync["null_carriers"]],
        "obw_hz": round(float(sync["obw_hz"]), 2),
        "fc_hz": round(float(sync["fc_hz"]), 2),
        "cfo_frac_hz": round(float(sync["cfo_frac_hz"]), 3),
        "cfo_int_carriers": int(sync["cfo_int_carriers"]),
        "cp_corr_peak": round(float(sync["cp_corr_peak"]), 4),
        "snr_est_db": round(float(sync["snr_est_db"]), 2),
        "zc_symbols": copy.deepcopy(sync.get("zc_symbols") or []),
        "phase_ref": str(sync["phase_ref"]),
        "phase_ambiguity_deg": float(sync["phase_ambiguity_deg"]),
        "modulation": sync.get("modulation"),
        "symbol_modulations": list(sync.get("symbol_modulations") or []),
        "evm_pct": None if sync.get("evm_pct") is None else round(float(sync["evm_pct"]), 2),
        "mer_db": None if sync.get("mer_db") is None else round(float(sync["mer_db"]), 2),
        "demod_status": str(sync["demod_status"]),
        "bits_per_symbol_row": int(sync.get("bits_per_symbol_row") or 0),
        "symbol_bits_per_row": list(sync.get("symbol_bits_per_row") or []),
    })

    bits = sync.get("bits")
    if bits:
        bits_s = str(bits)
        meta["bits"] = bits_s
        meta["hex"] = _bits_to_hex(bits_s)
        meta["num_bits"] = int(len(bits_s))
    return meta


def _hover(previous: str, sync: dict, max_hover_bits: int) -> str:
    raw = previous or ""
    kept = [
        line for line in raw.splitlines()
        if not line.strip().startswith(_OFDM_LINE_PREFIXES)
    ]
    base = "\n".join(kept).strip()
    summary = _summary_line(sync)
    text = (base + "\n" + summary).strip() if base else summary
    bits = sync.get("bits")
    if not bits:
        return text
    return format_hover_bits(text, str(bits), hex_str=_bits_to_hex(str(bits)), max_hover_bits=max_hover_bits)


def _add_debug_plots(result: PluginResult, box_idx: int, sync: dict) -> None:
    debug = sync.get("debug") or {}

    # 1. B#n Lag Corr
    lag_us = debug.get("lag_us")
    rho = debug.get("rho")
    if lag_us is not None and rho is not None and len(lag_us) > 1:
        tu_us = float(debug.get("tu_us", 0.0))
        res_us = max(float(debug.get("tu_res_us", 0.1)), tu_us * 0.005)
        result.add_plot(
            title=f"B#{box_idx} Lag Corr",
            y={"ρ(L)": np.asarray(rho, dtype=np.float64)},
            x=np.asarray(lag_us, dtype=np.float64),
            x_label="Lag",
            x_units="µs",
            y_label="Normalized Autocorrelation",
            primary_mode="TIME",
            regions=[{
                "x_start": tu_us - res_us,
                "x_end": tu_us + res_us,
                "color": "#00c853",
                "alpha": 0.25,
                "label": f"Tu={tu_us:.2f} µs",
            }],
        )

    # 2. B#n CP Sync
    t_gamma_ms = debug.get("t_gamma_ms")
    gamma = debug.get("gamma")
    if t_gamma_ms is not None and gamma is not None and len(gamma) > 1:
        y_traces = {"Γ[n] (CP Metric)": np.asarray(gamma, dtype=np.float64)}
        ymag = debug.get("ymag_norm")
        if ymag is not None and len(ymag) == len(gamma):
            y_traces["|y| (norm)"] = np.asarray(ymag, dtype=np.float64)
        result.add_plot(
            title=f"B#{box_idx} CP Sync",
            y=y_traces,
            x=np.asarray(t_gamma_ms, dtype=np.float64),
            x_label="Time",
            x_units="ms",
            y_label="Metric / Norm Mag",
            primary_mode="TIME",
            regions=list(debug.get("cp_regions") or []),
        )

    # 3. B#n Carriers
    freq_khz = debug.get("freq_khz")
    power_db = debug.get("power_db")
    if freq_khz is not None and power_db is not None and len(freq_khz) > 1:
        result.add_plot(
            title=f"B#{box_idx} Carriers",
            y={"Carrier Power": np.asarray(power_db, dtype=np.float64)},
            x=np.asarray(freq_khz, dtype=np.float64),
            x_label="Freq Offset",
            x_units="kHz",
            y_label="Power (dB)",
            primary_mode="FREQ",
            regions=list(debug.get("carrier_regions") or []),
        )

    # 4. B#n ZC / Sym
    sym_idx = debug.get("sym_idx")
    if sym_idx is not None and len(sym_idx) >= 2:
        sym_traces = {}
        if debug.get("sym_zc_cohs") is not None:
            sym_traces["ZC Coherence"] = np.asarray(debug["sym_zc_cohs"], dtype=np.float64)
        if debug.get("sym_gamma") is not None:
            sym_traces["Γ Peak"] = np.asarray(debug["sym_gamma"], dtype=np.float64)
        if debug.get("sym_evms") is not None:
            evms = np.asarray(debug["sym_evms"], dtype=np.float64)
            # Scale EVM (%) to [0, 1] for shared plot readability (100% -> 1.0)
            sym_traces["EVM / 100"] = np.where(np.isfinite(evms), evms / 100.0, np.nan)
        result.add_plot(
            title=f"B#{box_idx} ZC / Sym",
            y=sym_traces,
            x=np.asarray(sym_idx, dtype=np.float64),
            x_label="Symbol Index",
            x_units="",
            y_label="Coherence / Γ / EVM÷100",
            primary_mode="TIME",
        )

    # 5. Native Constellation Scatter(s) — split per modulation group on mixed-modulation bursts
    const_groups = debug.get("constellation_groups") or []
    if len(const_groups) > 1:
        for grp in const_groups:
            pts = np.asarray(grp.get("samples"))
            if pts.size == 0:
                continue
            if pts.size > 20000:
                stride = int(np.ceil(pts.size / 20000.0))
                pts = pts[::stride]
            g_mod = grp.get("modulation") or "QAM"
            g_cnt = int(grp.get("n_symbols") or 0)
            g_evm = grp.get("evm_pct")
            evm_txt = f" EVM {float(g_evm):.1f}%" if g_evm is not None else ""
            result.open_constellation(
                pts.astype(np.complex64, copy=False),
                fs=1.0,
                title=f"OFDM B#{box_idx} {g_mod} ({g_cnt}sym){evm_txt}",
            )
    else:
        const = debug.get("constellation")
        if const is not None and len(const) > 0:
            mod = debug.get("modulation") or sync.get("modulation") or "QAM"
            evm = debug.get("evm_pct")
            evm_txt = f" EVM {float(evm):.1f}%" if evm is not None else ""
            pts = np.asarray(const)
            if pts.size > 20000:
                stride = int(np.ceil(pts.size / 20000.0))
                pts = pts[::stride]
            result.open_constellation(
                pts.astype(np.complex64, copy=False),
                fs=1.0,
                title=f"OFDM B#{box_idx} {mod}{evm_txt}",
            )

    zc_raw = debug.get("zc_raw_constellation")
    if zc_raw is not None and len(zc_raw) > 0:
        result.open_constellation(
            np.asarray(zc_raw, dtype=np.complex64),
            fs=1.0,
            title=f"OFDM B#{box_idx} Raw ZC Symbol",
        )


def run(samples: np.ndarray, info) -> PluginResult:
    result = PluginResult()
    params = info.params
    margin_pct = float(np.clip(params.get("search_margin_pct", 10.0), 0.0, 50.0))
    max_hover_bits = max(8, int(params.get("max_hover_bits", 64)))
    debug_plots = bool(params.get("debug_plots", False))

    sync_params = {
        "min_carriers": int(params.get("min_carriers", 16)),
        "max_fft": int(params.get("max_fft", 8192)),
        "detect_threshold": float(params.get("detect_threshold", 3.0)),
        "cp_corr_threshold": float(params.get("cp_corr_threshold", 0.30)),
        "extend_with_energy": bool(params.get("extend_with_energy", True)),
        "obw_percent": float(np.clip(params.get("obw_percent", 99.0), 50.0, 99.9)),
        "zc_search": bool(params.get("zc_search", True)),
        "zc_coherence": float(np.clip(params.get("zc_coherence", 0.70), 0.30, 0.99)),
        "modulation": str(params.get("modulation", "Auto")),
        "max_evm_pct": float(params.get("max_evm_pct", 30.0)),
    }

    candidates = _candidate_rects(info)
    if not candidates:
        result.warning(
            "No Rect overlays found in the active scope.\n\n"
            "Draw a rectangle around each suspect OFDM burst (or run a burst detector first) and re-run.",
            title="OFDM Detector",
        )
        return result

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

    for index, overlay in enumerate(candidates):
        if info.is_cancelled():
            break
        info.progress(
            int((index / max(1, total)) * 95),
            f"OFDM sync {index + 1}/{total}…",
        )

        t_a, t_b = float(overlay.t_start), float(overlay.t_end)
        f_a, f_b = float(overlay.f_start), float(overlay.f_end)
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
            result.log(f"Rect {index + 1}: could not extract IQ for search window.")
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
        n_sync += 1
        if sync.get("bits"):
            n_bits += 1
        result.log(f"Rect {index + 1}: {_label(sync)} | {_summary_line(sync)}")

        if want_debug and sync.get("debug"):
            _add_debug_plots(result, index + 1, sync)
            n_debug += 1

    if n_debug:
        result.set_plot_tab_title("OFDM Debug")

    result.log(f"OFDM Detector: synced {n_sync}/{total} Rect(s); demodulated bits on {n_bits}.")
    if n_sync == 0 and not info.is_cancelled():
        result.warning(
            "No OFDM cyclic-prefix signature found in the selected Rect(s).\n\n"
            "Ensure each box spans the burst, or lower CP Lag Threshold for short CPs.",
            title="OFDM Detector",
        )
    if not info.is_cancelled():
        info.progress(100, "Done")
    return result
