"""iqview/plugins/builtin/open_in_orbit.py

Built-in IQView Plugin: Open in OrBit.

Exports demodulated bitstreams (`metadata["bits"]`) from overlays in the active
scope directly into OrBit via its single-instance JSON/CLI bridge. Works both
as a standalone plugin and as a sink step at the end of a `PluginChain`
(e.g. `Channelizer Energy Detector -> FSK Demodulator -> Open in OrBit`).
"""

from __future__ import annotations

from typing import Any, List

import numpy as np

from iqview import PluginContext, PluginResult
from iqview.utils.orbit_bridge import (
    OrbitNotFoundError,
    extract_overlay_bits,
    open_overlays_in_orbit,
)


PLUGIN_NAME              = "Open in OrBit"
PLUGIN_DESCRIPTION       = (
    "Opens demodulated burst bitstreams (metadata['bits']) from overlays in OrBit "
    "(standalone or at the end of a PluginChain)."
)
PLUGIN_CATEGORY          = "Export & Integration"
PLUGIN_NEEDS_WIDEBAND_IQ = False

PLUGIN_DOC = """# Open in OrBit

Sends demodulated bitstreams stored in overlay `metadata["bits"]` directly to **OrBit** for deep binary inspection, framing, descrambling, CRC reverse-engineering, and protocol dissection.

### Usage Modes

1. **Standalone**: Run after demodulating bursts in IQView (e.g., via *FSK Demodulator*, *Sync Word Slicer*, *CRC Checker*, or a custom plugin) to open all bursts with a `"bits"` field in OrBit.
2. **Plugin Chain Sink**: Append **Open in OrBit** to the end of a `PluginChain` such as:
   `Channelizer Energy Detector -> FSK Demodulator -> Open in OrBit`
   Every demodulated burst produced upstream in the chain is forwarded to OrBit automatically while preserving all IQView overlays untouched.

### Data Mapping

- **Segments**: Each overlay with a valid `metadata["bits"]` entry becomes a segment in OrBit (labeled by the overlay's display tag or burst timestamp). Missing/erasure markers (`?`, `x`, `*`) are preserved as OrBit tri-state `?` bits.
- **RF & Demod Properties**: When **Attach RF & Demod Properties** is enabled, overlay geometry (`t_start_s`, `t_end_s`, `f_center_hz`, `bandwidth_hz`) and scalar metadata (`baud_rate`, `cfo_hz`, `snr_db`, `crc_valid`, etc.) are attached as OrBit segment properties.
- **Pre-Sync Overlays**: When **Use Pre-Sync Bits** is enabled and an upstream *Sync Word Slicer* saved `metadata["bits_pre_sync"]`, the full pre-sync stream is sent with automatic `Sync` (green) and `Payload` (blue) OrBit overlays.

### Requirements

Requires OrBit (`orbitw` / `orbit`) on your system `PATH` (run `orbit --register-path` in OrBit) or an explicit path configured in **OrBit Executable Path**. If OrBit is already open, the dataset opens seamlessly as a new tab in the active OrBit window.
"""


PLUGIN_PARAMS = {
    "dataset_name": {
        "type": "str",
        "default": "",
        "label": "Dataset Name (blank = auto)",
        "tooltip": "Tab title in OrBit. Leave blank to auto-name from the recording filename or burst label.",
    },
    "combine_segments": {
        "type": "bool",
        "default": True,
        "label": "Combine Bursts into One Dataset",
        "tooltip": (
            "When enabled, all bursts open as consecutive segments in one OrBit dataset "
            "(ideal for entropy, correlation, and CRC reverse-engineering). "
            "When disabled, each burst opens in its own tab."
        ),
    },
    "include_pre_sync": {
        "type": "bool",
        "default": False,
        "label": "Use Pre-Sync Bits (with Sync Overlay)",
        "tooltip": (
            "If an upstream Sync Word Slicer stored metadata['bits_pre_sync'], send the "
            "untrimmed stream and attach Sync/Payload overlays in OrBit."
        ),
    },
    "include_rf_properties": {
        "type": "bool",
        "default": True,
        "label": "Attach RF & Demod Properties",
        "tooltip": "Attach burst time/frequency bounds and scalar demod metadata as OrBit segment properties.",
    },
    "wrap_width": {
        "type": "int",
        "default": 0,
        "min": 0,
        "max": 65536,
        "label": "Wrap Width (bits, 0 = OrBit default)",
        "tooltip": "Optional initial bits-per-row wrap width in OrBit. Set to 0 to use OrBit's saved preference.",
    },
    "new_window": {
        "type": "bool",
        "default": False,
        "label": "Open in New OrBit Window (-N)",
        "tooltip": "Force OrBit to launch a separate window instead of adding a tab to an active OrBit window.",
    },
    "orbit_cmd": {
        "type": "str",
        "default": "",
        "label": "OrBit Executable Path (blank = auto)",
        "tooltip": "Optional explicit path to orbit/orbitw executable. Leave blank to auto-detect on PATH.",
    },
}


