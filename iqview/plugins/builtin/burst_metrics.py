"""iqview/plugins/builtin/burst_metrics.py

Built-in IQView Plugin: Burst Metrics (SNR & OBW).

Measures SNR (dB), Occupied Bandwidth (OBW, Hz), Carrier Frequency Offset
(CFO, Hz), and Peak-to-Average Power Ratio (PAPR, dB) on `Rect` overlays,
annotating their `hover_str` and `metadata`.
"""

from __future__ import annotations

import copy
import numpy as np
from scipy import fft as sp_fft
from scipy import special as sp_special

from iqview import PluginResult
from iqview.dsp.burst_snr import estimate_inband_burst_snr


PLUGIN_NAME              = "Burst Metrics (SNR & OBW)"
PLUGIN_DESCRIPTION       = (
    "Measures SNR, 99% Occupied Bandwidth (OBW), Carrier Frequency Offset (CFO), "
    "and PAPR for each Rect overlay and annotates hover tooltips & metadata."
)
PLUGIN_CATEGORY          = "Analysis"
PLUGIN_NEEDS_WIDEBAND_IQ = False

PLUGIN_DOC = """# Burst Metrics (SNR & OBW)

Measures spectral and time-domain signal quality metrics for every `Rect` overlay in the active scope and writes them into `o.metadata` and `o.hover_str`.

### Algorithm & Operation

1. **Time-Domain Power & PAPR**: Computes mean power (RMS dBFS), peak power, and Peak-to-Average Power Ratio (`PAPR = 10 * log10(P_peak / P_mean)`).
2. **Welch / Windowed FFT Spectrum**: Computes a Hanning-windowed power spectrum across the overlay's baseband IQ (averaging overlapping segments for long bursts).
3. **Occupied Bandwidth (OBW) & CFO**: Subtracts the external out-of-burst noise floor (falling back to a Gamma-unbiased spectral noise floor when no recording context is available) to find the frequency span containing `obw_percent`% of burst power, and computes the spectral centroid Carrier Frequency Offset (`cfo_hz`) relative to the box center.
4. **Exact-BW In-Band SNR**: Estimates in-band noise power strictly outside the burst in time through the identical narrowband filter matching the burst's exact occupied bandwidth (`OBW`), computing `10 * log10((P_burst - P_noise) / P_noise)` (with a local out-of-band PSD fallback for continuous 100%-duty-cycle signals).
5. **Optional OBW Frequency Snap**: When **Snap Overlay Freq Bounds to OBW** is enabled, reshapes each `Rect`'s frequency bounds `[f_start, f_end]` to match the measured OBW.
"""


PLUGIN_PARAMS = {
    "obw_percent": {
        "type": "float",
        "default": 99.0,
        "label": "Occupied BW Percentage (%)",
        "tooltip": "Percentage of integrated power used to define Occupied Bandwidth (e.g. 99.0).",
    },
    "fit_freq_to_obw": {
        "type": "bool",
        "default": False,
        "label": "Snap Overlay Freq Bounds to OBW",
        "tooltip": "When enabled, adjusts each Rect overlay's [f_start, f_end] to match the measured OBW.",
    },
    "debug_plots": {
        "type": "bool",
        "default": False,
        "label": "Debug Plots (Burst PSD & OBW)",
        "tooltip": "Open a plot tab showing the Power Spectral Density (dB) and shaded OBW span for up to 5 bursts.",
    },
}


