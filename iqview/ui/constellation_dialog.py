"""iqview/ui/constellation_dialog.py

Interactive Scatter Plot / Constellation tab for IQView.
Allows dynamic tuning of downsampling factor, sample timing offset,
carrier phase, and 3-tier frequency offset for complex IQ signals.

Features:
 - Integer Downsampling Factor N (with Baud Rate info)
 - Dynamic Sample Offset slider ranging from 0 to N-1
 - Two-tier (Coarse + Fine) Carrier Phase sliders centered at 0°
 - Three-tier (Coarse + Medium + Fine) Frequency Offset sliders dynamically scaled with fs
 - Mini waveform overview with two draggable range handles
 - Plot controls: Point size, trajectory lines, quadrant crosshairs, unit circle
 - High-contrast Dark/Light theme integration with fully functional spinbox buttons
"""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QSpinBox, QDoubleSpinBox,
    QFrame, QSizePolicy, QFormLayout, QGroupBox,
    QSlider, QCheckBox,
)

from .themes import get_palette
from .widgets import key_event_to_name, format_tooltip_with_keybind

# ── Constants ────────────────────────────────────────────────────────────────

MAX_CONSTELLATION_SAMPLES = 500_000   # hard cap to keep rendering ultra-fast

# ── Constellation DSP Core ───────────────────────────────────────────────────

def _process_constellation(samples: np.ndarray, rate: float,
                           downsample_factor: int, sample_offset: int,
                           phase_deg: float, freq_hz: float) -> np.ndarray:
    """
    Applies frequency offset correction, phase rotation, and downsampling.
    """
    n = len(samples)
    if n == 0 or downsample_factor < 1:
        return np.empty(0, dtype=np.complex64)

    # 1. Frequency Offset Correction: e^(-j 2pi f_offset t)
    if abs(freq_hz) > 1e-9 and rate > 0:
        t = np.arange(n, dtype=np.float64) / rate
        cfo_corr = np.exp(-1j * 2.0 * np.pi * freq_hz * t).astype(np.complex64)
        samples = samples * cfo_corr

    # 2. Carrier Phase Rotation: e^(j rad)
    if abs(phase_deg) > 1e-9:
        phase_rad = np.radians(phase_deg)
        samples = samples * np.complex64(np.exp(1j * phase_rad))

    # 3. Downsampling with Sample Offset
    offset = min(max(0, int(sample_offset)), downsample_factor - 1)
    downsampled = samples[offset::downsample_factor]
    return downsampled


# ── Main View Widget ─────────────────────────────────────────────────────────

