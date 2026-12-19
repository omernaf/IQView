from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from PyQt6.QtCore import Qt, pyqtSignal, QSize, QEvent
from PyQt6.QtGui import QFont, QColor, QIcon, QPixmap
import importlib.resources
import os
import re
from typing import Any, Dict, Optional, Tuple
from .widgets import FormattedLineEdit, DoubleClickButton, format_tooltip_with_keybind, get_theme_icon
from .themes import get_palette

class MarkerPanel(QFrame):
    interactionModeChanged = pyqtSignal(str) # 'TIME', 'FREQ', 'ZOOM', 'OVERLAY', …
    resetZoomRequested = pyqtSignal()
    markerClearRequested = pyqtSignal(str)
    clearOverlaysRequested = pyqtSignal()

    DEFAULT_HEIGHT = 114

    def __init__(self, parent_window):
        super().__init__()
        self.parent_window = parent_window
        self.setup_ui()

    def sizeHint(self) -> QSize:
        sh = super().sizeHint()
        return QSize(sh.width(), self.DEFAULT_HEIGHT)

    def setup_ui(self):
        self.setMinimumHeight(self.DEFAULT_HEIGHT)
        self.header_font = QFont("Segoe UI", 8, QFont.Weight.Bold)
        self.mono_font = QFont("Consolas", 9)
        
        self.main_layout = QHBoxLayout(self)
        self.main_layout.setContentsMargins(10, 5, 10, 3)
        self.main_layout.setSpacing(10)

        # State
        self.current_mode = 'TIME'
        self.last_marker_mode = 'TIME'
        self.lock_states = {
            'TIME':   {'delta': False, 'center': False, 'm1': False, 'm2': False},
            'FREQ':   {'delta': False, 'center': False, 'm1': False, 'm2': False},
            'FILTER': {'delta': False, 'center': False, 'm1': False, 'm2': False}
        }

        # --- Interaction Mode Buttons (Left Side, anchored to top when extended) ---
        self.mode_btn_container = QWidget()
        self.mode_btn_container.setFixedHeight(100)
        self.mode_btn_layout = QGridLayout(self.mode_btn_container)
        self.mode_btn_layout.setContentsMargins(0, 0, 0, 0)
        self.mode_btn_layout.setSpacing(4)
        self.main_layout.addWidget(self.mode_btn_container, 0, Qt.AlignmentFlag.AlignTop)

        # 1. Time (Top-Left)
        self.btn_marker_time = DoubleClickButton("")
        self.btn_marker_time.setObjectName("mode_btn")
        self.btn_marker_time.setCheckable(True)
        self.mode_btn_layout.addWidget(self.btn_marker_time, 0, 0)
        
        # 1b. Time Endless
        self.btn_marker_time_endless = DoubleClickButton("")
        self.btn_marker_time_endless.setObjectName("mode_btn")
        self.btn_marker_time_endless.setCheckable(True)
        self.mode_btn_layout.addWidget(self.btn_marker_time_endless, 0, 1)

        # 2. Zoom
        self.btn_zoom = QPushButton("")
        self.btn_zoom.setIcon(self._get_icon("zoom_mode"))
        self.btn_zoom.setIconSize(QSize(26, 26))
        self.btn_zoom.setObjectName("mode_btn")
        self.btn_zoom.setToolTip("Zoom Mode (Rubberband)")
        self.btn_zoom.setCheckable(True)
        self.mode_btn_layout.addWidget(self.btn_zoom, 0, 2)
        
        # 3. Home
        self.btn_home = QPushButton("")
        self.btn_home.setIcon(self._get_icon("reset_zoom"))
        self.btn_home.setIconSize(QSize(26, 26))
        self.btn_home.setObjectName("mode_btn")
        self.btn_home.setToolTip("Reset Zoom (Home)")
        self.mode_btn_layout.addWidget(self.btn_home, 0, 3)

        # --- Row 2 ---
        
        # 4. Freq
        self.btn_marker_freq = DoubleClickButton("")
        self.btn_marker_freq.setObjectName("mode_btn")
        self.btn_marker_freq.setCheckable(True)
        self.mode_btn_layout.addWidget(self.btn_marker_freq, 1, 0)
        
        # 4b. Freq Endless
        self.btn_marker_freq_endless = DoubleClickButton("")
        self.btn_marker_freq_endless.setObjectName("mode_btn")
        self.btn_marker_freq_endless.setCheckable(True)
        self.mode_btn_layout.addWidget(self.btn_marker_freq_endless, 1, 1)

        # 5. Move
        self.btn_move = QPushButton("")
        self.btn_move.setIcon(self._get_icon("free_move_mode"))
        self.btn_move.setIconSize(QSize(26, 26))
        self.btn_move.setObjectName("mode_btn")
        self.btn_move.setToolTip("Free Move Mode (Pan)")
        self.btn_move.setCheckable(True)
        self.mode_btn_layout.addWidget(self.btn_move, 1, 2)
        
        # 6. BPF Mode
        self.btn_bpf = DoubleClickButton("")
        self.btn_bpf.setIcon(self._get_icon("bpf_selection_mode"))
        self.btn_bpf.setIconSize(QSize(26, 26))
        self.btn_bpf.setObjectName("mode_btn")
        self.btn_bpf.setToolTip("BPF Selection Mode (Double-click to clear)")
        self.btn_bpf.setCheckable(True)
        self.mode_btn_layout.addWidget(self.btn_bpf, 1, 3)

        # 7. Overlay Mode
        self.btn_overlay = QPushButton("")
        self.btn_overlay.setIcon(self._get_icon("overlays"))
        self.btn_overlay.setIconSize(QSize(26, 26))
        self.btn_overlay.setObjectName("mode_btn")
        self.btn_overlay.setToolTip("Overlay Mode — click or drag to place a shape")
        self.btn_overlay.setCheckable(True)
        self.mode_btn_layout.addWidget(self.btn_overlay, 0, 4)

        # 8. Plugins Mode
        self.btn_plugins = DoubleClickButton("")
        self.btn_plugins.setIcon(self._get_icon("plugins"))
        self.btn_plugins.setIconSize(QSize(26, 26))
        self.btn_plugins.setObjectName("mode_btn")
        self.btn_plugins.setToolTip("Plugins Panel — manage and run plugins (Double-click for Plugin Studio)")
        self.btn_plugins.setCheckable(True)
        self.mode_btn_layout.addWidget(self.btn_plugins, 1, 4)

        # Re-assign BPF to row 1, col 3 (push it down) — already done above

        self.btn_home.clicked.connect(self.resetZoomRequested.emit)
        
        # Mutual Exclusion Group
        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.btn_marker_time)
        self.mode_group.addButton(self.btn_marker_freq)
        self.mode_group.addButton(self.btn_marker_time_endless)
        self.mode_group.addButton(self.btn_marker_freq_endless)
        self.mode_group.addButton(self.btn_zoom)
        self.mode_group.addButton(self.btn_move)
        self.mode_group.addButton(self.btn_bpf)
        self.mode_group.addButton(self.btn_overlay)
        self.mode_group.addButton(self.btn_plugins)
        self.mode_group.setExclusive(True)

        # Connections
        self.btn_marker_time.clicked.connect(lambda: self.interactionModeChanged.emit('TIME'))
        self.btn_marker_freq.clicked.connect(lambda: self.interactionModeChanged.emit('FREQ'))
        self.btn_marker_time_endless.clicked.connect(lambda: self.interactionModeChanged.emit('TIME_ENDLESS'))
        self.btn_marker_freq_endless.clicked.connect(lambda: self.interactionModeChanged.emit('FREQ_ENDLESS'))
        self.btn_zoom.clicked.connect(lambda: self.interactionModeChanged.emit('ZOOM'))
        self.btn_move.clicked.connect(lambda: self.interactionModeChanged.emit('MOVE'))
        self.btn_bpf.clicked.connect(lambda: self.interactionModeChanged.emit('FILTER'))
        self.btn_overlay.clicked.connect(lambda: self.interactionModeChanged.emit('OVERLAY'))
        self.btn_plugins.clicked.connect(lambda: self.interactionModeChanged.emit('PLUGINS'))
        
        self.btn_marker_time.doubleClicked.connect(lambda: self.markerClearRequested.emit('TIME'))
        self.btn_marker_freq.doubleClicked.connect(lambda: self.markerClearRequested.emit('FREQ'))
        self.btn_marker_time_endless.doubleClicked.connect(lambda: self.markerClearRequested.emit('TIME_ENDLESS'))
        self.btn_marker_freq_endless.doubleClicked.connect(lambda: self.markerClearRequested.emit('FREQ_ENDLESS'))
        self.btn_bpf.doubleClicked.connect(lambda: self.markerClearRequested.emit('FILTER'))
        self.btn_plugins.doubleClicked.connect(lambda: self.parent_window.open_plugin_studio(initial_tab=0))

        # --- Data Display Stack ---
        self.stack = QStackedWidget()
        self.main_layout.addWidget(self.stack, 1)

        # Page 0: Fixed 2-marker layout (anchored to top when panel is extended)
        self.fixed_page = QWidget()
        self.fixed_page_layout = QVBoxLayout(self.fixed_page)
        self.fixed_page_layout.setContentsMargins(0, 0, 0, 0)
        self.fixed_page_layout.setSpacing(0)
        self.fixed_widget = QWidget()
        self.fixed_widget.setFixedHeight(100)
        self.fixed_page_layout.addWidget(self.fixed_widget)
        self.fixed_page_layout.addStretch(1)
        self.stack.addWidget(self.fixed_page)
        self.grid = QGridLayout(self.fixed_widget)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(8)
        self.grid.setVerticalSpacing(3)

        # Table Headers — Marker 1 and Marker 2 are clickable lock toggles,
        # same style as the Delta and Center buttons.
        self.grid.addWidget(QLabel(""), 0, 0) # Top-left empty

        self.btn_lock_m1 = QPushButton("Marker 1")
        self.btn_lock_m1.setFont(self.header_font)
        self.btn_lock_m1.setCheckable(True)
        self.grid.addWidget(self.btn_lock_m1, 0, 1, Qt.AlignmentFlag.AlignCenter)

        self.btn_lock_m2 = QPushButton("Marker 2")
        self.btn_lock_m2.setFont(self.header_font)
        self.btn_lock_m2.setCheckable(True)
        self.grid.addWidget(self.btn_lock_m2, 0, 2, Qt.AlignmentFlag.AlignCenter)

        # Delta Header (Combined with Lock)
        self.btn_lock_delta = QPushButton("Delta (Δ)")
        self.btn_lock_delta.setFont(self.header_font)
        self.btn_lock_delta.setCheckable(True)
        self.grid.addWidget(self.btn_lock_delta, 0, 3)

        # Center Header (Combined with Lock)
        self.btn_lock_center = QPushButton("Center")
        self.btn_lock_center.setFont(self.header_font)
        self.btn_lock_center.setCheckable(True)
        self.grid.addWidget(self.btn_lock_center, 0, 4)

        # Side labels (Row names)
        self.row1_label = QLabel("Samples")
        self.row2_label = QLabel("Time (sec)")
        self.row3_label = QLabel("1/T (Hz)")
        self.row1_label.setObjectName("header_label")
        self.row2_label.setObjectName("header_label")
        self.row3_label.setObjectName("header_label")
        self.grid.addWidget(self.row1_label, 1, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.grid.addWidget(self.row2_label, 2, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.grid.addWidget(self.row3_label, 3, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        # Edit Widgets — adaptive width so 100 MHz / GHz space-grouped values
        # (e.g. "2 451 876 543.000 000") never truncate mid-digit while keeping
        # compact minimum width on narrower windows.
        self.widgets = []
        for i in range(2):
            sam_edit = FormattedLineEdit(); sam_edit.setMinimumWidth(134); sam_edit.setMaximumWidth(168); sam_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
            sec_edit = FormattedLineEdit(); sec_edit.setMinimumWidth(134); sec_edit.setMaximumWidth(168); sec_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
            inv_edit = FormattedLineEdit(); inv_edit.setMinimumWidth(134); inv_edit.setMaximumWidth(168); inv_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
            
            sam_edit.setObjectName(f"m{i}_sam")
            sec_edit.setObjectName(f"m{i}_sec")
            inv_edit.setObjectName(f"m{i}_inv")
            
            sam_edit.returnPressed.connect(self.parent_window.marker_edit_finished)
            sec_edit.returnPressed.connect(self.parent_window.marker_edit_finished)
            inv_edit.setReadOnly(True)  
            
            self.grid.addWidget(sam_edit, 1, i + 1)
            self.grid.addWidget(sec_edit, 2, i + 1)
            self.grid.addWidget(inv_edit, 3, i + 1)
            self.widgets.append({'sam': sam_edit, 'sec': sec_edit, 'inv': inv_edit})

        # Delta/Center Edits
        self.delta_sam = FormattedLineEdit(); self.delta_sam.setMinimumWidth(134); self.delta_sam.setMaximumWidth(168); self.delta_sam.setObjectName("delta_sam"); self.delta_sam.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.delta_sec = FormattedLineEdit(); self.delta_sec.setMinimumWidth(134); self.delta_sec.setMaximumWidth(168); self.delta_sec.setObjectName("delta_sec"); self.delta_sec.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.delta_inv = FormattedLineEdit(); self.delta_inv.setMinimumWidth(134); self.delta_inv.setMaximumWidth(168); self.delta_inv.setObjectName("delta_inv"); self.delta_inv.setAlignment(Qt.AlignmentFlag.AlignCenter); self.delta_inv.setReadOnly(True)
        
        self.center_sam = FormattedLineEdit(); self.center_sam.setMinimumWidth(134); self.center_sam.setMaximumWidth(168); self.center_sam.setObjectName("center_sam"); self.center_sam.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.center_sec = FormattedLineEdit(); self.center_sec.setMinimumWidth(134); self.center_sec.setMaximumWidth(168); self.center_sec.setObjectName("center_sec"); self.center_sec.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.center_inv = FormattedLineEdit(); self.center_inv.setMinimumWidth(134); self.center_inv.setMaximumWidth(168); self.center_inv.setObjectName("center_inv"); self.center_inv.setAlignment(Qt.AlignmentFlag.AlignCenter); self.center_inv.setReadOnly(True)
        
        for w in [self.delta_sam, self.delta_sec, self.center_sam, self.center_sec]:
            w.returnPressed.connect(self.parent_window.marker_edit_finished)
            
        self.grid.addWidget(self.delta_sam, 1, 3); self.grid.addWidget(self.delta_sec, 2, 3); self.grid.addWidget(self.delta_inv, 3, 3)
        self.grid.addWidget(self.center_sam, 1, 4); self.grid.addWidget(self.center_sec, 2, 4); self.grid.addWidget(self.center_inv, 3, 4)

        for col in (1, 2, 3, 4):
            self.grid.setColumnStretch(col, 4)
        self.grid.setColumnStretch(6, 1)

        # Connect locks to parent
        self.btn_lock_m1.toggled.connect(self.on_lock_m1_toggled)
        self.btn_lock_m2.toggled.connect(self.on_lock_m2_toggled)
        self.btn_lock_delta.toggled.connect(self.on_lock_delta_toggled)
        self.btn_lock_center.toggled.connect(self.on_lock_center_toggled)

        # Filter Activation Checkboxes (BPF / BSF)
        self.filter_container = QWidget()
        self.filter_layout = QVBoxLayout(self.filter_container)
        self.filter_layout.setContentsMargins(0, 0, 0, 0)
        self.filter_layout.setSpacing(2)
        
        self.cb_bpf = QCheckBox("BPF")
        self.cb_bsf = QCheckBox("BSF")
        self.cb_bpf.setToolTip("Enable Band-Pass Filter")
        self.cb_bsf.setToolTip("Enable Band-Stop Filter")
        
        for cb in [self.cb_bpf, self.cb_bsf]:
            cb.setEnabled(False)
            cb.clicked.connect(self.on_filter_clicked)
            self.filter_layout.addWidget(cb)
            
        self.filter_container.setFixedWidth(80)
        self.filter_container.setVisible(False)
        self.grid.addWidget(self.filter_container, 1, 5, 2, 1)
        
        # Page 1: Endless Marker List
        self.endless_widget = QWidget()
        self.stack.addWidget(self.endless_widget)
        self.endless_layout = QVBoxLayout(self.endless_widget)
        self.endless_layout.setContentsMargins(0, 0, 0, 0)
        self.endless_layout.setSpacing(2)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollArea > QWidget#qt_scrollarea_viewport { background: transparent; }"
        )
        
        self.scroll_content = QWidget()
        self.scroll_content.setObjectName("mp_scroll_content")
        self.scroll_content.setStyleSheet("QWidget#mp_scroll_content { background: transparent; }")
        self.scroll_layout = QVBoxLayout(self.scroll_content)
        self.scroll_layout.setContentsMargins(0, 0, 10, 0)
        self.scroll_layout.setSpacing(4)
        self.scroll_layout.addStretch()
        
        self.scroll.setWidget(self.scroll_content)
        self.endless_layout.addWidget(self.scroll, 1)

        # Page 2: Overlay Mode
        self.overlay_widget = QWidget()
        self.stack.addWidget(self.overlay_widget)
        self.overlay_layout = QVBoxLayout(self.overlay_widget)
        self.overlay_layout.setContentsMargins(0, 0, 0, 0)
        self.overlay_layout.setSpacing(2)
        
        # --- Overlay Control Header ---
        self.overlay_control_widget = QWidget()
        self.overlay_control_layout = QHBoxLayout(self.overlay_control_widget)
        self.overlay_control_layout.setContentsMargins(5, 2, 5, 2)
        self.overlay_control_layout.setSpacing(10)
        
        from PyQt6.QtWidgets import QComboBox
        from .overlay import SHAPE_LABELS
        self.cb_overlay_shape = QComboBox()
        for label, shape in SHAPE_LABELS.items():
            self.cb_overlay_shape.addItem(label, userData=shape)
            
        self.btn_manual_overlay = QPushButton("")
        self.btn_manual_overlay.setFixedSize(26, 24)
        self.btn_manual_overlay.setIconSize(QSize(14, 14))
        self.btn_manual_overlay.setStyleSheet("QPushButton { padding: 0px; }")
        self.btn_manual_overlay.clicked.connect(self._on_manual_overlay_add)
        
        self.btn_clear_overlays_overlay = QPushButton("")
        self.btn_clear_overlays_overlay.setFixedSize(26, 24)
        self.btn_clear_overlays_overlay.setIconSize(QSize(14, 14))
        self.btn_clear_overlays_overlay.setStyleSheet(
            "QPushButton { border: 1px solid #ff4444; border-radius: 4px; padding: 0px; }"
            "QPushButton:hover { background: rgba(255,68,68,0.2); }"
        )
        self.btn_clear_overlays_overlay.clicked.connect(
            lambda: self.parent_window.clear_overlays(_record_undo=True)
        )
        
        self.overlay_control_layout.addWidget(QLabel("Place Shape:"))
        self.overlay_control_layout.addWidget(self.cb_overlay_shape, 1)
        self.overlay_control_layout.addWidget(self.btn_manual_overlay)
        self.overlay_control_layout.addWidget(self.btn_clear_overlays_overlay)
        
        self.overlay_layout.addWidget(self.overlay_control_widget)
        
        # --- Overlay Scroll Area ---
        self.overlay_scroll = QScrollArea()
        self.overlay_scroll.setWidgetResizable(True)
        self.overlay_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.overlay_scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollArea > QWidget#qt_scrollarea_viewport { background: transparent; }"
        )
        
        self.overlay_scroll_content = QWidget()
        self.overlay_scroll_content.setObjectName("mp_scroll_content")
        self.overlay_scroll_content.setStyleSheet("QWidget#mp_scroll_content { background: transparent; }")
        self.overlay_scroll_layout = QVBoxLayout(self.overlay_scroll_content)
        self.overlay_scroll_layout.setContentsMargins(0, 0, 10, 0)
        self.overlay_scroll_layout.setSpacing(2)
        self.overlay_scroll_layout.addStretch()
        
        self.overlay_scroll.setWidget(self.overlay_scroll_content)
        self.overlay_layout.addWidget(self.overlay_scroll, 1)

        # Page 3: Plugins Mode
        self.plugins_widget = QWidget()
        self.stack.addWidget(self.plugins_widget)
        self.plugins_layout = QVBoxLayout(self.plugins_widget)
        self.plugins_layout.setContentsMargins(0, 0, 0, 0)
        self.plugins_layout.setSpacing(2)
        
        # --- Plugins Control Header (Quick-Run Bar + Studio + Scope) ---
        self.plugins_control_widget = QWidget()
        self.plugins_control_layout = QHBoxLayout(self.plugins_control_widget)
        self.plugins_control_layout.setContentsMargins(5, 2, 5, 2)
        self.plugins_control_layout.setSpacing(6)

        self.cb_quick_plugin = QComboBox()
        self.cb_quick_plugin.setFixedHeight(24)
        self.cb_quick_plugin.setMinimumWidth(160)
        self.cb_quick_plugin.setPlaceholderText("Select a plugin…")
        self.cb_quick_plugin.setToolTip("Quick-select a plugin or chain to run/configure")
        self.cb_quick_plugin.currentIndexChanged.connect(self._on_quick_plugin_changed)

        self.btn_quick_run = QPushButton("")
        self.btn_quick_run.setFixedSize(26, 24)
        self.btn_quick_run.setIconSize(QSize(14, 14))
        self.btn_quick_run.setToolTip("Run the selected plugin in the active scope")
        self.btn_quick_run.setStyleSheet(
            "QPushButton { border: 1px solid #00cc66; border-radius: 4px; padding: 0px; }"
            "QPushButton:hover { background: rgba(0,204,102,0.2); }"
            "QPushButton:disabled { border-color: #444444; }"
        )
        self.btn_quick_run.clicked.connect(self._on_quick_run_clicked)

        self.btn_quick_config = QPushButton("")
        self.btn_quick_config.setFixedSize(26, 24)
        self.btn_quick_config.setIconSize(QSize(14, 14))
        self.btn_quick_config.setStyleSheet("QPushButton { padding: 0px; }")
        self.btn_quick_config.setToolTip("Configure selected plugin parameters")
        self.btn_quick_config.clicked.connect(self._on_quick_config_clicked)
        
        self.cb_plugin_scope = QComboBox()
        self.cb_plugin_scope.setFixedHeight(24)
        self.cb_plugin_scope.addItem("Scope: Current View", userData="view")
        self.cb_plugin_scope.addItem("Scope: Between Markers", userData="markers")
        self.cb_plugin_scope.addItem("Scope: Full File", userData="full_file")
        self.cb_plugin_scope.setToolTip(
            "Choose time/frequency range passed to plugins:\n"
            "• Current View: visible spectrogram viewport\n"
            "• Between Markers: M1..M2 time/frequency markers (falls back to view)\n"
            "• Full File: entire recording from 0s to end"
        )

        self.btn_plugin_studio = QPushButton("")
        self.btn_plugin_studio.setFixedSize(26, 24)
        self.btn_plugin_studio.setIconSize(QSize(14, 14))
        self.btn_plugin_studio.setStyleSheet("QPushButton { padding: 0px; }")
        self.btn_plugin_studio.setToolTip("Open Plugin Studio (Manage & Run, Chain Builder, Template Generator)")
        self.btn_plugin_studio.clicked.connect(lambda: self.parent_window.open_plugin_studio(initial_tab=0))

        self.btn_load_plugin = QPushButton("")
        self.btn_load_plugin.setFixedSize(26, 24)
        self.btn_load_plugin.setIconSize(QSize(14, 14))
        self.btn_load_plugin.setStyleSheet("QPushButton { padding: 0px; }")
        self.btn_load_plugin.clicked.connect(self.parent_window.load_plugin)
        
        self.btn_clear_overlays_plugins = QPushButton("")
        self.btn_clear_overlays_plugins.setFixedSize(26, 24)
        self.btn_clear_overlays_plugins.setIconSize(QSize(14, 14))
        self.btn_clear_overlays_plugins.setStyleSheet(
            "QPushButton { border: 1px solid #ff4444; border-radius: 4px; padding: 0px; }"
            "QPushButton:hover { background: rgba(255,68,68,0.2); }"
        )
        self.btn_clear_overlays_plugins.clicked.connect(
            lambda: self.parent_window.clear_overlays(_record_undo=True)
        )
        
        self.plugins_control_layout.addWidget(QLabel("Quick Run:"))
        self.plugins_control_layout.addWidget(self.cb_quick_plugin)
        self.plugins_control_layout.addWidget(self.btn_quick_run)
        self.plugins_control_layout.addWidget(self.btn_quick_config)
        self.plugins_control_layout.addStretch()
        self.plugins_control_layout.addWidget(self.cb_plugin_scope)
        self.plugins_control_layout.addWidget(self.btn_plugin_studio)
        self.plugins_control_layout.addWidget(self.btn_load_plugin)
        self.plugins_control_layout.addWidget(self.btn_clear_overlays_plugins)
        
        self.plugins_layout.addWidget(self.plugins_control_widget)

        # --- Active Plugin Overlays Pills Bar ---
        self.plugin_pills_widget = QWidget()
        self.plugin_pills_layout = QHBoxLayout(self.plugin_pills_widget)
        self.plugin_pills_layout.setContentsMargins(6, 1, 6, 1)
        self.plugin_pills_layout.setSpacing(6)
        self.plugin_pills_widget.setVisible(False)
        self.plugins_layout.addWidget(self.plugin_pills_widget)
        
        # --- Plugins Scroll Area ---
        self.plugins_scroll = QScrollArea()
        self.plugins_scroll.setWidgetResizable(True)
        self.plugins_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.plugins_scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollArea > QWidget#qt_scrollarea_viewport { background: transparent; }"
        )
        
        self.plugins_scroll_content = QWidget()
        self.plugins_scroll_content.setObjectName("mp_scroll_content")
        self.plugins_scroll_content.setStyleSheet("QWidget#mp_scroll_content { background: transparent; }")
        self.plugins_scroll_layout = QVBoxLayout(self.plugins_scroll_content)
        self.plugins_scroll_layout.setContentsMargins(0, 0, 10, 0)
        self.plugins_scroll_layout.setSpacing(4)
        self.plugins_scroll_layout.addStretch()
        
        self.plugins_scroll.setWidget(self.plugins_scroll_content)
        self.plugins_layout.addWidget(self.plugins_scroll, 1)

        # Explicit Default Force
        self.btn_marker_time.setChecked(True)
        self.interactionModeChanged.emit('TIME')

        for btn in [
            self.btn_marker_time, self.btn_marker_time_endless,
            self.btn_marker_freq, self.btn_marker_freq_endless,
            self.btn_zoom, self.btn_move, self.btn_home,
            self.btn_bpf, self.btn_overlay, self.btn_plugins,
            self.btn_lock_m1, self.btn_lock_m2, self.btn_lock_delta, self.btn_lock_center,
            self.cb_bpf, self.cb_bsf,
            self.cb_overlay_shape,
            self.btn_manual_overlay, self.btn_clear_overlays_overlay,
            self.cb_quick_plugin, self.cb_plugin_scope,
            self.btn_quick_run, self.btn_quick_config,
            self.btn_plugin_studio,
            self.btn_load_plugin, self.btn_clear_overlays_plugins,
        ]:
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        # Apply icons for initial (standard) mode
        self._apply_marker_button_icons(waterfall=False)

        # Apply theme (must be done AFTER buttons are initialized)
        self.refresh_theme()

    def _apply_marker_button_icons(self, waterfall):
        """Set button icons, tooltips according to orientation mode."""
        if waterfall:
            self.btn_marker_time.setIcon(self._get_icon("horizontal_markers"))
            self.btn_marker_time_endless.setIcon(self._get_icon("endless_horizontal_markers"))
            self.btn_marker_freq.setIcon(self._get_icon("vertical_markers"))
            self.btn_marker_freq_endless.setIcon(self._get_icon("endless_vertical_markers"))
        else:
            self.btn_marker_time.setIcon(self._get_icon("vertical_markers"))
            self.btn_marker_time_endless.setIcon(self._get_icon("endless_vertical_markers"))
            self.btn_marker_freq.setIcon(self._get_icon("horizontal_markers"))
            self.btn_marker_freq_endless.setIcon(self._get_icon("endless_horizontal_markers"))
        for btn in (self.btn_marker_time, self.btn_marker_time_endless,
                    self.btn_marker_freq, self.btn_marker_freq_endless):
            btn.setIconSize(QSize(26, 26))
        self.update_button_tooltips(waterfall=waterfall)

    def update_button_tooltips(self, waterfall=None):
        """Refresh all button hover tooltips with current keybinds in brackets."""
        if waterfall is None:
            waterfall = self.parent_window.spectrogram_view.is_waterfall if (hasattr(self, 'parent_window') and hasattr(self.parent_window, 'spectrogram_view')) else False
        s = getattr(self.parent_window, 'settings_mgr', None)
        def _kb(key, default):
            return s.get(key, default) if s else default

        time_ori = "horizontal lines" if waterfall else "vertical lines"
        freq_ori = "vertical lines" if waterfall else "horizontal lines"

        self.btn_marker_time.setToolTip(format_tooltip_with_keybind(
            f"Time Markers — {time_ori} (Double-click to clear)", _kb("keybinds/time_markers", "T")))
        self.btn_marker_time_endless.setToolTip(format_tooltip_with_keybind(
            f"Endless Time Markers — {time_ori} (Double-click to clear)", _kb("keybinds/time_endless_markers", "E")))
        self.btn_marker_freq.setToolTip(format_tooltip_with_keybind(
            f"Frequency Markers — {freq_ori} (Double-click to clear)", _kb("keybinds/freq_markers", "F")))
        self.btn_marker_freq_endless.setToolTip(format_tooltip_with_keybind(
            f"Endless Frequency Markers — {freq_ori} (Double-click to clear)", _kb("keybinds/freq_endless_markers", "G")))
        self.btn_zoom.setToolTip(format_tooltip_with_keybind(
            "Zoom Mode (Rubberband)", _kb("keybinds/zoom_mode", "Ctrl"), is_hold=True))
        self.btn_move.setToolTip(format_tooltip_with_keybind(
            "Free Move Mode (Pan)", _kb("keybinds/move_mode", "Space"), is_hold=True))
        self.btn_home.setToolTip(format_tooltip_with_keybind(
            "Reset Zoom (Home)", _kb("keybinds/reset_zoom", "R")))
        self.btn_bpf.setToolTip(format_tooltip_with_keybind(
            "BPF / BSF Filter Mode (Double-click to clear)", _kb("keybinds/filter_mode", "B")))
        self.btn_overlay.setToolTip(format_tooltip_with_keybind(
            "Overlay Mode — click or drag to place a shape", _kb("keybinds/overlay_mode", "O")))
        self.btn_plugins.setToolTip(format_tooltip_with_keybind(
            "Plugins Panel — manage and run plugins (Double-click for Plugin Studio)", _kb("keybinds/plugins_mode", "P")))

        if hasattr(self, 'btn_lock_m1'):
            self.btn_lock_m1.setToolTip(format_tooltip_with_keybind("Lock Marker 1", _kb("keybinds/lock_m1", "1")))
            self.btn_lock_m2.setToolTip(format_tooltip_with_keybind("Lock Marker 2", _kb("keybinds/lock_m2", "2")))
            self.btn_lock_delta.setToolTip(format_tooltip_with_keybind("Lock Delta (Δ)", _kb("keybinds/lock_delta", "D")))
            self.btn_lock_center.setToolTip(format_tooltip_with_keybind("Lock Center", _kb("keybinds/lock_center", "C")))

        if hasattr(self, 'cb_bpf'):
            self.cb_bpf.setToolTip(format_tooltip_with_keybind("Enable Band-Pass Filter", _kb("keybinds/toggle_bpf", "[")))
            self.cb_bsf.setToolTip(format_tooltip_with_keybind("Enable Band-Stop Filter", _kb("keybinds/toggle_bsf", "]")))

        if hasattr(self, 'btn_manual_overlay'):
            self.btn_manual_overlay.setToolTip(format_tooltip_with_keybind("Manually add an overlay", _kb("keybinds/panel_action", "A")))
            self.btn_clear_overlays_overlay.setToolTip(format_tooltip_with_keybind("Clear all placed overlays", _kb("keybinds/clear_markers", "Backspace")))

        if hasattr(self, 'btn_load_plugin'):
            self.btn_load_plugin.setToolTip(format_tooltip_with_keybind("Load a plugin from file", _kb("keybinds/panel_action", "A")))
            self.btn_clear_overlays_plugins.setToolTip(format_tooltip_with_keybind("Clear all placed overlays", _kb("keybinds/clear_markers", "Backspace")))

    def refresh_waterfall_ui(self):
        """Called from apply_waterfall_mode() when the user toggles the Waterfall setting.
        Swaps button icons and refreshes the current table headers."""
        waterfall = self.parent_window.spectrogram_view.is_waterfall if (hasattr(self, 'parent_window') and hasattr(self.parent_window, 'spectrogram_view')) else False
        self._apply_marker_button_icons(waterfall)
        # Re-apply current mode so row labels also refresh
        self.update_headers(self.current_mode)

    def _get_icon(self, name):
        """Load icon using the current app theme (Light or Dark)."""
        theme = self.parent_window.settings_mgr.get("ui/theme", "Light") if hasattr(self, 'parent_window') else "Light"
        return get_theme_icon(name, theme)

    def _resolve_lock_mode(self, mode=None):
        """Resolve *mode* (or current_mode) to a valid lock_states key, or None."""
        target = mode if mode else self.current_mode
        if target in ('ZOOM', 'MOVE'):
            target = getattr(self, 'last_marker_mode', 'TIME')
        return target if target in self.lock_states else None

    def _clear_marker_locks(self, mode=None, keep=None):
        """Uncheck all marker-position locks except the one named in `keep`."""
        target_mode = self._resolve_lock_mode(mode)
        if target_mode is None:
            return

        for key, btn in [
            ('m1',     self.btn_lock_m1),
            ('m2',     self.btn_lock_m2),
            ('delta',  self.btn_lock_delta),
            ('center', self.btn_lock_center),
        ]:
            if key == keep:
                continue
            btn.blockSignals(True)
            btn.setChecked(False)
            self.lock_states[target_mode][key] = False
            btn.blockSignals(False)

    def set_locks_enabled(self, m1_placed, m2_placed):
        """Enable/disable lock buttons based on marker presence."""
        self.btn_lock_m1.setEnabled(m1_placed)
        self.btn_lock_m2.setEnabled(m2_placed)
        
        can_pair_lock = m1_placed and m2_placed
        self.btn_lock_delta.setEnabled(can_pair_lock)
        self.btn_lock_center.setEnabled(can_pair_lock)
        
        # If a marker was removed, visually uncheck and clear lock state without re-entrant signals
        target_mode = self._resolve_lock_mode()
        for allowed, key, btn in (
            (m1_placed, 'm1', self.btn_lock_m1),
            (m2_placed, 'm2', self.btn_lock_m2),
            (can_pair_lock, 'delta', self.btn_lock_delta),
            (can_pair_lock, 'center', self.btn_lock_center),
        ):
            if not allowed and btn.isChecked():
                btn.blockSignals(True)
                btn.setChecked(False)
                btn.blockSignals(False)
                if target_mode is not None and target_mode in self.lock_states:
                    self.lock_states[target_mode][key] = False

    def _toggle_lock_key(self, key, btn, checked):
        target_mode = self._resolve_lock_mode()
        if target_mode is None:
            if checked:
                btn.blockSignals(True)
                btn.setChecked(False)
                btn.blockSignals(False)
            return
        self.lock_states[target_mode][key] = checked
        if checked:
            self._clear_marker_locks(mode=target_mode, keep=key)
        self.parent_window.handle_lock_change(key, checked)

    def on_lock_delta_toggled(self, checked):
        self._toggle_lock_key('delta', self.btn_lock_delta, checked)

    def on_lock_center_toggled(self, checked):
        self._toggle_lock_key('center', self.btn_lock_center, checked)

    def on_lock_m1_toggled(self, checked):
        self._toggle_lock_key('m1', self.btn_lock_m1, checked)

    def on_lock_m2_toggled(self, checked):
        self._toggle_lock_key('m2', self.btn_lock_m2, checked)

    def on_filter_clicked(self):
        """Handle BPF/BSF exclusivity and notify parent."""
        sender = self.sender()
        if sender == self.cb_bpf and self.cb_bpf.isChecked():
            self.cb_bsf.setChecked(False)
        elif sender == self.cb_bsf and self.cb_bsf.isChecked():
            self.cb_bpf.setChecked(False)
            
        # Determine mode
        mode = None
        if self.cb_bpf.isChecked(): mode = 'bpf'
        elif self.cb_bsf.isChecked(): mode = 'bsf'
        
        self.parent_window.on_filter_changed(mode)

    def flip_m_lock(self):
        """Silently swap the m1/m2 lock buttons when markers cross each other."""
        m1 = self.btn_lock_m1.isChecked()
        m2 = self.btn_lock_m2.isChecked()
        if not m1 and not m2:
            return  # neither locked — nothing to flip
        target_mode = self._resolve_lock_mode()
        self.btn_lock_m1.blockSignals(True)
        self.btn_lock_m2.blockSignals(True)
        self.btn_lock_m1.setChecked(m2)
        self.btn_lock_m2.setChecked(m1)
        if target_mode is not None:
            self.lock_states[target_mode]['m1'] = m2
            self.lock_states[target_mode]['m2'] = m1
        self.btn_lock_m1.blockSignals(False)
        self.btn_lock_m2.blockSignals(False)

    def update_headers(self, mode):
        # Force exclusion sync
        self.btn_marker_time.blockSignals(True)
        self.btn_marker_freq.blockSignals(True)
        self.btn_marker_time_endless.blockSignals(True)
        self.btn_marker_freq_endless.blockSignals(True)
        self.btn_zoom.blockSignals(True)
        self.btn_move.blockSignals(True)
        self.btn_bpf.blockSignals(True)
        self.btn_overlay.blockSignals(True)
        if hasattr(self, 'btn_plugins'): self.btn_plugins.blockSignals(True)
        
        self.btn_marker_time.setChecked(mode == 'TIME')
        self.btn_marker_freq.setChecked(mode == 'FREQ')
        self.btn_marker_time_endless.setChecked(mode == 'TIME_ENDLESS')
        self.btn_marker_freq_endless.setChecked(mode == 'FREQ_ENDLESS')
        self.btn_zoom.setChecked(mode == 'ZOOM')
        self.btn_move.setChecked(mode == 'MOVE')
        self.btn_bpf.setChecked(mode == 'FILTER')
        self.btn_overlay.setChecked(mode == 'OVERLAY')
        if hasattr(self, 'btn_plugins'): self.btn_plugins.setChecked(mode == 'PLUGINS')
        
        self.btn_marker_time.blockSignals(False)
        self.btn_marker_freq.blockSignals(False)
        self.btn_marker_time_endless.blockSignals(False)
        self.btn_marker_freq_endless.blockSignals(False)
        self.btn_zoom.blockSignals(False)
        self.btn_move.blockSignals(False)
        self.btn_bpf.blockSignals(False)
        self.btn_overlay.blockSignals(False)
        if hasattr(self, 'btn_plugins'): self.btn_plugins.blockSignals(False)

        self.current_mode = mode
        
        # Keep marker button icons in sync with the current waterfall setting
        waterfall = self.parent_window.spectrogram_view.is_waterfall if (hasattr(self, 'parent_window') and hasattr(self.parent_window, 'spectrogram_view')) else False
        self._apply_marker_button_icons(waterfall)
        
        # Track the last valid marker mode to display in the table
        if mode in ['TIME', 'FREQ', 'TIME_ENDLESS', 'FREQ_ENDLESS', 'FILTER', 'OVERLAY', 'PLUGINS']:
            self.last_marker_mode = mode
            
        display_mode = self.last_marker_mode if mode in ['ZOOM', 'MOVE'] else mode

        if display_mode == 'OVERLAY':
            self.stack.setCurrentIndex(2)
        elif display_mode == 'PLUGINS':
            self.stack.setCurrentIndex(3)
        elif display_mode in ['TIME_ENDLESS', 'FREQ_ENDLESS']:
            self.stack.setCurrentIndex(1)
        else:
            self.stack.setCurrentIndex(0)

        if display_mode in ['FREQ', 'FREQ_ENDLESS', 'FILTER']:
            self.row1_label.setText("Bin")
            self.row2_label.setText("Freq (Hz)")
            self.row1_label.show()
            self.row2_label.show()
            
            # Move Frequency widgets back to Row 2
            self.grid.addWidget(self.row1_label, 1, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.grid.addWidget(self.row2_label, 2, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            for i in range(2):
                self.grid.addWidget(self.widgets[i]['sam'], 1, i + 1)
                self.grid.addWidget(self.widgets[i]['sec'], 2, i + 1)
                self.widgets[i]['sam'].show()
                self.widgets[i]['sec'].show()
            self.grid.addWidget(self.delta_sam, 1, 3); self.delta_sam.show()
            self.grid.addWidget(self.delta_sec, 2, 3); self.delta_sec.show()
            self.grid.addWidget(self.center_sam, 1, 4); self.center_sam.show()
            self.grid.addWidget(self.center_sec, 2, 4); self.center_sec.show()

            if display_mode == 'FILTER':
                # Enable checkboxes only if 2 bounds are placed
                has_bounds = getattr(self.parent_window, 'filter_placed', False)
                self.cb_bpf.setEnabled(has_bounds)
                self.cb_bsf.setEnabled(has_bounds)
        elif display_mode in ['TIME', 'TIME_ENDLESS']:
            self.row1_label.setText("Samples")
            self.row2_label.setText("Time (sec)")
            self.row1_label.show()
            self.row2_label.show()
            
            # Move Time widgets back to Row 2
            self.grid.addWidget(self.row1_label, 1, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.grid.addWidget(self.row2_label, 2, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            for i in range(2):
                self.grid.addWidget(self.widgets[i]['sam'], 1, i + 1)
                self.grid.addWidget(self.widgets[i]['sec'], 2, i + 1)
                self.widgets[i]['sam'].show()
                self.widgets[i]['sec'].show()
            self.grid.addWidget(self.delta_sam, 1, 3); self.delta_sam.show()
            self.grid.addWidget(self.delta_sec, 2, 3); self.delta_sec.show()
            self.grid.addWidget(self.center_sam, 1, 4); self.center_sam.show()
            self.grid.addWidget(self.center_sec, 2, 4); self.center_sec.show()
            
        show_inv = self.parent_window.settings_mgr.get("ui/show_inv_time", False)
        is_time_mode = display_mode in ['TIME', 'TIME_ENDLESS']
        should_show = show_inv and is_time_mode
        self.row3_label.setVisible(should_show)
        for i in range(2): self.widgets[i]['inv'].setVisible(should_show)
        self.delta_inv.setVisible(should_show)
        self.center_inv.setVisible(should_show)
            
        # Sync lock checked state for this display mode (enablement is governed by set_locks_enabled)
        if display_mode in self.lock_states:
            for key, btn in [
                ('m1',     self.btn_lock_m1),
                ('m2',     self.btn_lock_m2),
                ('delta',  self.btn_lock_delta),
                ('center', self.btn_lock_center),
            ]:
                locked = self.lock_states[display_mode].get(key, False)
                btn.blockSignals(True)
                btn.setChecked(locked)
                btn.blockSignals(False)
        else:
            for btn in [self.btn_lock_m1, self.btn_lock_m2, self.btn_lock_delta, self.btn_lock_center]:
                btn.setEnabled(False)

    def update_overlay_list(self, overlays):
        """
        Populate the shared scroll area with overlay rows.
        Each row: index-label | shape | display-tag | Edit btn | Del btn
        No dialog is shown on Add — the overlay was already placed via click/drag.
        Edit opens the full OverlayDialog.
        """
        if not hasattr(self, '_overlay_rows'):
            self._overlay_rows = []

        # Build / rebuild header once
        if not hasattr(self, '_overlay_header_widget'):
            hw = QWidget()
            hl = QHBoxLayout(hw)
            hl.setContentsMargins(9, 2, 15, 2)
            hl.setSpacing(8)
            l_id   = QLabel("#");          l_id.setFixedWidth(22);  l_id.setObjectName("header_label")
            l_sh   = QLabel("Shape");      l_sh.setObjectName("header_label"); l_sh.setFixedWidth(68)
            l_tag  = QLabel("Tag");        l_tag.setObjectName("header_label")
            hl.addWidget(l_id)
            hl.addWidget(l_sh)
            hl.addWidget(l_tag, 1)
            self._overlay_header_widget = hw
            # Pin header above the scroll area so column titles stay sticky while scrolling
            self.overlay_layout.insertWidget(1, hw)

        # Sync row count
        while len(self._overlay_rows) > len(overlays):
            rd = self._overlay_rows.pop()
            rd['widget'].hide()
            rd['widget'].setParent(None)
            rd['widget'].deleteLater()
        while len(self._overlay_rows) < len(overlays):
            from PyQt6.QtWidgets import QLineEdit
            i   = len(self._overlay_rows)
            row = QWidget()
            row.setObjectName("overlay_row")
            row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            row.setFixedHeight(30)
            rl  = QHBoxLayout(row)
            rl.setContentsMargins(6, 2, 6, 2)
            rl.setSpacing(8)

            lbl_id  = QLabel(f"{i+1}")
            lbl_id.setFixedWidth(22)
            lbl_id.setStyleSheet("color: #008800; font-weight: bold;")

            lbl_shape = QLabel("RECT")
            lbl_shape.setFixedWidth(68)

            edit_tag = QLineEdit()
            edit_tag.setFixedHeight(24)
            edit_tag.setPlaceholderText("...")

            btn_inspect = QPushButton("")
            btn_inspect.setFixedSize(26, 24)
            btn_inspect.setIconSize(QSize(14, 14))
            btn_inspect.setStyleSheet("QPushButton { padding: 0px; }")
            btn_inspect.setToolTip("Inspect overlay metadata, full text/bits, and narrowband IQ")

            btn_orbit = QPushButton("")
            btn_orbit.setFixedSize(26, 24)
            btn_orbit.setIconSize(QSize(14, 14))
            btn_orbit.setToolTip("Open this overlay's demodulated bits (metadata['bits']) in OrBit")
            btn_orbit.setStyleSheet(
                "QPushButton { border: 1px solid #0ea5e9; border-radius: 4px; padding: 0px; }"
                "QPushButton:hover { background: rgba(14,165,233,0.16); }"
            )
            btn_orbit.setVisible(False)

            btn_vis = QPushButton("")
            btn_vis.setFixedSize(26, 24)
            btn_vis.setIconSize(QSize(14, 14))
            btn_vis.setStyleSheet("QPushButton { padding: 0px; }")
            btn_vis.setToolTip("Hide overlay")

            btn_lock = QPushButton("")
            btn_lock.setFixedSize(26, 24)
            btn_lock.setIconSize(QSize(14, 14))
            btn_lock.setStyleSheet("QPushButton { padding: 0px; }")
            btn_lock.setToolTip("Lock overlay (prevent move/resize)")

            btn_edit = QPushButton("")
            btn_edit.setFixedSize(26, 24)
            btn_edit.setIconSize(QSize(14, 14))
            btn_edit.setStyleSheet("QPushButton { padding: 0px; }")
            btn_edit.setToolTip("Edit overlay properties")

            btn_del = QPushButton("")
            btn_del.setFixedSize(26, 24)
            btn_del.setIconSize(QSize(14, 14))
            btn_del.setToolTip("Delete overlay")
            btn_del.setStyleSheet("""
                QPushButton { background: none; border-radius: 4px; border: 1px solid #ff4444; padding: 0px; }
                QPushButton:hover { background: rgba(255,68,68,0.2); }
            """)

            for b in (btn_inspect, btn_orbit, btn_vis, btn_lock, btn_edit, btn_del):
                b.setFocusPolicy(Qt.FocusPolicy.NoFocus)

            rl.addWidget(lbl_id)
            rl.addWidget(lbl_shape)
            rl.addWidget(edit_tag, 1)
            rl.addWidget(btn_inspect)
            rl.addWidget(btn_orbit)
            rl.addWidget(btn_vis)
            rl.addWidget(btn_lock)
            rl.addWidget(btn_edit)
            rl.addWidget(btn_del)

            self.overlay_scroll_layout.insertWidget(self.overlay_scroll_layout.count()-1, row)
            rd_entry = {
                'widget': row, 'lbl_id': lbl_id,
                'lbl_shape': lbl_shape, 'edit_tag': edit_tag,
                'btn_inspect': btn_inspect, 'btn_orbit': btn_orbit,
                'btn_vis': btn_vis, 'btn_lock': btn_lock,
                'btn_edit': btn_edit, 'btn_del': btn_del,
                'overlay_id': None,
            }
            def _make_row_press(r=rd_entry):
                def _on_press(ev):
                    if ev.button() == Qt.MouseButton.LeftButton and r.get('overlay_id'):
                        if hasattr(self.parent_window, 'select_overlay'):
                            self.parent_window.select_overlay(r['overlay_id'], scroll_to_row=False)
                    QWidget.mousePressEvent(r['widget'], ev)
                return _on_press
            row.mousePressEvent = _make_row_press(rd_entry)
            self._overlay_rows.append(rd_entry)

        # Update data
        from iqview.utils.orbit_bridge import overlay_has_bits
        from .widgets import make_monochrome_svg_icon, make_orbit_svg_icon
        theme_now = self.parent_window.settings_mgr.get("ui/theme", "Dark") if hasattr(self.parent_window, 'settings_mgr') else "Dark"
        p_ov = get_palette(theme_now)
        amber_col = "#cc6600" if theme_now == "Light" else "#ffaa00"
        inspect_blue = "#0077cc" if theme_now == "Light" else "#00aaff"
        orbit_border = "#0284c7" if theme_now == "Light" else "#0ea5e9"
        icon_inspect_hi = make_monochrome_svg_icon("inspect", inspect_blue, 14)
        icon_inspect_lo = make_monochrome_svg_icon("inspect", p_ov.text_main, 14)
        icon_orbit = make_orbit_svg_icon(theme_now, 14)
        icon_eye = make_monochrome_svg_icon("eye", p_ov.text_main, 14)
        icon_eye_off = make_monochrome_svg_icon("eye_off", p_ov.text_dim, 14)
        icon_locked = make_monochrome_svg_icon("lock", amber_col, 14)
        icon_unlocked = make_monochrome_svg_icon("unlock", p_ov.text_main, 14)
        icon_edit = make_monochrome_svg_icon("edit", p_ov.text_main, 14)
        icon_trash = make_monochrome_svg_icon("trash", "#ff4444", 14)

        any_has_bits = any(overlay_has_bits(o) for o in overlays)
        for i, overlay in enumerate(overlays):
            rd = self._overlay_rows[i]
            rd['overlay_id'] = overlay.id
            rd['widget'].setVisible(True)
            rd['lbl_id'].setText(str(i + 1))
            raw_col = overlay.border_color or overlay.color or '#008800'
            qc = QColor(raw_col)
            if qc.isValid():
                luma = 0.299 * qc.red() + 0.587 * qc.green() + 0.114 * qc.blue()
                if theme_now == "Light" and luma > 165:
                    qc = qc.darker(190)
                elif theme_now != "Light" and luma < 75:
                    qc = qc.lighter(190)
                idx_col = qc.name()
            else:
                idx_col = raw_col
            rd['lbl_id'].setStyleSheet(f"color: {idx_col}; font-weight: bold;")
            shape_str = overlay.shape.value if hasattr(overlay.shape, 'value') else str(overlay.shape)
            rd['lbl_shape'].setText(shape_str)
            rd['edit_tag'].blockSignals(True)
            rd['edit_tag'].setText(overlay.display_str or "")
            hover_tip = (
                overlay.get_truncated_hover()
                if hasattr(overlay, 'get_truncated_hover')
                else (overlay.hover_str or "")
            )
            rd['edit_tag'].setToolTip(hover_tip)
            rd['lbl_shape'].setToolTip(f"Source: {getattr(overlay, 'source', 'user')}")
            rd['edit_tag'].blockSignals(False)

            has_meta_or_iq = bool(getattr(overlay, 'metadata', None)) or (getattr(overlay, 'iq', None) is not None)
            rd['btn_inspect'].setIcon(icon_inspect_hi if has_meta_or_iq else icon_inspect_lo)
            rd['btn_inspect'].setStyleSheet(
                f"QPushButton {{ border: 1px solid {inspect_blue}; border-radius: 4px; padding: 0px; }}"
                "QPushButton:hover { background: rgba(0,170,255,0.15); }"
                if has_meta_or_iq else "QPushButton { padding: 0px; }"
            )

            has_bits = overlay_has_bits(overlay)
            sp_orbit = rd['btn_orbit'].sizePolicy()
            if sp_orbit.retainSizeWhenHidden() != any_has_bits:
                sp_orbit.setRetainSizeWhenHidden(any_has_bits)
                rd['btn_orbit'].setSizePolicy(sp_orbit)
            rd['btn_orbit'].setIcon(icon_orbit)
            rd['btn_orbit'].setStyleSheet(
                f"QPushButton {{ border: 1px solid {orbit_border}; border-radius: 4px; padding: 0px; }}"
                "QPushButton:hover { background: rgba(14,165,233,0.16); }"
            )
            rd['btn_orbit'].setVisible(has_bits)

            rd['btn_vis'].setIcon(icon_eye if overlay.visible else icon_eye_off)
            rd['btn_vis'].setToolTip("Hide overlay" if overlay.visible else "Show overlay")

            # Lock button — highlight when locked
            is_locked = getattr(overlay, 'locked', False)
            rd['btn_lock'].setIcon(icon_locked if is_locked else icon_unlocked)
            rd['btn_lock'].setToolTip("Unlock overlay" if is_locked else "Lock overlay (prevent move/resize)")
            rd['btn_lock'].setStyleSheet(
                f"QPushButton {{ border: 1px solid {amber_col}; border-radius: 4px; padding: 0px; }}"
                "QPushButton:hover { background: rgba(255,170,0,0.15); }"
                if is_locked else "QPushButton { padding: 0px; }"
            )
            rd['btn_edit'].setIcon(icon_edit)
            rd['btn_del'].setIcon(icon_trash)

            oid = overlay.id
            try: rd['edit_tag'].editingFinished.disconnect()
            except Exception: pass
            try: rd['btn_inspect'].clicked.disconnect()
            except Exception: pass
            try: rd['btn_orbit'].clicked.disconnect()
            except Exception: pass
            try: rd['btn_vis'].clicked.disconnect()
            except Exception: pass
            try: rd['btn_lock'].clicked.disconnect()
            except Exception: pass
            try: rd['btn_edit'].clicked.disconnect()
            except Exception: pass
            try: rd['btn_del'].clicked.disconnect()
            except Exception: pass
            
            rd['edit_tag'].editingFinished.connect(lambda r=rd, o=oid: self.parent_window.update_overlay(o, _record_undo=True, display_str=r['edit_tag'].text()))
            rd['btn_inspect'].clicked.connect(lambda _, o=oid: self.parent_window.inspect_overlay(o))
            if hasattr(self.parent_window, 'open_overlay_in_orbit'):
                rd['btn_orbit'].clicked.connect(lambda _, o=oid: self.parent_window.open_overlay_in_orbit(o))
            rd['btn_vis'].clicked.connect(lambda _, o=oid: self._toggle_overlay_visible(o))
            rd['btn_lock'].clicked.connect(lambda _, o=oid: self._toggle_overlay_locked(o))
            rd['btn_edit'].clicked.connect(lambda _, o=oid: self._on_overlay_edit(o))
            rd['btn_del'].clicked.connect(lambda _, o=oid: self.parent_window.remove_overlay(o, _record_undo=True))

        # Hide extra overlay rows that don't correspond to any overlay
        for rd in self._overlay_rows[len(overlays):]:
            rd['overlay_id'] = None
            rd['widget'].setVisible(False)

        sel_id = getattr(self.parent_window, 'selected_overlay_id', None)
        self.set_selected_overlay(sel_id, scroll_to_row=False)

    def set_selected_overlay(self, overlay_id, scroll_to_row: bool = True):
        """Highlight the row matching *overlay_id* and optionally scroll it into view."""
        if not hasattr(self, '_overlay_rows'):
            return
        theme_now = (
            self.parent_window.settings_mgr.get("ui/theme", "Dark")
            if hasattr(self.parent_window, 'settings_mgr')
            else "Dark"
        )
        is_light = (theme_now == "Light")
        accent = "#0077cc" if is_light else "#00aaff"
        border_col = "rgba(0, 119, 204, 0.55)" if is_light else "rgba(0, 170, 255, 0.55)"
        bg_tint = "rgba(0, 119, 204, 0.07)" if is_light else "rgba(0, 170, 255, 0.08)"

        sel_style = (
            f"QWidget#overlay_row {{"
            f" background: {bg_tint};"
            f" border: 1px solid {border_col};"
            f" border-left: 3px solid {accent};"
            f" border-radius: 4px;"
            f"}}"
        )
        unsel_style = (
            "QWidget#overlay_row {"
            " background: transparent;"
            " border: 1px solid transparent;"
            " border-left: 3px solid transparent;"
            " border-radius: 4px;"
            "}"
        )

        target_widget = None
        for rd in self._overlay_rows:
            oid = rd.get('overlay_id')
            is_sel = (oid is not None and oid == overlay_id)
            if is_sel:
                rd['widget'].setStyleSheet(sel_style)
                rd['lbl_shape'].setStyleSheet(f"color: {accent}; font-weight: bold;")
                target_widget = rd['widget']
            else:
                rd['widget'].setStyleSheet(unsel_style)
                rd['lbl_shape'].setStyleSheet("")

        if scroll_to_row and target_widget is not None and hasattr(self, 'overlay_scroll'):
            self.overlay_scroll.ensureWidgetVisible(target_widget, 0, 24)
            self._scroll_target_overlay_id = overlay_id
            if not hasattr(self, '_scroll_ensure_timer') or self._scroll_ensure_timer is None:
                from PyQt6.QtCore import QTimer
                self._scroll_ensure_timer = QTimer(self)
                self._scroll_ensure_timer.setSingleShot(True)
                self._scroll_ensure_timer.timeout.connect(self._ensure_selected_overlay_visible)
            self._scroll_ensure_timer.start(0)

    def _toggle_overlay_visible(self, overlay_id):
        ov = self.parent_window._get_overlay_by_id(overlay_id)
        if ov is not None:
            self.parent_window.update_overlay(overlay_id, visible=not ov.visible)

    def _toggle_overlay_locked(self, overlay_id):
        ov = self.parent_window._get_overlay_by_id(overlay_id)
        if ov is not None:
            self.parent_window.update_overlay(overlay_id, locked=not getattr(ov, 'locked', False))

    def _ensure_selected_overlay_visible(self):
        target_id = getattr(self, '_scroll_target_overlay_id', None)
        if target_id is None or not hasattr(self, 'overlay_scroll') or not hasattr(self, '_overlay_rows'):
            return
        for rd in self._overlay_rows:
            if rd.get('overlay_id') == target_id:
                w = rd.get('widget')
                if w is not None:
                    try:
                        self.overlay_scroll.ensureWidgetVisible(w, 0, 24)
                    except RuntimeError:
                        pass
                break

    def _show_endless_rows(self):
        """Switch the scroll area back to showing endless-marker rows."""
        # Now handled by QStackedWidget, no-op
        pass

    def _on_manual_overlay_add(self):
        from PyQt6.QtWidgets import QDialog
        from .overlay_dialog import OverlayDialog
        from .overlay import Overlay
        
        # Pre-select the combo box shape by creating a dummy overlay
        dummy = Overlay()
        dummy.shape = self.cb_overlay_shape.currentData() or dummy.shape
        
        dlg = OverlayDialog(
            parent=self,
            parent_window=self.parent_window,
            overlay=dummy,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            new_overlay = dlg.get_overlay()
            self.parent_window.add_overlay(new_overlay, _record_undo=True)


    def _on_overlay_edit(self, overlay_id):
        overlay = self.parent_window._get_overlay_by_id(overlay_id)
        if overlay is None:
            return
        from PyQt6.QtWidgets import QDialog
        from .overlay_dialog import OverlayDialog
        dlg = OverlayDialog(
            parent=self,
            parent_window=self.parent_window,
            overlay=overlay,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            updated = dlg.get_overlay()
            self.parent_window.update_overlay(
                overlay_id,
                _record_undo=True,
                shape=updated.shape,
                points=updated.points,
                center=updated.center,
                color=updated.color,
                alpha=updated.alpha,
                border_width=updated.border_width,
                border_color=updated.border_color,
                border_style=updated.border_style,
                display_str=updated.display_str,
                hover_str=updated.hover_str,
                tag_pos=updated.tag_pos,
                visible=updated.visible,
                z_order=updated.z_order,
                source=updated.source,
            )

    def update_endless_list(self, markers, mode):
        """Update the scroll area with rows for each endless marker, reusing widgets where possible."""
        # Switch header/rows to endless view
        self._show_endless_rows()
        is_freq = 'FREQ' in mode
        unit_main = "Hz" if is_freq else "sec"
        unit_sub = "Bin" if is_freq else "Sam"

        
        # 1. Initialize or find internal row storage
        if not hasattr(self, '_endless_rows'):
            self._endless_rows = []
        if not hasattr(self, '_header_widget'):
            self._header_widget = QWidget()
            h_layout = QHBoxLayout(self._header_widget)
            h_layout.setContentsMargins(5, 2, 15, 2)
            h_layout.setSpacing(10)
            
            l_id = QLabel("ID"); l_id.setFixedWidth(30); l_id.setObjectName("header_label")
            l_sub = QLabel(unit_sub)
            l_sub.setMinimumWidth(140)
            l_sub.setMaximumWidth(220)
            l_sub.setObjectName("header_label")
            l_sub.setProperty("role", "sub_header")
            l_main = QLabel(f"Pos ({unit_main})")
            l_main.setMinimumWidth(140)
            l_main.setMaximumWidth(220)
            l_main.setObjectName("header_label")
            l_main.setProperty("role", "pos_header")
            l_del = QLabel("")
            l_del.setFixedWidth(26)
            
            h_layout.addWidget(l_id)
            h_layout.addWidget(l_sub, 1)
            h_layout.addWidget(l_main, 1)
            h_layout.addWidget(l_del)
            h_layout.addStretch(1)
            # Pin header above the scroll area so column titles stay sticky while scrolling
            self.endless_layout.insertWidget(0, self._header_widget)

        # 2. Update header labels
        for lbl in self._header_widget.findChildren(QLabel, "header_label"):
            if lbl.property("role") == "pos_header":
                lbl.setText(f"Pos ({unit_main})")
            elif lbl.property("role") == "sub_header":
                lbl.setText(unit_sub)

        # 3. Synchronize row count
        # Remove excess rows
        while len(self._endless_rows) > len(markers):
            row_data = self._endless_rows.pop()
            row_data['widget'].hide()
            row_data['widget'].setParent(None)
            row_data['widget'].deleteLater()

        # Add missing rows
        while len(self._endless_rows) < len(markers):
            i = len(self._endless_rows)
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(5, 0, 5, 0)
            row_layout.setSpacing(10)
            
            lbl_id = QLabel(f"M{i+1}")
            lbl_id.setFixedWidth(30)
            lbl_id.setStyleSheet("color: #ff6400; font-weight: bold;")
            
            edit_sub = FormattedLineEdit()
            edit_sub.setFixedHeight(24)
            edit_sub.setMinimumWidth(140)
            edit_sub.setMaximumWidth(220)
            edit_sub.returnPressed.connect(self.parent_window.marker_edit_finished)

            edit_pos = FormattedLineEdit()
            edit_pos.setFixedHeight(24)
            edit_pos.setMinimumWidth(140)
            edit_pos.setMaximumWidth(220)
            edit_pos.returnPressed.connect(self.parent_window.marker_edit_finished)
            
            from .widgets import make_monochrome_svg_icon
            btn_del = QPushButton("")
            btn_del.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn_del.setFixedSize(26, 24)
            btn_del.setIconSize(QSize(14, 14))
            btn_del.setIcon(make_monochrome_svg_icon("trash", "#ff4444", 14))
            btn_del.setToolTip("Remove marker")
            btn_del.setStyleSheet("""
                QPushButton { background: none; border-radius: 4px; border: 1px solid #ff4444; padding: 0px; }
                QPushButton:hover { background: rgba(255, 68, 68, 0.2); }
            """)
            
            row_layout.addWidget(lbl_id)
            row_layout.addWidget(edit_sub, 1)
            row_layout.addWidget(edit_pos, 1)
            row_layout.addWidget(btn_del)
            row_layout.addStretch(1)
            
            # Insert into layout (before the stretch)
            # Find index of header row or offset
            self.scroll_layout.insertWidget(self.scroll_layout.count()-1, row)
            
            self._endless_rows.append({
                'widget': row,
                'lbl_id': lbl_id,
                'edit_pos': edit_pos,
                'edit_sub': edit_sub,
                'btn_del': btn_del
            })

        # 4. Update data for all rows
        for i, m in enumerate(markers):
            row_data = self._endless_rows[i]
            val = m.value()
            prec = int(self.parent_window.settings_mgr.get("ui/label_precision", 6 if is_freq else 9))
            
            row_data['lbl_id'].setText(f"M{i+1}")
            
            # Update position
            row_data['edit_pos'].blockSignals(True)
            row_data['edit_pos'].setObjectName(f"em_{i}_hz" if is_freq else f"em_{i}_sec")
            row_data['edit_pos'].setText(f"{val:.{prec}f}")
            row_data['edit_pos'].blockSignals(False)
            
            # Update sub-unit (guard against rate <= 0 or fft_size <= 0)
            rate = float(getattr(self.parent_window, 'rate', 0.0) or 0.0)
            fft_size = int(getattr(self.parent_window, 'fft_size', 0) or 0)
            if is_freq:
                rbw = (rate / fft_size) if (rate > 0 and fft_size > 0) else 0.0
                if rbw > 0:
                    sub_val = int(round((val - (self.parent_window.fc - rate / 2.0)) / rbw)) + 1
                else:
                    sub_val = 1
            else:
                sub_val = int(round(val * rate)) + 1 if rate > 0 else 1
            
            row_data['edit_sub'].blockSignals(True)
            row_data['edit_sub'].setObjectName(f"em_{i}_bin" if is_freq else f"em_{i}_sam")
            row_data['edit_sub'].setText(f"{sub_val}")
            row_data['edit_sub'].blockSignals(False)
            
            # Update delete button connection
            try: row_data['btn_del'].clicked.disconnect()
            except Exception: pass
            row_data['btn_del'].clicked.connect(lambda _, m=m: self.parent_window.remove_marker_item(m, mode))

    def refresh_theme(self):
        theme = self.parent_window.settings_mgr.get("ui/theme", "Dark")
        p = get_palette(theme)
        
        # Update non-marker-type icons (always the same regardless of waterfall)
        self.btn_zoom.setIcon(self._get_icon("zoom_mode"))
        self.btn_move.setIcon(self._get_icon("free_move_mode"))
        self.btn_home.setIcon(self._get_icon("reset_zoom"))
        self.btn_bpf.setIcon(self._get_icon("bpf_selection_mode"))
        self.btn_overlay.setIcon(self._get_icon("overlays"))
        
        # TIME/FREQ marker icons depend on waterfall state — delegate
        waterfall = self.parent_window.spectrogram_view.is_waterfall if (hasattr(self, 'parent_window') and hasattr(self.parent_window, 'spectrogram_view')) else False
        self._apply_marker_button_icons(waterfall)
        
        is_light = (theme == "Light")
        mode_bg = "#f7f7f7" if is_light else "#2f2f2f"
        mode_border = "#bdbdbd" if is_light else "#464646"
        mode_hover_bg = "#ffffff" if is_light else "#3b3b3b"
        mode_hover_border = "#8e8e8e" if is_light else "#666666"

        self.setStyleSheet(f"""
            MarkerPanel {{ 
                background-color: {p.bg_widget}; 
                border: none;
            }}
            QPushButton#mode_btn {{
                background-color: {mode_bg};
                border: 1px solid {mode_border};
                border-radius: 5px;
                min-width: 30px;
                min-height: 30px;
                font-size: 14px;
                padding: 3px;
            }}
            QPushButton#mode_btn:hover {{
                background-color: {mode_hover_bg};
                border-color: {mode_hover_border};
            }}
            QPushButton#mode_btn:pressed {{
                background-color: {p.bg_input};
                border-color: {p.accent};
            }}
            QPushButton#mode_btn:checked {{ 
                background-color: {p.accent_dim}; 
                border: 2px solid {p.accent};
                padding: 2px;
                color: {p.accent};
            }}
            QLineEdit {{
                background-color: {p.bg_input};
                font-family: 'Consolas', 'Courier New';
                font-size: 11px;
                border: 1px solid {p.border};
                border-radius: 3px;
                padding: 1px 4px;
                color: {p.text_main};
            }}
            QLineEdit:focus {{ border-color: {p.accent}; }}
            QLabel#header_label {{
                color: {p.text_dim};
                font-size: 10px;
                text-transform: uppercase;
                font-weight: bold;
            }}
        """)
        
        lock_style = f"""
            QPushButton {{ 
                background: none; 
                border: 1px solid transparent; 
                border-radius: 4px;
                color: {p.text_dim}; 
                padding: 1px 4px; 
                text-transform: uppercase; 
                font-size: 10px; 
            }}
            QPushButton:hover {{ color: {p.text_header}; background-color: {p.border}; }}
            QPushButton:checked {{ 
                color: {p.accent}; 
                border: 1px solid {p.accent};
                background-color: {p.accent_dim};
            }}
        """
        if hasattr(self, 'btn_lock_delta'):
            for btn in [self.btn_lock_m1, self.btn_lock_m2, self.btn_lock_delta, self.btn_lock_center]:
                btn.setStyleSheet(lock_style)

        if hasattr(self, 'btn_plugins'):
            self.btn_plugins.setIcon(self._get_icon("plugins"))
        if hasattr(self, 'btn_quick_run'):
            from .widgets import make_monochrome_svg_icon
            run_green = "#00994d" if theme == "Light" else "#00cc66"
            self.btn_quick_run.setIcon(make_monochrome_svg_icon(
                "play", run_green if self.btn_quick_run.isEnabled() else p.text_dim, 14
            ))
        if hasattr(self, 'btn_quick_config'):
            from .widgets import make_monochrome_svg_icon
            self.btn_quick_config.setIcon(make_monochrome_svg_icon("gear", p.text_main, 14))
        if hasattr(self, 'btn_manual_overlay'):
            from .widgets import make_monochrome_svg_icon
            self.btn_manual_overlay.setIcon(make_monochrome_svg_icon("add_overlay", p.text_main, 14))
        if hasattr(self, 'btn_clear_overlays_overlay'):
            from .widgets import make_monochrome_svg_icon
            self.btn_clear_overlays_overlay.setIcon(make_monochrome_svg_icon("clear_all", "#ff4444", 14))
        if hasattr(self, 'btn_plugin_studio'):
            from .widgets import make_monochrome_svg_icon
            self.btn_plugin_studio.setIcon(make_monochrome_svg_icon("plugin_studio", p.text_main, 14))
        if hasattr(self, 'btn_load_plugin'):
            from .widgets import make_monochrome_svg_icon
            self.btn_load_plugin.setIcon(make_monochrome_svg_icon("load_plugin", p.text_main, 14))
        if hasattr(self, 'btn_clear_overlays_plugins'):
            from .widgets import make_monochrome_svg_icon
            self.btn_clear_overlays_plugins.setIcon(make_monochrome_svg_icon("clear_all", "#ff4444", 14))

        # Re-theme plugin row icons on live theme switch
        if hasattr(self, '_plugin_rows') and self._plugin_rows:
            from .widgets import make_monochrome_svg_icon
            star_gold = "#d49000" if theme == "Light" else "#f5b800"
            run_green = "#00994d" if theme == "Light" else "#00cc66"
            icon_on = make_monochrome_svg_icon("star", star_gold, 14)
            icon_off = make_monochrome_svg_icon("star_outline", p.text_dim, 14)
            icon_edit_on = make_monochrome_svg_icon("edit", p.text_main, 14)
            icon_edit_off = make_monochrome_svg_icon("edit", p.text_dim, 14)
            icon_docs = make_monochrome_svg_icon("docs", p.text_main, 14)
            icon_cfg_on = make_monochrome_svg_icon("gear", p.text_main, 14)
            icon_cfg_off = make_monochrome_svg_icon("gear", p.text_dim, 14)
            icon_run = make_monochrome_svg_icon("play", run_green, 14)
            icon_del_on = make_monochrome_svg_icon("trash", "#ff4444", 14)
            icon_del_off = make_monochrome_svg_icon("trash", "#666666", 14)
            for rd in self._plugin_rows:
                rd['btn_pin'].setIcon(icon_on if rd.get('is_pin') else icon_off)
                rd['btn_edit'].setIcon(icon_edit_on if rd['btn_edit'].isEnabled() else icon_edit_off)
                rd['btn_docs'].setIcon(icon_docs)
                rd['btn_config'].setIcon(icon_cfg_on if rd['btn_config'].isEnabled() else icon_cfg_off)
                rd['btn_run'].setIcon(icon_run)
                rd['btn_del'].setIcon(icon_del_on if rd['btn_del'].isEnabled() else icon_del_off)
        if hasattr(self, 'cb_quick_plugin') and self.cb_quick_plugin.count() > 0:
            from .widgets import make_monochrome_svg_icon
            star_gold = "#d49000" if theme == "Light" else "#f5b800"
            icon_cb = make_monochrome_svg_icon("star", star_gold, 13)
            for idx in range(self.cb_quick_plugin.count()):
                if not self.cb_quick_plugin.itemIcon(idx).isNull():
                    self.cb_quick_plugin.setItemIcon(idx, icon_cb)

        # Re-theme active plugin overlay pills and overlay index contrast on live theme switch
        overlays = getattr(self.parent_window, 'overlays', None)
        if overlays:
            self.update_plugin_overlay_pills(overlays)
            if hasattr(self, '_overlay_rows') and self._overlay_rows:
                self.update_overlay_list(overlays)

    def update_plugins_list(self, loaded_plugins):
        """
        Populate the shared scroll area with plugin rows and sync the Quick-Run dropdown.
        Each row: Pin btn | Name + Badge | Edit btn | Docs btn | Config btn | Run btn | Del btn
        """
        if not hasattr(self, '_plugin_rows'):
            self._plugin_rows = []

        pinned_set = set(
            self.parent_window.get_pinned_plugins()
            if hasattr(self.parent_window, 'get_pinned_plugins')
            else []
        )
        pinned_list = (
            self.parent_window.get_pinned_plugins()
            if hasattr(self.parent_window, 'get_pinned_plugins')
            else []
        )
        history_list = (
            self.parent_window.get_plugin_history()
            if hasattr(self.parent_window, 'get_plugin_history')
            else []
        )

        # Show only favorite (pinned) plugins on the main Plugins tab
        all_items = list(loaded_plugins.items())
        plugins_data = [(n, inf) for n, inf in all_items if n in pinned_set]

        # Sync Quick-Run dropdown with plugin use history followed by remaining favorites
        if hasattr(self, 'cb_quick_plugin'):
            valid_history = [name for name in history_list if name in loaded_plugins]
            remaining_favorites = [
                name for name in pinned_list
                if name in loaded_plugins and name not in valid_history
            ]
            for n, _ in all_items:
                if n in pinned_set and n not in valid_history and n not in remaining_favorites:
                    remaining_favorites.append(n)

            quick_plugin_names = valid_history + remaining_favorites

            from .widgets import make_monochrome_svg_icon
            qr_theme = (
                self.parent_window.settings_mgr.get("ui/theme", "Dark")
                if hasattr(self.parent_window, 'settings_mgr') else "Dark"
            )
            qr_gold = "#d49000" if qr_theme == "Light" else "#f5b800"
            qr_star_icon = make_monochrome_svg_icon("star", qr_gold, 13)

            self.cb_quick_plugin.blockSignals(True)
            self.cb_quick_plugin.clear()
            self.cb_quick_plugin.setIconSize(QSize(13, 13))
            for name in quick_plugin_names:
                is_fav = name in pinned_set
                if is_fav:
                    self.cb_quick_plugin.addItem(qr_star_icon, name, userData=name)
                else:
                    self.cb_quick_plugin.addItem(name, userData=name)
                idx = self.cb_quick_plugin.count() - 1
                if name in valid_history and is_fav:
                    tip = f"{name} (Favorite • Recently used)"
                elif name in valid_history:
                    tip = f"{name} (Recently used)"
                else:
                    tip = f"{name} (Favorite)"
                self.cb_quick_plugin.setItemData(idx, tip, Qt.ItemDataRole.ToolTipRole)

            if len(quick_plugin_names) > 0:
                self.cb_quick_plugin.setCurrentIndex(0)

            self.cb_quick_plugin.blockSignals(False)
            has_options = len(quick_plugin_names) > 0
            self.cb_quick_plugin.setEnabled(has_options)
            if hasattr(self, 'btn_quick_run'):
                self.btn_quick_run.setEnabled(has_options)
                qr_green = "#00994d" if qr_theme == "Light" else "#00cc66"
                qr_p = get_palette(qr_theme)
                self.btn_quick_run.setIcon(make_monochrome_svg_icon(
                    "play", qr_green if has_options else qr_p.text_dim, 14
                ))
            if hasattr(self, 'btn_quick_config'):
                self.btn_quick_config.setEnabled(has_options)
            if hasattr(self, 'btn_quick_docs'):
                self.btn_quick_docs.setEnabled(has_options)
            self._on_quick_plugin_changed()

        # Build / rebuild header once
        if not hasattr(self, '_plugin_header_widget'):
            hw = QWidget()
            hl = QHBoxLayout(hw)
            hl.setContentsMargins(5, 2, 5, 2)
            hl.setSpacing(8)
            l_name = QLabel("Favorite Plugins"); l_name.setObjectName("header_label")
            hl.addWidget(l_name, 1)
            self._plugin_header_widget = hw
            self.plugins_scroll_layout.insertWidget(0, hw)

        if not hasattr(self, '_lbl_no_favorites'):
            self._lbl_no_favorites = QLabel(
                "<i>No favorite plugins marked yet. Open 'Plugin Studio…' to browse all plugins, "
                "run them, or mark favorites (</i>"
                "<span style=\"font-style: normal;\">&#9733;</span>"
                "<i>) to pin them here.</i>"
            )
            self._lbl_no_favorites.setTextFormat(Qt.TextFormat.RichText)
            self._lbl_no_favorites.setStyleSheet("color: #888888; padding: 6px 8px;")
            self._lbl_no_favorites.setWordWrap(True)
            self.plugins_scroll_layout.insertWidget(1, self._lbl_no_favorites)

        self._plugin_header_widget.setVisible(len(plugins_data) > 0)
        self._lbl_no_favorites.setVisible(len(plugins_data) == 0)

        # Sync row count
        while len(self._plugin_rows) > len(plugins_data):
            rd = self._plugin_rows.pop()
            rd['widget'].hide()
            rd['widget'].setParent(None)
            rd['widget'].deleteLater()
        while len(self._plugin_rows) < len(plugins_data):
            row = QWidget()
            rl  = QHBoxLayout(row)
            rl.setContentsMargins(5, 0, 5, 0)
            rl.setSpacing(8)

            btn_pin = QPushButton("")
            btn_pin.setFixedSize(28, 28)
            btn_pin.setIconSize(QSize(14, 14))
            btn_pin.setToolTip("Remove from favorite plugins")
            btn_pin.setStyleSheet("QPushButton { padding: 0px; }")

            lbl_name = QLabel()
            lbl_name.setStyleSheet("font-weight: bold; color: #00aaff;")

            btn_edit = QPushButton("")
            btn_edit.setFixedSize(28, 28)
            btn_edit.setIconSize(QSize(14, 14))
            btn_edit.setStyleSheet("QPushButton { padding: 0px; }")
            btn_edit.setToolTip("Open this plugin's .py file in Plugin Studio")

            btn_docs = QPushButton("")
            btn_docs.setFixedSize(28, 28)
            btn_docs.setIconSize(QSize(14, 14))
            btn_docs.setStyleSheet("QPushButton { padding: 0px; }")
            btn_docs.setToolTip("View detailed plugin documentation, operation, and parameters")

            btn_config = QPushButton("")
            btn_config.setFixedSize(28, 28)
            btn_config.setIconSize(QSize(14, 14))
            btn_config.setStyleSheet("QPushButton { padding: 0px; }")
            btn_config.setToolTip("Configure plugin parameters")

            btn_run = QPushButton("")
            btn_run.setFixedSize(28, 28)
            btn_run.setIconSize(QSize(14, 14))
            btn_run.setToolTip("Run this plugin")
            btn_run.setStyleSheet("""
                QPushButton { background: none; border-radius: 4px; border: 1px solid #00cc66; padding: 0px; }
                QPushButton:hover { background: rgba(0,204,102,0.2); }
            """)

            btn_del = QPushButton("")
            btn_del.setFixedSize(28, 28)
            btn_del.setIconSize(QSize(14, 14))
            btn_del.setToolTip("Unload this plugin")
            btn_del.setStyleSheet("""
                QPushButton { background: none; border-radius: 4px; border: 1px solid #ff4444; padding: 0px; }
                QPushButton:hover { background: rgba(255,68,68,0.2); }
                QPushButton:disabled { border-color: #444444; }
            """)

            for b in (btn_pin, btn_edit, btn_docs, btn_config, btn_run, btn_del):
                b.setFocusPolicy(Qt.FocusPolicy.NoFocus)

            rl.addWidget(btn_pin)
            rl.addWidget(lbl_name, 1)
            rl.addWidget(btn_edit)
            rl.addWidget(btn_docs)
            rl.addWidget(btn_config)
            rl.addWidget(btn_run)
            rl.addWidget(btn_del)

            self.plugins_scroll_layout.insertWidget(self.plugins_scroll_layout.count()-1, row)
            self._plugin_rows.append({
                'widget': row, 'btn_pin': btn_pin, 'lbl_name': lbl_name,
                'btn_edit': btn_edit, 'btn_docs': btn_docs,
                'btn_config': btn_config, 'btn_run': btn_run, 'btn_del': btn_del,
            })

        # Update data
        from .widgets import make_monochrome_svg_icon
        theme = (
            self.parent_window.settings_mgr.get("ui/theme", "Dark")
            if hasattr(self.parent_window, 'settings_mgr') else "Dark"
        )
        p = get_palette(theme)
        star_gold = "#d49000" if theme == "Light" else "#f5b800"
        run_green = "#00994d" if theme == "Light" else "#00cc66"
        icon_star_on = make_monochrome_svg_icon("star", star_gold, 14)
        icon_star_off = make_monochrome_svg_icon("star_outline", p.text_dim, 14)
        icon_edit_on = make_monochrome_svg_icon("edit", p.text_main, 14)
        icon_edit_off = make_monochrome_svg_icon("edit", p.text_dim, 14)
        icon_docs = make_monochrome_svg_icon("docs", p.text_main, 14)
        icon_cfg_on = make_monochrome_svg_icon("gear", p.text_main, 14)
        icon_cfg_off = make_monochrome_svg_icon("gear", p.text_dim, 14)
        icon_run = make_monochrome_svg_icon("play", run_green, 14)
        icon_del_on = make_monochrome_svg_icon("trash", "#ff4444", 14)
        icon_del_off = make_monochrome_svg_icon("trash", "#666666", 14)

        for i, (name, info) in enumerate(plugins_data):
            rd = self._plugin_rows[i]
            rd['widget'].setVisible(True)
            is_pin = name in pinned_set
            rd['is_pin'] = is_pin
            is_chain = info.get("chain") is not None
            is_builtin = bool(info.get("builtin", False))
            badge = " [Chain]" if is_chain else (" [Built-In]" if is_builtin else " [Custom]")

            rd['btn_pin'].setIcon(icon_star_on if is_pin else icon_star_off)
            rd['btn_pin'].setToolTip("Remove from favorite plugins" if is_pin else "Add to favorite plugins")
            rd['lbl_name'].setText(f"{name}{badge}")
            
            desc = info.get("description", "")
            if desc:
                rd['lbl_name'].setToolTip(desc)
            else:
                rd['lbl_name'].setToolTip("No description provided.")

            has_params = bool(info.get("params_spec"))
            file_path = str(info.get("path") or "")
            has_file = bool(file_path) and os.path.isfile(file_path)
            rd['btn_edit'].setEnabled(has_file)
            rd['btn_edit'].setIcon(icon_edit_on if has_file else icon_edit_off)
            rd['btn_edit'].setToolTip(
                f"Edit {file_path} in Plugin Studio" if has_file
                else "This plugin has no .py file on disk"
            )
            rd['btn_docs'].setIcon(icon_docs)
            rd['btn_config'].setEnabled(has_params)
            rd['btn_config'].setIcon(icon_cfg_on if has_params else icon_cfg_off)
            rd['btn_run'].setIcon(icon_run)
            rd['btn_del'].setEnabled(not is_builtin)
            rd['btn_del'].setIcon(icon_del_off if is_builtin else icon_del_on)
            rd['btn_del'].setToolTip(
                "Built-in plugins are always available" if is_builtin else "Unload this plugin"
            )

            try: rd['btn_pin'].clicked.disconnect()
            except Exception: pass
            try: rd['btn_edit'].clicked.disconnect()
            except Exception: pass
            try: rd['btn_docs'].clicked.disconnect()
            except Exception: pass
            try: rd['btn_config'].clicked.disconnect()
            except Exception: pass
            try: rd['btn_run'].clicked.disconnect()
            except Exception: pass
            try: rd['btn_del'].clicked.disconnect()
            except Exception: pass

            rd['btn_pin'].clicked.connect(lambda _, n=name: self.parent_window.toggle_pinned_plugin(n))
            rd['btn_edit'].clicked.connect(lambda _, n=name: self._on_plugin_edit(n))
            rd['btn_docs'].clicked.connect(lambda _, n=name: self._on_plugin_docs(n))
            rd['btn_config'].clicked.connect(lambda _, n=name: self._on_plugin_config(n))
            rd['btn_run'].clicked.connect(lambda _, n=name: self.parent_window.run_plugin(n))
            rd['btn_del'].clicked.connect(lambda _, n=name: self._on_plugin_unload(n))

        for rd in self._plugin_rows[len(plugins_data):]:
            rd['widget'].setVisible(False)

        if hasattr(self.parent_window, 'overlays'):
            self.update_plugin_overlay_pills(self.parent_window.overlays)

    def _on_plugin_edit(self, name: str) -> None:
        """Open Plugin Studio with this plugin's .py file in the source editor."""
        if hasattr(self.parent_window, "open_plugin_studio"):
            self.parent_window.open_plugin_studio(
                initial_tab=0,
                select_plugin=name,
                edit_source=True,
            )

    def _on_quick_plugin_changed(self, index=None):
        if not hasattr(self, 'cb_quick_plugin'):
            return
        name = self.cb_quick_plugin.currentData()
        info = (
            self.parent_window._loaded_plugins.get(name)
            if (hasattr(self, 'parent_window') and hasattr(self.parent_window, '_loaded_plugins') and name)
            else None
        )
        has_params = bool(info and info.get("params_spec"))
        if hasattr(self, 'btn_quick_config'):
            self.btn_quick_config.setEnabled(bool(name and has_params))

    def _on_quick_run_clicked(self):
        if not hasattr(self, 'cb_quick_plugin'):
            return
        name = self.cb_quick_plugin.currentData()
        if name:
            self.parent_window.run_plugin(name)

    def _on_quick_config_clicked(self):
        if not hasattr(self, 'cb_quick_plugin'):
            return
        name = self.cb_quick_plugin.currentData()
        if name:
            self._on_plugin_config(name)

    def _on_quick_docs_clicked(self):
        if not hasattr(self, 'cb_quick_plugin'):
            return
        name = self.cb_quick_plugin.currentData()
        if name:
            self._on_plugin_docs(name)

    def update_plugin_overlay_pills(self, overlays):
        """Render compact pills for each plugin that currently has overlays on the spectrogram."""
        if not hasattr(self, 'plugin_pills_widget') or not hasattr(self, 'plugin_pills_layout'):
            return

        while self.plugin_pills_layout.count():
            item = self.plugin_pills_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        counts = {}
        vis_map = {}
        for o in overlays or []:
            src = str(getattr(o, 'source', '') or '')
            if src.startswith('plugin:'):
                counts[src] = counts.get(src, 0) + 1
                if getattr(o, 'visible', True):
                    vis_map[src] = True
                elif src not in vis_map:
                    vis_map[src] = False

        if not counts:
            self.plugin_pills_widget.setVisible(False)
            return

        theme = self.parent_window.settings_mgr.get("ui/theme", "Dark") if hasattr(self.parent_window, 'settings_mgr') else "Dark"
        p = get_palette(theme)

        self.plugin_pills_widget.setVisible(True)
        lbl_hdr = QLabel("Active Overlays:")
        lbl_hdr.setStyleSheet(f"font-size: 11px; font-weight: bold; color: {p.text_dim};")
        self.plugin_pills_layout.addWidget(lbl_hdr)

        for src, cnt in counts.items():
            pname = src[len('plugin:'):]
            is_vis = vis_map.get(src, True)

            pill = QFrame()
            pill.setObjectName("plugin_overlay_pill")
            pill.setStyleSheet(
                f"QFrame#plugin_overlay_pill {{ border: 1px solid {p.border}; background-color: {p.bg_input}; border-radius: 4px; padding: 1px 4px; }}"
            )
            pl = QHBoxLayout(pill)
            pl.setContentsMargins(4, 1, 4, 1)
            pl.setSpacing(4)

            lbl = QLabel(f"{pname} ({cnt})")
            lbl.setStyleSheet("border: none; font-size: 11px;")
            pl.addWidget(lbl)

            from .widgets import make_monochrome_svg_icon
            btn_vis = QPushButton("")
            btn_vis.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn_vis.setFixedSize(22, 22)
            btn_vis.setIconSize(QSize(14, 14))
            btn_vis.setIcon(make_monochrome_svg_icon(
                "eye" if is_vis else "eye_off",
                p.text_main if is_vis else p.text_dim,
                14,
            ))
            btn_vis.setToolTip(f"Show/Hide overlays from '{pname}'")
            btn_vis.setStyleSheet("QPushButton { padding: 0px; }")
            btn_vis.clicked.connect(lambda _, s=src: self.parent_window.toggle_source_overlays_visible(s))
            pl.addWidget(btn_vis)

            btn_clr = QPushButton("")
            btn_clr.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn_clr.setFixedSize(22, 22)
            btn_clr.setIconSize(QSize(14, 14))
            btn_clr.setIcon(make_monochrome_svg_icon("trash", p.text_main, 14))
            btn_clr.setToolTip(f"Clear overlays created by '{pname}'")
            btn_clr.setStyleSheet("QPushButton { padding: 0px; }")
            btn_clr.clicked.connect(lambda _, s=src: self.parent_window.clear_overlays(source=s, _record_undo=True))
            pl.addWidget(btn_clr)

            self.plugin_pills_layout.addWidget(pill)

        self.plugin_pills_layout.addStretch(1)

    def _on_plugin_docs(self, name):
        info = self.parent_window._loaded_plugins.get(name)
        if not info:
            return
        dlg = PluginDocDialog(name, info, parent=self)
        dlg.exec()

    def _on_plugin_config(self, name):
        info = self.parent_window._loaded_plugins.get(name)
        if not info:
            return
            
        params_spec = info.get("params_spec", {})
        current_params = info.get("params", {})
        
        from PyQt6.QtWidgets import QDialog
        dlg = PluginConfigDialog(name, params_spec, current_params, self, plugin_info=info)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            new_values = dlg.get_values()
            info["params"] = new_values
            if hasattr(self.parent_window, "save_plugin_params"):
                self.parent_window.save_plugin_params(name, new_values)
            self.parent_window.statusBar().showMessage(f"Updated parameters for {name}", 3000)
            if dlg.requested_step_run is not None:
                step_idx = int(dlg.requested_step_run)
                if hasattr(self.parent_window, "run_plugin_step"):
                    self.parent_window.run_plugin_step(name, step_idx, single_step_only=True)

    def _on_plugin_unload(self, name):
        self.parent_window.unload_plugin(name)


class ScientificNumberEdit(QLineEdit):
    """Numeric line edit for plugin parameters that accepts scientific notation (e.g. 500e3, 1e-4)."""

    def __init__(self, value=0.0, is_int: bool = False, min_val=None, max_val=None, parent=None):
        super().__init__(parent)
        self._is_int = is_int
        self._min_val = min_val
        self._max_val = max_val
        self._fallback = int(value or 0) if is_int else float(value or 0.0)
        self.setValue(self._fallback)
        self.editingFinished.connect(self._normalize_display)

    def setValue(self, val):
        if val is None:
            return
        if self._is_int:
            v = int(round(float(val)))
            self._fallback = v
            self.setText(str(v))
        else:
            v = float(val)
            self._fallback = v
            self.setText(f"{v:g}")

    def value(self):
        raw = self.text().strip().replace(" ", "").replace("_", "")
        if not raw:
            return self._fallback
        try:
            # Support optional SI suffixes if typed, plus standard scientific notation (e.g. 500e3)
            mult = 1.0
            if len(raw) > 1 and raw[-1] in ("k", "K", "M", "G", "m", "u", "n"):
                sfx = raw[-1]
                raw = raw[:-1]
                mult = {
                    "k": 1e3, "K": 1e3,
                    "M": 1e6, "G": 1e9,
                    "m": 1e-3, "u": 1e-6, "n": 1e-9,
                }[sfx]
            parsed = float(raw) * mult
            import math
            if not math.isfinite(parsed):
                return self._fallback
            if self._min_val is not None:
                parsed = max(float(self._min_val), parsed)
            if self._max_val is not None:
                parsed = min(float(self._max_val), parsed)
            if self._is_int:
                res = int(round(parsed))
            else:
                res = float(parsed)
            self._fallback = res
            return res
        except (ValueError, OverflowError):
            return self._fallback

    def _normalize_display(self):
        self.setValue(self.value())


def _resolve_dialog_theme(widget, default: str = "Dark") -> str:
    """Walk the Qt parent chain to resolve the active UI theme reliably."""
    cur = widget.parent() if widget is not None else None
    while cur is not None:
        sm = getattr(cur, "settings_mgr", None)
        if sm is not None:
            return str(sm.get("ui/theme", default))
        pw = getattr(cur, "parent_window", None)
        if pw is not None:
            pw_sm = getattr(pw, "settings_mgr", None)
            if pw_sm is not None:
                return str(pw_sm.get("ui/theme", default))
        cur = cur.parent() if callable(getattr(cur, "parent", None)) else None
    try:
        from ..utils.settings_manager import SettingsManager
        return str(SettingsManager().get("ui/theme", default))
    except Exception:
        return default


class PluginDocDialog(QDialog):
    """Rich documentation dialog displaying a plugin's operation, algorithm, and parameter reference."""

    def __init__(self, plugin_name: str, plugin_info: dict, parent=None):
        super().__init__(parent)
        self.plugin_name = plugin_name
        self.plugin_info = plugin_info or {}
        self.setWindowTitle(f"Plugin Documentation — {plugin_name}")
        from .dialog_utils import auto_fit_dialog, enable_resizable_dialog
        enable_resizable_dialog(self)
        self._build_ui()
        auto_fit_dialog(self, preferred_size=(620, 480), min_size=(440, 340))

    def changeEvent(self, event):
        if event.type() == QEvent.Type.WindowStateChange and self.isMinimized():
            self.setWindowState(
                (self.windowState() & ~Qt.WindowState.WindowMinimized)
                | Qt.WindowState.WindowActive
            )
            event.ignore()
            return
        super().changeEvent(event)

    def _build_ui(self):
        from PyQt6.QtWidgets import QTextBrowser
        import html as _html

        layout = QVBoxLayout(self)

        theme = _resolve_dialog_theme(self)
        from .themes import get_main_stylesheet, get_palette
        p = get_palette(theme)

        self.setStyleSheet(get_main_stylesheet(theme))

        browser = QTextBrowser(self)
        browser.setOpenExternalLinks(True)
        browser.setStyleSheet(
            f"QTextBrowser {{ background-color: {p.bg_input}; color: {p.text_main}; "
            f"border: 1px solid {p.border}; border-radius: 6px; padding: 12px; font-size: 13px; }}"
        )

        cat = _html.escape(str(self.plugin_info.get("category", "General")))
        is_builtin = bool(self.plugin_info.get("builtin", False))
        needs_wb = bool(self.plugin_info.get("needs_wideband_iq", True))
        desc = _html.escape(str(self.plugin_info.get("description", "")))
        raw_doc = str(self.plugin_info.get("doc", "") or "").strip()
        params_spec = self.plugin_info.get("params_spec", {}) or {}

        badge_type = "Built-In Plugin" if is_builtin else "Custom / Chain Plugin"
        iq_mode = "Wideband IQ (extracts scope IQ)" if needs_wb else "Overlay Baseband IQ (zero-copy o.iq / lazy DDC)"

        is_html = bool(re.search(r"<(?:h[1-6]|p|div|table|ol|ul|br)\b", raw_doc, re.IGNORECASE))

        if not is_html:
            # Markdown rendering mode
            rows_md = []
            for key, spec in params_spec.items():
                if not isinstance(spec, dict):
                    spec = {"type": type(spec).__name__, "default": spec, "label": key}
                lbl = str(spec.get("label", key))
                ptype = str(spec.get("type", "str"))
                def_val = str(spec.get("default", ""))
                tip = str(spec.get("tooltip", "") or "—")
                step_title = spec.get("step_title")
                if step_title:
                    lbl = f"[{step_title}] {lbl}"
                rows_md.append(f"| **{lbl}** (`{key}`) | `{ptype}` | `{def_val}` | {tip} |")

            params_table_md = (
                "### Parameters Reference\n\n"
                "| Parameter | Type | Default | Description |\n"
                "| :--- | :--- | :--- | :--- |\n"
                + "\n".join(rows_md)
                if rows_md
                else "*This plugin has no configurable parameters.*"
            )

            body_doc = raw_doc if raw_doc else f"# {self.plugin_name}\n\n{desc}"
            has_inline_table = ("<table" in raw_doc.lower()) or ("| ---" in raw_doc or "|:---" in raw_doc or "| :---" in raw_doc)
            extra_params_block = "" if has_inline_table else f"\n\n---\n\n{params_table_md}"

            full_md = (
                f"**Category:** {cat} | **Type:** {badge_type} | **IQ Mode:** {iq_mode}\n\n"
                f"---\n\n"
                f"{body_doc}"
                f"{extra_params_block}"
            )
            browser.setMarkdown(full_md)
        else:
            # Legacy HTML rendering mode
            rows_html = []
            for key, spec in params_spec.items():
                if not isinstance(spec, dict):
                    spec = {"type": type(spec).__name__, "default": spec, "label": key}
                lbl = _html.escape(str(spec.get("label", key)))
                ptype = _html.escape(str(spec.get("type", "str")))
                def_val = _html.escape(str(spec.get("default", "")))
                tip = _html.escape(str(spec.get("tooltip", "") or "—"))
                step_title = spec.get("step_title")
                if step_title:
                    lbl = f"[{_html.escape(str(step_title))}] {lbl}"
                rows_html.append(
                    f"<tr>"
                    f"<td style='padding:6px 8px; border-bottom:1px solid {p.border};'><b>{lbl}</b><br/>"
                    f"<code style='color:{p.text_dim};'>{_html.escape(str(key))}</code></td>"
                    f"<td style='padding:6px 8px; border-bottom:1px solid {p.border};'><code>{ptype}</code></td>"
                    f"<td style='padding:6px 8px; border-bottom:1px solid {p.border};'><code>{def_val}</code></td>"
                    f"<td style='padding:6px 8px; border-bottom:1px solid {p.border};'>{tip}</td>"
                    f"</tr>"
                )

            params_table_html = (
                f"<h4>Parameters Reference</h4>"
                f"<table width='100%' cellspacing='0' cellpadding='0' style='border-collapse:collapse;'>"
                f"<thead><tr style='background-color:{p.bg_widget};'>"
                f"<th align='left' style='padding:6px 8px; border-bottom:2px solid {p.border};'>Parameter</th>"
                f"<th align='left' style='padding:6px 8px; border-bottom:2px solid {p.border};'>Type</th>"
                f"<th align='left' style='padding:6px 8px; border-bottom:2px solid {p.border};'>Default</th>"
                f"<th align='left' style='padding:6px 8px; border-bottom:2px solid {p.border};'>Description</th>"
                f"</tr></thead>"
                f"<tbody>{''.join(rows_html)}</tbody></table>"
                if rows_html
                else "<p><i>This plugin has no configurable parameters.</i></p>"
            )

            body_doc = raw_doc if raw_doc else f"<h3>{_html.escape(self.plugin_name)}</h3><p>{desc}</p>"
            has_inline_table = "<table" in raw_doc.lower()
            extra_params_block = (
                ""
                if has_inline_table
                else f'<hr style="border: 0; border-top: 1px solid {p.border}; margin: 14px 0;" />{params_table_html}'
            )

            full_html = f"""
            <div style="font-family: 'Segoe UI', sans-serif; line-height: 1.45;">
                <div style="margin-bottom: 10px; color: {p.text_dim}; font-size: 12px;">
                    <b>Category:</b> {cat} &nbsp;|&nbsp;
                    <b>Type:</b> {badge_type} &nbsp;|&nbsp;
                    <b>IQ Mode:</b> {iq_mode}
                </div>
                {body_doc}
                {extra_params_block}
            </div>
            """
            browser.setHtml(full_html)
        layout.addWidget(browser, 1)

        btn_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        btn_box.rejected.connect(self.reject)
        btn_box.accepted.connect(self.accept)
        layout.addWidget(btn_box)


def _set_dialog_widget_value(w: QWidget, val: Any) -> None:
    """Set value on an arbitrary param editor widget."""
    if val is None:
        return
    if isinstance(w, ScientificNumberEdit):
        w.setValue(val)
    elif isinstance(w, QCheckBox):
        w.setChecked(bool(val))
    elif isinstance(w, QComboBox):
        w.setCurrentText(str(val))
    elif isinstance(w, QLineEdit):
        w.setText(str(val))


def setup_preset_overrides(params_spec: dict, widgets_map: dict, set_val_fn) -> None:
    """
    Connect choice dropdowns that define 'preset_values' to dynamically override
    other parameter widgets when a preset is selected, and revert the preset to 'Custom'
    if the user manually edits any of the overridden fields.
    """
    if not isinstance(params_spec, dict) or not widgets_map:
        return

    for key, spec in params_spec.items():
        if not isinstance(spec, dict):
            continue
        preset_values = spec.get("preset_values")
        if not preset_values or not isinstance(preset_values, dict):
            continue

        cb_widget = widgets_map.get(key)
        if isinstance(cb_widget, tuple):
            cb_widget = cb_widget[0]
        if not isinstance(cb_widget, QComboBox):
            continue

        def _make_preset_handler(p_cb, p_vals):
            def _on_preset_changed(selected_text):
                text = str(selected_text).strip()
                if text not in p_vals:
                    return
                overrides = p_vals[text]
                for target_key, target_val in overrides.items():
                    target_w = widgets_map.get(target_key)
                    if isinstance(target_w, tuple):
                        target_w = target_w[0]
                    if target_w is not None:
                        target_w.blockSignals(True)
                        set_val_fn(target_w, target_val)
                        target_w.blockSignals(False)
            return _on_preset_changed

        cb_widget.currentTextChanged.connect(_make_preset_handler(cb_widget, preset_values))

        # Collect all parameters affected by any preset
        target_keys = set()
        for overrides in preset_values.values():
            if isinstance(overrides, dict):
                target_keys.update(overrides.keys())

        def _make_manual_edit_handler(p_cb):
            def _on_manual_edit(*args):
                custom_label = None
                for i in range(p_cb.count()):
                    txt = p_cb.itemText(i)
                    if "custom" in txt.lower():
                        custom_label = txt
                        break
                if custom_label and p_cb.currentText() != custom_label:
                    p_cb.blockSignals(True)
                    p_cb.setCurrentText(custom_label)
                    p_cb.blockSignals(False)
            return _on_manual_edit

        for t_key in target_keys:
            t_w = widgets_map.get(t_key)
            if isinstance(t_w, tuple):
                t_w = t_w[0]
            if t_w is None:
                continue
            handler = _make_manual_edit_handler(cb_widget)
            if isinstance(t_w, (QLineEdit, ScientificNumberEdit)):
                t_w.textChanged.connect(handler)
            elif isinstance(t_w, QCheckBox):
                t_w.toggled.connect(handler)
            elif isinstance(t_w, QComboBox):
                t_w.currentTextChanged.connect(handler)


_PARAM_ACRONYMS = {
    "fc": "Fc", "fs": "Fs", "iq": "IQ", "db": "dB", "dbfs": "dBFS",
    "hz": "Hz", "khz": "kHz", "mhz": "MHz", "rf": "RF", "bw": "BW",
    "fft": "FFT", "psd": "PSD", "snr": "SNR", "cfo": "CFO", "sps": "SPS",
    "uw": "UW", "crc": "CRC", "fir": "FIR", "iir": "IIR", "ma": "MA",
    "id": "ID", "url": "URL", "path": "Path",
}


def _humanize_param_label(key: str) -> str:
    """Convert raw snake_case parameter keys into readable Title Case labels."""
    parts = [p for p in str(key).replace("-", "_").split("_") if p]
    if not parts:
        return str(key)
    return " ".join(_PARAM_ACRONYMS.get(p.lower(), p.capitalize()) for p in parts)


def _infer_param_type(val) -> str:
    if isinstance(val, bool):
        return "bool"
    if isinstance(val, int):
        return "int"
    if isinstance(val, float):
        return "float"
    return "str"


class PluginConfigDialog(QDialog):
    def __init__(self, plugin_name, params_spec, current_params, parent=None, plugin_info=None):
        super().__init__(parent)
        self.plugin_name = plugin_name
        self.plugin_info = plugin_info or {}
        self.requested_step_run = None
        self.setWindowTitle(f"Configure {plugin_name}")
        from .dialog_utils import enable_resizable_dialog
        enable_resizable_dialog(self)
        self.setup_ui(params_spec, current_params)

    def changeEvent(self, event):
        if event.type() == QEvent.Type.WindowStateChange and self.isMinimized():
            self.setWindowState(
                (self.windowState() & ~Qt.WindowState.WindowMinimized)
                | Qt.WindowState.WindowActive
            )
            event.ignore()
            return
        super().changeEvent(event)
        
    def setup_ui(self, params_spec, current_params):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        form_container = QWidget()
        form_layout = QFormLayout(form_container)
        form_layout.setContentsMargins(4, 4, 6, 4)
        form_layout.setSpacing(6)
        form_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        
        theme = _resolve_dialog_theme(self)
        from .themes import get_main_stylesheet
        self.setStyleSheet(get_main_stylesheet(theme))
        
        self.widgets = {}
        last_step_index = None
        
        for key, spec in params_spec.items():
            if not isinstance(spec, dict):
                spec = {"type": _infer_param_type(spec), "default": spec}

            step_idx = spec.get("step_index")
            step_title = spec.get("step_title")
            if step_idx is not None and step_idx != last_step_index:
                last_step_index = step_idx
                hdr_row = QWidget()
                hdr_lay = QHBoxLayout(hdr_row)
                hdr_lay.setContentsMargins(0, 8 if step_idx > 0 else 0, 0, 2)
                lbl_hdr = QLabel(f"<b>{step_title or f'Step {step_idx + 1}'}</b>")
                hdr_lay.addWidget(lbl_hdr)
                hdr_lay.addStretch()
                from .widgets import make_monochrome_svg_icon
                run_green = "#00994d" if theme == "Light" else "#00cc66"
                btn_step = QPushButton("Run Step Only")
                btn_step.setIcon(make_monochrome_svg_icon("play", run_green, 12))
                btn_step.setIconSize(QSize(12, 12))
                btn_step.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_step.setToolTip(
                    f"Apply parameters and run only {step_title or f'Step {step_idx + 1}'} "
                    "on existing overlays / cached IQ"
                )
                btn_step.clicked.connect(lambda _c, idx=step_idx: self._on_run_step_clicked(idx))
                hdr_lay.addWidget(btn_step)
                form_layout.addRow(hdr_row)
                
            raw_label = spec.get("label")
            label_text = str(raw_label) if raw_label else _humanize_param_label(key)
            default_val = spec.get("default")
            curr_val = current_params.get(key, default_val)
            param_type = spec.get("type") or _infer_param_type(
                curr_val if curr_val is not None else default_val
            )
            # Treat explicit 2-value True/False choice lists as a boolean checkbox
            raw_choices = spec.get("choices") if "choices" in spec else spec.get("options")
            if raw_choices is not None and len(raw_choices) == 2:
                norm_choices = {str(c).strip().lower() for c in raw_choices}
                if norm_choices == {"true", "false"}:
                    param_type = "bool"
            tooltip = spec.get("tooltip", "")
            
            if param_type == "float":
                widget = ScientificNumberEdit(
                    value=curr_val if curr_val is not None else 0.0,
                    is_int=False,
                    min_val=spec.get("min", -1e15),
                    max_val=spec.get("max", 1e15),
                )
            elif param_type == "int":
                widget = ScientificNumberEdit(
                    value=curr_val if curr_val is not None else 0,
                    is_int=True,
                    min_val=spec.get("min", -2147483648),
                    max_val=spec.get("max", 2147483647),
                )
            elif param_type == "bool":
                widget = QCheckBox()
                if curr_val is not None:
                    widget.setChecked(bool(curr_val))
            elif param_type in ("choice", "dropdown", "select", "enum") or ("choices" in spec) or ("options" in spec):
                widget = QComboBox()
                raw_choices = spec.get("choices") if "choices" in spec else spec.get("options", [])
                choices = [str(c) for c in raw_choices]
                widget.addItems(choices)
                if bool(spec.get("editable", False)):
                    widget.setEditable(True)
                if curr_val is not None and str(curr_val) in choices:
                    widget.setCurrentText(str(curr_val))
                elif curr_val is not None and widget.isEditable():
                    widget.setCurrentText(str(curr_val))
                elif choices:
                    widget.setCurrentIndex(0)
            elif param_type in ("file", "filepath", "path"):
                container = QWidget()
                h_lay = QHBoxLayout(container)
                h_lay.setContentsMargins(0, 0, 0, 0)
                h_lay.setSpacing(4)
                line_edit = QLineEdit()
                if curr_val is not None:
                    line_edit.setText(str(curr_val))
                btn_browse = QPushButton("Browse...")
                btn_browse.setCursor(Qt.CursorShape.PointingHandCursor)
                def _on_browse(_=False, le=line_edit, label=label_text):
                    from PyQt6.QtWidgets import QFileDialog
                    fn, _ = QFileDialog.getOpenFileName(self, f"Select {label}")
                    if fn:
                        le.setText(fn)
                btn_browse.clicked.connect(_on_browse)
                h_lay.addWidget(line_edit, 1)
                h_lay.addWidget(btn_browse)
                widget = container
                if tooltip:
                    line_edit.setToolTip(tooltip)
                form_layout.addRow(QLabel(label_text), widget)
                self.widgets[key] = (line_edit, param_type)
                continue
            else:
                widget = QLineEdit()
                if curr_val is not None:
                    widget.setText(str(curr_val))
                    
            if tooltip:
                widget.setToolTip(tooltip)
                
            form_layout.addRow(QLabel(label_text), widget)
            self.widgets[key] = (widget, param_type)

        setup_preset_overrides(params_spec, self.widgets, _set_dialog_widget_value)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(form_container)
        layout.addWidget(scroll, 1)

        bottom_row = QHBoxLayout()
        btn_docs = QPushButton("Docs")
        btn_docs.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_docs.setToolTip("Open detailed plugin documentation and parameter reference")
        btn_docs.clicked.connect(self._on_docs_clicked)
        bottom_row.addWidget(btn_docs)

        bottom_row.addStretch()
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        bottom_row.addWidget(buttons)
        layout.addLayout(bottom_row)

        from .dialog_utils import apply_compact_dialog_density, auto_fit_dialog
        apply_compact_dialog_density(self)
        self.ensurePolished()
        form_layout.activate()
        form_hint = form_layout.sizeHint()
        pref_w = max(380, min(form_hint.width() + 48, 560))
        pref_h = max(180, min(form_hint.height() + 72, 520))
        auto_fit_dialog(self, preferred_size=(pref_w, pref_h), min_size=(340, min(pref_h, 260)))

    def _on_docs_clicked(self):
        dlg = PluginDocDialog(self.plugin_name, self.plugin_info, parent=self)
        dlg.exec()

    def _on_run_step_clicked(self, step_idx: int):
        self.requested_step_run = step_idx
        self.accept()
        
    def get_values(self):
        values = {}
        for key, (widget, param_type) in self.widgets.items():
            if param_type in ("float", "int"):
                values[key] = widget.value()
            elif param_type == "bool":
                values[key] = widget.isChecked()
            elif isinstance(widget, QComboBox):
                values[key] = widget.currentText()
            else:
                values[key] = widget.text()
        return values
