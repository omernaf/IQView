"""iqview/plugins/builtin/fsk_demodulator.py

Built-in IQView Plugin: FSK Demodulator.

Operates on existing `Rect` overlays in `info.overlays` (using cached `o.iq`
from upstream detectors or lazily extracting from file via `o.get_samples(info)`).
Performs FM discrimination, automatic CFO removal, symbol rate & clock recovery,
and bit slicing, annotating each overlay's `metadata`, `hover_str`, and `display_str`.
"""

from __future__ import annotations

import copy
import numpy as np
from scipy import fft as sp_fft
from scipy import signal as sp_signal

from iqview import PluginResult


PLUGIN_NAME              = "FSK Demodulator"
PLUGIN_DESCRIPTION       = (
    "Demodulates 2-FSK / GFSK bursts inside Rect overlays, recovering CFO, "
    "frequency deviation, baud rate, and bit/hex sequences."
)
PLUGIN_CATEGORY          = "Demodulation"
PLUGIN_NEEDS_WIDEBAND_IQ = False

PLUGIN_DOC = """# FSK Demodulator

Demodulates 2-FSK and GFSK bursts inside existing `Rect` overlays in the active scope. Uses the zero-copy baseband IQ cached on each overlay (`o.iq`, `o.fs`) by an upstream detector, or lazily extracts baseband IQ from the recording via `o.get_samples(samples, info)`.

### Algorithm & Operation

1. **Edge Trimming**: Optionally trims low-energy leading/trailing guard samples so noise ramps do not corrupt symbol clock recovery or add spurious edge bits.
2. **FM Quadrature Discriminator**: Computes instantaneous frequency in Hz via conjugate delay-multiply `f_inst[n] = arg(x[n] * conj(x[n-1])) * fs / (2 * pi)`.
3. **Automatic CFO & Deviation Estimation**: Estimates Carrier Frequency Offset (CFO) from the midpoint between the upper (mark) and lower (space) frequency percentiles, centers the discriminator waveform, and measures peak frequency deviation `±Δf` (Hz).
4. **Baud Rate & Symbol Clock Recovery**: When `baud_rate = 0` (Auto), estimates the symbol rate from zero-crossing intervals and spectral timing tone analysis, then finds the optimal sampling phase that maximizes symbol eye opening.
5. **Bit Slicing & Hex Decoding**: Slices symbols into binary (`0`/`1`) and hexadecimal strings, annotating each overlay's tooltip and `metadata["bits"]` / `metadata["hex"]`.
"""


PLUGIN_PARAMS = {
    "baud_rate": {
        "type": "float",
        "default": 0.0,
        "label": "Baud Rate (sym/s, 0 = Auto)",
        "tooltip": (
            "Symbol rate in baud (symbols/sec). Set to 0 to automatically "
            "estimate baud rate from symbol transitions."
        ),
    },
    "invert_bits": {
        "type": "bool",
        "default": False,
        "label": "Invert Bit Polarity (0 ↔ 1)",
        "tooltip": "When enabled, negative frequency deviation maps to 1 and positive to 0.",
    },
    "trim_edges": {
        "type": "bool",
        "default": True,
        "label": "Trim Noise Edges",
        "tooltip": "Automatically trim low-energy leading/trailing edge samples before bit slicing.",
    },
    "max_hover_bits": {
        "type": "int",
        "default": 64,
        "label": "Max Bits Shown in Tooltip",
        "tooltip": "Maximum number of bits displayed directly in the hover tooltip (full bits stored in metadata).",
    },
    "debug_plots": {
        "type": "bool",
        "default": False,
        "label": "Debug Plots (FM Discriminator & Bits)",
        "tooltip": "Open a plot tab showing the FM discriminator waveform and sliced bit regions for up to 5 bursts.",
    },
}


