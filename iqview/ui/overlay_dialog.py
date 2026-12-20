"""iqview/ui/overlay_dialog.py

Dialog for creating or editing a single Overlay.

Sections
--------
1. Shape selector (QComboBox)
2. Geometry editor   — stacked widget, one pane per shape
3. Style editor      — fill colour, alpha, border
4. Annotation editor — display_str, hover_str, tag_pos
"""

from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QButtonGroup,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .dialog_utils import auto_fit_dialog, enable_resizable_dialog
from .overlay import Overlay, OverlayShape, SHAPE_LABELS, TAG_POSITIONS
from .themes import get_main_stylesheet


# Reverse map: OverlayShape → human label
_SHAPE_TO_LABEL = {v: k for k, v in SHAPE_LABELS.items()}

_BIG = 1e15   # "infinite" spinbox limit


class OverlayDialog(QDialog):
    """
    Modal dialog for creating / editing an Overlay.

    Parameters
    ----------
    parent_window : SpectrogramWindow
        Used to read current view range for sensible geometry defaults.
    overlay       : Overlay | None
        If provided, the dialog opens pre-filled (edit mode).
        If None, a fresh overlay is initialised with view-range defaults.
    """

    def __init__(self, parent=None, parent_window=None, overlay: Optional[Overlay] = None):
        super().__init__(parent)
        self.parent_window = parent_window
        self._editing = overlay is not None
        if overlay is not None:
            import copy
            clone = copy.copy(overlay)
            clone.points = list(overlay.points) if overlay.points else []
            clone.metadata = dict(overlay.metadata) if overlay.metadata else {}
            self._overlay = clone
            self._initial_geom = (
                overlay.shape,
                list(overlay.points) if overlay.points else [],
                overlay.center,
            )
        else:
            self._overlay = Overlay()
            self._initial_geom = None

        enable_resizable_dialog(self)

        self.setWindowTitle("Edit Overlay" if self._editing else "Add Overlay")
        self.setModal(True)

        theme = "Dark"
        node = self.parent_window or self.parent()
        while node is not None:
            sm = getattr(node, "settings_mgr", None)
            if sm is not None:
                theme = str(sm.get("ui/theme", "Dark"))
                break
            pw = getattr(node, "parent_window", None)
            node = pw if pw is not None else (node.parent() if hasattr(node, "parent") else None)
        self.setStyleSheet(get_main_stylesheet(theme))

        self._geom_dirty = False
        self._populating = False
        self._build_ui()
        self._populate_from_overlay(self._overlay)
        auto_fit_dialog(self, preferred_size=(440, 520), min_size=(360, 380))

    def changeEvent(self, event) -> None:
        from PyQt6.QtCore import QEvent
        if event.type() == QEvent.Type.WindowStateChange and self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        super().changeEvent(event)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        # ── 1. Shape selector ──────────────────────────────────────────
        shape_row = QHBoxLayout()
        shape_row.addWidget(QLabel("Shape:"))
        self.cb_shape = QComboBox()
        for label in SHAPE_LABELS:
            self.cb_shape.addItem(label)
        shape_row.addWidget(self.cb_shape, 1)
        root.addLayout(shape_row)

        # Single unified scrollable form hosting Geometry, Style, Annotation, and Advanced
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        form_container = QWidget()
        body_lay = QVBoxLayout(form_container)
        body_lay.setContentsMargins(0, 0, 6, 4)
        body_lay.setSpacing(8)

        # ── 2. Geometry ────────────────────────────────────────────────
        geo_grp = QGroupBox("Geometry")
        geo_lay = QVBoxLayout(geo_grp)

        # Input mode toggle (shown for range shapes: RECT, X_REGION, Y_REGION)
        self._geom_mode_row = QWidget()
        mode_lay = QHBoxLayout(self._geom_mode_row)
        mode_lay.setContentsMargins(0, 0, 0, 0)
        mode_lay.setSpacing(10)
        mode_lay.addWidget(QLabel("Input mode:"))
        self.rb_center_span = QRadioButton("Center / Span")
        self.rb_start_end = QRadioButton("Start / End")
        self.rb_center_span.setChecked(True)
        self._geom_mode_group = QButtonGroup(self)
        self._geom_mode_group.addButton(self.rb_center_span)
        self._geom_mode_group.addButton(self.rb_start_end)
        mode_lay.addWidget(self.rb_center_span)
        mode_lay.addWidget(self.rb_start_end)
        mode_lay.addStretch(1)
        geo_lay.addWidget(self._geom_mode_row)

        self._geo_stack = QStackedWidget()

        # One pane per shape (order must match SHAPE_LABELS insertion order)
        self._panes: dict[str, QWidget] = {}
        self._panes["rect"]    = self._make_rect_pane()
        self._panes["line"]    = self._make_line_pane()
        self._panes["hline"]   = self._make_hline_pane()
        self._panes["xregion"] = self._make_xregion_pane()
        self._panes["yregion"] = self._make_yregion_pane()

        for pane in self._panes.values():
            self._geo_stack.addWidget(pane)

        geo_lay.addWidget(self._geo_stack)
        body_lay.addWidget(geo_grp)

        # Connect mode toggle & shape selector
        self.rb_center_span.toggled.connect(self._on_geom_mode_toggled)
        self.cb_shape.currentIndexChanged.connect(self._on_shape_changed)
        self._update_geom_mode_visibility(self._overlay.shape)

        # ── 3. Style ───────────────────────────────────────────────────
        style_grp = QGroupBox("Style")
        style_form = QFormLayout(style_grp)
        style_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)

        # Fill color
        self._fill_color = "#00aaff"
        self.btn_color = QPushButton()
        self.btn_color.setMinimumHeight(26)
        self._update_color_btn(self.btn_color, self._fill_color)
        self.btn_color.clicked.connect(lambda: self._pick_color('fill'))
        style_form.addRow("Fill Color:", self.btn_color)

        # Alpha
        alpha_row = QHBoxLayout()
        self.sld_alpha = QSlider(Qt.Orientation.Horizontal)
        self.sld_alpha.setRange(0, 100)
        self.sld_alpha.setValue(25)
        self.lbl_alpha = QLabel("25%")
        self.lbl_alpha.setMinimumWidth(36)
        self.sld_alpha.valueChanged.connect(
            lambda v: self.lbl_alpha.setText(f"{v}%"))
        alpha_row.addWidget(self.sld_alpha, 1)
        alpha_row.addWidget(self.lbl_alpha)
        style_form.addRow("Fill Opacity:", alpha_row)

        # Border width
        self.sp_border_w = QSpinBox()
        self.sp_border_w.setRange(0, 20)
        self.sp_border_w.setValue(2)
        style_form.addRow("Border Width (px):", self.sp_border_w)

        # Border color (with "use fill color" checkbox)
        border_color_row = QHBoxLayout()
        self._border_color = ""
        self.btn_border_color = QPushButton()
        self.btn_border_color.setMinimumHeight(26)
        self._update_color_btn(self.btn_border_color, self._fill_color)
        self.btn_border_color.clicked.connect(lambda: self._pick_color('border'))
        self.chk_border_auto = QCheckBox("Same as fill")
        self.chk_border_auto.setChecked(True)
        self.chk_border_auto.toggled.connect(self._on_border_auto_toggled)
        self.btn_border_color.setEnabled(False)
        border_color_row.addWidget(self.btn_border_color, 1)
        border_color_row.addWidget(self.chk_border_auto)
        style_form.addRow("Border Color:", border_color_row)

        # Border style
        self.cb_border_style = QComboBox()
        for s in ("solid", "dash", "dot", "dashdot"):
            self.cb_border_style.addItem(s.capitalize(), s)
        style_form.addRow("Border Style:", self.cb_border_style)

        body_lay.addWidget(style_grp)

        # ── 4. Annotation ──────────────────────────────────────────────
        ann_grp = QGroupBox("Annotation")
        ann_form = QFormLayout(ann_grp)
        ann_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)

        self.le_display = QLineEdit()
        self.le_display.setPlaceholderText("Short tag shown on overlay…")
        ann_form.addRow("Display tag:", self.le_display)

        self.te_hover = QPlainTextEdit()
        self.te_hover.setMinimumHeight(52)
        self.te_hover.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.te_hover.setPlaceholderText("Longer text shown on mouse hover…")
        ann_form.addRow("Hover text:", self.te_hover)

        self.cb_tag_pos = QComboBox()
        for pos in TAG_POSITIONS:
            self.cb_tag_pos.addItem(pos.replace("-", " ").title(), pos)
        ann_form.addRow("Tag position:", self.cb_tag_pos)

        body_lay.addWidget(ann_grp)

        # ── 5. Advanced ────────────────────────────────────────────────
        adv_grp = QGroupBox("Advanced")
        adv_form = QFormLayout(adv_grp)
        adv_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)

        self.sp_z_order = QSpinBox()
        self.sp_z_order.setRange(0, 100)
        self.sp_z_order.setValue(8)
        adv_form.addRow("Z Order:", self.sp_z_order)

        self.le_source = QLineEdit()
        self.le_source.setPlaceholderText("user")
        self.le_source.setText("user")
        adv_form.addRow("Source:", self.le_source)

        body_lay.addWidget(adv_grp)
        body_lay.addStretch(1)
        scroll.setWidget(form_container)
        root.addWidget(scroll, 1)

        # ── Dialog buttons ─────────────────────────────────────────────
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok |
            QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    # ── Geometry panes ─────────────────────────────────────────────────

    def _make_rect_pane(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        t_min, t_max, f_lo, f_hi = self._default_view_range()

        self._rect_mode_stack = QStackedWidget()

        # Page 0: Center / Span
        cs_w = QWidget()
        cs_f = QFormLayout(cs_w)
        cs_f.setContentsMargins(0, 0, 0, 0)
        self.rect_t_center = self._dspin((t_min + t_max) / 2.0, -_BIG, _BIG, "s")
        self.rect_t_span   = self._dspin(max(0.0, t_max - t_min), 0.0, _BIG, "s")
        self.rect_f_center = self._dspin((f_lo + f_hi) / 2.0, -_BIG, _BIG, "Hz")
        self.rect_f_span   = self._dspin(max(0.0, f_hi - f_lo), 0.0, _BIG, "Hz")
        cs_f.addRow("Time Center:", self.rect_t_center)
        cs_f.addRow("Time Span:",   self.rect_t_span)
        cs_f.addRow("Freq Center:", self.rect_f_center)
        cs_f.addRow("Freq Span:",   self.rect_f_span)
        self._rect_bounds_lbl = QLabel()
        self._rect_bounds_lbl.setStyleSheet("color: #888; font-size: 10px;")
        self._rect_bounds_lbl.setWordWrap(True)
        cs_f.addRow(self._rect_bounds_lbl)
        self._rect_mode_stack.addWidget(cs_w)

        # Page 1: Start / End
        se_w = QWidget()
        se_f = QFormLayout(se_w)
        se_f.setContentsMargins(0, 0, 0, 0)
        self.rect_t_min = self._dspin(t_min, -_BIG, _BIG, "s")
        self.rect_t_max = self._dspin(t_max, -_BIG, _BIG, "s")
        self.rect_f_min = self._dspin(f_lo,  -_BIG, _BIG, "Hz")
        self.rect_f_max = self._dspin(f_hi,  -_BIG, _BIG, "Hz")
        se_f.addRow("Time Start:", self.rect_t_min)
        se_f.addRow("Time End:",   self.rect_t_max)
        se_f.addRow("Freq Start:", self.rect_f_min)
        se_f.addRow("Freq End:",   self.rect_f_max)
        self._rect_cs_lbl = QLabel()
        self._rect_cs_lbl.setStyleSheet("color: #888; font-size: 10px;")
        self._rect_cs_lbl.setWordWrap(True)
        se_f.addRow(self._rect_cs_lbl)
        self._rect_mode_stack.addWidget(se_w)

        lay.addWidget(self._rect_mode_stack)

        for sb in (self.rect_t_center, self.rect_t_span, self.rect_f_center, self.rect_f_span):
            sb.valueChanged.connect(self._on_rect_cs_changed)
        for sb in (self.rect_t_min, self.rect_t_max, self.rect_f_min, self.rect_f_max):
            sb.valueChanged.connect(self._on_rect_se_changed)
        self._update_rect_bounds_label()
        self._update_rect_cs_label()
        return w

    def _make_line_pane(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        t_min, t_max, _, _ = self._default_view_range()
        self.line_t = self._dspin((t_min + t_max) / 2, -_BIG, _BIG, "s")
        self.line_t.valueChanged.connect(self._mark_geom_dirty)
        f.addRow("Time Position:", self.line_t)
        return w

    def _make_hline_pane(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        _, _, f_lo, f_hi = self._default_view_range()
        self.hline_f = self._dspin((f_lo + f_hi) / 2, -_BIG, _BIG, "Hz")
        self.hline_f.valueChanged.connect(self._mark_geom_dirty)
        f.addRow("Freq Position:", self.hline_f)
        return w

    def _make_xregion_pane(self) -> QWidget:
        """X-Region: time range (center/span or start/end) — covers full frequency range."""
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        t_min, t_max, _, _ = self._default_view_range()
        t_q = (t_max - t_min) / 4.0
        t0_def = t_min + t_q
        t1_def = t_min + 3.0 * t_q

        self._xreg_mode_stack = QStackedWidget()

        # Page 0: Center / Span
        cs_w = QWidget()
        cs_f = QFormLayout(cs_w)
        cs_f.setContentsMargins(0, 0, 0, 0)
        self.xreg_t_center = self._dspin((t0_def + t1_def) / 2.0, -_BIG, _BIG, "s")
        self.xreg_t_span   = self._dspin(max(0.0, t1_def - t0_def), 0.0, _BIG, "s")
        cs_f.addRow("Time Center:", self.xreg_t_center)
        cs_f.addRow("Time Span:",   self.xreg_t_span)
        self._xreg_bounds_lbl = QLabel()
        self._xreg_bounds_lbl.setStyleSheet("color: #888; font-size: 10px;")
        self._xreg_bounds_lbl.setWordWrap(True)
        cs_f.addRow(self._xreg_bounds_lbl)
        self._xreg_mode_stack.addWidget(cs_w)

        # Page 1: Start / End
        se_w = QWidget()
        se_f = QFormLayout(se_w)
        se_f.setContentsMargins(0, 0, 0, 0)
        self.xreg_t0 = self._dspin(t0_def, -_BIG, _BIG, "s")
        self.xreg_t1 = self._dspin(t1_def, -_BIG, _BIG, "s")
        se_f.addRow("Time Start:", self.xreg_t0)
        se_f.addRow("Time End:",   self.xreg_t1)
        self._xreg_cs_lbl = QLabel()
        self._xreg_cs_lbl.setStyleSheet("color: #888; font-size: 10px;")
        self._xreg_cs_lbl.setWordWrap(True)
        se_f.addRow(self._xreg_cs_lbl)
        self._xreg_mode_stack.addWidget(se_w)

        lay.addWidget(self._xreg_mode_stack)

        note = QLabel("Fills the entire frequency axis across the specified time range.")
        note.setStyleSheet("color: #888; font-size: 10px;")
        note.setWordWrap(True)
        lay.addWidget(note)

        for sb in (self.xreg_t_center, self.xreg_t_span):
            sb.valueChanged.connect(self._on_xreg_cs_changed)
        for sb in (self.xreg_t0, self.xreg_t1):
            sb.valueChanged.connect(self._on_xreg_se_changed)
        self._update_xreg_bounds_label()
        self._update_xreg_cs_label()
        return w

    def _make_yregion_pane(self) -> QWidget:
        """Y-Region: frequency range (center/span or start/end) — covers full time range."""
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        _, _, f_lo, f_hi = self._default_view_range()
        f_q = (f_hi - f_lo) / 4.0
        f0_def = f_lo + f_q
        f1_def = f_lo + 3.0 * f_q

        self._yreg_mode_stack = QStackedWidget()

        # Page 0: Center / Span
        cs_w = QWidget()
        cs_f = QFormLayout(cs_w)
        cs_f.setContentsMargins(0, 0, 0, 0)
        self.yreg_f_center = self._dspin((f0_def + f1_def) / 2.0, -_BIG, _BIG, "Hz")
        self.yreg_f_span   = self._dspin(max(0.0, f1_def - f0_def), 0.0, _BIG, "Hz")
        cs_f.addRow("Freq Center:", self.yreg_f_center)
        cs_f.addRow("Freq Span:",   self.yreg_f_span)
        self._yreg_bounds_lbl = QLabel()
        self._yreg_bounds_lbl.setStyleSheet("color: #888; font-size: 10px;")
        self._yreg_bounds_lbl.setWordWrap(True)
        cs_f.addRow(self._yreg_bounds_lbl)
        self._yreg_mode_stack.addWidget(cs_w)

        # Page 1: Start / End
        se_w = QWidget()
        se_f = QFormLayout(se_w)
        se_f.setContentsMargins(0, 0, 0, 0)
        self.yreg_f0 = self._dspin(f0_def, -_BIG, _BIG, "Hz")
        self.yreg_f1 = self._dspin(f1_def, -_BIG, _BIG, "Hz")
        se_f.addRow("Freq Start:", self.yreg_f0)
        se_f.addRow("Freq End:",   self.yreg_f1)
        self._yreg_cs_lbl = QLabel()
        self._yreg_cs_lbl.setStyleSheet("color: #888; font-size: 10px;")
        self._yreg_cs_lbl.setWordWrap(True)
        se_f.addRow(self._yreg_cs_lbl)
        self._yreg_mode_stack.addWidget(se_w)

        lay.addWidget(self._yreg_mode_stack)

        note = QLabel("Fills the entire time axis across the specified frequency range.")
        note.setStyleSheet("color: #888; font-size: 10px;")
        note.setWordWrap(True)
        lay.addWidget(note)

        for sb in (self.yreg_f_center, self.yreg_f_span):
            sb.valueChanged.connect(self._on_yreg_cs_changed)
        for sb in (self.yreg_f0, self.yreg_f1):
            sb.valueChanged.connect(self._on_yreg_se_changed)
        self._update_yreg_bounds_label()
        self._update_yreg_cs_label()
        return w


    # ── Helpers ────────────────────────────────────────────────────────

    @staticmethod
    def _fmt_bound(val: float, decimals: int) -> str:
        s = f"{val:.{decimals}f}".rstrip("0").rstrip(".")
        return "0" if s in ("", "-0") else s

    def _mark_geom_dirty(self) -> None:
        if not getattr(self, "_populating", False):
            self._geom_dirty = True

    def _update_geom_mode_visibility(self, shape: OverlayShape) -> None:
        show = shape in (OverlayShape.RECT, OverlayShape.X_REGION, OverlayShape.Y_REGION)
        self._geom_mode_row.setVisible(show)

    @staticmethod
    def _set_spin_silent(sb: QDoubleSpinBox, val: float) -> None:
        sb.blockSignals(True)
        sb.setValue(val)
        sb.blockSignals(False)

    def _on_geom_mode_toggled(self, use_center_span: bool) -> None:
        # Before the user edits geometry, both sets of spinboxes already hold the
        # exact populated values from the original overlay — don't overwrite them
        # with rounded round-trip conversions.
        if self._geom_dirty:
            if use_center_span:
                # Start / End -> Center / Span
                t0 = min(self.rect_t_min.value(), self.rect_t_max.value())
                t1 = max(self.rect_t_min.value(), self.rect_t_max.value())
                f0 = min(self.rect_f_min.value(), self.rect_f_max.value())
                f1 = max(self.rect_f_min.value(), self.rect_f_max.value())
                self._set_spin_silent(self.rect_t_center, (t0 + t1) / 2.0)
                self._set_spin_silent(self.rect_t_span,   t1 - t0)
                self._set_spin_silent(self.rect_f_center, (f0 + f1) / 2.0)
                self._set_spin_silent(self.rect_f_span,   f1 - f0)

                xt0 = min(self.xreg_t0.value(), self.xreg_t1.value())
                xt1 = max(self.xreg_t0.value(), self.xreg_t1.value())
                self._set_spin_silent(self.xreg_t_center, (xt0 + xt1) / 2.0)
                self._set_spin_silent(self.xreg_t_span,   xt1 - xt0)

                yf0 = min(self.yreg_f0.value(), self.yreg_f1.value())
                yf1 = max(self.yreg_f0.value(), self.yreg_f1.value())
                self._set_spin_silent(self.yreg_f_center, (yf0 + yf1) / 2.0)
                self._set_spin_silent(self.yreg_f_span,   yf1 - yf0)
            else:
                # Center / Span -> Start / End
                tc, ts = self.rect_t_center.value(), self.rect_t_span.value()
                fc, fs = self.rect_f_center.value(), self.rect_f_span.value()
                self._set_spin_silent(self.rect_t_min, tc - ts / 2.0)
                self._set_spin_silent(self.rect_t_max, tc + ts / 2.0)
                self._set_spin_silent(self.rect_f_min, fc - fs / 2.0)
                self._set_spin_silent(self.rect_f_max, fc + fs / 2.0)

                xtc, xts = self.xreg_t_center.value(), self.xreg_t_span.value()
                self._set_spin_silent(self.xreg_t0, xtc - xts / 2.0)
                self._set_spin_silent(self.xreg_t1, xtc + xts / 2.0)

                yfc, yfs = self.yreg_f_center.value(), self.yreg_f_span.value()
                self._set_spin_silent(self.yreg_f0, yfc - yfs / 2.0)
                self._set_spin_silent(self.yreg_f1, yfc + yfs / 2.0)

        if use_center_span:
            self._update_rect_bounds_label()
            self._update_xreg_bounds_label()
            self._update_yreg_bounds_label()
            mode_idx = 0
        else:
            self._update_rect_cs_label()
            self._update_xreg_cs_label()
            self._update_yreg_cs_label()
            mode_idx = 1

        self._rect_mode_stack.setCurrentIndex(mode_idx)
        self._xreg_mode_stack.setCurrentIndex(mode_idx)
        self._yreg_mode_stack.setCurrentIndex(mode_idx)

    def _on_rect_cs_changed(self) -> None:
        self._mark_geom_dirty()
        self._update_rect_bounds_label()

    def _on_rect_se_changed(self) -> None:
        self._mark_geom_dirty()
        self._update_rect_cs_label()

    def _on_xreg_cs_changed(self) -> None:
        self._mark_geom_dirty()
        self._update_xreg_bounds_label()

    def _on_xreg_se_changed(self) -> None:
        self._mark_geom_dirty()
        self._update_xreg_cs_label()

    def _on_yreg_cs_changed(self) -> None:
        self._mark_geom_dirty()
        self._update_yreg_bounds_label()

    def _on_yreg_se_changed(self) -> None:
        self._mark_geom_dirty()
        self._update_yreg_cs_label()

    def _update_rect_bounds_label(self) -> None:
        tc, ts = self.rect_t_center.value(), self.rect_t_span.value()
        fc, fs = self.rect_f_center.value(), self.rect_f_span.value()
        t0, t1 = tc - ts / 2.0, tc + ts / 2.0
        f0, f1 = fc - fs / 2.0, fc + fs / 2.0
        self._rect_bounds_lbl.setText(
            f"Time: {self._fmt_bound(t0, 9)} s to {self._fmt_bound(t1, 9)} s\n"
            f"Freq: {self._fmt_bound(f0, 6)} Hz to {self._fmt_bound(f1, 6)} Hz"
        )

    def _update_rect_cs_label(self) -> None:
        t0 = min(self.rect_t_min.value(), self.rect_t_max.value())
        t1 = max(self.rect_t_min.value(), self.rect_t_max.value())
        f0 = min(self.rect_f_min.value(), self.rect_f_max.value())
        f1 = max(self.rect_f_min.value(), self.rect_f_max.value())
        self._rect_cs_lbl.setText(
            f"Time: center {self._fmt_bound((t0 + t1) / 2.0, 9)} s, span {self._fmt_bound(t1 - t0, 9)} s\n"
            f"Freq: center {self._fmt_bound((f0 + f1) / 2.0, 6)} Hz, span {self._fmt_bound(f1 - f0, 6)} Hz"
        )

    def _update_xreg_bounds_label(self) -> None:
        tc, ts = self.xreg_t_center.value(), self.xreg_t_span.value()
        t0, t1 = tc - ts / 2.0, tc + ts / 2.0
        self._xreg_bounds_lbl.setText(
            f"Time: {self._fmt_bound(t0, 9)} s to {self._fmt_bound(t1, 9)} s"
        )

    def _update_xreg_cs_label(self) -> None:
        t0 = min(self.xreg_t0.value(), self.xreg_t1.value())
        t1 = max(self.xreg_t0.value(), self.xreg_t1.value())
        self._xreg_cs_lbl.setText(
            f"Time: center {self._fmt_bound((t0 + t1) / 2.0, 9)} s, span {self._fmt_bound(t1 - t0, 9)} s"
        )

    def _update_yreg_bounds_label(self) -> None:
        fc, fs = self.yreg_f_center.value(), self.yreg_f_span.value()
        f0, f1 = fc - fs / 2.0, fc + fs / 2.0
        self._yreg_bounds_lbl.setText(
            f"Freq: {self._fmt_bound(f0, 6)} Hz to {self._fmt_bound(f1, 6)} Hz"
        )

    def _update_yreg_cs_label(self) -> None:
        f0 = min(self.yreg_f0.value(), self.yreg_f1.value())
        f1 = max(self.yreg_f0.value(), self.yreg_f1.value())
        self._yreg_cs_lbl.setText(
            f"Freq: center {self._fmt_bound((f0 + f1) / 2.0, 6)} Hz, span {self._fmt_bound(f1 - f0, 6)} Hz"
        )

    @staticmethod
    def _dspin(value: float, lo: float, hi: float, suffix: str = "") -> QDoubleSpinBox:
        sb = QDoubleSpinBox()
        sb.setRange(lo, hi)
        sb.setDecimals(9 if suffix == "s" else 6)
        sb.setValue(value)
        if suffix:
            sb.setSuffix(f" {suffix}")
        sb.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        return sb

    def _default_view_range(self):
        try:
            sv = self.parent_window.spectrogram_view
            xr, yr = sv.plot_item.viewRange()
            if getattr(sv, "is_waterfall", False):
                return min(yr[0], yr[1]), max(yr[0], yr[1]), min(xr[0], xr[1]), max(xr[0], xr[1])
            return min(xr[0], xr[1]), max(xr[0], xr[1]), min(yr[0], yr[1]), max(yr[0], yr[1])
        except Exception:
            return 0.0, 1.0, -5e6, 5e6

    def _default_center(self):
        t_min, t_max, f_lo, f_hi = self._default_view_range()
        return (t_min + t_max) / 2, (f_lo + f_hi) / 2

    def _update_color_btn(self, btn: QPushButton, hex_color: str) -> None:
        btn.setStyleSheet(
            f"QPushButton {{ background-color: {hex_color}; "
            f"border: 1px solid #888; border-radius: 3px; }}"
        )
        btn.setText(hex_color)

    def _pick_color(self, target: str) -> None:
        current = self._fill_color if target == 'fill' else (
            self._border_color or self._fill_color)
        color = QColorDialog.getColor(QColor(current), self, "Choose colour")
        if not color.isValid():
            return
        hex_color = color.name()
        if target == 'fill':
            self._fill_color = hex_color
            self._update_color_btn(self.btn_color, hex_color)
            if self.chk_border_auto.isChecked():
                self._update_color_btn(self.btn_border_color, hex_color)
        else:
            self._border_color = hex_color
            self._update_color_btn(self.btn_border_color, hex_color)

    def _on_border_auto_toggled(self, checked: bool) -> None:
        self.btn_border_color.setEnabled(not checked)
        if checked:
            self._border_color = ""
            self._update_color_btn(self.btn_border_color, self._fill_color)

    def _on_shape_changed(self, index: int) -> None:
        self._geo_stack.setCurrentIndex(index)
        shape = SHAPE_LABELS.get(self.cb_shape.currentText(), OverlayShape.RECT)
        self._update_geom_mode_visibility(shape)
        self._mark_geom_dirty()

    # ------------------------------------------------------------------
    # Populate from existing overlay (edit mode)
    # ------------------------------------------------------------------

    def _populate_from_overlay(self, overlay: Overlay) -> None:
        self._populating = True
        try:
            # Shape
            label = _SHAPE_TO_LABEL.get(overlay.shape, "Rectangle")
            idx = self.cb_shape.findText(label)
            if idx >= 0:
                self.cb_shape.setCurrentIndex(idx)
                self._geo_stack.setCurrentIndex(idx)

            shape = overlay.shape
            self._update_geom_mode_visibility(shape)

            # Geometry (populate both Center/Span and Start/End representations)
            if shape == OverlayShape.RECT and len(overlay.points) >= 2:
                t0 = min(overlay.points[0][0], overlay.points[1][0])
                t1 = max(overlay.points[0][0], overlay.points[1][0])
                f0 = min(overlay.points[0][1], overlay.points[1][1])
                f1 = max(overlay.points[0][1], overlay.points[1][1])
                self.rect_t_min.setValue(t0)
                self.rect_t_max.setValue(t1)
                self.rect_f_min.setValue(f0)
                self.rect_f_max.setValue(f1)
                self.rect_t_center.setValue((t0 + t1) / 2.0)
                self.rect_t_span.setValue(t1 - t0)
                self.rect_f_center.setValue((f0 + f1) / 2.0)
                self.rect_f_span.setValue(f1 - f0)
                self._update_rect_bounds_label()
                self._update_rect_cs_label()

            elif shape == OverlayShape.LINE and overlay.points:
                self.line_t.setValue(overlay.points[0][0])

            elif shape == OverlayShape.HLINE and overlay.points:
                self.hline_f.setValue(overlay.points[0][1])

            elif shape == OverlayShape.X_REGION and len(overlay.points) >= 2:
                t0 = min(overlay.points[0][0], overlay.points[1][0])
                t1 = max(overlay.points[0][0], overlay.points[1][0])
                self.xreg_t0.setValue(t0)
                self.xreg_t1.setValue(t1)
                self.xreg_t_center.setValue((t0 + t1) / 2.0)
                self.xreg_t_span.setValue(t1 - t0)
                self._update_xreg_bounds_label()
                self._update_xreg_cs_label()

            elif shape == OverlayShape.Y_REGION and len(overlay.points) >= 2:
                f0 = min(overlay.points[0][1], overlay.points[1][1])
                f1 = max(overlay.points[0][1], overlay.points[1][1])
                self.yreg_f0.setValue(f0)
                self.yreg_f1.setValue(f1)
                self.yreg_f_center.setValue((f0 + f1) / 2.0)
                self.yreg_f_span.setValue(f1 - f0)
                self._update_yreg_bounds_label()
                self._update_yreg_cs_label()
        finally:
            self._populating = False
            self._geom_dirty = False

        # Style
        self._fill_color = overlay.color
        self._update_color_btn(self.btn_color, overlay.color)
        self.sld_alpha.setValue(int(overlay.alpha * 100))
        self.sp_border_w.setValue(overlay.border_width)

        if overlay.border_color:
            self._border_color = overlay.border_color
            self.chk_border_auto.setChecked(False)
            self.btn_border_color.setEnabled(True)
            self._update_color_btn(self.btn_border_color, overlay.border_color)
        else:
            self.chk_border_auto.setChecked(True)
            self._update_color_btn(self.btn_border_color, overlay.color)

        bi = self.cb_border_style.findData(overlay.border_style)
        if bi >= 0:
            self.cb_border_style.setCurrentIndex(bi)

        # Annotation
        self.le_display.setText(overlay.display_str)
        self.te_hover.setPlainText(overlay.hover_str)
        ti = self.cb_tag_pos.findData(overlay.tag_pos)
        if ti >= 0:
            self.cb_tag_pos.setCurrentIndex(ti)

        # Advanced
        self.sp_z_order.setValue(overlay.z_order)
        self.le_source.setText(overlay.source)

    # ------------------------------------------------------------------
    # Build an Overlay from the dialog values
    # ------------------------------------------------------------------

    def get_overlay(self) -> Overlay:
        """Return an Overlay populated from the current dialog state."""
        o = self._overlay if self._editing else Overlay()

        # Shape
        shape_label = self.cb_shape.currentText()
        o.shape = SHAPE_LABELS.get(shape_label, OverlayShape.RECT)

        # Geometry — preserve exact original points if the user did not edit geometry
        use_center_span = self.rb_center_span.isChecked()
        if (
            self._initial_geom is not None
            and o.shape == self._initial_geom[0]
            and len(self._initial_geom[1]) > 0
            and not self._geom_dirty
        ):
            o.points = list(self._initial_geom[1])
            o.center = self._initial_geom[2]
        elif o.shape == OverlayShape.RECT:
            if use_center_span:
                tc, ts = self.rect_t_center.value(), self.rect_t_span.value()
                fc, fs = self.rect_f_center.value(), self.rect_f_span.value()
                t_half, f_half = ts / 2.0, fs / 2.0
                o.points = [
                    (tc - t_half, fc - f_half),
                    (tc + t_half, fc + f_half),
                ]
            else:
                t0, t1 = self.rect_t_min.value(), self.rect_t_max.value()
                f0, f1 = self.rect_f_min.value(), self.rect_f_max.value()
                o.points = [
                    (min(t0, t1), min(f0, f1)),
                    (max(t0, t1), max(f0, f1)),
                ]
            o.center = None

        elif o.shape == OverlayShape.LINE:
            o.points = [(self.line_t.value(), 0.0)]
            o.center = None

        elif o.shape == OverlayShape.HLINE:
            o.points = [(0.0, self.hline_f.value())]
            o.center = None

        elif o.shape == OverlayShape.X_REGION:
            if use_center_span:
                tc, ts = self.xreg_t_center.value(), self.xreg_t_span.value()
                t_half = ts / 2.0
                o.points = [(tc - t_half, 0.0), (tc + t_half, 0.0)]
            else:
                t0, t1 = self.xreg_t0.value(), self.xreg_t1.value()
                o.points = [(min(t0, t1), 0.0), (max(t0, t1), 0.0)]
            o.center = None

        elif o.shape == OverlayShape.Y_REGION:
            if use_center_span:
                fc, fs = self.yreg_f_center.value(), self.yreg_f_span.value()
                f_half = fs / 2.0
                o.points = [(0.0, fc - f_half), (0.0, fc + f_half)]
            else:
                f0, f1 = self.yreg_f0.value(), self.yreg_f1.value()
                o.points = [(0.0, min(f0, f1)), (0.0, max(f0, f1))]
            o.center = None

        # Style
        o.color        = self._fill_color
        o.alpha        = self.sld_alpha.value() / 100.0
        o.border_width = self.sp_border_w.value()
        o.border_color = "" if self.chk_border_auto.isChecked() else self._border_color
        o.border_style = self.cb_border_style.currentData() or "solid"

        # Annotation
        o.display_str = self.le_display.text().strip()
        o.hover_str   = self.te_hover.toPlainText().strip()
        o.tag_pos     = self.cb_tag_pos.currentData() or "center"

        # Advanced
        o.z_order = self.sp_z_order.value()
        o.source  = self.le_source.text().strip() or "user"

        # Invalidate cached IQ on the returned copy if geometry changed
        if self._initial_geom is not None:
            new_geom = (o.shape, list(o.points) if o.points else [], o.center)
            if new_geom != self._initial_geom:
                o.iq = None
                o.fs = None

        return o