def _measure_burst(
    iq: np.ndarray,
    fs: float,
    obw_percent: float = 99.0,
    external_noise_psd: float | None = None,
    cancel_cb=None,
):
    """Compute spectral and time-domain metrics for a baseband burst."""
    n = len(iq)
    if n < 8 or fs <= 0:
        return None

    pwr = (iq.real.astype(np.float64) ** 2) + (iq.imag.astype(np.float64) ** 2)
    mean_pwr = max(float(np.mean(pwr)), 1e-24)
    peak_pwr = max(float(np.max(pwr)), 1e-24)
    rms_dbfs = float(10.0 * np.log10(mean_pwr))
    papr_db = float(10.0 * np.log10(peak_pwr / mean_pwr))

    nfft = min(4096, max(64, 1 << int(np.ceil(np.log2(min(n * 2, 2048))))))
    if n <= nfft:
        win = np.hanning(n).astype(np.float64)
        win_norm = max(float(np.sum(win ** 2)), 1e-20)
        spec = (np.abs(sp_fft.fftshift(sp_fft.fft(iq * win, n=nfft))) ** 2) / win_norm
        count = 1
    else:
        # Average overlapping segments (Welch-style), including the trailing segment
        step = max(1, nfft // 2)
        seg_win = np.hanning(nfft).astype(np.float64)
        seg_norm = max(float(np.sum(seg_win ** 2)), 1e-20)
        acc = np.zeros(nfft, dtype=np.float64)
        count = 0
        starts = list(range(0, n - nfft + 1, step))
        if not starts or starts[-1] < (n - nfft):
            starts.append(n - nfft)
        for i_seg, s0 in enumerate(starts):
            if cancel_cb is not None and (i_seg & 15) == 0 and cancel_cb():
                return None
            seg = iq[s0 : s0 + nfft] * seg_win
            acc += (np.abs(sp_fft.fftshift(sp_fft.fft(seg, n=nfft))) ** 2) / seg_norm
            count += 1
        spec = acc / max(1, count)

    freqs_rel = sp_fft.fftshift(sp_fft.fftfreq(nfft, d=1.0 / fs))

    if count <= 1:
        k_eff = 1.0
    else:
        rho = 1.0 / 36.0
        k_eff = count / (1.0 + 2.0 * ((count - 1.0) / count) * rho)

    if external_noise_psd is not None and np.isfinite(external_noise_psd) and external_noise_psd > 0.0:
        # Parseval scaling: E[|FFT(n*w)|^2 / sum(w^2)] = sigma^2 = N_0 * fs
        noise_bin = max(float(external_noise_psd) * float(fs), 1e-24)
    else:
        # Unbiased Gamma/chi2 noise-floor estimator accounting for Welch averaging DOF.
        # Pass 1: Gamma-quantile-unbiased 25th-percentile initial estimate
        c_25 = float(sp_special.gammaincinv(k_eff, 0.25) / k_eff)
        noise_init = max(float(np.percentile(spec, 25.0)) / max(c_25, 1e-12), 1e-24)

        # Pass 2: Truncated-Gamma unbiased mean over noise-classified bins (<= 99th pct)
        u_99 = float(sp_special.gammaincinv(k_eff, 0.99) / k_eff)
        is_noise = spec <= (noise_init * u_99)
        if int(np.count_nonzero(is_noise)) >= max(8, nfft // 8):
            trunc_factor = float(sp_special.gammainc(k_eff + 1.0, k_eff * u_99) / 0.99)
            noise_bin = max(float(np.mean(spec[is_noise])) / max(trunc_factor, 1e-12), 1e-24)
        else:
            c_125 = float(sp_special.gammaincinv(k_eff, 0.125) / k_eff)
            noise_bin = max(float(np.percentile(spec, 12.5)) / max(c_125, 1e-12), 1e-24)

    total_power = max(float(np.sum(spec)), 1e-24)

    # Gate out-of-band noise fluctuations before integrating OBW CDF so wide boxes
    # don't let distant positive noise spikes inflate OBW (and dilute in-band SNR).
    smooth_bins = max(3, min(15, nfft // 64))
    if smooth_bins > 1 and nfft > smooth_bins:
        k_smooth = np.ones(smooth_bins, dtype=np.float64) / float(smooth_bins)
        spec_smooth = np.convolve(spec, k_smooth, mode="same")
    else:
        spec_smooth = spec
    # Effective DOF after bin smoothing (Hann window correlates ~1.5 adjacent bins)
    k_gate = max(1.0, k_eff * max(1.0, smooth_bins / 1.5))
    u_gate = float(sp_special.gammaincinv(k_gate, 0.999) / k_gate)
    active_bins = spec_smooth >= (noise_bin * max(u_gate, 1.5))
    if np.any(active_bins):
        clean_spec = np.where(active_bins, np.maximum(0.0, spec - noise_bin), 0.0)
    else:
        clean_spec = np.maximum(0.0, spec - noise_bin * 1.25)

    clean_sum = float(np.sum(clean_spec))
    if clean_sum <= 1e-24:
        clean_spec = spec
        clean_sum = total_power

    cdf = np.cumsum(clean_spec) / clean_sum
    frac = float(np.clip(obw_percent / 100.0, 0.50, 0.999))
    tail = 0.5 * (1.0 - frac)
    idx_lo = int(np.clip(np.searchsorted(cdf, tail), 0, nfft - 1))
    idx_hi = int(np.clip(np.searchsorted(cdf, 1.0 - tail), idx_lo, nfft - 1))

    f_lo_rel = float(freqs_rel[idx_lo])
    f_hi_rel = float(freqs_rel[idx_hi])
    obw_hz = max(float(fs / nfft), f_hi_rel - f_lo_rel)

    # Fallback in-band SNR integrated strictly over the burst's OBW bins (not full box)
    obw_raw = spec[idx_lo : idx_hi + 1]
    obw_noise = max(noise_bin * float(len(obw_raw)), 1e-24)
    obw_sig = max(float(np.sum(obw_raw)) - obw_noise, 0.0)
    snr_db = float(10.0 * np.log10(max(obw_sig / obw_noise, 1e-6)))

    # Carrier Frequency Offset (spectral centroid within OBW)
    obw_slice = clean_spec[idx_lo : idx_hi + 1]
    obw_freqs = freqs_rel[idx_lo : idx_hi + 1]
    obw_sum = float(np.sum(obw_slice))
    if obw_sum > 1e-24:
        cfo_hz = float(np.sum(obw_freqs * obw_slice) / obw_sum)
    else:
        cfo_hz = 0.5 * (f_lo_rel + f_hi_rel)

    psd_db = 10.0 * np.log10(np.maximum(spec / max(float(fs), 1e-30), 1e-24))

    return {
        "snr_db": snr_db,
        "obw_hz": obw_hz,
        "cfo_hz": cfo_hz,
        "papr_db": papr_db,
        "rms_dbfs": rms_dbfs,
        "f_lo_rel": f_lo_rel,
        "f_hi_rel": f_hi_rel,
        "freqs_rel": freqs_rel,
        "psd_db": psd_db,
    }


def run(samples: np.ndarray, info) -> PluginResult:
    result = PluginResult()

    params = info.params
    obw_percent     = float(np.clip(params.get("obw_percent", 99.0), 50.0, 99.9))
    fit_freq_to_obw = bool(params.get("fit_freq_to_obw", False))
    debug_plots     = bool(params.get("debug_plots", False))

    candidates = [
        o for o in info.overlays_in_scope(shapes=("RECT",))
        if o.duration > 0 and o.bandwidth > 0
    ]

    if not candidates:
        result.log("No Rect overlays found in active scope.")
        return result

    MAX_DEBUG_PLOTS = 5
    debug_items = []
    n_measured = 0

    for idx, o in enumerate(candidates):
        if info.is_cancelled():
            break

        if idx % max(1, len(candidates) // 10) == 0:
            pct = int((idx / max(1, len(candidates))) * 95)
            info.progress(pct, f"Measuring burst {idx + 1}/{len(candidates)}…")

        burst_iq, burst_fs = o.get_samples(samples, info)
        if burst_iq is None or len(burst_iq) < 8 or burst_fs <= 0:
            continue

        orig_t0, orig_t1 = float(o.t_start), float(o.t_end)
        orig_f0, orig_f1 = float(o.f_start), float(o.f_end)
        fc_orig = float(o.f_center)

        # Pass 1: External out-of-burst noise PSD for unbiased OBW subtraction on tight boxes
        box_snr_est = estimate_inband_burst_snr(
            t0=orig_t0,
            t1=orig_t1,
            f_lo=orig_f0,
            f_hi=orig_f1,
            info=info,
        )
        ext_n0 = box_snr_est["noise_psd"] if box_snr_est is not None else None

        metrics = _measure_burst(
            burst_iq,
            burst_fs,
            obw_percent=obw_percent,
            external_noise_psd=ext_n0,
            cancel_cb=info.is_cancelled,
        )
        if metrics is None:
            continue

        # Pass 2: Exact in-band SNR over the burst's measured occupied bandwidth [obw_f0, obw_f1]
        obw_f0 = max(orig_f0, fc_orig + metrics["f_lo_rel"])
        obw_f1 = min(orig_f1, fc_orig + metrics["f_hi_rel"])
        if obw_f1 <= obw_f0:
            obw_f0, obw_f1 = orig_f0, orig_f1

        if (obw_f1 - obw_f0) < 0.92 * max(orig_f1 - orig_f0, 1.0):
            exact_snr_est = estimate_inband_burst_snr(
                t0=orig_t0,
                t1=orig_t1,
                f_lo=obw_f0,
                f_hi=obw_f1,
                info=info,
                fallback_iq=burst_iq,
                fallback_fs=burst_fs,
            )
        else:
            exact_snr_est = box_snr_est

        if exact_snr_est is not None:
            snr_db = exact_snr_est["snr_db"]
            papr_db = exact_snr_est["papr_db"]
            rms_dbfs = exact_snr_est["rms_dbfs"]
        else:
            snr_db = metrics["snr_db"]
            papr_db = metrics["papr_db"]
            rms_dbfs = metrics["rms_dbfs"]

        obw_hz = metrics["obw_hz"]
        cfo_hz = metrics["cfo_hz"]

        new_meta = copy.deepcopy(getattr(o, "metadata", {}) or {})
        new_meta.update({
            "snr_db": round(snr_db, 2),
            "obw_hz": round(obw_hz, 2),
            "obw_percent": round(obw_percent, 1),
            "cfo_hz": round(cfo_hz, 2),
            "papr_db": round(papr_db, 2),
            "rms_dbfs": round(rms_dbfs, 2),
        })

        base_hover = (getattr(o, "hover_str", "") or "").strip()
        kept_lines = [
            ln for ln in base_hover.splitlines()
            if not ln.startswith("Metrics:")
        ]
        kept_lines.append(
            f"Metrics: SNR {snr_db:.1f} dB | OBW({obw_percent:g}%): {obw_hz:,.1f} Hz | "
            f"CFO: {cfo_hz:+,.1f} Hz | PAPR: {papr_db:.1f} dB"
        )
        new_hover = "\n".join(kept_lines)

        update_kwargs = {
            "hover_str": new_hover,
            "metadata": new_meta,
        }
        if fit_freq_to_obw:
            fc_orig = float(o.f_center)
            new_flo = fc_orig + metrics["f_lo_rel"]
            new_fhi = fc_orig + metrics["f_hi_rel"]
            if new_fhi > new_flo:
                update_kwargs["points"] = [(float(o.t_start), new_flo), (float(o.t_end), new_fhi)]

        result.update(o.id, **update_kwargs)
        n_measured += 1

        if debug_plots and len(debug_items) < MAX_DEBUG_PLOTS:
            debug_items.append((idx + 1, o, burst_fs, metrics))

    if debug_plots and debug_items:
        result.set_plot_tab_title("Burst Metrics (PSD & OBW)")
        for b_num, o, burst_fs, metrics in debug_items:
            fc_orig = float(o.f_center)
            freqs_abs = fc_orig + metrics["freqs_rel"]
            regions = [{
                "x_start": fc_orig + metrics["f_lo_rel"],
                "x_end": fc_orig + metrics["f_hi_rel"],
                "color": "#00e5ff",
                "alpha": 0.22,
                "label": f"OBW ({metrics['obw_hz'] / 1e3:.2f} kHz)",
            }]
            result.add_plot(
                title=f"Burst #{b_num} PSD",
                y={"PSD (dB/Hz)": metrics["psd_db"]},
                x=freqs_abs,
                fs=burst_fs,
                x_label="Frequency",
                x_units="Hz",
                y_label="PSD (dB/Hz)",
                primary_mode="FREQ",
                regions=regions,
            )

    result.log(f"Measured SNR & OBW on {n_measured} burst(s)")
    info.progress(100, "Done")
    return result