def run(samples: np.ndarray, info: PluginContext) -> PluginResult:
    result = PluginResult()

    dataset_name          = str(info.params.get("dataset_name", "") or "").strip()
    combine_segments      = bool(info.params.get("combine_segments", True))
    include_pre_sync      = bool(info.params.get("include_pre_sync", False))
    include_rf_properties = bool(info.params.get("include_rf_properties", True))
    wrap_width            = int(info.params.get("wrap_width", 0) or 0)
    new_window            = bool(info.params.get("new_window", False))
    orbit_cmd             = str(info.params.get("orbit_cmd", "") or "").strip()

    overlays = info.overlays_in_scope()
    if not overlays:
        msg = "No overlays found in the active scope."
        result.log(msg)
        result.warning(
            msg + "\n\nRun a burst detector and demodulator (e.g. FSK Demodulator) first, "
            "or append 'Open in OrBit' at the end of a PluginChain.",
            title=PLUGIN_NAME,
        )
        return result

    matched_overlays: List[Any] = []
    total = len(overlays)
    for idx, ov in enumerate(overlays):
        if info.is_cancelled():
            return result
        info.progress(int((idx / max(1, total)) * 60), f"Scanning overlay {idx + 1}/{total}…")
        bits_str = extract_overlay_bits(ov, prefer_pre_sync=include_pre_sync)
        if bits_str:
            matched_overlays.append(ov)

    if info.is_cancelled():
        return result

    if not matched_overlays:
        msg = (
            f"None of the {total} overlay(s) in scope contain a valid 'bits' metadata field."
        )
        result.log(msg)
        result.warning(
            msg + "\n\nEnsure an upstream demodulator (such as FSK Demodulator) "
            "populates overlay.metadata['bits'] before running Open in OrBit.",
            title=PLUGIN_NAME,
        )
        return result

    info.progress(80, f"Launching OrBit with {len(matched_overlays)} burst(s)…")
    import os
    source_file = getattr(info, "file_path", None)
    if isinstance(source_file, (str, os.PathLike)):
        source_file = os.fspath(source_file)
    else:
        source_file = None

    try:
        launch = open_overlays_in_orbit(
            matched_overlays,
            dataset_name=dataset_name,
            combine_segments=combine_segments,
            include_pre_sync=include_pre_sync,
            include_rf_properties=include_rf_properties,
            wrap_width=wrap_width,
            new_window=new_window,
            source_file=source_file,
            custom_cmd=orbit_cmd,
        )
    except OrbitNotFoundError as exc:
        result.log(f"OrBit not found: {exc}")
        result.error(str(exc), title=PLUGIN_NAME)
        return result
    except Exception as exc:
        result.log(f"Failed to open bursts in OrBit: {exc}")
        result.error(f"Failed to launch OrBit:\n\n{exc}", title=PLUGIN_NAME)
        return result

    info.progress(100, f"Sent {launch.num_segments} burst(s) to OrBit.")
    result.log(
        f"Opened {launch.num_segments} burst(s) ({launch.total_bits:,} total bits) "
        f"in OrBit across {launch.num_datasets} tab(s): {', '.join(launch.dataset_names)}."
    )
    return result
