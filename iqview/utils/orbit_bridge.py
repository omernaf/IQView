"""iqview/utils/orbit_bridge.py

Out-of-process bridge between IQView (PyQt6) and OrBit (PySide6).

Provides:
- Bitstream extraction from IQView overlay ``metadata["bits"]`` (with tri-state
  missing/erasure bit ``?`` preservation).
- OrBit JSON dataset serialization (segments, RF segment properties, and
  optional Sync/Payload/CRC OrBit overlays).
- Cross-platform OrBit CLI discovery (``orbitw`` / ``orbit`` / ``python -m orbit``)
  and detached non-blocking launch via ``--load-json <tmp> --delete-file``.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np


_MISSING_CHARS = frozenset("?xX*.")
_BIT_CHARS = frozenset("01")
_SKIP_META_KEYS = frozenset({
    "bits",
    "bits_pre_sync",
    "hex",
    "raw_bits",
    "soft_bits",
    "symbols",
    "llrs",
})


class OrbitNotFoundError(FileNotFoundError):
    """Raised when no usable OrBit executable or module can be located."""


@dataclass(frozen=True)
class OrbitLaunchResult:
    """Summary returned after successfully launching OrBit."""

    command: List[str]
    num_datasets: int
    num_segments: int
    total_bits: int
    dataset_names: List[str]


# ---------------------------------------------------------------------------
# Bit extraction helpers
# ---------------------------------------------------------------------------

def normalize_bits_value(raw: Any) -> Optional[str]:
    """
    Normalize a raw ``bits`` metadata entry into an OrBit tri-state bitstring
    containing only ``'0'``, ``'1'``, and ``'?'``.

    Returns ``None`` if *raw* does not contain at least one valid bit character.
    """
    if raw is None:
        return None

    if isinstance(raw, str):
        cleaned = raw.strip()
        if cleaned.startswith(("0b", "0B")):
            cleaned = cleaned[2:]
        out: List[str] = []
        for ch in cleaned:
            if ch in _BIT_CHARS:
                out.append(ch)
            elif ch in _MISSING_CHARS:
                out.append("?")
            elif ch in " _\t\r\n,-":
                continue
            else:
                # Non-binary character encountered — treat as invalid bitstring
                return None
        return "".join(out) if out else None

    if isinstance(raw, (bytes, bytearray)):
        if len(raw) == 0:
            return None
        arr = np.frombuffer(raw, dtype=np.uint8)
        # Treat as an ASCII bitstring only when at least one bit/missing character is present
        # and every byte belongs to the same ASCII bit/missing/separator alphabet as the str branch
        # (so pure-separator binary payloads like b"\x20" or b"\x0a\x0d" unpack as raw bytes).
        arr_check = arr[2:] if (len(arr) > 2 and bytes(arr[:2]) in (b"0b", b"0B")) else arr
        ascii_data = [ord(c) for c in (_BIT_CHARS | _MISSING_CHARS)]
        ascii_allowed = ascii_data + [ord(c) for c in " _\t\r\n,-"]
        if (
            len(arr_check) > 0
            and np.any(np.isin(arr_check, ascii_data))
            and np.all(np.isin(arr_check, ascii_allowed))
        ):
            return normalize_bits_value(raw.decode("ascii", errors="ignore"))
        bits = np.unpackbits(arr)
        return "".join("1" if b else "0" for b in bits)

    if isinstance(raw, (list, tuple, np.ndarray)):
        if isinstance(raw, np.ndarray):
            if raw.size == 0:
                return None
            if raw.ndim == 0:
                scalar = raw.item()
                if isinstance(scalar, (str, bytes, bytearray)):
                    return normalize_bits_value(scalar)
                arr_seq = [scalar]
            elif raw.ndim == 1:
                arr_seq = raw.tolist()
            else:
                squeezed = np.squeeze(raw)
                if squeezed.ndim == 0:
                    scalar = squeezed.item()
                    if isinstance(scalar, (str, bytes, bytearray)):
                        return normalize_bits_value(scalar)
                    arr_seq = [scalar]
                elif squeezed.ndim == 1:
                    arr_seq = squeezed.tolist()
                else:
                    return None
        else:
            arr_seq = raw
        if len(arr_seq) == 0:
            return None
        out = []
        for item in arr_seq:
            if item is None:
                out.append("?")
            elif isinstance(item, str):
                s = item.strip()
                if s in _BIT_CHARS:
                    out.append(s)
                elif s in _MISSING_CHARS:
                    out.append("?")
                else:
                    return None
            elif isinstance(item, (bool, np.bool_)):
                out.append("1" if item else "0")
            elif isinstance(item, (int, np.integer)):
                if item in (0, 1):
                    out.append("1" if item else "0")
                elif item < 0:
                    out.append("?")
                else:
                    return None
            elif isinstance(item, (float, np.floating)):
                if np.isnan(item):
                    out.append("?")
                elif item in (0.0, 1.0):
                    out.append("1" if item else "0")
                else:
                    return None
            else:
                return None
        return "".join(out) if out else None

    return None


def extract_overlay_bits(overlay: Any, *, prefer_pre_sync: bool = False) -> Optional[str]:
    """
    Extract a normalized OrBit bitstring from an IQView overlay's metadata.

    Parameters
    ----------
    overlay : Overlay
        IQView overlay instance (or any object with a ``metadata`` dict).
    prefer_pre_sync : bool, default False
        If True and ``metadata["bits_pre_sync"]`` is present and valid, return
        those bits instead of ``metadata["bits"]``.
    """
    meta = getattr(overlay, "metadata", None)
    if not isinstance(meta, dict):
        return None

    if prefer_pre_sync and "bits_pre_sync" in meta:
        pre = normalize_bits_value(meta.get("bits_pre_sync"))
        if pre:
            return pre

    if "bits" in meta:
        return normalize_bits_value(meta.get("bits"))
    return None


def overlay_has_bits(overlay: Any) -> bool:
    """Return True iff *overlay* carries a non-empty valid ``metadata['bits']`` field."""
    return extract_overlay_bits(overlay, prefer_pre_sync=False) is not None


# ---------------------------------------------------------------------------
# OrBit JSON payload construction
# ---------------------------------------------------------------------------

def _to_json_scalar(val: Any) -> Optional[Any]:
    """Convert numpy/Python scalar values to JSON-safe primitives; skip complex blobs."""
    if val is None or isinstance(val, bool):
        return val
    if isinstance(val, np.bool_):
        return bool(val)
    if isinstance(val, (int, np.integer)):
        return int(val)
    if isinstance(val, (float, np.floating)):
        f = float(val)
        return f if np.isfinite(f) else None
    if isinstance(val, str):
        return val if len(val) <= 256 else None
    return None


def _overlay_segment_name(overlay: Any, index: int) -> str:
    tag = (getattr(overlay, "display_str", "") or "").strip()
    if tag:
        return tag
    t_start = getattr(overlay, "t_start", None)
    if isinstance(t_start, (int, float)) and np.isfinite(t_start):
        return f"Burst #{index + 1} ({t_start:.4f}s)"
    return f"Burst #{index + 1}"


def _extract_segment_properties(
    overlay: Any,
    source_file: Optional[str] = None,
) -> Dict[str, Any]:
    """Collect compact RF geometry and scalar metadata properties for an OrBit segment."""
    props: Dict[str, Any] = {}

    oid = getattr(overlay, "id", None)
    if oid:
        props["iqview_overlay_id"] = str(oid)
    if source_file:
        props["iqview_file"] = os.path.normpath(os.path.abspath(str(source_file)))
    src = getattr(overlay, "source", None)
    if src:
        props["iqview_source"] = str(src)

    for attr, key in (
        ("t_start", "t_start_s"),
        ("t_end", "t_end_s"),
        ("duration", "duration_s"),
        ("f_start", "f_start_hz"),
        ("f_end", "f_end_hz"),
        ("f_center", "f_center_hz"),
        ("bandwidth", "bandwidth_hz"),
    ):
        val = getattr(overlay, attr, None)
        if isinstance(val, (int, float, np.floating, np.integer)):
            fval = float(val)
            if np.isfinite(fval):
                props[key] = round(fval, 9)

    meta = getattr(overlay, "metadata", None)
    if isinstance(meta, dict):
        for k, v in meta.items():
            ks = str(k)
            if ks in _SKIP_META_KEYS or ks in props:
                continue
            scalar = _to_json_scalar(v)
            if scalar is not None:
                props[ks] = scalar

    return props


def _build_auto_overlays_for_segment(
    overlay: Any,
    seg_idx: int,
    bit_len: int,
    *,
    used_pre_sync: bool,
) -> List[Dict[str, Any]]:
    """
    Build OrBit overlay annotations from IQView metadata when pre-sync bit
    indices are available (e.g. ``uw_sync`` metadata).
    """
    if not used_pre_sync or bit_len <= 0:
        return []
    meta = getattr(overlay, "metadata", None)
    if not isinstance(meta, dict):
        return []

    uw_found = meta.get("uw_found")
    uw_index = meta.get("uw_index")
    uw_hex = meta.get("uw_hex_received")
    if not uw_found or not isinstance(uw_index, (int, np.integer)):
        return []

    start = int(uw_index)
    if start < 0 or start >= bit_len:
        return []

    uw_bits_len = 0
    explicit_len = meta.get("uw_bit_len")
    if isinstance(explicit_len, (int, np.integer)) and int(explicit_len) > 0:
        uw_bits_len = int(explicit_len)
    else:
        hex_bits = 0
        if isinstance(uw_hex, str):
            hex_clean = uw_hex.strip().lower().removeprefix("0x").replace(" ", "").replace("_", "")
            if hex_clean:
                hex_bits = len(hex_clean) * 4

        inferred = 0
        post_bits = normalize_bits_value(meta.get("bits"))
        if post_bits is not None:
            diff = bit_len - start - len(post_bits)
            if diff > 0:
                inferred = diff

        # uw_hex_received is zero-padded to whole bytes (0..7 padding bits), so when
        # `inferred` lies in [hex_bits - 7, hex_bits], it gives the exact unpadded bit length
        # without being fooled by downstream CRC stripping (which inflates `inferred` > hex_bits).
        if hex_bits > 0 and inferred > 0 and (hex_bits - 7) <= inferred <= hex_bits:
            uw_bits_len = inferred
        elif hex_bits > 0:
            uw_bits_len = hex_bits
        elif inferred > 0:
            uw_bits_len = inferred

    if uw_bits_len <= 0:
        return []

    sync_end = min(bit_len, start + uw_bits_len)
    overlays_out: List[Dict[str, Any]] = []
    if sync_end > start:
        sync_props: Dict[str, Any] = {}
        for k in ("uw_hex_received", "uw_match_pct", "uw_bit_errors", "uw_polarity"):
            if k in meta:
                sv = _to_json_scalar(meta[k])
                if sv is not None:
                    sync_props[k] = sv
        overlays_out.append({
            "name": "Sync",
            "seg": seg_idx,
            "start": start,
            "end": sync_end,
            "color": "#10b981",
            "properties": sync_props,
        })
        if sync_end < bit_len:
            overlays_out.append({
                "name": "Payload",
                "seg": seg_idx,
                "start": sync_end,
                "end": bit_len,
                "color": "#38bdf8",
                "properties": {},
            })
    return overlays_out


def build_orbit_payload(
    overlays: Sequence[Any],
    *,
    dataset_name: str = "",
    combine_segments: bool = True,
    include_pre_sync: bool = False,
    include_rf_properties: bool = True,
    wrap_width: int = 0,
    source_file: Optional[str] = None,
) -> Tuple[Dict[str, Any], int, int, List[str]]:
    """
    Build an OrBit ``--load-json`` payload dictionary for one or more IQView overlays.

    Returns
    -------
    (payload_dict, num_segments, total_bits, dataset_names)
    """
    entries: List[Tuple[Any, str, bool]] = []
    for ov in overlays:
        meta = getattr(ov, "metadata", None) or {}
        used_pre_sync = False
        bits_str: Optional[str] = None
        if include_pre_sync and isinstance(meta, dict) and "bits_pre_sync" in meta:
            bits_str = normalize_bits_value(meta.get("bits_pre_sync"))
            if bits_str:
                used_pre_sync = True
        if not bits_str:
            bits_str = extract_overlay_bits(ov, prefer_pre_sync=False)
        if bits_str:
            entries.append((ov, bits_str, used_pre_sync))

    if not entries:
        return {"datasets": []}, 0, 0, []

    total_bits = sum(len(b) for _, b, _ in entries)
    default_base = (
        dataset_name.strip()
        if dataset_name and dataset_name.strip()
        else (
            os.path.basename(source_file)
            if source_file
            else (
                _overlay_segment_name(entries[0][0], 0)
                if len(entries) == 1
                else "IQView Bursts"
            )
        )
    )

    datasets: List[Dict[str, Any]] = []
    dataset_names: List[str] = []

    if combine_segments or len(entries) == 1:
        segments: List[Dict[str, Any]] = []
        orbit_overlays: List[Dict[str, Any]] = []

        for idx, (ov, bits_str, used_pre_sync) in enumerate(entries):
            seg_dict: Dict[str, Any] = {
                "name": _overlay_segment_name(ov, idx),
                "bin": bits_str,
            }
            if include_rf_properties:
                props = _extract_segment_properties(ov, source_file=source_file)
                if props:
                    seg_dict["properties"] = props
            segments.append(seg_dict)
            orbit_overlays.extend(
                _build_auto_overlays_for_segment(
                    ov, idx, len(bits_str), used_pre_sync=used_pre_sync
                )
            )

        ds_obj: Dict[str, Any] = {
            "name": default_base,
            "segments": segments,
        }
        if wrap_width and int(wrap_width) > 0:
            ds_obj["wrap_width"] = int(wrap_width)
        if orbit_overlays:
            ds_obj["overlays"] = orbit_overlays

        datasets.append(ds_obj)
        dataset_names.append(default_base)
    else:
        for idx, (ov, bits_str, used_pre_sync) in enumerate(entries):
            seg_name = _overlay_segment_name(ov, idx)
            tab_name = f"{default_base} - {seg_name}" if dataset_name and dataset_name.strip() else seg_name
            seg_dict = {
                "name": seg_name,
                "bin": bits_str,
            }
            if include_rf_properties:
                props = _extract_segment_properties(ov, source_file=source_file)
                if props:
                    seg_dict["properties"] = props

            ds_obj = {
                "name": tab_name,
                "segments": [seg_dict],
            }
            if wrap_width and int(wrap_width) > 0:
                ds_obj["wrap_width"] = int(wrap_width)
            auto_ovs = _build_auto_overlays_for_segment(
                ov, 0, len(bits_str), used_pre_sync=used_pre_sync
            )
            if auto_ovs:
                ds_obj["overlays"] = auto_ovs

            datasets.append(ds_obj)
            dataset_names.append(tab_name)

    return {"datasets": datasets}, len(entries), total_bits, dataset_names


# ---------------------------------------------------------------------------
# OrBit executable discovery & detached launch
# ---------------------------------------------------------------------------

def find_orbit_command(custom_cmd: str = "") -> Optional[List[str]]:
    """
    Locate a runnable OrBit CLI command.

    Resolution order:
    1. Explicit *custom_cmd* if provided (resolved via file check or ``shutil.which``).
    2. ``orbitw`` (Windows GUI-subsystem launcher) / ``orbit`` on ``PATH``.
    3. Current Python interpreter ``[sys.executable, "-m", "orbit"]`` if the
       ``orbit`` package is importable in the active environment.
    """
    custom = (custom_cmd or "").strip()
    if custom:
        import shlex
        try:
            tokens = shlex.split(custom, posix=(os.name != "nt"))
        except ValueError:
            tokens = [custom]
        tokens = [t.strip('"') if (os.name == "nt" and len(t) >= 2 and t[0] == '"' and t[-1] == '"') else t for t in tokens if t]
        if not tokens:
            return None
        head, tail = tokens[0], tokens[1:]
        norm_head = os.path.normpath(os.path.abspath(head))
        if os.path.isfile(norm_head):
            return [norm_head, *tail]
        resolved = shutil.which(head)
        if resolved:
            return [os.path.normpath(os.path.abspath(resolved)), *tail]
        # Also allow a bare unquoted path containing spaces (e.g. C:\Program Files\OrBit\orbit.exe)
        stripped_full = custom.strip('"')
        norm_full = os.path.normpath(os.path.abspath(stripped_full))
        if os.path.isfile(norm_full):
            return [norm_full]
        return None

    candidates = ("orbitw", "orbit") if os.name == "nt" else ("orbit", "orbitw")
    for name in candidates:
        found = shutil.which(name)
        if found:
            return [os.path.normpath(os.path.abspath(found))]

    if importlib.util.find_spec("orbit") is not None:
        return [os.path.normpath(os.path.abspath(sys.executable)), "-m", "orbit"]

    return None


def launch_orbit_payload(
    payload: Dict[str, Any],
    *,
    new_window: bool = False,
    theme: str = "",
    custom_cmd: str = "",
) -> List[str]:
    """
    Write *payload* to a temporary JSON file and launch OrBit in detached mode
    with ``--load-json <temp_file> --delete-file``.

    Returns the exact argv list passed to ``subprocess.Popen``.
    Raises ``OrbitNotFoundError`` if OrBit cannot be found.
    """
    base_cmd = find_orbit_command(custom_cmd=custom_cmd)
    if not base_cmd:
        if custom_cmd and custom_cmd.strip():
            raise OrbitNotFoundError(
                f"Configured OrBit executable was not found: {custom_cmd!r}."
            )
        raise OrbitNotFoundError(
            "OrBit ('orbit' / 'orbitw') was not found on your system PATH.\n\n"
            "Install OrBit or run 'orbit --register-path' (or set the OrBit "
            "executable path in the plugin parameters)."
        )

    fd, tmp_path = tempfile.mkstemp(prefix="iqview_orbit_", suffix=".json")
    tmp_path = os.path.normpath(os.path.abspath(tmp_path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    argv: List[str] = [*base_cmd, "--load-json", tmp_path, "--delete-file"]
    if new_window:
        argv.append("-N")
    if theme and theme.strip().lower() in ("dark", "light", "system"):
        argv.extend(["--theme", theme.strip().lower()])

    popen_kwargs: Dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        ) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        popen_kwargs["creationflags"] = creationflags
    else:
        popen_kwargs["start_new_session"] = True

    try:
        subprocess.Popen(argv, **popen_kwargs)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    return argv


def open_overlays_in_orbit(
    overlays: Iterable[Any],
    *,
    dataset_name: str = "",
    combine_segments: bool = True,
    include_pre_sync: bool = False,
    include_rf_properties: bool = True,
    wrap_width: int = 0,
    new_window: bool = False,
    theme: str = "",
    source_file: Optional[str] = None,
    custom_cmd: str = "",
) -> OrbitLaunchResult:
    """
    High-level entry point: serialize one or more IQView overlays containing
    ``metadata["bits"]`` and open them in OrBit.

    Raises
    ------
    ValueError
        If none of the provided overlays contain a valid ``bits`` field.
    OrbitNotFoundError
        If OrBit is not installed or cannot be located.
    """
    ov_list = list(overlays)
    payload, num_segments, total_bits, ds_names = build_orbit_payload(
        ov_list,
        dataset_name=dataset_name,
        combine_segments=combine_segments,
        include_pre_sync=include_pre_sync,
        include_rf_properties=include_rf_properties,
        wrap_width=wrap_width,
        source_file=source_file,
    )
    if num_segments == 0:
        raise ValueError("None of the selected overlays contain a valid 'bits' metadata field.")

    argv = launch_orbit_payload(
        payload,
        new_window=new_window,
        theme=theme,
        custom_cmd=custom_cmd,
    )
    return OrbitLaunchResult(
        command=argv,
        num_datasets=len(payload.get("datasets", [])),
        num_segments=num_segments,
        total_bits=total_bits,
        dataset_names=ds_names,
    )