def _trim_active_span(iq: np.ndarray) -> tuple[np.ndarray, int]:
    """Trim leading/trailing low-energy noise/ramp samples; return (trimmed_iq, start_offset)."""
    n = len(iq)
    if n < 16:
        return iq, 0
    mag2 = (iq.real.astype(np.float64) ** 2) + (iq.imag.astype(np.float64) ** 2)
    win = max(1, min(16, n // 8))
    if win > 1:
        k = np.ones(win, dtype=np.float64) / float(win)
        env = np.convolve(mag2, k, mode="same")
    else:
        env = mag2

    env_max = float(np.max(env))
    if env_max <= 1e-20:
        return iq, 0

    # Estimate burst plateau power from samples in the upper half of the smoothed envelope
    # (works for any duty cycle, including <25% bursts where p75 sits in the noise floor).
    hi_samples = env[env >= 0.5 * env_max]
    burst_ref = float(np.median(hi_samples)) if len(hi_samples) > 0 else env_max
    noise_ref = float(np.percentile(env, 10.0))

    if burst_ref > 2.5 * max(noise_ref, 1e-30):
        thresh = max(0.25 * burst_ref, noise_ref + 0.25 * (burst_ref - noise_ref))
    else:
        thresh = 0.20 * burst_ref

    mask = env >= thresh
    active_idx = np.where(mask)[0]
    if len(active_idx) < 8:
        return iq, 0

    # Group contiguous active runs (bridging small gaps <= max(4, win)) and keep the
    # highest-energy run so isolated noise blips in padded margins do not widen the span.
    gap_bridge = max(4, win)
    breaks = np.where(np.diff(active_idx) > gap_bridge)[0]
    starts = np.concatenate(([active_idx[0]], active_idx[breaks + 1]))
    ends = np.concatenate((active_idx[breaks] + 1, [active_idx[-1] + 1]))

    best_s0, best_s1 = int(starts[0]), int(ends[0])
    best_energy = -1.0
    for rs, re in zip(starts, ends):
        if (re - rs) < 8:
            continue
        e = float(np.sum(env[rs:re]))
        if e > best_energy:
            best_energy = e
            best_s0, best_s1 = int(rs), int(re)

    if best_energy < 0.0 or (best_s1 - best_s0) < 8:
        return iq, 0
    return iq[best_s0:best_s1], best_s0


def _estimate_baud_rate(f_demod: np.ndarray, fs: float) -> float:
    """
    Auto-estimate symbol baud rate from the cyclostationary transition envelope
    |diff(f_demod)| and zero-crossing run lengths.
    """
    n = len(f_demod)
    if n < 12 or fs <= 0:
        return max(100.0, fs / 8.0)

    # 1. Multi-scale cyclostationary tone of |df/dt|
    # Search octave block-averaged scales so effective sps falls in [2.1, 32]
    # and high-frequency FM discriminator noise is suppressed on wide channels (sps > 64).
    best_score = -1.0
    baud_fft = fs / 4.0
    best_m = 1

    for m in (1, 4, 16, 64, 256):
        n_m = n // m
        if n_m < 16:
            break
        if m == 1:
            # Mild zero-phase smoothing suppresses raw discriminator noise spikes at moderate SNR
            if n >= 5:
                k3 = np.array([0.25, 0.5, 0.25], dtype=np.float64)
                f_m = np.convolve(f_demod, k3, mode="same")
            else:
                f_m = f_demod
        else:
            f_m = f_demod[: n_m * m].reshape(n_m, m).mean(axis=1)
        fs_m = fs / m

        df = np.abs(np.diff(f_m))
        max_seg = 65536
        df_seg = df[:max_seg]
        df_seg = df_seg - np.mean(df_seg)
        nfft = max(256, min(max_seg * 2, 1 << int(np.ceil(np.log2(max(1, len(df_seg)) * 4)))))
        win = np.hanning(len(df_seg))
        spec = np.abs(sp_fft.rfft(df_seg * win, n=nfft))
        freqs = sp_fft.rfftfreq(nfft, d=1.0 / fs_m)

        f_min = max(fs_m / max(len(df_seg) * 0.5, 4.0), 3.0 * fs_m / nfft, fs_m / 32.0)
        f_max = fs_m / 2.1
        valid = (freqs >= f_min) & (freqs <= f_max)
        if not np.any(valid):
            continue
        sub_spec = spec[valid]
        sub_freqs = freqs[valid]
        med = float(np.median(sub_spec))
        if med <= 1e-20:
            continue
        peak_idx = int(np.argmax(sub_spec))
        score = float(sub_spec[peak_idx]) / med
        if score > best_score:
            best_score = score
            baud_fft = float(sub_freqs[peak_idx])
            best_m = m

    # 2. Zero-crossing interval check at the winning scale to avoid harmonic lock
    n_ref = n // best_m
    f_ref = f_demod if best_m == 1 else f_demod[: n_ref * best_m].reshape(n_ref, best_m).mean(axis=1)
    fs_ref = fs / best_m
    signs = f_ref >= 0.0
    zc = np.where(signs[1:] != signs[:-1])[0]
    if len(zc) >= 3:
        intervals = np.diff(zc).astype(np.float64)
        # Filter out 1-sample noise glitches when estimating symbol period
        long_intervals = intervals[intervals >= 2.0]
        if len(long_intervals) >= 3:
            # Minimum symbol duration is around the 25th percentile of zero-crossing intervals
            t_sym_samples = float(np.percentile(long_intervals, 25.0))
            if t_sym_samples >= 2.0:
                baud_zc = fs_ref / t_sym_samples
                # If FFT picked 2x harmonic of zero-crossing baud, prefer fundamental
                if 1.75 * baud_zc <= baud_fft <= 2.25 * baud_zc:
                    return float(np.clip(baud_zc, max(1.0, fs / 4096.0), fs / 2.0))

    return float(np.clip(baud_fft, max(1.0, fs / 4096.0), fs / 2.0))


def _estimate_cfo_and_fdev(
    core: np.ndarray,
    fs: float,
    *,
    return_bimodal: bool = False,
):
    """
    Estimate CFO and frequency deviation using outlier-trimmed 1D 2-means clustering
    with Ashman's D unimodality guard so >85% unbalanced and constant-tone bursts
    do not collapse `cfo_hz` onto the majority tone.
    """
    p1, p99 = np.percentile(core, [1.0, 99.0])
    clipped = core[(core >= p1) & (core <= p99)]
    if len(clipped) < 4:
        clipped = core

    c_lo = float(np.percentile(clipped, 2.0))
    c_hi = float(np.percentile(clipped, 98.0))
    span = c_hi - c_lo

    # Noiseless / ultra-high-SNR constant tone (e.g. all-1s or all-0s)
    if span < max(1.0, 1e-4 * fs):
        res = (0.0, max(1.0, abs(float(np.median(clipped)))))
        return (*res, False) if return_bimodal else res

    for _ in range(8):
        mid = 0.5 * (c_lo + c_hi)
        lo_vals = clipped[clipped <= mid]
        hi_vals = clipped[clipped > mid]
        if len(lo_vals) == 0 or len(hi_vals) == 0:
            res = (0.0, max(1.0, abs(float(np.median(clipped)))))
            return (*res, False) if return_bimodal else res
        new_lo = float(np.median(lo_vals))
        new_hi = float(np.median(hi_vals))
        if abs(new_lo - c_lo) < 1e-6 and abs(new_hi - c_hi) < 1e-6:
            c_lo, c_hi = new_lo, new_hi
            break
        c_lo, c_hi = new_lo, new_hi

    mid = 0.5 * (c_lo + c_hi)
    lo_vals = clipped[clipped <= mid]
    hi_vals = clipped[clipped > mid]
    std_lo = float(np.std(lo_vals)) if len(lo_vals) > 1 else 0.0
    std_hi = float(np.std(hi_vals)) if len(hi_vals) > 1 else 0.0
    denom = float(np.hypot(std_lo, std_hi))
    ashman_d = (np.sqrt(2.0) * (c_hi - c_lo) / denom) if denom > 1e-9 else float("inf")
    is_bimodal = bool(ashman_d >= 2.85)
    if not is_bimodal and abs(mid) > 0.5 * (c_hi - c_lo):
        # Unimodal shifted tone (all-1s or all-0s in noise): preserve 0 Hz discriminator center
        res = (0.0, max(1.0, abs(float(np.median(clipped)))))
        return (*res, False) if return_bimodal else res

    res = (0.5 * (c_lo + c_hi), max(1.0, 0.5 * (c_hi - c_lo)))
    return (*res, is_bimodal) if return_bimodal else res


def _demodulate_fsk_burst(
    iq: np.ndarray,
    fs: float,
    target_baud: float = 0.0,
    invert_bits: bool = False,
    trim_edges: bool = True,
):
    """
    Demodulate a single complex baseband FSK burst.

    Returns
    -------
    dict with keys:
      bits: np.ndarray of uint8 (0/1)
      bits_str: str
      hex_str: str
      baud_rate: float
      f_dev_hz: float
      cfo_hz: float
      f_demod: np.ndarray (centered FM discriminator trace in Hz)
      sample_times_s: np.ndarray (symbol sampling instants relative to trimmed start)
      trim_offset: int
    """
    if trim_edges:
        work_iq, trim_offset = _trim_active_span(iq)
    else:
        work_iq, trim_offset = iq, 0

    if len(work_iq) < 6 or fs <= 0:
        return None

    # Instantaneous frequency via complex conjugate product: x[n] * conj(x[n-1]).
    # Pre-center the complex phase difference by its circular mean BEFORE np.angle()
    # so |CFO| + f_dev > fs/2 never wraps across ±pi (which would invert mark/space).
    prod = (work_iq[1:].astype(np.complex128) * np.conj(work_iq[:-1].astype(np.complex128)))
    core_lo = max(1, len(prod) // 10)
    core_hi = max(2, len(prod) - len(prod) // 10)
    prod_core = prod[core_lo:core_hi] if (core_hi - core_lo) >= 4 else prod

    mean_vec = complex(np.mean(prod_core))
    theta_coarse = float(np.angle(mean_vec)) if abs(mean_vec) > 1e-30 else 0.0
    cfo_coarse = theta_coarse * (fs / (2.0 * np.pi))

    prod_rot_core = prod_core * np.exp(-1j * theta_coarse)
    f_rot_core = np.angle(prod_rot_core).astype(np.float64) * (fs / (2.0 * np.pi))
    cfo_resid, f_dev_rot, is_bimodal = _estimate_cfo_and_fdev(
        f_rot_core, fs, return_bimodal=True
    )

    if is_bimodal:
        # Combine coarse circular CFO + fine 2-means residual wrapped into (-fs/2, +fs/2],
        # then derotate `prod` directly to 0 Hz BEFORE np.angle() for full ±fs/2 headroom.
        cfo_hz = ((cfo_coarse + cfo_resid + 0.5 * fs) % fs) - 0.5 * fs
        f_dev_hz = f_dev_rot
        theta_cfo = 2.0 * np.pi * (cfo_hz / fs)
        f_demod = np.angle(prod * np.exp(-1j * theta_cfo)).astype(np.float64) * (fs / (2.0 * np.pi))
    else:
        # Unimodal constant tone (e.g. all-1s or all-0s): keep 0 Hz discriminator center
        f_inst = np.angle(prod).astype(np.float64) * (fs / (2.0 * np.pi))
        core = f_inst[core_lo:core_hi] if (core_hi - core_lo) >= 4 else f_inst
        cfo_hz, f_dev_hz = _estimate_cfo_and_fdev(core, fs)
        f_demod = f_inst - cfo_hz

    if invert_bits:
        f_demod = -f_demod

    requested_baud = float(target_baud) if target_baud > 0 else _estimate_baud_rate(f_demod, fs)
    raw_sps = fs / max(requested_baud, 1e-3)
    if raw_sps < 1.5:
        sps = 1.5
        baud_rate = fs / sps
        baud_clamped = True
    else:
        sps = raw_sps
        baud_rate = requested_baud
        baud_clamped = False

    # Matched / moving-average filter of ~0.75 symbol period
    filt_len = max(1, int(round(0.75 * sps)))
    if filt_len > 1 and filt_len < len(f_demod):
        kernel = np.ones(filt_len, dtype=np.float64) / float(filt_len)
        f_filt = np.convolve(f_demod, kernel, mode="same")
    else:
        f_filt = f_demod

    # Symbol clock recovery: search full fractional sampling phase tau in [0, sps)
    # that maximizes the mean absolute eye opening
    idx_grid = np.arange(len(f_filt), dtype=np.float64)
    n_phases = 32
    best_tau = 0.5 * sps
    best_eye = -1.0

    for tau in np.linspace(0.0, sps, n_phases, endpoint=False):
        sample_pos = np.arange(tau, len(f_filt), sps)
        if len(sample_pos) < 1:
            continue
        vals = np.interp(sample_pos, idx_grid, f_filt)
        score = float(np.mean(np.abs(vals)))
        if score > best_eye:
            best_eye = score
            best_tau = float(tau)

    sample_pos = np.arange(best_tau, len(f_filt), sps)
    if len(sample_pos) == 0:
        sample_pos = np.array([0.5 * len(f_filt)], dtype=np.float64)

    sym_vals = np.interp(sample_pos, idx_grid, f_filt)
    bits = (sym_vals >= 0.0).astype(np.uint8)
    bits_str = "".join("1" if b else "0" for b in bits)

    # Convert bits to padded hex string
    if len(bits) > 0:
        pad = (4 - (len(bits) % 4)) % 4
        padded_bits = bits_str + ("0" * pad)
        hex_digits = [
            f"{int(padded_bits[i : i + 4], 2):X}"
            for i in range(0, len(padded_bits), 4)
        ]
        hex_str = "".join(hex_digits)
    else:
        hex_str = ""

    return {
        "bits": bits,
        "bits_str": bits_str,
        "hex_str": hex_str,
        "baud_rate": baud_rate,
        "requested_baud": requested_baud,
        "baud_clamped": baud_clamped,
        "sps": sps,
        "f_dev_hz": f_dev_hz,
        "cfo_hz": cfo_hz,
        "f_demod": f_filt,
        "sample_pos": sample_pos,
        "trim_offset": trim_offset,
    }


def run(samples: np.ndarray, info) -> PluginResult:
    result = PluginResult()

    params = info.params
    target_baud    = float(params.get("baud_rate", 0.0))
    invert_bits    = bool(params.get("invert_bits", False))
    trim_edges     = bool(params.get("trim_edges", True))
    max_hover_bits = max(8, int(params.get("max_hover_bits", 64)))
    debug_plots    = bool(params.get("debug_plots", False))

    t_start_scope = float(info.t_start)
    t_end_scope   = float(info.t_end)
    f_start_scope = float(info.f_start)
    f_end_scope   = float(info.f_end)

    candidates = []
    for o in info.overlays:
        sh = o.shape.value if hasattr(o.shape, "value") else str(o.shape)
        if sh != "RECT":
            continue
        if o.t_end < t_start_scope or o.t_start > t_end_scope:
            continue
        if o.f_end < f_start_scope or o.f_start > f_end_scope:
            continue
        candidates.append(o)

    if not candidates:
        result.log("No Rect overlays found in active scope to demodulate.")
        result.warning("No Rect overlays found in active scope to demodulate.", title="FSK Demodulator")
        return result

    MAX_DEBUG_PLOTS = 5
    debug_items = []
    n_demod = 0

    for idx, o in enumerate(candidates):
        if info.is_cancelled():
            break

        if idx % max(1, len(candidates) // 10) == 0:
            pct = int((idx / max(1, len(candidates))) * 95)
            info.progress(pct, f"Demodulating FSK burst {idx + 1}/{len(candidates)}…")

        burst_iq, burst_fs = o.get_samples(samples, info)
        if burst_iq is None or len(burst_iq) < 8 or burst_fs <= 0:
            continue

        demod = _demodulate_fsk_burst(
            burst_iq,
            burst_fs,
            target_baud=target_baud,
            invert_bits=invert_bits,
            trim_edges=trim_edges,
        )
        if demod is None:
            continue

        bits_str = demod["bits_str"]
        hex_str  = demod["hex_str"]
        n_bits   = len(bits_str)
        baud_est = demod["baud_rate"]
        f_dev    = demod["f_dev_hz"]
        cfo      = demod["cfo_hz"]
        if demod.get("baud_clamped"):
            result.log(
                f"Burst #{idx + 1}: requested baud {demod['requested_baud']:,.1f} Hz exceeds "
                f"fs/1.5 ({burst_fs / 1.5:,.1f} Hz); clamped to {baud_est:,.1f} Hz."
            )

        bits_preview = (
            bits_str if len(bits_str) <= max_hover_bits
            else bits_str[:max_hover_bits] + f"... ({n_bits} bits)"
        )

        new_meta = copy.deepcopy(getattr(o, "metadata", {}) or {})
        new_meta.update({
            "modulation": "2-FSK",
            "baud_rate": round(float(baud_est), 2),
            "f_dev_hz": round(float(f_dev), 2),
            "cfo_hz": round(float(cfo), 2),
            "num_bits": int(n_bits),
            "bits": bits_str,
            "hex": hex_str,
        })

        base_hover = (getattr(o, "hover_str", "") or "").strip()
        # Strip any previous FSK Demod lines so re-running updates cleanly
        kept_lines = [
            ln for ln in base_hover.splitlines()
            if not ln.startswith("FSK:") and not ln.startswith("Bits:") and not ln.startswith("Hex:")
        ]
        kept_lines.append(
            f"FSK: {baud_est:,.1f} Bd | ±{f_dev:,.1f} Hz | CFO: {cfo:+,.1f} Hz | {n_bits} bits"
        )
        kept_lines.append(f"Bits: {bits_preview}")
        kept_lines.append(f"Hex: {hex_str[:42] + ('...' if len(hex_str) > 42 else '')}")
        new_hover = "\n".join(kept_lines)

        base_label = (getattr(o, "display_str", "") or "").split(" [")[0].strip()
        if not base_label:
            base_label = f"Burst #{idx + 1}"
        new_label = f"{base_label} [{n_bits}b @ {baud_est / 1e3:.2f}kBd]"

        result.update(
            o.id,
            display_str=new_label,
            hover_str=new_hover,
            metadata=new_meta,
        )
        n_demod += 1

        if debug_plots and len(debug_items) < MAX_DEBUG_PLOTS:
            debug_items.append((idx + 1, o, burst_fs, demod))

    if debug_plots and debug_items:
        result.set_plot_tab_title("FSK Demod Debug")
        for b_num, o, burst_fs, demod in debug_items:
            f_demod = demod["f_demod"]
            trim_off = demod["trim_offset"]
            sps = demod["sps"]
            sample_pos = demod["sample_pos"]
            bits = demod["bits"]

            t0 = float(o.t_start) + (trim_off / burst_fs)
            t_axis = t0 + np.arange(len(f_demod), dtype=np.float64) / burst_fs
            zero_line = np.zeros_like(f_demod)

            regions = []
            half_sym = 0.5 * sps / burst_fs
            for pos, bit_val in zip(sample_pos, bits):
                tc = t0 + (float(pos) / burst_fs)
                regions.append({
                    "x_start": max(t0, tc - half_sym),
                    "x_end": min(float(t_axis[-1]), tc + half_sym),
                    "color": "#00e676" if bit_val == 1 else "#ff5252",
                    "alpha": 0.16,
                    "label": "Bit 1" if bit_val == 1 else "Bit 0",
                })

            result.add_plot(
                title=f"Burst #{b_num} ({len(bits)}b)",
                y={
                    "FM Discrim (Hz)": f_demod,
                    "Slice Threshold": zero_line,
                },
                x=t_axis,
                fs=burst_fs,
                x_label="Time",
                x_units="s",
                y_label="Frequency Deviation (Hz)",
                regions=regions,
            )

    result.log(f"Demodulated {n_demod}/{len(candidates)} FSK burst(s)")
    if n_demod == 0 and len(candidates) > 0:
        result.warning(
            f"Could not demodulate FSK signals in any of the {len(candidates)} candidate burst(s).\n\n"
            "Possible causes:\n"
            "• Bursts are not 2-FSK modulated or use a different modulation (e.g. LoRa or PSK).\n"
            "• Configured Baud Rate does not match the burst transmission rate.\n"
            "• Signal SNR is too low for frequency deviation slicing.",
            title="FSK Demodulator",
        )
    info.progress(100, "Done")
    return result