class ConstellationView(QWidget):
    """
    Tab widget containing the interactive scatter plot / constellation viewer.

    Parameters
    ----------
    samples : np.ndarray  complex (or real) IQ samples
    sample_rate : float   samples per second
    parent_window :       SpectrogramWindow — used for theme
    """

    # Expose for DetachableTabBar ghost preview
    is_spectrogram = False

    def __init__(self, samples: np.ndarray, sample_rate: float,
                 parent_window=None, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.parent_window = parent_window
        self.settings_mgr = parent_window.settings_mgr if parent_window else None

        # ── Data ────────────────────────────────────────────────────────────
        self._raw_samples = samples.astype(np.complex64) if np.iscomplexobj(samples) else samples.astype(np.float32) + 0j
        self._rate = float(sample_rate)

        # Truncate to max allowed
        if len(self._raw_samples) > MAX_CONSTELLATION_SAMPLES:
            self._raw_samples = self._raw_samples[:MAX_CONSTELLATION_SAMPLES]

        self._trunc_samples = self._raw_samples   # range-limited sub-segment
        self._trunc_start = 0                     # index into _raw_samples
        self._trunc_end = len(self._raw_samples)

        # DSP parameters
        self._downsample_factor = 1
        self._sample_offset = 0
        self._phase_coarse = 0.0     # [-180, +180] deg
        self._phase_fine = 0.0       # [-5, +5] deg
        self._freq_coarse = 0.0      # [-rate/2, +rate/2] Hz
        self._freq_medium = 0.0      # [-coarse/1000, +coarse/1000] Hz
        self._freq_fine = 0.0        # [-medium/1000, +medium/1000] Hz

        # Plot customization
        self._point_size = 4
        self._show_trajectory = False
        self._show_crosshairs = False

        # Suppress recursive slider signal loops
        self._updating = False

        # ── Layout ──────────────────────────────────────────────────────────
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        # ── Options toolbar ─────────────────────────────────────────────────
        self._build_options_toolbar(root)

        # ── Main scatter plot ───────────────────────────────────────────────
        self._plot_widget = pg.PlotWidget()
        self._plot_item = self._plot_widget.getPlotItem()
        self._plot_item.setMenuEnabled(False)
        self._plot_item.hideButtons()
        self._plot_item.showGrid(x=self._show_crosshairs, y=self._show_crosshairs, alpha=0.2)
        self._plot_item.setLabel('bottom', 'In-Phase (I)')
        self._plot_item.setLabel('left', 'Quadrature (Q)')
        self._plot_item.setAspectLocked(True, 1.0)

        # Crosshairs at I=0, Q=0
        self._cross_v = pg.InfiniteLine(pos=0, angle=90, pen=pg.mkPen('#555555', width=1, style=Qt.PenStyle.DashLine))
        self._cross_h = pg.InfiniteLine(pos=0, angle=0, pen=pg.mkPen('#555555', width=1, style=Qt.PenStyle.DashLine))
        self._cross_v.setVisible(self._show_crosshairs)
        self._cross_h.setVisible(self._show_crosshairs)
        self._plot_item.addItem(self._cross_v, ignoreBounds=True)
        self._plot_item.addItem(self._cross_h, ignoreBounds=True)

        # Unit Circle reference (ignoreBounds=True so autoRange fits low-amplitude constellations)
        t_circle = np.linspace(0, 2 * np.pi, 200)
        self._unit_circle = pg.PlotDataItem(
            np.cos(t_circle), np.sin(t_circle),
            pen=pg.mkPen('#444444', width=1, style=Qt.PenStyle.DotLine)
        )
        self._unit_circle.setVisible(self._show_crosshairs)
        self._plot_item.addItem(self._unit_circle, ignoreBounds=True)

        # Constellation data item
        self._scatter_item = pg.PlotDataItem(
            pen=None,
            symbol='o',
            symbolSize=self._point_size,
            symbolPen=None,
            symbolBrush=pg.mkBrush('#0072BD')
        )
        from PyQt6.QtWidgets import QSplitter
        from .dialog_utils import configure_splitter, ensure_button_fits

        self._main_splitter = QSplitter(Qt.Orientation.Vertical, self)
        self._plot_item.addItem(self._scatter_item)
        self._plot_widget.setMinimumHeight(140)
        self._main_splitter.addWidget(self._plot_widget)

        # ── Mini overview plot ──────────────────────────────────────────────
        self._build_mini_overview(self._main_splitter)

        # ── Control sliders + info panel ────────────────────────────────────
        self._build_controls(self._main_splitter)

        configure_splitter(self._main_splitter, sizes=[440, 85, 190], stretch_factors=[4, 1, 0])
        root.addWidget(self._main_splitter, stretch=1)
        ensure_button_fits(self._btn_reset_phase)
        ensure_button_fits(self._btn_reset_freq)

        # ── Initial render ──────────────────────────────────────────────────
        self.refresh_theme()
        self._update_constellation()

    # ── Options Toolbar ──────────────────────────────────────────────────────

    def _build_options_toolbar(self, parent_layout):
        toolbar = QFrame()
        toolbar.setObjectName("td_toolbar")
        tl = QHBoxLayout(toolbar)
        tl.setContentsMargins(8, 4, 8, 4)
        tl.setSpacing(12)

        # Point size (adequately sized spinbox with working step controls)
        lbl_pt = QLabel("Point Size:")
        tl.addWidget(lbl_pt)
        self._spin_point_size = QSpinBox()
        self._spin_point_size.setRange(1, 20)
        self._spin_point_size.setSingleStep(1)
        self._spin_point_size.setValue(self._point_size)
        self._spin_point_size.setFixedWidth(80)
        self._spin_point_size.setMinimumWidth(80)
        self._spin_point_size.valueChanged.connect(self._on_point_size_changed)
        tl.addWidget(self._spin_point_size)

        # Trajectory
        self._chk_trajectory = QCheckBox("Trajectory Lines")
        self._chk_trajectory.setChecked(self._show_trajectory)
        self._chk_trajectory.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._chk_trajectory.toggled.connect(self._on_trajectory_toggled)
        tl.addWidget(self._chk_trajectory)

        # Crosshairs & Circle
        self._chk_crosshairs = QCheckBox("Grid & Crosshairs")
        self._chk_crosshairs.setChecked(self._show_crosshairs)
        self._chk_crosshairs.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._chk_crosshairs.toggled.connect(self._on_crosshairs_toggled)
        tl.addWidget(self._chk_crosshairs)

        tl.addStretch()

        # Sample count info
        n = len(self._raw_samples)
        was_capped = n >= MAX_CONSTELLATION_SAMPLES
        info_lbl = QLabel(
            f"{n:,} samples" + (" (capped at 500 k)" if was_capped else "")
        )
        info_lbl.setStyleSheet("color: #888; font-size: 10px; font-family: Consolas;")
        tl.addWidget(info_lbl)

        parent_layout.addWidget(toolbar)

    # ── Mini overview ─────────────────────────────────────────────────────────

    def _build_mini_overview(self, parent_layout):
        self._mini_widget = pg.PlotWidget()
        self._mini_item = self._mini_widget.getPlotItem()
        self._mini_item.setMenuEnabled(False)
        self._mini_item.hideButtons()
        self._mini_item.setMouseEnabled(x=False, y=False)
        self._mini_item.getAxis('left').setStyle(showValues=False)
        self._mini_item.getAxis('left').setWidth(10)
        self._mini_item.setLabel('bottom', 'Sample Index')

        n = len(self._raw_samples)
        sig_mag = np.abs(self._raw_samples)
        mx = np.max(sig_mag) if len(sig_mag) else 1.0
        if mx < 1e-12:
            mx = 1.0
        norm = sig_mag / mx

        self._mini_curve = pg.PlotDataItem(
            np.arange(n, dtype=np.float32), norm,
            pen=pg.mkPen('#0072BD', width=0.5)
        )
        self._mini_item.addItem(self._mini_curve)
        self._mini_item.setXRange(0, n, padding=0)
        self._mini_item.setYRange(0, 1.05, padding=0)

        # Draggable handles (theme-adaptive so they stay visible in Light Mode)
        theme = self.settings_mgr.get("ui/theme", "Dark") if self.settings_mgr else "Dark"
        handle_pen = pg.mkPen(get_palette(theme).text_main, width=2)
        self._handle1 = pg.InfiniteLine(pos=0, angle=90, movable=True,
                                        pen=handle_pen)
        self._handle2 = pg.InfiniteLine(pos=n, angle=90, movable=True,
                                        pen=handle_pen)
        self._handle1.setBounds([0, n])
        self._handle2.setBounds([0, n])
        self._mini_item.addItem(self._handle1)
        self._mini_item.addItem(self._handle2)

        # Gray shade patches
        self._shade_left = pg.LinearRegionItem(
            [0, 0], orientation='vertical',
            brush=pg.mkBrush(128, 128, 128, 100), movable=False
        )
        self._shade_left.lines[0].setPen(pg.mkPen(None))
        self._shade_left.lines[1].setPen(pg.mkPen(None))

        self._shade_right = pg.LinearRegionItem(
            [n, n], orientation='vertical',
            brush=pg.mkBrush(128, 128, 128, 100), movable=False
        )
        self._shade_right.lines[0].setPen(pg.mkPen(None))
        self._shade_right.lines[1].setPen(pg.mkPen(None))

        self._mini_item.addItem(self._shade_left)
        self._mini_item.addItem(self._shade_right)

        self._handle1.sigPositionChanged.connect(self._on_handle_moved)
        self._handle2.sigPositionChanged.connect(self._on_handle_moved)

        self._mini_widget.setMinimumHeight(55)
        parent_layout.addWidget(self._mini_widget)

    # ── Controls Panel ────────────────────────────────────────────────────────

    def _build_controls(self, parent_layout):
        from PyQt6.QtWidgets import QSplitter
        from .dialog_utils import configure_splitter

        ctrl = QSplitter(Qt.Orientation.Horizontal, self)
        self._ctrl_splitter = ctrl

        def _make_int_slider(lo, hi, init=0):
            s = QSlider(Qt.Orientation.Horizontal)
            s.setRange(lo, hi)
            s.setValue(init)
            return s

        def _make_float_slider(lo, hi, init=0.0, ticks=10000):
            s = QSlider(Qt.Orientation.Horizontal)
            s.setRange(0, ticks)
            s._lo = float(lo)
            s._hi = float(hi)
            s._ticks = ticks

            def _get():
                return s._lo + (s.value() / s._ticks) * (s._hi - s._lo)

            def _set(v):
                frac = (v - s._lo) / (s._hi - s._lo) if (s._hi != s._lo) else 0.0
                s.setValue(int(round(max(0.0, min(1.0, frac)) * s._ticks)))

            _set(init)
            return s, _get, _set

        # ── 1. Downsampling & Timing Group ──────────────────────────────────
        grp_timing = QGroupBox("Downsampling & Timing")
        fl_timing = QFormLayout(grp_timing)
        fl_timing.setSpacing(4)

        # Downsample Factor N
        self._sld_downsample = _make_int_slider(1, 500, init=1)
        self._spin_downsample = QSpinBox()
        self._spin_downsample.setRange(1, 10000)
        self._spin_downsample.setSingleStep(1)
        self._spin_downsample.setValue(1)
        self._spin_downsample.setFixedWidth(80)

        row_ds = QHBoxLayout()
        row_ds.addWidget(self._sld_downsample)
        row_ds.addWidget(self._spin_downsample)
        fl_timing.addRow("Downsample (N):", row_ds)

        # Sample Offset (0 to N-1)
        self._sld_offset = _make_int_slider(0, 0, init=0)
        self._spin_offset = QSpinBox()
        self._spin_offset.setRange(0, 0)
        self._spin_offset.setSingleStep(1)
        self._spin_offset.setValue(0)
        self._spin_offset.setFixedWidth(80)

        row_off = QHBoxLayout()
        row_off.addWidget(self._sld_offset)
        row_off.addWidget(self._spin_offset)
        fl_timing.addRow("Offset (0..N-1):", row_off)

        self._sld_downsample.valueChanged.connect(self._on_downsample_slider)
        self._spin_downsample.valueChanged.connect(self._on_downsample_spin)
        self._sld_offset.valueChanged.connect(self._on_offset_slider)
        self._spin_offset.valueChanged.connect(self._on_offset_spin)

        grp_timing.setMinimumWidth(180)
        ctrl.addWidget(grp_timing)

        # ── 2. Carrier Phase Group ──────────────────────────────────────────
        grp_phase = QGroupBox("Carrier Phase")
        fl_phase = QFormLayout(grp_phase)
        fl_phase.setSpacing(4)

        self._sld_p_coarse, self._get_p_coarse, self._set_p_coarse = _make_float_slider(-180.0, 180.0, 0.0)
        self._spin_p_coarse = QDoubleSpinBox()
        self._spin_p_coarse.setRange(-180.0, 180.0)
        self._spin_p_coarse.setSingleStep(1.0)
        self._spin_p_coarse.setDecimals(1)
        self._spin_p_coarse.setSuffix("°")
        self._spin_p_coarse.setFixedWidth(85)

        row_pc = QHBoxLayout()
        row_pc.addWidget(self._sld_p_coarse)
        row_pc.addWidget(self._spin_p_coarse)
        fl_phase.addRow("Coarse:", row_pc)

        self._sld_p_fine, self._get_p_fine, self._set_p_fine = _make_float_slider(-5.0, 5.0, 0.0)
        self._spin_p_fine = QDoubleSpinBox()
        self._spin_p_fine.setRange(-5.0, 5.0)
        self._spin_p_fine.setSingleStep(0.1)
        self._spin_p_fine.setDecimals(2)
        self._spin_p_fine.setSuffix("°")
        self._spin_p_fine.setFixedWidth(85)

        row_pf = QHBoxLayout()
        row_pf.addWidget(self._sld_p_fine)
        row_pf.addWidget(self._spin_p_fine)
        fl_phase.addRow("Fine:", row_pf)

        self._btn_reset_phase = QPushButton("Reset 0°")
        self._btn_reset_phase.setMinimumWidth(85)
        self._btn_reset_phase.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_reset_phase.clicked.connect(self._on_reset_phase)
        fl_phase.addRow("", self._btn_reset_phase)

        self._sld_p_coarse.valueChanged.connect(self._on_phase_coarse_slider)
        self._spin_p_coarse.valueChanged.connect(self._on_phase_coarse_spin)
        self._sld_p_fine.valueChanged.connect(self._on_phase_fine_slider)
        self._spin_p_fine.valueChanged.connect(self._on_phase_fine_spin)

        grp_phase.setMinimumWidth(190)
        ctrl.addWidget(grp_phase)

        # ── 3. Frequency Offset Group (Dynamically Scaled with fs) ─────────
        grp_freq = QGroupBox("Frequency Offset")
        fl_freq = QFormLayout(grp_freq)
        fl_freq.setSpacing(4)

        # Dynamic frequency bounds based on fs:
        # Tier 1: Coarse  [-fs/2, +fs/2]
        # Tier 2: Medium  1000x finer than Coarse -> [-coarse/1000, +coarse/1000]
        # Tier 3: Fine    1000x finer than Medium -> [-medium/1000, +medium/1000]
        max_f_coarse = max(10.0, float(self._rate / 2.0))
        max_f_medium = max(0.1, max_f_coarse / 1000.0)
        max_f_fine = max(0.0001, max_f_medium / 1000.0)

        # Tier 1: Coarse
        self._sld_f_coarse, self._get_f_coarse, self._set_f_coarse = _make_float_slider(-max_f_coarse, max_f_coarse, 0.0)
        self._spin_f_coarse = QDoubleSpinBox()
        self._spin_f_coarse.setRange(-max_f_coarse, max_f_coarse)
        self._spin_f_coarse.setSingleStep(max(0.1, round(max_f_coarse / 100.0, 1)))
        self._spin_f_coarse.setDecimals(1)
        self._spin_f_coarse.setSuffix(" Hz")
        self._spin_f_coarse.setFixedWidth(105)

        row_fc = QHBoxLayout()
        row_fc.addWidget(self._sld_f_coarse)
        row_fc.addWidget(self._spin_f_coarse)
        fl_freq.addRow("Coarse:", row_fc)

        # Tier 2: Medium (1000x finer)
        self._sld_f_medium, self._get_f_medium, self._set_f_medium = _make_float_slider(-max_f_medium, max_f_medium, 0.0)
        self._spin_f_medium = QDoubleSpinBox()
        self._spin_f_medium.setRange(-max_f_medium, max_f_medium)
        self._spin_f_medium.setSingleStep(max(0.01, round(max_f_medium / 100.0, 3)))
        self._spin_f_medium.setDecimals(3 if max_f_medium < 100 else 1)
        self._spin_f_medium.setSuffix(" Hz")
        self._spin_f_medium.setFixedWidth(105)

        row_fm = QHBoxLayout()
        row_fm.addWidget(self._sld_f_medium)
        row_fm.addWidget(self._spin_f_medium)
        fl_freq.addRow("Medium:", row_fm)

        # Tier 3: Fine (1000x finer than Medium)
        self._sld_f_fine, self._get_f_fine, self._set_f_fine = _make_float_slider(-max_f_fine, max_f_fine, 0.0)
        self._spin_f_fine = QDoubleSpinBox()
        self._spin_f_fine.setRange(-max_f_fine, max_f_fine)
        self._spin_f_fine.setSingleStep(max(0.0001, round(max_f_fine / 100.0, 5)))
        self._spin_f_fine.setDecimals(5 if max_f_fine < 1 else 3)
        self._spin_f_fine.setSuffix(" Hz")
        self._spin_f_fine.setFixedWidth(105)

        row_ff = QHBoxLayout()
        row_ff.addWidget(self._sld_f_fine)
        row_ff.addWidget(self._spin_f_fine)
        fl_freq.addRow("Fine:", row_ff)

        self._btn_reset_freq = QPushButton("Reset 0 Hz")
        self._btn_reset_freq.setMinimumWidth(105)
        self._btn_reset_freq.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_reset_freq.clicked.connect(self._on_reset_freq)
        fl_freq.addRow("", self._btn_reset_freq)

        self._sld_f_coarse.valueChanged.connect(self._on_freq_coarse_slider)
        self._spin_f_coarse.valueChanged.connect(self._on_freq_coarse_spin)
        self._sld_f_medium.valueChanged.connect(self._on_freq_medium_slider)
        self._spin_f_medium.valueChanged.connect(self._on_freq_medium_spin)
        self._sld_f_fine.valueChanged.connect(self._on_freq_fine_slider)
        self._spin_f_fine.valueChanged.connect(self._on_freq_fine_spin)

        grp_freq.setMinimumWidth(220)
        ctrl.addWidget(grp_freq)

        # ── 4. Signal Info Panel ────────────────────────────────────────────
        info_grp = QGroupBox("Signal Info")
        il = QFormLayout(info_grp)
        il.setSpacing(4)

        def _ro_label():
            lbl = QLabel("—")
            lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            lbl.setStyleSheet("font-family: Consolas; font-size: 11px;")
            return lbl

        self._lbl_fs       = _ro_label()
        self._lbl_ds       = _ro_label()
        self._lbl_br       = _ro_label()
        self._lbl_ts       = _ro_label()
        self._lbl_tot_p    = _ro_label()
        self._lbl_tot_f    = _ro_label()
        self._lbl_symbols  = _ro_label()

        il.addRow("Sample Freq:",  self._lbl_fs)
        il.addRow("Downsample:",   self._lbl_ds)
        il.addRow("Baud Rate:",    self._lbl_br)
        il.addRow("Symbol Time:",  self._lbl_ts)
        il.addRow("Total Phase:",  self._lbl_tot_p)
        il.addRow("Total Freq:",   self._lbl_tot_f)
        il.addRow("Symbols:",      self._lbl_symbols)

        info_grp.setMinimumWidth(180)
        ctrl.addWidget(info_grp)
        configure_splitter(ctrl, sizes=[220, 220, 310, 200], stretch_factors=[2, 2, 3, 1])
        parent_layout.addWidget(ctrl)

        self._update_info_panel()

    # ── Dynamic Control Sync Slots ──────────────────────────────────────────

    def _sync_offset_bounds(self):
        """Update maximum allowed sample offset slider/spinbox based on current N."""
        n = max(1, self._downsample_factor)
        max_offset = n - 1
        self._updating = True
        try:
            self._sld_offset.setRange(0, max_offset)
            self._spin_offset.setRange(0, max_offset)
            if self._sample_offset > max_offset:
                self._sample_offset = max_offset
                self._sld_offset.setValue(max_offset)
                self._spin_offset.setValue(max_offset)
        finally:
            self._updating = False

    def _on_downsample_slider(self, val: int):
        if self._updating: return
        self._downsample_factor = max(1, val)
        self._updating = True
        self._spin_downsample.setValue(self._downsample_factor)
        self._updating = False
        self._sync_offset_bounds()
        self._update_info_panel()
        self._schedule_update()

    def _on_downsample_spin(self, val: int):
        if self._updating: return
        self._downsample_factor = max(1, val)
        self._updating = True
        if self._downsample_factor <= self._sld_downsample.maximum():
            self._sld_downsample.setValue(self._downsample_factor)
        self._updating = False
        self._sync_offset_bounds()
        self._update_info_panel()
        self._schedule_update()

    def _on_offset_slider(self, val: int):
        if self._updating: return
        self._sample_offset = max(0, min(val, self._downsample_factor - 1))
        self._updating = True
        self._spin_offset.setValue(self._sample_offset)
        self._updating = False
        self._schedule_update()

    def _on_offset_spin(self, val: int):
        if self._updating: return
        self._sample_offset = max(0, min(val, self._downsample_factor - 1))
        self._updating = True
        self._sld_offset.setValue(self._sample_offset)
        self._updating = False
        self._schedule_update()

    # Phase slots
    def _on_phase_coarse_slider(self):
        if self._updating: return
        self._phase_coarse = self._get_p_coarse()
        self._updating = True
        self._spin_p_coarse.setValue(self._phase_coarse)
        self._updating = False
        self._update_info_panel()
        self._schedule_update()

    def _on_phase_coarse_spin(self, val: float):
        if self._updating: return
        self._phase_coarse = val
        self._updating = True
        self._set_p_coarse(val)
        self._updating = False
        self._update_info_panel()
        self._schedule_update()

    def _on_phase_fine_slider(self):
        if self._updating: return
        self._phase_fine = self._get_p_fine()
        self._updating = True
        self._spin_p_fine.setValue(self._phase_fine)
        self._updating = False
        self._update_info_panel()
        self._schedule_update()

    def _on_phase_fine_spin(self, val: float):
        if self._updating: return
        self._phase_fine = val
        self._updating = True
        self._set_p_fine(val)
        self._updating = False
        self._update_info_panel()
        self._schedule_update()

    def _on_reset_phase(self):
        self._phase_coarse = 0.0
        self._phase_fine = 0.0
        self._updating = True
        self._set_p_coarse(0.0)
        self._spin_p_coarse.setValue(0.0)
        self._set_p_fine(0.0)
        self._spin_p_fine.setValue(0.0)
        self._updating = False
        self._update_info_panel()
        self._schedule_update()

    # Frequency slots (3 Tiers)
    def _on_freq_coarse_slider(self):
        if self._updating: return
        self._freq_coarse = self._get_f_coarse()
        self._updating = True
        self._spin_f_coarse.setValue(self._freq_coarse)
        self._updating = False
        self._update_info_panel()
        self._schedule_update()

    def _on_freq_coarse_spin(self, val: float):
        if self._updating: return
        self._freq_coarse = val
        self._updating = True
        self._set_f_coarse(val)
        self._updating = False
        self._update_info_panel()
        self._schedule_update()

    def _on_freq_medium_slider(self):
        if self._updating: return
        self._freq_medium = self._get_f_medium()
        self._updating = True
        self._spin_f_medium.setValue(self._freq_medium)
        self._updating = False
        self._update_info_panel()
        self._schedule_update()

    def _on_freq_medium_spin(self, val: float):
        if self._updating: return
        self._freq_medium = val
        self._updating = True
        self._set_f_medium(val)
        self._updating = False
        self._update_info_panel()
        self._schedule_update()

    def _on_freq_fine_slider(self):
        if self._updating: return
        self._freq_fine = self._get_f_fine()
        self._updating = True
        self._spin_f_fine.setValue(self._freq_fine)
        self._updating = False
        self._update_info_panel()
        self._schedule_update()

    def _on_freq_fine_spin(self, val: float):
        if self._updating: return
        self._freq_fine = val
        self._updating = True
        self._set_f_fine(val)
        self._updating = False
        self._update_info_panel()
        self._schedule_update()

    def _on_reset_freq(self):
        self._freq_coarse = 0.0
        self._freq_medium = 0.0
        self._freq_fine = 0.0
        self._updating = True
        self._set_f_coarse(0.0)
        self._spin_f_coarse.setValue(0.0)
        self._set_f_medium(0.0)
        self._spin_f_medium.setValue(0.0)
        self._set_f_fine(0.0)
        self._spin_f_fine.setValue(0.0)
        self._updating = False
        self._update_info_panel()
        self._schedule_update()

    # Plot option slots
    def _on_point_size_changed(self, val: int):
        self._point_size = val
        self._scatter_item.setSymbolSize(val)

    def _on_trajectory_toggled(self, checked: bool):
        self._show_trajectory = checked
        if checked:
            self._scatter_item.setPen(pg.mkPen('#0072BD', width=0.5))
        else:
            self._scatter_item.setPen(None)

    def _on_crosshairs_toggled(self, checked: bool):
        self._show_crosshairs = checked
        self._plot_item.showGrid(x=checked, y=checked, alpha=0.2)
        self._cross_v.setVisible(checked)
        self._cross_h.setVisible(checked)
        self._unit_circle.setVisible(checked)

    def _on_handle_moved(self):
        n = len(self._raw_samples)
        h1 = max(0, min(n - 1, int(round(self._handle1.value()))))
        h2 = max(1, min(n, int(round(self._handle2.value()))))
        lo, hi = min(h1, h2), max(h1, h2)
        if hi <= lo:
            hi = lo + 1

        self._trunc_start = lo
        self._trunc_end = hi
        self._trunc_samples = self._raw_samples[lo:hi]

        # Update shaded regions
        self._shade_left.setRegion([0, lo])
        self._shade_right.setRegion([hi, n])

        self._schedule_update()

    # ── Info Panel Update ────────────────────────────────────────────────────

    def _update_info_panel(self):
        fs = self._rate
        n = max(1, self._downsample_factor)
        br = fs / n
        ts = 1.0 / br if br > 0 else float('inf')
        tot_phase = self._phase_coarse + self._phase_fine
        tot_freq = self._freq_coarse + self._freq_medium + self._freq_fine
        num_symbols = len(self._trunc_samples) // n

        def _fmt_freq(f):
            if abs(f) >= 1e9:   return f"{f/1e9:.4g} GHz"
            if abs(f) >= 1e6:   return f"{f/1e6:.4g} MHz"
            if abs(f) >= 1e3:   return f"{f/1e3:.4g} kHz"
            return f"{f:.4g} Hz"

        def _fmt_time(t):
            if t == float('inf'): return "∞"
            if t < 1e-6:  return f"{t*1e9:.4g} ns"
            if t < 1e-3:  return f"{t*1e6:.4g} µs"
            if t < 1.0:   return f"{t*1e3:.4g} ms"
            return f"{t:.4g} s"

        self._lbl_fs.setText(_fmt_freq(fs))
        self._lbl_ds.setText(str(n))
        self._lbl_br.setText(_fmt_freq(br))
        self._lbl_ts.setText(_fmt_time(ts))
        self._lbl_tot_p.setText(f"{tot_phase:.2f}°")
        self._lbl_tot_f.setText(_fmt_freq(tot_freq))
        self._lbl_symbols.setText(f"{num_symbols:,}")

    # ── Debounced Render ─────────────────────────────────────────────────────

    def _schedule_update(self, delay_ms: int = 30):
        if not hasattr(self, '_update_timer'):
            self._update_timer = QTimer(self)
            self._update_timer.setSingleShot(True)
            self._update_timer.timeout.connect(self._update_constellation)
        self._update_timer.start(delay_ms)

    def _update_constellation(self):
        tot_phase = self._phase_coarse + self._phase_fine
        tot_freq = self._freq_coarse + self._freq_medium + self._freq_fine

        symbols = _process_constellation(
            self._trunc_samples, self._rate,
            self._downsample_factor, self._sample_offset,
            tot_phase, tot_freq
        )

        if len(symbols) == 0:
            self._scatter_item.setData([], [])
            return

        x = symbols.real.astype(np.float32)
        y = symbols.imag.astype(np.float32)
        self._scatter_item.setData(x, y)

    # ── Theme ────────────────────────────────────────────────────────────────

    def update_button_tooltips(self):
        s = self.settings_mgr
        kb1 = s.get("keybinds/plot_mode_1", "F1") if s else "F1"
        kb2 = s.get("keybinds/plot_mode_2", "F2") if s else "F2"
        kb_act = s.get("keybinds/panel_action", "A") if s else "A"
        kb_clr = s.get("keybinds/clear_markers", "Backspace") if s else "Backspace"
        if hasattr(self, '_chk_trajectory'):
            self._chk_trajectory.setToolTip(format_tooltip_with_keybind("Toggle Trajectory Lines", kb1))
        if hasattr(self, '_chk_crosshairs'):
            self._chk_crosshairs.setToolTip(format_tooltip_with_keybind("Toggle Grid & Crosshairs", kb2))
        if hasattr(self, '_btn_reset_phase'):
            self._btn_reset_phase.setToolTip(format_tooltip_with_keybind("Reset Carrier Phase to 0°", kb_act))
        if hasattr(self, '_btn_reset_freq'):
            self._btn_reset_freq.setToolTip(format_tooltip_with_keybind("Reset Frequency Offset to 0 Hz", kb_clr))

    def _get_kb(self, key, default):
        return str(self.settings_mgr.get(key, default)) if self.settings_mgr else default

    def reset_zoom(self):
        self._plot_item.autoRange()

    def keyPressEvent(self, event):
        event._from_subview = True
        if event.isAutoRepeat(): return
        from PyQt6.QtWidgets import QApplication, QLineEdit, QDoubleSpinBox, QSpinBox
        if isinstance(QApplication.focusWidget(), (QLineEdit, QDoubleSpinBox, QSpinBox)):
            super().keyPressEvent(event)
            return

        key_name = key_event_to_name(event)
        if not key_name:
            super().keyPressEvent(event)
            return

        if key_name == self._get_kb("keybinds/reset_zoom", "R"):
            self.reset_zoom()
            return
        elif key_name == self._get_kb("keybinds/open_settings", "I"):
            if self.parent_window and hasattr(self.parent_window, 'sidebar'):
                self.parent_window.sidebar.open_settings()
            return
        elif key_name == self._get_kb("keybinds/open_logs", "L"):
            if self.parent_window:
                if hasattr(self.parent_window, "open_log_viewer"):
                    self.parent_window.open_log_viewer()
                elif hasattr(self.parent_window, "sidebar") and hasattr(self.parent_window.sidebar, "open_logs"):
                    self.parent_window.sidebar.open_logs()
            return
        elif key_name == self._get_kb("keybinds/plot_mode_1", "F1"):
            if hasattr(self, '_chk_trajectory'):
                self._chk_trajectory.click()
            return
        elif key_name == self._get_kb("keybinds/plot_mode_2", "F2"):
            if hasattr(self, '_chk_crosshairs'):
                self._chk_crosshairs.click()
            return
        elif key_name == self._get_kb("keybinds/panel_action", "A"):
            if hasattr(self, '_btn_reset_phase'):
                self._btn_reset_phase.click()
            return
        elif key_name == self._get_kb("keybinds/clear_markers", "Backspace"):
            if hasattr(self, '_btn_reset_freq'):
                self._btn_reset_freq.click()
            return

        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        event._from_subview = True
        super().keyReleaseEvent(event)

    def refresh_theme(self):
        theme = self.settings_mgr.get("ui/theme", "Dark") if self.settings_mgr else "Dark"
        p = get_palette(theme)
        self.update_button_tooltips()

        # Background
        self._plot_widget.setBackground(p.plot_bg)
        self._mini_widget.setBackground(p.plot_bg)

        # Symbols & trajectory pen
        self._scatter_item.setSymbolBrush(pg.mkBrush('#0072BD'))
        if self._show_trajectory:
            self._scatter_item.setPen(pg.mkPen('#0072BD', width=0.5))

        # Mini curve colour & handles
        self._mini_curve.setPen(pg.mkPen('#0072BD', width=0.5))
        handle_pen = pg.mkPen(p.text_main, width=2)
        if hasattr(self, '_handle1') and self._handle1 is not None:
            self._handle1.setPen(handle_pen)
        if hasattr(self, '_handle2') and self._handle2 is not None:
            self._handle2.setPen(handle_pen)

        # Axis pens
        for pi in (self._plot_item, self._mini_item):
            for ax in ('left', 'bottom'):
                pi.getAxis(ax).setPen(p.text_dim)
                pi.getAxis(ax).setTextPen(p.text_dim)

        # High-contrast theme stylesheet with fully functional spinbox subcontrols
        style = f"""
            QWidget {{
                color: {p.text_main};
                font-family: 'Inter', 'Segoe UI', system-ui, sans-serif;
            }}
            QFrame#td_toolbar {{
                background-color: {p.bg_sidebar};
                border-bottom: 1px solid {p.border};
            }}
            QGroupBox {{
                font-weight: bold;
                border: 1px solid {p.border};
                border-radius: 4px;
                margin-top: 10px;
                padding-top: 10px;
                color: {p.text_header};
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                subcontrol-position: top left;
                padding: 0 4px;
                color: {p.text_header};
            }}
            QLabel {{
                color: {p.text_main};
            }}
            QSpinBox, QDoubleSpinBox {{
                background-color: {p.bg_input};
                color: {p.text_main};
                border: 1px solid {p.border};
                border-radius: 3px;
                padding: 2px 18px 2px 4px;
            }}
            QSpinBox::up-button, QDoubleSpinBox::up-button {{
                subcontrol-origin: border;
                subcontrol-position: top right;
                width: 16px;
                border-left: 1px solid {p.border};
                border-bottom: 1px solid {p.border};
                background-color: {p.bg_widget};
            }}
            QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover {{
                background-color: {p.accent_dim};
            }}
            QSpinBox::down-button, QDoubleSpinBox::down-button {{
                subcontrol-origin: border;
                subcontrol-position: bottom right;
                width: 16px;
                border-left: 1px solid {p.border};
                background-color: {p.bg_widget};
            }}
            QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
                background-color: {p.accent_dim};
            }}
            QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
                width: 7px;
                height: 7px;
            }}
            QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
                width: 7px;
                height: 7px;
            }}
            QPushButton {{
                background-color: {p.bg_widget};
                color: {p.text_main};
                border: 1px solid {p.border};
                border-radius: 3px;
                padding: 3px 8px;
            }}
            QPushButton:hover {{
                background-color: {p.accent_dim};
                border-color: {p.accent};
            }}
        """
        self.setStyleSheet(style)
