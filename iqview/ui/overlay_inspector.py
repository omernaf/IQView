"""iqview/ui/overlay_inspector.py

Visual Overlay & Metadata Inspector Dialog (`OverlayInspectorDialog`).

Opened by right-clicking an overlay on the spectrogram (or clicking 'Inspect'
in the Overlays panel). Displays:
  - Shape, label, source provenance, and in-memory cached IQ status (`o.iq`)
  - Formatted geometry bounds (t_start, t_end, duration, f_start, f_end, bandwidth)
  - Full untruncated `hover_str` with 1-click Copy
  - Visual key-value table of `o.metadata` (e.g. extracted bits, hex, baud rate, SNR)
    with individual 1-click Copy buttons for every field
  - Quick-action buttons to analyze the overlay's narrowband DDC'd IQ in
    Time Domain, Freq Domain, Eye Diagram, or Scatter Plot tabs
"""

from __future__ import annotations

import json
from typing import Any, Optional

from PyQt6.QtCore import Qt, QTimer, QSize
from PyQt6.QtGui import QFont, QIcon
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .dialog_utils import (
    auto_fit_dialog,
    configure_splitter,
    enable_resizable_dialog,
    ensure_button_fits,
)
from .overlay import Overlay, OverlayShape
from .themes import get_palette, get_scrollbar_stylesheet, get_splitter_stylesheet
from iqview.utils.orbit_bridge import OrbitNotFoundError, open_overlays_in_orbit, overlay_has_bits


def _fmt_time(sec: float) -> str:
    """Format seconds with both SI unit and raw seconds."""
    abs_s = abs(sec)
    if abs_s == 0:
        return "0.000000 s"
    if abs_s < 1e-3:
        return f"{sec * 1e6:.3f} µs ({sec:.9f} s)"
    if abs_s < 1.0:
        return f"{sec * 1e3:.4f} ms ({sec:.6f} s)"
    return f"{sec:.6f} s"


def _fmt_freq(hz: float) -> str:
    """Format frequency in Hz with human-readable kHz/MHz/GHz."""
    abs_f = abs(hz)
    raw = f"{hz:,.0f} Hz" if abs(hz - round(hz)) < 0.05 else f"{hz:,.1f} Hz"
    if abs_f >= 1e9:
        return f"{hz / 1e9:.6f} GHz ({raw})"
    if abs_f >= 1e6:
        return f"{hz / 1e6:.6f} MHz ({raw})"
    if abs_f >= 1e3:
        return f"{hz / 1e3:.3f} kHz ({raw})"
    return f"{hz:.2f} Hz"


class OverlayInspectorDialog(QDialog):
    """
    Visual popup for inspecting an Overlay's geometry, full hover text,
    and structured metadata dictionary with ready-to-copy fields.
    """

    def __init__(
        self,
        overlay: Overlay,
        parent_window=None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent or parent_window)
        self.overlay = overlay
        self.parent_window = parent_window

        enable_resizable_dialog(self)

        title_tag = f" — {overlay.display_str}" if overlay.display_str else ""
        self.setWindowTitle(f"Overlay Inspector ({overlay.shape.value}){title_tag}")

        self._setup_ui()
        auto_fit_dialog(self, preferred_size=(780, 580), min_size=(580, 440))

    def changeEvent(self, event) -> None:
        from PyQt6.QtCore import QEvent
        if event.type() == QEvent.Type.WindowStateChange and self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        super().changeEvent(event)

    def _get_theme_name(self) -> str:
        node = self.parent_window or self.parent()
        while node is not None:
            sm = getattr(node, "settings_mgr", None)
            if sm is not None:
                return str(sm.get("ui/theme", "Dark"))
            pw = getattr(node, "parent_window", None)
            node = pw if pw is not None else (node.parent() if hasattr(node, "parent") else None)
        return "Dark"

    def _get_theme_palette(self):
        return get_palette(self._get_theme_name())

    @staticmethod
    def _detect_markup(text: str) -> str:
        """Return 'html', 'markdown', or 'plain'."""
        raw = (text or "").strip()
        if not raw:
            return "plain"
        raw_lower = raw.lower()
        if (
            "<html" in raw_lower
            or "<table" in raw_lower
            or "<br" in raw_lower
            or "<p" in raw_lower
            or "<div" in raw_lower
            or "<pre" in raw_lower
        ):
            return "html"
        if (
            ("\n|" in raw or raw.startswith("|"))
            or ("\n#" in raw or raw.startswith("#"))
            or ("**" in raw or "```" in raw)
            or ("\n- " in raw or raw.startswith("- "))
            or ("\n* " in raw or raw.startswith("* "))
        ):
            return "markdown"
        return "plain"

    def _copy_with_feedback(self, text: str, btn: QPushButton, orig_label: str = "Copy") -> None:
        from .widgets import make_monochrome_svg_icon

        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(str(text))
        theme = self._get_theme_name()
        check_green = "#00994d" if theme == "Light" else "#00cc66"
        gen = int(btn.property("_copy_gen") or 0) + 1
        btn.setProperty("_copy_gen", gen)
        btn.setIcon(make_monochrome_svg_icon("check", check_green, 13))
        btn.setIconSize(QSize(13, 13))
        btn.setText("Copied")

        def _restore() -> None:
            try:
                if btn and int(btn.property("_copy_gen") or 0) == gen:
                    btn.setIcon(QIcon())
                    btn.setText(orig_label)
            except RuntimeError:
                pass

        QTimer.singleShot(1200, _restore)

    def _setup_ui(self) -> None:
        p = self._get_theme_palette()
        o = self.overlay

        self.setStyleSheet(f"""
            QDialog {{
                background-color: {p.bg_main};
                color: {p.text_main};
            }}
            QLabel {{
                color: {p.text_main};
                background-color: transparent;
            }}
            QFrame#card {{
                background-color: {p.bg_widget};
                border: 1px solid {p.border};
                border-radius: 6px;
            }}
            QLabel#section_title {{
                color: {p.text_header};
                font-weight: bold;
                font-size: 11px;
                text-transform: uppercase;
            }}
            QLabel#field_label {{
                color: {p.text_dim};
                font-size: 11px;
                font-weight: bold;
            }}
            QLineEdit, QPlainTextEdit {{
                background-color: {p.bg_input};
                color: {p.text_main};
                border: 1px solid {p.border};
                border-radius: 4px;
                padding: 3px 6px;
                font-family: 'Consolas', 'Courier New', monospace;
                font-size: 11px;
            }}
            QTextBrowser#hover_browser {{
                background-color: {p.bg_input};
                color: {p.text_main};
                border: 1px solid {p.border};
                border-radius: 4px;
                padding: 6px 8px;
            }}
            QPushButton {{
                background-color: {p.bg_input};
                color: {p.text_main};
                border: 1px solid {p.border};
                border-radius: 4px;
                padding: 4px 10px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                border-color: {p.accent};
                color: {p.accent};
                background-color: {p.accent_dim};
            }}
            QPushButton#accent_btn {{
                border: 1px solid {p.accent};
                color: {p.accent};
            }}
            QPushButton#accent_btn:hover {{
                background-color: {p.accent_dim};
            }}
            QPushButton#orbit_btn {{
                border: 1px solid {"#7c3aed" if p.bg_main == "#f5f5f5" else "#a855f7"};
                color: {"#7c3aed" if p.bg_main == "#f5f5f5" else "#c084fc"};
            }}
            QPushButton#orbit_btn:hover {{
                border-color: {"#6d28d9" if p.bg_main == "#f5f5f5" else "#c084fc"};
                color: {"#5b21b6" if p.bg_main == "#f5f5f5" else "#e9d5ff"};
                background-color: rgba(168, 85, 247, 0.16);
            }}
            {get_splitter_stylesheet(p)}
            {get_scrollbar_stylesheet(p)}
        """)

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(6)

        # ── 1. Header Banner ─────────────────────────────────────────────
        header_card = QFrame()
        header_card.setObjectName("card")
        hl_outer = QVBoxLayout(header_card)
        hl_outer.setContentsMargins(10, 6, 10, 6)
        hl_outer.setSpacing(4)

        hl_top = QHBoxLayout()
        hl_top.setContentsMargins(0, 0, 0, 0)
        hl_top.setSpacing(8)

        swatch = QLabel()
        swatch.setFixedSize(16, 16)
        swatch_col = o.border_color or o.color or "#00aaff"
        swatch.setStyleSheet(
            f"background-color: {swatch_col}; border: 1px solid {p.border}; border-radius: 4px;"
        )
        hl_top.addWidget(swatch)

        shape_badge = QLabel(o.shape.value)
        shape_badge.setStyleSheet(
            f"background-color: {p.accent_dim}; color: {p.accent}; "
            f"padding: 2px 8px; border-radius: 4px; font-weight: bold; font-size: 11px;"
        )
        hl_top.addWidget(shape_badge)

        title_lbl = QLabel(o.display_str if o.display_str else "(No Display Tag)")
        title_font = QFont("Segoe UI", 11, QFont.Weight.Bold)
        title_lbl.setFont(title_font)
        title_lbl.setStyleSheet(f"color: {p.text_header};")
        title_lbl.setWordWrap(True)
        hl_top.addWidget(title_lbl, 1)
        hl_outer.addLayout(hl_top)

        hl_badges = QHBoxLayout()
        hl_badges.setContentsMargins(0, 0, 0, 0)
        hl_badges.setSpacing(8)

        src_badge = QLabel(f"Source: {o.source}")
        src_badge.setStyleSheet(
            f"color: {p.text_dim}; font-size: 11px; padding: 2px 6px; "
            f"border: 1px solid {p.border}; border-radius: 4px;"
        )
        hl_badges.addWidget(src_badge)

        if o.iq is not None and hasattr(o.iq, "__len__") and len(o.iq) > 0:
            iq_fs_str = f" @ {o.fs / 1e3:.1f} kHz" if o.fs else ""
            iq_badge = QLabel(f"● Cached IQ: {len(o.iq):,} samples{iq_fs_str}")
            iq_badge.setToolTip(
                "This overlay has its narrowband baseband IQ cached in memory.\n"
                "Downstream plugins (like FSK Demodulator) can re-run on it instantaneously."
            )
            iq_badge.setStyleSheet(
                "background-color: rgba(0, 204, 102, 0.15); color: #00cc66; "
                "border: 1px solid #00cc66; padding: 2px 8px; border-radius: 4px; "
                "font-size: 11px; font-weight: bold;"
            )
            hl_badges.addWidget(iq_badge)

        hl_badges.addStretch()
        hl_outer.addLayout(hl_badges)

        root.addWidget(header_card)

        # Resizable vertical splitter hosting Geometry, Hover Summary, and Metadata cards
        self.content_splitter = QSplitter(Qt.Orientation.Vertical, self)
        splitter_sizes = []

        # ── 2. Geometry Section ──────────────────────────────────────────
        geom_card = QFrame()
        geom_card.setObjectName("card")
        gl_outer = QVBoxLayout(geom_card)
        gl_outer.setContentsMargins(12, 8, 12, 10)
        gl_outer.setSpacing(6)

        geom_hdr = QHBoxLayout()
        lbl_g = QLabel("Geometry & Bounds")
        lbl_g.setObjectName("section_title")
        geom_hdr.addWidget(lbl_g)
        geom_hdr.addStretch()

        btn_copy_geom = QPushButton("Copy Geometry JSON")
        geom_dict = {
            "shape": o.shape.value,
            "t_start": o.t_start,
            "t_end": o.t_end,
            "t_center": o.t_center,
            "duration": o.duration,
            "f_start": o.f_start,
            "f_end": o.f_end,
            "f_center": o.f_center,
            "bandwidth": o.bandwidth,
        }
        btn_copy_geom.clicked.connect(
            lambda: self._copy_with_feedback(
                json.dumps(geom_dict, indent=2), btn_copy_geom, "Copy Geometry JSON"
            )
        )
        ensure_button_fits(btn_copy_geom, alt_texts=("Copied",))
        geom_hdr.addWidget(btn_copy_geom)
        gl_outer.addLayout(geom_hdr)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)

        geom_fields = [
            ("Start Time", _fmt_time(o.t_start), "Start Freq", _fmt_freq(o.f_start)),
            ("End Time", _fmt_time(o.t_end), "End Freq", _fmt_freq(o.f_end)),
            ("Center Time", _fmt_time(o.t_center), "Center Freq", _fmt_freq(o.f_center)),
            ("Duration (Δt)", _fmt_time(o.duration), "Bandwidth (Δf)", _fmt_freq(o.bandwidth)),
        ]
        for r_idx, (l1, v1, l2, v2) in enumerate(geom_fields):
            k1 = QLabel(l1)
            k1.setObjectName("field_label")
            e1 = QLineEdit(v1)
            e1.setReadOnly(True)
            e1.setMinimumHeight(24)
            e1.setCursorPosition(0)
            e1.setToolTip(v1)
            k2 = QLabel(l2)
            k2.setObjectName("field_label")
            e2 = QLineEdit(v2)
            e2.setReadOnly(True)
            e2.setMinimumHeight(24)
            e2.setCursorPosition(0)
            e2.setToolTip(v2)
            grid.addWidget(k1, r_idx, 0)
            grid.addWidget(e1, r_idx, 1)
            grid.addWidget(k2, r_idx, 2)
            grid.addWidget(e2, r_idx, 3)

        grid.setColumnStretch(1, 3)
        grid.setColumnStretch(3, 4)

        gl_outer.addLayout(grid)
        geom_card.setMinimumHeight(158)
        self.content_splitter.addWidget(geom_card)
        splitter_sizes.append(168)

        # ── 3. Full Hover Text (`hover_str`) ─────────────────────────────
        if o.hover_str:
            hover_card = QFrame()
            hover_card.setObjectName("card")
            hl_vbox = QVBoxLayout(hover_card)
            hl_vbox.setContentsMargins(12, 8, 12, 10)
            hl_vbox.setSpacing(6)

            h_hdr = QHBoxLayout()
            lbl_h = QLabel("Hover Summary / Decoded Text")
            lbl_h.setObjectName("section_title")
            h_hdr.addWidget(lbl_h)
            h_hdr.addStretch()

            markup_type = self._detect_markup(o.hover_str)

            if markup_type in ("markdown", "html"):
                btn_toggle_raw = QPushButton("Show Raw")
                ensure_button_fits(btn_toggle_raw, alt_texts=("Show Raw", "Show Formatted"))
                h_hdr.addWidget(btn_toggle_raw)
            else:
                btn_toggle_raw = None

            btn_copy_hover = QPushButton("Copy Text")
            btn_copy_hover.clicked.connect(
                lambda: self._copy_with_feedback(o.hover_str, btn_copy_hover, "Copy Text")
            )
            ensure_button_fits(btn_copy_hover, alt_texts=("Copied",), extra_horizontal_px=34)
            h_hdr.addWidget(btn_copy_hover)
            hl_vbox.addLayout(h_hdr)

            hover_edit = QTextBrowser()
            hover_edit.setObjectName("hover_browser")
            hover_edit.setReadOnly(True)
            hover_edit.setOpenExternalLinks(True)
            hover_edit.setMinimumHeight(64)

            showing_raw = False

            def _render_hover_content():
                if showing_raw:
                    hover_edit.setPlainText(o.hover_str)
                    hover_edit.setFont(QFont("Consolas", 10))
                    if btn_toggle_raw:
                        btn_toggle_raw.setText("Show Formatted")
                else:
                    if markup_type == "markdown":
                        from PyQt6.QtGui import QTextDocument
                        doc = QTextDocument()
                        doc.setMarkdown(o.hover_str)
                        html = doc.toHtml()
                        style_block = (
                            f"<style type='text/css'>"
                            f"body {{ color: {p.text_main}; font-family: 'Segoe UI', system-ui, sans-serif; font-size: 12px; }}"
                            f"table {{ border: 1px solid {p.border}; border-collapse: collapse; margin-top: 6px; margin-bottom: 6px; }}"
                            f"th, td {{ padding: 4px 8px; border: 1px solid {p.border}; font-size: 11px; }}"
                            f"th {{ background-color: {p.bg_widget}; color: {p.accent}; font-weight: bold; }}"
                            f"h3, h4 {{ margin-top: 2px; margin-bottom: 6px; color: {p.accent}; }}"
                            f"p {{ margin-top: 2px; margin-bottom: 4px; }}"
                            f"ul {{ margin-top: 2px; margin-bottom: 4px; padding-left: 18px; }}"
                            f"li {{ margin-top: 1px; margin-bottom: 1px; }}"
                            f"hr {{ height: 1px; background-color: {p.border}; border: none; margin: 6px 0; }}"
                            f"code {{ font-family: 'Consolas', 'Courier New', monospace; background-color: {p.bg_widget}; padding: 1px 3px; border-radius: 3px; }}"
                            f"</style>"
                        )
                        if "</head>" in html:
                            html = html.replace("</head>", style_block + "</head>")
                        hover_edit.setHtml(html)
                    elif markup_type == "html":
                        hover_edit.setHtml(o.hover_str)
                    else:
                        hover_edit.setPlainText(o.hover_str)
                        hover_edit.setFont(QFont("Consolas", 10))
                    if btn_toggle_raw:
                        btn_toggle_raw.setText("Show Raw")

            def _toggle_raw():
                nonlocal showing_raw
                showing_raw = not showing_raw
                _render_hover_content()

            if btn_toggle_raw:
                btn_toggle_raw.clicked.connect(_toggle_raw)

            _render_hover_content()
            hl_vbox.addWidget(hover_edit, 1)
            hover_card.setMinimumHeight(96)
            self.content_splitter.addWidget(hover_card)
            splitter_sizes.append(155)

        # ── 4. Visual Metadata Inspector (`o.metadata`) ──────────────────
        meta_card = QFrame()
        meta_card.setObjectName("card")
        ml_vbox = QVBoxLayout(meta_card)
        ml_vbox.setContentsMargins(12, 8, 12, 10)
        ml_vbox.setSpacing(6)

        meta = o.metadata if isinstance(o.metadata, dict) else {}
        m_hdr = QHBoxLayout()
        lbl_m = QLabel(f"Metadata Fields ({len(meta)})")
        lbl_m.setObjectName("section_title")
        m_hdr.addWidget(lbl_m)
        m_hdr.addStretch()

        if meta:
            btn_copy_all_meta = QPushButton("Copy All Metadata (JSON)")
            btn_copy_all_meta.clicked.connect(
                lambda: self._copy_with_feedback(
                    self._serialize_metadata(), btn_copy_all_meta, "Copy All Metadata (JSON)"
                )
            )
            ensure_button_fits(btn_copy_all_meta, alt_texts=("Copied",))
            m_hdr.addWidget(btn_copy_all_meta)

        ml_vbox.addLayout(m_hdr)

        if not meta:
            empty_lbl = QLabel("No metadata dictionary entries attached to this overlay.")
            empty_lbl.setStyleSheet(f"color: {p.text_dim}; font-style: italic; padding: 8px 0;")
            ml_vbox.addWidget(empty_lbl)
        else:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setStyleSheet("background: transparent;")

            content = QWidget()
            content_layout = QVBoxLayout(content)
            content_layout.setContentsMargins(0, 0, 4, 0)
            content_layout.setSpacing(6)

            key_font = QFont("Consolas", 10, QFont.Weight.Bold)
            fm_key = self.fontMetrics()
            max_key_w = max(
                (fm_key.horizontalAdvance(str(k)) for k in meta.keys()),
                default=100,
            )
            key_col_w = max(120, min(230, max_key_w + 28))

            for key, val in meta.items():
                row_w = QWidget()
                row_l = QHBoxLayout(row_w)
                row_l.setContentsMargins(0, 0, 0, 0)
                row_l.setSpacing(8)

                key_lbl = QLabel(str(key))
                key_lbl.setFont(key_font)
                key_lbl.setMinimumWidth(key_col_w)
                key_lbl.setMaximumWidth(key_col_w)
                key_lbl.setWordWrap(True)
                key_lbl.setToolTip(str(key))
                key_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
                key_lbl.setStyleSheet(
                    f"color: {p.accent}; font-family: 'Consolas', monospace; "
                    f"font-weight: bold; font-size: 12px; padding-top: 4px;"
                )
                row_l.addWidget(key_lbl)

                val_str = self._format_meta_val(val)
                if len(val_str) > 80 or "\n" in val_str:
                    val_widget = QPlainTextEdit()
                    val_widget.setReadOnly(True)
                    val_widget.setPlainText(val_str)
                    val_widget.setMinimumHeight(min(95, max(48, 22 * (1 + len(val_str) // 70))))
                    val_widget.setMaximumHeight(140)
                    row_l.addWidget(val_widget, 1)
                else:
                    val_widget = QLineEdit(val_str)
                    val_widget.setReadOnly(True)
                    row_l.addWidget(val_widget, 1)

                btn_cp = QPushButton("Copy")
                ensure_button_fits(btn_cp, alt_texts=("Copy", "Copied"), extra_horizontal_px=34)
                btn_cp.clicked.connect(
                    lambda _checked=False, s=val_str, b=btn_cp: self._copy_with_feedback(
                        s, b, "Copy"
                    )
                )
                row_l.addWidget(btn_cp, 0, Qt.AlignmentFlag.AlignTop)

                content_layout.addWidget(row_w)

            content_layout.addStretch()
            scroll.setWidget(content)
            ml_vbox.addWidget(scroll, 1)

        meta_card.setMinimumHeight(96)
        self.content_splitter.addWidget(meta_card)
        splitter_sizes.append(170)

        configure_splitter(self.content_splitter, sizes=splitter_sizes)
        root.addWidget(self.content_splitter, 1)

        # ── 5. Footer: Burst Actions & Dialog Controls ───────────────────
        has_cached_iq = getattr(o, "iq", None) is not None and len(o.iq) > 0
        can_analyze = (
            self.parent_window is not None
            and hasattr(self.parent_window, "analyze_overlay_in_tab")
            and (o.duration > 0 or has_cached_iq)
        )
        has_bits = overlay_has_bits(o)

        if can_analyze:
            actions_row = QHBoxLayout()
            actions_row.setSpacing(6)
            lbl_an = QLabel("Analyze in:")
            lbl_an.setObjectName("field_label")
            actions_row.addWidget(lbl_an)

            for label, mode_key in [
                ("Time Domain", "time"),
                ("Freq Domain", "freq"),
                ("Eye Diagram", "eye"),
                ("Scatter Plot", "constellation"),
            ]:
                btn_an = QPushButton(label)
                btn_an.setObjectName("accent_btn")
                btn_an.clicked.connect(
                    lambda _c=False, m=mode_key: self._on_analyze_clicked(m)
                )
                actions_row.addWidget(btn_an)

            actions_row.addStretch()
            root.addLayout(actions_row)

        footer = QHBoxLayout()
        footer.setSpacing(6)

        if has_bits:
            btn_orbit = QPushButton("Open in OrBit")
            btn_orbit.setObjectName("orbit_btn")
            btn_orbit.setToolTip(
                "Open this overlay's demodulated bits (metadata['bits']) in OrBit"
            )
            btn_orbit.clicked.connect(self._on_open_in_orbit)
            footer.addWidget(btn_orbit)

        if self.parent_window is not None and hasattr(self.parent_window, "marker_panel"):
            btn_edit = QPushButton("Edit Style / Geometry…")
            btn_edit.clicked.connect(self._on_edit_overlay)
            footer.addWidget(btn_edit)

        footer.addStretch()

        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        footer.addWidget(btn_close)

        root.addLayout(footer)

    def _format_meta_val(self, val: Any) -> str:
        if isinstance(val, float):
            return f"{val:.6g}"
        if isinstance(val, (dict, list, tuple)):
            try:
                return json.dumps(val, ensure_ascii=False)
            except Exception:
                return str(val)
        return str(val)

    def _serialize_metadata(self) -> str:
        def _default(obj):
            if hasattr(obj, "tolist"):
                return obj.tolist()
            return str(obj)

        try:
            return json.dumps(self.overlay.metadata, indent=2, default=_default)
        except Exception:
            return str(self.overlay.metadata)

    def _on_analyze_clicked(self, tab_type: str) -> None:
        if self.parent_window and hasattr(self.parent_window, "analyze_overlay_in_tab"):
            self.parent_window.analyze_overlay_in_tab(self.overlay, tab_type)

    def _on_open_in_orbit(self) -> None:
        if self.parent_window and hasattr(self.parent_window, "open_overlay_in_orbit"):
            self.parent_window.open_overlay_in_orbit(self.overlay)
            return

        from PyQt6.QtWidgets import QMessageBox

        ds_name = (self.overlay.display_str or "").strip() or "IQView Overlay"
        try:
            open_overlays_in_orbit([self.overlay], dataset_name=ds_name)
        except OrbitNotFoundError as exc:
            QMessageBox.warning(self, "Open in OrBit", str(exc))
        except Exception as exc:
            QMessageBox.warning(self, "Open in OrBit", f"Failed to launch OrBit:\n\n{exc}")

    def _on_edit_overlay(self) -> None:
        if self.parent_window and hasattr(self.parent_window, "marker_panel"):
            mp = self.parent_window.marker_panel
            if hasattr(mp, "_on_overlay_edit"):
                self.accept()
                mp._on_overlay_edit(self.overlay.id)
