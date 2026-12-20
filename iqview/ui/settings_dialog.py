from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QStackedWidget, 
                             QWidget, QLabel, QLineEdit, QComboBox, QPushButton, 
                             QFormLayout, QDialogButtonBox, QKeySequenceEdit, QCheckBox,
                             QColorDialog, QSlider, QSpinBox, QDoubleSpinBox, QListWidget, QListWidgetItem,
                             QAbstractItemView, QTableWidget, QTableWidgetItem, QHeaderView,
                             QScrollArea, QFrame, QApplication, QSplitter)
from PyQt6.QtCore import Qt, pyqtSignal, QSize, QEvent, QTimer
from PyQt6.QtGui import QKeySequence, QIcon, QPixmap, QPainter, QLinearGradient, QColor, QPalette
from .dialog_utils import (
    apply_compact_dialog_density,
    auto_fit_dialog,
    configure_splitter,
    enable_resizable_dialog,
)
from .widgets import KeyBindEdit
from .themes import get_palette
from iqview.utils.helpers import (
    debug_print,
    TYPE_SPECS,
    RAW_BINARY_TYPES,
    FILE_TYPE_CHOICES,
    TYPE_CATEGORIES,
    canonicalize_type_str,
)

class ColorButton(QPushButton):
    colorChanged = pyqtSignal(str)

    def __init__(self, color, parent=None):
        super().__init__(parent)
        self._color = color
        self.setFixedSize(QSize(40, 24))
        self.clicked.connect(self._on_clicked)
        self._update_style()

    def _update_style(self):
        self.setStyleSheet(f"background-color: {self._color}; border: 1px solid #888; border-radius: 4px;")

    def color(self):
        return self._color

    def setColor(self, color):
        self._color = color
        self._update_style()

    def _on_clicked(self):
        new_color = QColorDialog.getColor(QColor(self._color), self)
        if new_color.isValid():
            self._color = new_color.name()
            self._update_style()
            self.colorChanged.emit(self._color)

class PlotItemWidget(QWidget):
    def __init__(self, text, checked, p, filter_len=None, parent=None):
        super().__init__(parent)
        self.text = text
        self.layout = QHBoxLayout(self)
        self.layout.setContentsMargins(10, 2, 10, 2)
        
        self.cb = QCheckBox(text)
        self.cb.setChecked(checked)
        self.layout.addWidget(self.cb)
        
        self.layout.addStretch()
        
        self.spin = None
        self.psd_combo = None
        if filter_len is not None:
            self.label = QLabel("Median Filter:")
            self.layout.addWidget(self.label)
            self.spin = QSpinBox()
            self.spin.setRange(1, 101)
            self.spin.setSingleStep(2)
            self.spin.setValue(filter_len)
            self.spin.setMinimumWidth(72)
            self.layout.addWidget(self.spin)
            
        if "power spectrum density" in text.lower():
            self.label = QLabel("Algorithm:")
            self.layout.addWidget(self.label)
            self.psd_combo = QComboBox()
            self.psd_combo.addItems(["Welch", "Periodogram"])
            # Set default or provided value later in add_plot_item
            self.layout.addWidget(self.psd_combo)
        
        self.set_theme(p)

    def set_theme(self, p):
        # Scope transparency to container/text so QCheckBox::indicator:checked,
        # QSpinBox, and QComboBox keep their themed backgrounds.
        self.setStyleSheet(
            f"PlotItemWidget {{ background: transparent; }} "
            f"QLabel {{ background: transparent; color: {p.text_main}; }} "
            f"QCheckBox {{ background: transparent; color: {p.text_main}; }}"
        )

class SettingsDialog(QDialog):
    settingsApplied = pyqtSignal()

    def __init__(self, settings_manager, parent=None):
        super().__init__(parent)
        self.mgr = settings_manager
        self.setWindowTitle("Settings")
        enable_resizable_dialog(self)
        
        self._themed_viewports = []
        self._themed_widgets = []
        self._themed_plot_widgets = []
        self._reset_buttons = []
        
        self.setup_ui()
        current_theme = self.mgr.get("ui/theme", "Dark")
        self._update_dialog_style(current_theme)
        self._apply_theme_to_subwidgets(current_theme)
        auto_fit_dialog(self, preferred_size=(680, 520), min_size=(480, 380))

    def _update_dialog_style(self, theme_text):
        from .themes import get_main_stylesheet
        self.setStyleSheet(get_main_stylesheet(theme_text))
        apply_compact_dialog_density(self)

    def _make_colormap_icon(self, cmap_name):
        from pyqtgraph.graphicsItems.GradientPresets import Gradients
        if cmap_name not in Gradients:
            return QIcon()
        
        pixmap = QPixmap(64, 16)
        pixmap.fill(QColor(0, 0, 0, 0))
        painter = QPainter(pixmap)
        
        gradient = QLinearGradient(0, 0, 64, 0)
        preset = Gradients[cmap_name]
        for pos, color in preset['ticks']:
            if isinstance(color, tuple):
                qcolor = QColor(*color)
            else:
                qcolor = QColor(color)
            gradient.setColorAt(pos, qcolor)
            
        painter.fillRect(pixmap.rect(), gradient)
        painter.end()
        return QIcon(pixmap)

    def _make_reset_button(self) -> QPushButton:
        reset_btn = QPushButton("")
        reset_btn.setToolTip("Reset to default")
        reset_btn.setFixedSize(26, 26)
        reset_btn.setIconSize(QSize(14, 14))
        reset_btn.setStyleSheet("padding: 0px;")
        reset_btn.setProperty("is_reset", True)
        reset_btn.setFlat(True)  # Make it subtly integrate better into the row layout
        self._reset_buttons.append(reset_btn)
        return reset_btn

    def _add_reset_row(self, form, label, widget, key_or_func):
        """Helper to add a row with a reset button. key_or_func can be a string or a callable."""
        row_layout = QHBoxLayout()
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(6)
        if isinstance(widget, (ColorButton, QCheckBox)):
            row_layout.addWidget(widget)
            row_layout.addStretch(1)
        else:
            widget.setMinimumWidth(0)
            row_layout.addWidget(widget, 1)
        
        reset_btn = self._make_reset_button()
        
        def reset_clicked():
            key = key_or_func() if callable(key_or_func) else key_or_func
            default_val = self.mgr.get_default(key)
            if default_val is None:
                return
            
            if isinstance(widget, KeyBindEdit):
                widget.setText(str(default_val))
            elif isinstance(widget, QLineEdit):
                if key == "core/overlap" and (default_val >= 100.0 or str(default_val).upper() == "MAX"):
                    widget.setText("MAX")
                else:
                    widget.setText(str(default_val))
            elif isinstance(widget, QComboBox):
                if isinstance(default_val, bool):
                    target_text = "On" if default_val else "Off"
                else:
                    target_text = str(default_val)
                
                # Find best match in combo
                index = widget.findText(target_text)
                if index >= 0:
                    widget.setCurrentIndex(index)
                else:
                    widget.setCurrentText(target_text)
            elif isinstance(widget, QSpinBox) or isinstance(widget, QDoubleSpinBox):
                widget.setValue(default_val)
            elif isinstance(widget, QKeySequenceEdit):
                widget.setKeySequence(QKeySequence(str(default_val)))
            elif isinstance(widget, QCheckBox):
                widget.setChecked(bool(default_val))
            elif isinstance(widget, QSlider):
                widget.setValue(int(default_val))
            elif isinstance(widget, ColorButton):
                widget.setColor(str(default_val))
        
        reset_btn.clicked.connect(reset_clicked)
        row_layout.addWidget(reset_btn)
        
        form.addRow(label, row_layout)

    def add_side_tab(self, widget, title):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(widget)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        
        # Register for dynamic theme updates
        self._themed_viewports.append(scroll.viewport())
        self._themed_widgets.append(widget)
        
        self.stacked_widget.addWidget(scroll)
        item = QListWidgetItem(title)
        fm = self.side_menu.fontMetrics()
        item_w = max(115, fm.horizontalAdvance(title) + 24)
        item.setSizeHint(QSize(item_w, 28))
        self.side_menu.addItem(item)
        if self.side_menu.minimumWidth() < item_w + 10:
            self.side_menu.setMinimumWidth(item_w + 10)

    def setup_ui(self):
        # Fetch palette once for all sub-components
        theme_name = self.mgr.get("ui/theme", "Dark")
        self.p = get_palette(theme_name)
        
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(8, 8, 8, 8)
        self.layout.setSpacing(6)

        # Resizable horizontal splitter: Side Navigation | Settings Content
        self.main_splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.side_menu = QListWidget()
        self.side_menu.setFrameShape(QFrame.Shape.NoFrame)
        self.side_menu.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.side_menu.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.side_menu.setMinimumWidth(118)
        self.side_menu.setMaximumWidth(280)

        self.stacked_widget = QStackedWidget()
        self.stacked_widget.setAutoFillBackground(True)
        self.stacked_widget.setMinimumWidth(240)
        self.main_splitter.addWidget(self.side_menu)
        self.main_splitter.addWidget(self.stacked_widget)
        configure_splitter(self.main_splitter, sizes=[132, 530], stretch_factors=[0, 1])
        self.layout.addWidget(self.main_splitter, 1)
        
        self.side_menu.currentRowChanged.connect(self.stacked_widget.setCurrentIndex)
        
        # --- Helper for Plot Lists ---
        def add_plot_item(list_widget, text, checked, filter_len=None, psd_algo=None):
            # Keep item empty so QListWidget doesn't render text/checkbox over our widget
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, 36))
            
            # Store serializable data in UserRole for drag-drop persistence
            # QVariant can handle dictionaries (QMap) fine without recursion errors
            data = {"text": text, "checked": checked, "filter_len": filter_len, "psd_algo": psd_algo}
            item.setData(Qt.ItemDataRole.UserRole, data)
            
            list_widget.addItem(item)
            widget = PlotItemWidget(text, checked, self.p, filter_len)
            if widget.psd_combo and psd_algo:
                widget.psd_combo.setCurrentText(psd_algo)
                
            self._themed_plot_widgets.append(widget)
            list_widget.setItemWidget(item, widget)
            
            # Sync widget changes back to item data dictionary
            def update_data():
                d = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(d, dict):
                    d["checked"] = widget.cb.isChecked()
                    if widget.spin:
                        d["filter_len"] = widget.spin.value()
                    if widget.psd_combo:
                        d["psd_algo"] = widget.psd_combo.currentText()
                    item.setData(Qt.ItemDataRole.UserRole, d)
                    
            widget.cb.toggled.connect(update_data)
            if widget.spin:
                widget.spin.valueChanged.connect(update_data)
            if widget.psd_combo:
                widget.psd_combo.currentTextChanged.connect(update_data)
            
            return item

        # Initialize all tabs and forms first so we can style them uniformly
        tabs_info = [
            ('general', 'General'),
            ('appearance', 'Appearance'),
            ('keyboard', 'Keyboard'),
            ('filter', 'Filter')
        ]
        
        for name, _ in tabs_info:
            content_widget = QWidget()
            form_layout = QFormLayout(content_widget)
            
            # Compact spacing for clean density without crowding
            form_layout.setSpacing(8)
            form_layout.setContentsMargins(10, 10, 10, 10)
            form_layout.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
            form_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            
            setattr(self, f"{name}_tab", content_widget)
            setattr(self, f"{name}_form", form_layout)
            setattr(self, f"{name}_content", content_widget)

        # --- General Tab Population ---
        fs_raw = self.mgr.get("core/fs", 1e6)
        fc_raw = self.mgr.get("core/fc", 0.0)
        self.fs_edit = QLineEdit(str(1e6 if fs_raw is None else fs_raw))
        self.fc_edit = QLineEdit(str(0.0 if fc_raw is None else fc_raw))
        
        self.type_combo = QComboBox()
        self.type_combo.addItems(RAW_BINARY_TYPES)
        saved_type = canonicalize_type_str(self.mgr.get("core/type", "complex64")) or "complex64"
        if saved_type not in RAW_BINARY_TYPES:
            saved_type = "complex64"
        self.type_combo.setCurrentText(saved_type)
        
        self.fft_combo = QComboBox()
        powers = [2**i for i in range(16, 4, -1)]
        self.fft_combo.addItems([str(p) for p in powers])
        self.fft_combo.setCurrentText(str(self.mgr.get("core/fft_size")))

        ov_val = self.mgr.get("core/overlap", 100.0)
        ov_str = "MAX" if (str(ov_val).upper() == "MAX" or (isinstance(ov_val, (int, float)) and float(ov_val) >= 100.0)) else str(ov_val)
        self.overlap_edit = QLineEdit(ov_str)
        self.window_combo = QComboBox()
        self.window_combo.addItems(["Hanning", "Hamming", "Blackman", "Bartlett", "Rectangular"])
        self.window_combo.setCurrentText(str(self.mgr.get("core/window_type")))

        self._add_reset_row(self.general_form, "Default Sample Rate (Hz):", self.fs_edit, "core/fs")
        self._add_reset_row(self.general_form, "Default Center Freq (Hz):", self.fc_edit, "core/fc")
        self._add_reset_row(self.general_form, "Default File Type:", self.type_combo, "core/type")
        self._add_reset_row(self.general_form, "Default FFT Size:", self.fft_combo, "core/fft_size")
        self._add_reset_row(self.general_form, "Default Overlap (%):", self.overlap_edit, "core/overlap")
        self._add_reset_row(self.general_form, "Default Window:", self.window_combo, "core/window_type")
        
        self.general_form.addRow(QLabel(" "))
        self.show_inv_cb = QCheckBox("Enabled")
        self.show_inv_cb.setChecked(bool(self.mgr.get("ui/show_inv_time", False)))
        self.show_inv_cb.setToolTip("Show the inverse-time 1/T (Hz) row in time marker tables")
        self._add_reset_row(self.general_form, "Show 1/T (Hz) Row:", self.show_inv_cb, "ui/show_inv_time")
        
        self.general_form.addRow(QLabel(" "))
        self.general_form.addRow(QLabel("<b>Performance</b>"))
        self.lazy_rendering_cb = QCheckBox("On-demand (lazy)")
        self.lazy_rendering_cb.setChecked(bool(self.mgr.get("core/lazy_rendering", True)))
        self.lazy_rendering_cb.setToolTip(
            "When enabled, only the signal data visible in the current viewport is\n"
            "processed. This makes large files open instantly and reduces memory usage.\n"
            "Zooming in will re-render at higher resolution automatically.\n"
            "Disable to revert to the classic full-file processing mode."
        )
        self._add_reset_row(self.general_form, "Lazy Rendering:", self.lazy_rendering_cb, "core/lazy_rendering")
        
        self.add_side_tab(self.general_tab, "General")

        # --- Appearance Tab ---
        self.theme_combo = QComboBox()
        self.theme_combo.addItems(["Dark", "Light"])
        self.theme_combo.setCurrentText(str(self.mgr.get("ui/theme")))
        self.theme_combo.currentTextChanged.connect(self._on_theme_changed)
        
        self.cmap_combo = QComboBox()
        cmaps = ['thermal', 'flame', 'yellowy', 'bipolar', 'spectrum', 'cyclic', 'greyclip', 'grey', 'viridis', 'inferno', 'plasma', 'magma', 'turbo']
        for name in cmaps:
            icon = self._make_colormap_icon(name)
            self.cmap_combo.addItem(icon, name)
        self.cmap_combo.setCurrentText(str(self.mgr.get("ui/colormap", "turbo")))
        
        self.cmap_reverse_cb = QCheckBox("Reverse")
        self.cmap_reverse_cb.setChecked(bool(self.mgr.get("ui/colormap_reversed", False)))

        self.waterfall_cb = QCheckBox("Waterfall (Freq→X, Time→Y)")
        self.waterfall_cb.setChecked(bool(self.mgr.get("ui/waterfall", False)))
        self.waterfall_cb.setToolTip(
            "When enabled the spectrogram is transposed so that frequency runs\n"
            "along the horizontal (X) axis and time runs along the vertical (Y)\n"
            "axis — the classic SDR waterfall layout.\n"
            "Default is OFF (Time → X, Frequency → Y)."
        )

        # Marker and Zoom Box Styles
        self.marker_styles = ["SolidLine", "DashLine", "DotLine", "DashDotLine"]
        
        # Time Markers
        self.time_color_btn = ColorButton("#000000")
        self.time_style_combo = QComboBox()
        self.time_style_combo.addItems(self.marker_styles)
        
        # Freq Markers
        self.freq_color_btn = ColorButton("#000000")
        self.freq_style_combo = QComboBox()
        self.freq_style_combo.addItems(self.marker_styles)
        
        # Zoom Box
        self.zoom_color_btn = ColorButton("#000000")
        self.zoom_style_combo = QComboBox()
        self.zoom_style_combo.addItems(self.marker_styles)

        self._add_reset_row(self.appearance_form, "Theme:", self.theme_combo, "ui/theme")
        self._add_reset_row(self.appearance_form, "Default Colormap:", self.cmap_combo, "ui/colormap")
        self._add_reset_row(self.appearance_form, "Reverse Colormap:", self.cmap_reverse_cb, "ui/colormap_reversed")
        self._add_reset_row(self.appearance_form, "Waterfall Mode:", self.waterfall_cb, "ui/waterfall")
        
        self.appearance_form.addRow(QLabel(" "))
        self.appearance_form.addRow(QLabel("<b>Grid Customization</b>"))
        
        self.grid_enabled_cb = QCheckBox("Enabled")
        self.grid_color_btn = ColorButton("#c8c8ff")
        self.grid_style_combo = QComboBox()
        self.grid_style_combo.addItems(["SolidLine", "DashLine", "DotLine", "DashDotLine"])
        
        self.grid_alpha_slider = QSlider(Qt.Orientation.Horizontal)
        self.grid_alpha_slider.setRange(0, 100)
        self.grid_alpha_slider.setTickInterval(10)
        self.grid_alpha_slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.grid_alpha_label = QLabel("30%")
        self.grid_alpha_slider.valueChanged.connect(lambda v: self.grid_alpha_label.setText(f"{v}%"))
        
        grid_alpha_layout = QHBoxLayout()
        grid_alpha_layout.addWidget(self.grid_alpha_slider)
        grid_alpha_layout.addWidget(self.grid_alpha_label)
        
        self._add_reset_row(self.appearance_form, "Grid Visibility:", self.grid_enabled_cb, "ui/grid_enabled")
        self._add_reset_row(self.appearance_form, "Grid Color:", self.grid_color_btn, lambda: f"ui/{self.theme_combo.currentText().lower()}/grid_color")
        self._add_reset_row(self.appearance_form, "Grid Style:", self.grid_style_combo, lambda: f"ui/{self.theme_combo.currentText().lower()}/grid_style")
        grid_alpha_reset = self._make_reset_button()
        grid_alpha_reset.clicked.connect(
            lambda: self.grid_alpha_slider.setValue(int(self.mgr.get_default("ui/grid_alpha") or 30))
        )
        grid_alpha_layout.addWidget(grid_alpha_reset)
        self.appearance_form.addRow("Grid Opacity:", grid_alpha_layout)

        # ── Marker Grid Section ──────────────────────────────────────────────
        self.appearance_form.addRow(QLabel(" "))
        self.appearance_form.addRow(QLabel("<b>Marker Grid Customization</b>"))
        mg_desc = QLabel(
            "<i>Controls the cyclic continuation lines drawn from your time/frequency markers.</i>"
        )
        mg_desc.setWordWrap(True)
        self.appearance_form.addRow(mg_desc)

        self.marker_grid_color_btn = ColorButton("#c8c8ff")
        self.marker_grid_style_combo = QComboBox()
        self.marker_grid_style_combo.addItems(["SolidLine", "DashLine", "DotLine", "DashDotLine"])

        self.marker_grid_alpha_slider = QSlider(Qt.Orientation.Horizontal)
        self.marker_grid_alpha_slider.setRange(0, 100)
        self.marker_grid_alpha_slider.setTickInterval(10)
        self.marker_grid_alpha_slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.marker_grid_alpha_label = QLabel("50%")
        self.marker_grid_alpha_slider.valueChanged.connect(
            lambda v: self.marker_grid_alpha_label.setText(f"{v}%")
        )
        marker_grid_alpha_layout = QHBoxLayout()
        marker_grid_alpha_layout.addWidget(self.marker_grid_alpha_slider)
        marker_grid_alpha_layout.addWidget(self.marker_grid_alpha_label)

        self.marker_grid_width_spin = QSpinBox()
        self.marker_grid_width_spin.setRange(1, 10)
        self.marker_grid_width_spin.setValue(1)
        self.marker_grid_width_spin.setSuffix(" px")

        self._add_reset_row(self.appearance_form, "Marker Grid Color:",
                            self.marker_grid_color_btn,
                            lambda: f"ui/{self.theme_combo.currentText().lower()}/marker_grid_color")
        self._add_reset_row(self.appearance_form, "Marker Grid Style:",
                            self.marker_grid_style_combo,
                            lambda: f"ui/{self.theme_combo.currentText().lower()}/marker_grid_style")
        self.appearance_form.addRow("Marker Grid Opacity:", marker_grid_alpha_layout)
        self._add_reset_row(self.appearance_form, "Marker Grid Width:",
                            self.marker_grid_width_spin, "ui/marker_grid_width")


        self.appearance_form.addRow(QLabel(" "))
        self.appearance_form.addRow(QLabel("<b>Font & Scaling</b>"))
        
        self.axis_font_spin = QSpinBox()
        self.axis_font_spin.setRange(6, 24)
        self.precision_spin = QSpinBox()
        self.precision_spin.setRange(0, 12)
        
        self._add_reset_row(self.appearance_form, "Axis Font Size:", self.axis_font_spin, "ui/axis_font_size")
        self._add_reset_row(self.appearance_form, "Label Precision:", self.precision_spin, "ui/label_precision")

        self.appearance_form.addRow(QLabel(" "))
        self.appearance_form.addRow(QLabel("<b>Marker & Zoom Customization</b>"))
        
        t_key = lambda: f"ui/{self.theme_combo.currentText().lower()}"
        self._add_reset_row(self.appearance_form, "Time Marker Color:", self.time_color_btn, lambda: f"{t_key()}/time_marker_color")
        self._add_reset_row(self.appearance_form, "Time Marker Style:", self.time_style_combo, lambda: f"{t_key()}/time_marker_style")
        
        self._add_reset_row(self.appearance_form, "Freq Marker Color:", self.freq_color_btn, lambda: f"{t_key()}/freq_marker_color")
        self._add_reset_row(self.appearance_form, "Freq Marker Style:", self.freq_style_combo, lambda: f"{t_key()}/freq_marker_style")
        
        self._add_reset_row(self.appearance_form, "Zoom Box Color:", self.zoom_color_btn, lambda: f"{t_key()}/zoom_box_color")
        self._add_reset_row(self.appearance_form, "Zoom Box Style:", self.zoom_style_combo, lambda: f"{t_key()}/zoom_box_style")

        # Initial load based on current theme
        self._load_theme_specific_settings(self.theme_combo.currentText())
        self._update_sidebar_style(self.theme_combo.currentText())
        
        self.add_side_tab(self.appearance_tab, "Appearance")

        # --- Keyboard Tab ---
        self.keybind_edits = {}
        keybind_sections = [
            ("Navigation & View Controls", [
                ("Zoom Mode (Hold):", "keybinds/zoom_mode"),
                ("Free Move / Pan Mode (Hold):", "keybinds/move_mode"),
                ("Reset Zoom (Home):", "keybinds/reset_zoom"),
                ("Undo (Zoom / Overlay):", "keybinds/undo_zoom"),
                ("Clear Active Markers / Overlays:", "keybinds/clear_markers"),
                ("Open Settings:", "keybinds/open_settings"),
                ("Open Log Viewer:", "keybinds/open_logs"),
            ]),
            ("Marker Modes", [
                ("Time Markers:", "keybinds/time_markers"),
                ("Endless Time Markers:", "keybinds/time_endless_markers"),
                ("Frequency Markers:", "keybinds/freq_markers"),
                ("Endless Frequency Markers:", "keybinds/freq_endless_markers"),
                ("Magnitude Markers:", "keybinds/mag_markers"),
                ("Endless Magnitude Markers:", "keybinds/mag_endless_markers"),
            ]),
            ("Analysis & Tool Modes", [
                ("BPF / BSF Filter Mode:", "keybinds/filter_mode"),
                ("Region Statistics Mode:", "keybinds/stats_mode"),
                ("Overlay Mode:", "keybinds/overlay_mode"),
                ("Plugins Panel Mode:", "keybinds/plugins_mode"),
            ]),
            ("Marker Locks & Sub-Controls", [
                ("Lock Marker 1:", "keybinds/lock_m1"),
                ("Lock Marker 2:", "keybinds/lock_m2"),
                ("Lock Delta (Δ):", "keybinds/lock_delta"),
                ("Lock Center:", "keybinds/lock_center"),
                ("Stats Definition Tab:", "keybinds/stats_def"),
                ("Stats Results Tab:", "keybinds/stats_res"),
                ("Toggle BPF Filter:", "keybinds/toggle_bpf"),
                ("Toggle BSF Filter:", "keybinds/toggle_bsf"),
                ("Panel Primary Action:", "keybinds/panel_action"),
            ]),
            ("Plot Mode Toolbar Buttons", [
                (f"Plot Mode {i}:", f"keybinds/plot_mode_{i}") for i in range(1, 11)
            ]),
        ]

        for sec_idx, (sec_title, rows) in enumerate(keybind_sections):
            if sec_idx > 0:
                self.keyboard_form.addRow(QLabel(" "))
            self.keyboard_form.addRow(QLabel(f"<b>{sec_title}</b>"))
            for label_text, setting_key in rows:
                kb_edit = KeyBindEdit()
                kb_edit.setText(str(self.mgr.get(setting_key, self.mgr.get_default(setting_key) or "")))
                if setting_key == "keybinds/panel_action":
                    kb_edit.setToolTip(
                        "Context-sensitive primary action for the active panel:\n"
                        "• Overlays: Add Overlay\n"
                        "• Plugins: Load .py Plugin\n"
                        "• Eye Diagram: Toggle SPS / Baud Rate\n"
                        "• Constellation: Reset Carrier Phase to 0°"
                    )
                self.keybind_edits[setting_key] = kb_edit
                self._add_reset_row(self.keyboard_form, label_text, kb_edit, setting_key)

        # Keep legacy attribute aliases for backwards compatibility
        self.time_key = self.keybind_edits["keybinds/time_markers"]
        self.freq_key = self.keybind_edits["keybinds/freq_markers"]
        self.mag_key = self.keybind_edits["keybinds/mag_markers"]
        self.zoom_key = self.keybind_edits["keybinds/zoom_mode"]

        self.keyboard_form.addRow(QLabel(" "))
        reset_all_kb_btn = QPushButton("Reset All Keybinds to Default")
        def _reset_all_keybinds():
            for skey, edit_w in self.keybind_edits.items():
                def_val = self.mgr.get_default(skey)
                edit_w.setText(str(def_val) if def_val is not None else "")
        reset_all_kb_btn.clicked.connect(_reset_all_keybinds)
        self.keyboard_form.addRow(reset_all_kb_btn)
        
        self.add_side_tab(self.keyboard_tab, "Keyboard")

        # --- Filter Tab ---
        self.filter_type_combo = QComboBox()
        self.filter_type_combo.addItems(["Butterworth", "Chebyshev I", "Chebyshev II", "Elliptic", "Bessel", "FIR (Windowed)"])
        self.filter_type_combo.setCurrentText(str(self.mgr.get("core/filter_type", "Elliptic")))
        self.filter_type_combo.currentTextChanged.connect(self._on_filter_type_changed)
        
        self.filter_order_spin = QSpinBox()
        self.filter_order_spin.setRange(1, 32)
        self.filter_order_spin.setValue(int(self.mgr.get("core/filter_order", 8)))
        
        self.filter_ripple_edit = QLineEdit(str(self.mgr.get("core/filter_ripple", 0.1)))
        self.filter_stopband_edit = QLineEdit(str(self.mgr.get("core/filter_stopband", 60.0)))
        
        self.filter_taps_spin = QSpinBox()
        self.filter_taps_spin.setRange(1, 1001)
        self.filter_taps_spin.setSingleStep(2)
        self.filter_taps_spin.setValue(int(self.mgr.get("core/filter_taps", 101)))
        
        self.fir_window_combo = QComboBox()
        self.fir_window_combo.addItems(["Hamming", "Hanning", "Blackman", "Bartlett", "Rectangular"])
        self.fir_window_combo.setCurrentText(str(self.mgr.get("core/fir_window", "Hamming")))
        
        self.filter_bessel_norm_combo = QComboBox()
        self.filter_bessel_norm_combo.addItems(["phase", "delay", "mag"])
        self.filter_bessel_norm_combo.setCurrentText(str(self.mgr.get("core/filter_bessel_norm", "phase")))
        
        self._add_reset_row(self.filter_form, "Filter Type:", self.filter_type_combo, "core/filter_type")
        self._add_reset_row(self.filter_form, "Filter Order:", self.filter_order_spin, "core/filter_order")
        self._add_reset_row(self.filter_form, "Passband Ripple (dB):", self.filter_ripple_edit, "core/filter_ripple")
        self._add_reset_row(self.filter_form, "Stopband Atten (dB):", self.filter_stopband_edit, "core/filter_stopband")
        self._add_reset_row(self.filter_form, "Number of Taps:", self.filter_taps_spin, "core/filter_taps")
        self._add_reset_row(self.filter_form, "FIR Window:", self.fir_window_combo, "core/fir_window")
        self._add_reset_row(self.filter_form, "Bessel Norm:", self.filter_bessel_norm_combo, "core/filter_bessel_norm")
        
        self._on_filter_type_changed(self.filter_type_combo.currentText())
        
        self.add_side_tab(self.filter_tab, "Filter")

        # --- Plots Tab ---
        self.plots_tab = QWidget()
        self.plots_layout = QVBoxLayout(self.plots_tab)
        
        help_lbl = QLabel("Drag to reorder. Checked plots appear in the Time Domain toolbar.")
        help_lbl.setStyleSheet("font-style: italic;")
        self.plots_layout.addWidget(help_lbl)
        
        self.plots_list = QListWidget()
        self.plots_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.plots_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        
        # All available plot types
        all_plots = [
            "Real", "Real [dB]", "Imaginary", "Imaginary [dB]", 
            "Phase", "Unwrapped phase", "instant frequency", 
            "magnitude", "magnitude [dB]", "magnitude^2"
        ]
        
        # Load active/sorted plots from settings (do not pass default=[] or it overrides DEFAULT_SETTINGS)
        saved_plots = self.mgr.get("core/time_plots") or []
        
        # 1. Add saved ones
        filter_len = int(self.mgr.get("core/inst_freq_filter_len", 7))
        for p in saved_plots:
            if p in all_plots:
                add_plot_item(self.plots_list, p, True, filter_len if p == "instant frequency" else None)
                
        # 2. Add remaining
        for p in all_plots:
            if p not in saved_plots:
                add_plot_item(self.plots_list, p, False, filter_len if p == "instant frequency" else None)
                
        self.plots_layout.addWidget(self.plots_list)
        
        # Reset to Default button
        reset_plots_btn = QPushButton("Reset to Default")
        def reset_plots():
            self.plots_list.clear()
            defaults = self.mgr.get_default("core/time_plots")
            default_fl = int(self.mgr.get_default("core/inst_freq_filter_len") or 7)
            for p in defaults:
                if p in all_plots:
                    add_plot_item(self.plots_list, p, True, default_fl if p == "instant frequency" else None)
            for p in all_plots:
                if p not in defaults:
                    add_plot_item(self.plots_list, p, False, default_fl if p == "instant frequency" else None)
        reset_plots_btn.clicked.connect(reset_plots)
        self.plots_layout.addWidget(reset_plots_btn)
        
        self.add_side_tab(self.plots_tab, "Time Plots")

        # --- Frequency Plots Tab ---
        self.freq_plots_tab = QWidget()
        self.freq_plots_layout = QVBoxLayout(self.freq_plots_tab)
        
        freq_help_lbl = QLabel("Select and reorder frequency domain plots (Drag-and-drop to reorder):")
        freq_help_lbl.setStyleSheet("font-style: italic;")
        self.freq_plots_layout.addWidget(freq_help_lbl)
        
        self.freq_plots_list = QListWidget()
        self.freq_plots_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.freq_plots_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        
        all_freq_plots = [
            "magnitude", "magnitude [dBFS]", "magnitude^2", 
            "power spectrum density (PSD)",
            "real", "real [dBFS]", 
            "imag", "imag [dBFS]", "phase", "unwrapped phase"
        ]
        
        saved_freq_plots = self.mgr.get("core/frequency_plots") or []
        psd_algo = str(self.mgr.get("core/psd_algorithm", "Welch"))
        
        # 1. Add saved ones (with alias mapping)
        mapped_saved = []
        for p in saved_freq_plots:
            if p == "magnitude [dB]": mapped_saved.append("magnitude [dBFS]")
            elif p == "real [dB]": mapped_saved.append("real [dBFS]")
            elif p == "imag [dB]": mapped_saved.append("imag [dBFS]")
            else: mapped_saved.append(p)

        for p in mapped_saved:
            if p in all_freq_plots:
                add_plot_item(self.freq_plots_list, p, True, psd_algo=psd_algo if "PSD" in p else None)
                
        # 2. Add remaining
        for p in all_freq_plots:
            if p not in mapped_saved:
                add_plot_item(self.freq_plots_list, p, False, psd_algo=psd_algo if "PSD" in p else None)
                
        self.freq_plots_layout.addWidget(self.freq_plots_list)
        
        reset_freq_plots_btn = QPushButton("Reset to Default")
        def reset_freq_plots():
            self.freq_plots_list.clear()
            defaults = self.mgr.get_default("core/frequency_plots")
            if not defaults: defaults = ["power spectrum density (PSD)", "magnitude [dBFS]", "magnitude"]
            default_psd = str(self.mgr.get_default("core/psd_algorithm") or "Welch")
            for p in defaults:
                if p in all_freq_plots:
                    add_plot_item(self.freq_plots_list, p, True, psd_algo=default_psd if "PSD" in p else None)
            for p in all_freq_plots:
                if p not in defaults:
                    add_plot_item(self.freq_plots_list, p, False, psd_algo=default_psd if "PSD" in p else None)
        reset_freq_plots_btn.clicked.connect(reset_freq_plots)
        self.freq_plots_layout.addWidget(reset_freq_plots_btn)
        
        self.add_side_tab(self.freq_plots_tab, "Frequency Plots")

        # --- File Types Tab ---
        self.file_types_tab = QWidget()
        self.file_types_layout = QVBoxLayout(self.file_types_tab)
        self.file_types_layout.setSpacing(6)
        
        ft_help = QLabel("Map file extensions (e.g. '.cf32', '.cu8', '.sigmf-meta') to a data type for automatic detection.")
        ft_help.setWordWrap(True)
        ft_help.setStyleSheet("font-style: italic;")
        self.file_types_layout.addWidget(ft_help)

        # Search & category filter bar
        filter_layout = QHBoxLayout()
        filter_layout.setContentsMargins(0, 0, 0, 0)
        filter_layout.setSpacing(6)

        self.ext_search_edit = QLineEdit()
        self.ext_search_edit.setPlaceholderText("Search extension, type, or format (e.g. .cu8, RTL-SDR, SigMF)...")
        self.ext_search_edit.setClearButtonEnabled(True)
        self.ext_search_edit.installEventFilter(self)
        self.ext_search_edit.textChanged.connect(self._apply_ext_filter)
        filter_layout.addWidget(self.ext_search_edit, 1)

        self.ext_category_combo = QComboBox()
        self.ext_category_combo.addItems(TYPE_CATEGORIES)
        self.ext_category_combo.setToolTip("Filter file types by category")
        self.ext_category_combo.currentIndexChanged.connect(self._apply_ext_filter)
        filter_layout.addWidget(self.ext_category_combo)

        self.ext_count_label = QLabel("")
        self.ext_count_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        filter_layout.addWidget(self.ext_count_label)
        self.file_types_layout.addLayout(filter_layout)
        
        self.ext_table = QTableWidget()
        self.ext_table.setColumnCount(3)
        self.ext_table.setHorizontalHeaderLabels(["Extension", "Data Type", "Description"])
        self.ext_table.verticalHeader().setVisible(False)
        self.ext_table.setAlternatingRowColors(True)
        header = self.ext_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.ext_table.setColumnWidth(0, 110)
        self.ext_table.setColumnWidth(1, 140)
        self.ext_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.ext_table.installEventFilter(self)
        self.ext_table.viewport().installEventFilter(self)
        self.ext_table.itemDelegate().commitData.connect(self._on_ext_editor_commit)
        self.ext_table.itemDelegate().closeEditor.connect(self._on_ext_editor_closed)
        self.file_types_layout.addWidget(self.ext_table, 1)
        
        btn_layout = QHBoxLayout()
        add_btn = QPushButton("Add")
        remove_btn = QPushButton("Remove Selected")
        reset_ft_btn = QPushButton("Reset to Default")
        btn_layout.addWidget(add_btn)
        btn_layout.addWidget(remove_btn)
        btn_layout.addStretch()
        btn_layout.addWidget(reset_ft_btn)
        self.file_types_layout.addLayout(btn_layout)
        
        self._load_extension_mappings()
        
        add_btn.clicked.connect(self._on_add_ext_clicked)
        remove_btn.clicked.connect(self._on_remove_ext_clicked)
        reset_ft_btn.clicked.connect(self._on_reset_ext_clicked)

        self.add_side_tab(self.file_types_tab, "File Types")
        if self.side_menu.count() > 0:
            self.side_menu.setCurrentRow(0)

        # --- Buttons ---
        self.button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | 
            QDialogButtonBox.StandardButton.Apply | 
            QDialogButtonBox.StandardButton.Cancel
        )
        self.button_box.accepted.connect(self.save_and_close)
        self.button_box.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(self.apply_settings)
        self.button_box.rejected.connect(self.reject)
        self.button_box.clicked.connect(self._on_settings_button_clicked)
        for standard in (
            QDialogButtonBox.StandardButton.Ok,
            QDialogButtonBox.StandardButton.Apply,
            QDialogButtonBox.StandardButton.Cancel,
        ):
            button = self.button_box.button(standard)
            if button is not None:
                button.installEventFilter(self)
        self.layout.addWidget(self.button_box)

    def apply_settings(self):
        if self.save_settings():
            self.settingsApplied.emit()

    def save_and_close(self):
        if self.save_settings():
            self.settingsApplied.emit()
            self.accept()

    def save_settings(self):
        try:
            import math
            # Stage all parsed values before writing anything to QSettings so a
            # validation failure never commits partial mutations to disk.
            pending = []
            fs_val = float(self.fs_edit.text())
            if not math.isfinite(fs_val) or fs_val <= 0.0:
                raise ValueError("Sample Rate must be a finite positive number.")
            fc_val = float(self.fc_edit.text())
            if not math.isfinite(fc_val):
                raise ValueError("Center Frequency must be a finite number.")

            pending.append(("core/fs", fs_val))
            pending.append(("core/fc", fc_val))
            pending.append(("core/type", self.type_combo.currentText()))
            pending.append(("core/fft_size", int(self.fft_combo.currentText())))
            ov_text = self.overlap_edit.text().strip()
            if ov_text.upper() == "MAX" or ov_text in ("100", "100.0", "100%"):
                pending.append(("core/overlap", 100.0))
            else:
                clean_ov = ov_text[:-1].strip() if ov_text.endswith("%") else ov_text
                ov_val = float(clean_ov)
                if not math.isfinite(ov_val):
                    raise ValueError("Overlap must be a finite number between 0 and 100.")
                if ov_val < 0.0:
                    ov_val = 0.0
                elif ov_val > 100.0:
                    ov_val = 100.0
                pending.append(("core/overlap", ov_val))
            pending.append(("core/window_type", self.window_combo.currentText()))
            pending.append(("ui/theme", self.theme_combo.currentText()))
            pending.append(("ui/colormap", self.cmap_combo.currentText()))
            pending.append(("ui/colormap_reversed", self.cmap_reverse_cb.isChecked()))
            pending.append(("ui/waterfall", self.waterfall_cb.isChecked()))
            
            # Save theme-specific styles for the CURRENTLY SELECTED theme in the dialog
            theme = self.theme_combo.currentText().lower()
            pending.append((f"ui/{theme}/time_marker_color", self.time_color_btn.color()))
            pending.append((f"ui/{theme}/time_marker_style", self.time_style_combo.currentText()))
            pending.append((f"ui/{theme}/freq_marker_color", self.freq_color_btn.color()))
            pending.append((f"ui/{theme}/freq_marker_style", self.freq_style_combo.currentText()))
            pending.append((f"ui/{theme}/zoom_box_color", self.zoom_color_btn.color()))
            pending.append((f"ui/{theme}/zoom_box_style", self.zoom_style_combo.currentText()))

            # Grid Settings
            pending.append(("ui/grid_enabled", self.grid_enabled_cb.isChecked()))
            pending.append(("ui/grid_alpha", self.grid_alpha_slider.value()))
            pending.append((f"ui/{theme}/grid_color", self.grid_color_btn.color()))
            pending.append((f"ui/{theme}/grid_style", self.grid_style_combo.currentText()))

            # Marker Grid Settings
            pending.append(("ui/marker_grid_alpha", self.marker_grid_alpha_slider.value()))
            pending.append(("ui/marker_grid_width", self.marker_grid_width_spin.value()))
            pending.append((f"ui/{theme}/marker_grid_color", self.marker_grid_color_btn.color()))
            pending.append((f"ui/{theme}/marker_grid_style", self.marker_grid_style_combo.currentText()))

            # Font & Scaling
            pending.append(("ui/axis_font_size", self.axis_font_spin.value()))
            pending.append(("ui/label_precision", self.precision_spin.value()))
            pending.append(("ui/show_inv_time", self.show_inv_cb.isChecked()))

            seen_kb = {}
            for skey, edit_w in self.keybind_edits.items():
                kb_val = edit_w.text().strip()
                if kb_val:
                    norm_kb = kb_val.lower()
                    if norm_kb in seen_kb:
                        raise ValueError(
                            f"Duplicate keybind '{kb_val}' assigned to both '{seen_kb[norm_kb]}' and '{skey}'."
                        )
                    seen_kb[norm_kb] = skey
                pending.append((skey, kb_val))

            # Filter Settings
            ripple_val = float(self.filter_ripple_edit.text())
            if not math.isfinite(ripple_val) or ripple_val <= 0.0:
                raise ValueError("Filter passband ripple must be a finite positive number.")
            stopband_val = float(self.filter_stopband_edit.text())
            if not math.isfinite(stopband_val) or stopband_val <= 0.0:
                raise ValueError("Filter stopband attenuation must be a finite positive number.")
            pending.append(("core/filter_type", self.filter_type_combo.currentText()))
            pending.append(("core/filter_order", self.filter_order_spin.value()))
            pending.append(("core/filter_ripple", ripple_val))
            pending.append(("core/filter_stopband", stopband_val))
            pending.append(("core/filter_taps", self.filter_taps_spin.value()))
            pending.append(("core/fir_window", self.fir_window_combo.currentText()))
            pending.append(("core/filter_bessel_norm", self.filter_bessel_norm_combo.currentText()))
            pending.append(("core/lazy_rendering", self.lazy_rendering_cb.isChecked()))
            
            # Save Plots
            active_plots = []
            for i in range(self.plots_list.count()):
                item = self.plots_list.item(i)
                widget = self.plots_list.itemWidget(item)
                data = item.data(Qt.ItemDataRole.UserRole)
                
                # Preferred: read from widget
                if widget:
                    if widget.spin:
                        pending.append(("core/inst_freq_filter_len", widget.spin.value()))
                    if widget.cb.isChecked():
                        active_plots.append(widget.text)
                # Fallback: read from persistent dictionary
                elif isinstance(data, dict):
                    plot_name = data.get("text")
                    if plot_name == "instant frequency":
                        pending.append(("core/inst_freq_filter_len", data.get("filter_len", 7)))
                    if data.get("checked"):
                        active_plots.append(plot_name)
            pending.append(("core/time_plots", active_plots))

            active_freq_plots = []
            for i in range(self.freq_plots_list.count()):
                item = self.freq_plots_list.item(i)
                widget = self.freq_plots_list.itemWidget(item)
                data = item.data(Qt.ItemDataRole.UserRole)
                
                if widget:
                    if widget.psd_combo:
                        pending.append(("core/psd_algorithm", widget.psd_combo.currentText()))
                    if widget.cb.isChecked():
                        active_freq_plots.append(widget.text)
                elif isinstance(data, dict):
                    plot_name = data.get("text")
                    if "PSD" in str(plot_name):
                        pending.append(("core/psd_algorithm", data.get("psd_algo", "Welch")))
                    if data.get("checked"):
                        active_freq_plots.append(plot_name)
            pending.append(("core/frequency_plots", active_freq_plots))
            
            # Save Extension Mappings (includes hidden/filtered-out rows)
            focus = QApplication.focusWidget()
            if isinstance(focus, QLineEdit) and self.ext_table.isAncestorOf(focus):
                index = self.ext_table.currentIndex()
                if index.isValid() and index.column() == 0:
                    item = self.ext_table.item(index.row(), 0)
                    if item is not None:
                        item.setText(focus.text())
            self.ext_table.clearFocus()

            self._log_open_ext_editor()
            ext_map = {}
            skipped = []
            for row in range(self.ext_table.rowCount()):
                ext_item = self.ext_table.item(row, 0)
                type_widget = self.ext_table.cellWidget(row, 1)

                if ext_item is None or type_widget is None:
                    skipped.append(
                        f"row {row} missing item={ext_item is not None} type={type_widget is not None}"
                    )
                    continue
                ext_text = ext_item.text().strip().lower()
                if ext_text and not ext_text.startswith('.'):
                    ext_text = '.' + ext_text
                if not ext_text:
                    skipped.append(f"row {row} empty {ext_item.text()!r}")
                    continue
                ext_map[ext_text] = type_widget.currentText()
            pending.append(("core/extension_mapping", ext_map))

            # Commit all validated settings atomically
            for skey, sval in pending:
                self.mgr.set(skey, sval)

            self._log_file_types(
                f"wrote {ext_map}"
                + (f" skipped: {', '.join(skipped)}" if skipped else "")
            )

            return True
        except ValueError as e:
            self._log_file_types(f"save aborted: ValueError: {e}")
            from PyQt6.QtWidgets import QMessageBox
            QMessageBox.critical(self, "Invalid Value", f"Please check your inputs.\nError: {str(e)}")
            return False
        except Exception as e:
            self._log_file_types(f"save aborted: {type(e).__name__}: {e}")
            raise

    def _on_theme_changed(self, theme_text):
        self._load_theme_specific_settings(theme_text, include_global=False)
        self._update_dialog_style(theme_text)
        self._update_sidebar_style(theme_text)
        self._apply_theme_to_subwidgets(theme_text)

    def _apply_theme_to_subwidgets(self, theme_text):
        p = get_palette(theme_text)
        self.p = p # Update cached palette
        
        # Update registered scroll area viewports
        for vp in self._themed_viewports:
            pal = vp.palette()
            pal.setColor(QPalette.ColorRole.Window, QColor(p.bg_main))
            vp.setPalette(pal)
            vp.setAutoFillBackground(True)
            
        # Update registered content widgets
        for w in self._themed_widgets:
            pal = w.palette()
            pal.setColor(QPalette.ColorRole.Window, QColor(p.bg_main))
            w.setPalette(pal)
            w.setAutoFillBackground(True)
            
        # Update registered plot widgets, pruning any destroyed by Reset or drag-reorder
        alive_plot_widgets = []
        for pw in self._themed_plot_widgets:
            try:
                pw.set_theme(p)
                alive_plot_widgets.append(pw)
            except RuntimeError:
                pass
        self._themed_plot_widgets = alive_plot_widgets

        # Update Reset-to-Default monochrome SVG icons to match active theme
        from .widgets import make_monochrome_svg_icon
        reset_icon = make_monochrome_svg_icon("reset", p.text_main, 14)
        for btn in self._reset_buttons:
            btn.setIcon(reset_icon)

        # Update File Types muted labels & description column colors
        if hasattr(self, 'ext_count_label'):
            self.ext_count_label.setStyleSheet(f"color: {p.text_dim}; font-size: 11px;")
        if hasattr(self, 'ext_table'):
            dim_color = QColor(p.text_dim)
            for row in range(self.ext_table.rowCount()):
                desc_item = self.ext_table.item(row, 2)
                if desc_item is not None:
                    desc_item.setForeground(dim_color)

    def _update_sidebar_style(self, theme_text):
        theme = theme_text.lower()
        if theme == "dark":
            bg = "#1e1e1e"
            text = "#d4d4d4"
            sel_bg = "#007acc"
            sel_text = "#ffffff"
        else:
            bg = "#f3f3f3"
            text = "#000000"
            sel_bg = "#007acc"
            sel_text = "#ffffff"
            
        self.side_menu.setStyleSheet(f"""
            QListWidget {{ 
                border: none; 
                outline: none; 
                background-color: {bg};
            }}
            QListWidget::item {{ 
                padding: 8px 5px; 
                border-radius: 4px; 
                color: {text};
                margin-bottom: 2px;
            }}
            QListWidget::item:hover {{
                background-color: rgba(128, 128, 128, 0.1);
            }}
            QListWidget::item:selected {{ 
                background-color: {sel_bg};
                color: {sel_text};
                font-weight: bold; 
            }}
        """)

    def _load_theme_specific_settings(self, theme_text, include_global: bool = True):
        theme = theme_text.lower()
        self.time_color_btn.setColor(str(self.mgr.get(f"ui/{theme}/time_marker_color")))
        self.time_style_combo.setCurrentText(str(self.mgr.get(f"ui/{theme}/time_marker_style")))
        self.freq_color_btn.setColor(str(self.mgr.get(f"ui/{theme}/freq_marker_color")))
        self.freq_style_combo.setCurrentText(str(self.mgr.get(f"ui/{theme}/freq_marker_style")))
        self.zoom_color_btn.setColor(str(self.mgr.get(f"ui/{theme}/zoom_box_color")))
        self.zoom_style_combo.setCurrentText(str(self.mgr.get(f"ui/{theme}/zoom_box_style")))
        
        self.grid_color_btn.setColor(str(self.mgr.get(f"ui/{theme}/grid_color")))
        self.grid_style_combo.setCurrentText(str(self.mgr.get(f"ui/{theme}/grid_style")))

        self.marker_grid_color_btn.setColor(str(self.mgr.get(f"ui/{theme}/marker_grid_color", "#c8c8ff")))
        self.marker_grid_style_combo.setCurrentText(str(self.mgr.get(f"ui/{theme}/marker_grid_style", "SolidLine")))

        if not include_global:
            return
        
        # Load non-theme specific but related to appearance (initial load only)
        self.grid_enabled_cb.setChecked(bool(self.mgr.get("ui/grid_enabled", True)))
        alpha = int(self.mgr.get("ui/grid_alpha", 30))
        self.grid_alpha_slider.setValue(alpha)
        self.grid_alpha_label.setText(f"{alpha}%")

        mg_alpha = int(self.mgr.get("ui/marker_grid_alpha", 50))
        self.marker_grid_alpha_slider.setValue(mg_alpha)
        self.marker_grid_alpha_label.setText(f"{mg_alpha}%")
        self.marker_grid_width_spin.setValue(int(self.mgr.get("ui/marker_grid_width", 1)))

        self.axis_font_spin.setValue(int(self.mgr.get("ui/axis_font_size", 10)))
        self.precision_spin.setValue(int(self.mgr.get("ui/label_precision", 6)))

    def _on_filter_type_changed(self, filter_type):
        """Show/Hide ripple, stopband, and norm inputs based on filter type."""
        is_fir = filter_type == "FIR (Windowed)"
        is_ripple_valid = filter_type in ["Chebyshev I", "Elliptic"]
        is_stopband_valid = filter_type in ["Chebyshev II", "Elliptic"]
        is_bessel = filter_type == "Bessel"
        
        # Row indices: 0:Type, 1:Order, 2:Ripple, 3:Stopband, 4:Taps, 5:Window, 6:Bessel Norm
        self.filter_form.setRowVisible(1, not is_fir)
        self.filter_form.setRowVisible(2, is_ripple_valid)
        self.filter_form.setRowVisible(3, is_stopband_valid)
        self.filter_form.setRowVisible(4, is_fir)
        self.filter_form.setRowVisible(5, is_fir)
        self.filter_form.setRowVisible(6, is_bessel)

    def _log_file_types(self, message):
        debug_print(f"[IQView] File types: {message}")

    def _file_types_snapshot(self):
        table = self.ext_table
        editing = table.state() == QAbstractItemView.State.EditingState
        selected = sorted({index.row() for index in table.selectedIndexes()})
        rows = []
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            type_widget = table.cellWidget(row, 1)
            ext = None if item is None else item.text()
            dtype = None if type_widget is None else type_widget.currentText()
            rows.append(f"{row}:{ext!r}->{dtype}")
        return (
            f"rows={table.rowCount()} current={table.currentRow()} "
            f"selected={selected} editing={editing} " + " ".join(rows)
        )

    def _watch_ext_editors(self):
        self._ext_watch_pending = False
        editors = self.ext_table.viewport().findChildren(
            QLineEdit, options=Qt.FindChildOption.FindDirectChildrenOnly
        )
        for child in editors:
            if getattr(child, "_iqview_ext_filter", False):
                continue
            child._iqview_ext_filter = True
            child.installEventFilter(self)
            self._log_file_types(
                f"editor opened text={child.text()!r} row={self.ext_table.currentRow()}"
            )

    def _log_open_ext_editor(self):
        focus = QApplication.focusWidget()
        if not isinstance(focus, QLineEdit) or not self.ext_table.isAncestorOf(focus):
            return
        index = self.ext_table.currentIndex()
        item = self.ext_table.item(index.row(), index.column()) if index.isValid() else None
        item_text = None if item is None else item.text()
        if focus.text() == (item_text or ""):
            return
        row = index.row() if index.isValid() else -1
        col = index.column() if index.isValid() else -1
        self._log_file_types(
            f"open editor text={focus.text()!r} item={item_text!r} row={row} col={col}"
        )

    def eventFilter(self, obj, event):
        event_type = event.type()
        if event_type == QEvent.Type.ChildAdded and obj is self.ext_table.viewport():
            # ChildAdded's child is a temporary wrapper that is deleted before the
            # line editor can be identified. Look the editor up on the next turn.
            if not getattr(self, "_ext_watch_pending", False):
                self._ext_watch_pending = True
                QTimer.singleShot(0, self._watch_ext_editors)
        elif event_type == QEvent.Type.KeyPress and event.key() in (
            Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Escape
        ):
            if obj is getattr(self, "ext_search_edit", None) and event.key() in (
                Qt.Key.Key_Return, Qt.Key.Key_Enter
            ):
                # Keep Enter inside the File Types search box from submitting the dialog
                return True
            if obj is self.ext_table or isinstance(obj, QLineEdit):
                key_name = "Escape" if event.key() == Qt.Key.Key_Escape else "Enter"
                editing = self.ext_table.state() == QAbstractItemView.State.EditingState
                self._log_file_types(
                    f"{key_name} in {type(obj).__name__} row={self.ext_table.currentRow()} "
                    f"editing={editing}"
                )
        elif event_type == QEvent.Type.MouseButtonPress and hasattr(self, "button_box"):
            for standard in (
                QDialogButtonBox.StandardButton.Ok,
                QDialogButtonBox.StandardButton.Apply,
                QDialogButtonBox.StandardButton.Cancel,
            ):
                if obj is self.button_box.button(standard):
                    name = standard.name if hasattr(standard, "name") else str(standard)
                    self._log_file_types(f"mouse press on {name}")
                    break
        return super().eventFilter(obj, event)

    def _on_settings_button_clicked(self, button):
        standard = self.button_box.standardButton(button)
        if standard == QDialogButtonBox.StandardButton.NoButton:
            name = button.text().replace("&", "")
        else:
            name = standard.name if hasattr(standard, "name") else str(standard)
        self._log_file_types(f"clicked {name}; {self._file_types_snapshot()}")

    def _on_ext_editor_commit(self, editor):
        text = editor.text() if hasattr(editor, "text") else repr(editor)
        index = self.ext_table.currentIndex()
        row = index.row() if index.isValid() else -1
        col = index.column() if index.isValid() else -1
        self._log_file_types(f"commit row={row} col={col} text={text!r}")

    def _on_ext_editor_closed(self, editor, hint):
        text = editor.text() if hasattr(editor, "text") else repr(editor)
        hint_name = hint.name if hasattr(hint, "name") else str(hint)
        index = self.ext_table.currentIndex()
        item = self.ext_table.item(index.row(), index.column()) if index.isValid() else None
        item_text = None if item is None else item.text()
        row = index.row() if index.isValid() else -1
        col = index.column() if index.isValid() else -1
        self._log_file_types(
            f"editor closed hint={hint_name} editor={text!r} item={item_text!r} "
            f"row={row} col={col}"
        )

    def _on_add_ext_clicked(self):
        cat = self.ext_category_combo.currentText() if hasattr(self, 'ext_category_combo') else "All Categories"
        default_dtype = {
            'Real': 'float32',
            'Audio': 'audio',
            'Container / Hardware': 'sigmf',
        }.get(cat, 'complex64')
        row = self.ext_table.rowCount()
        self._add_ext_mapping_row(ext="", dtype=default_dtype)
        # Always keep the newly added row visible even if a search query is active
        self.ext_table.setRowHidden(row, False)
        self._update_ext_count_label()
        ext_item = self.ext_table.item(row, 0)
        if ext_item is not None:
            self.ext_table.scrollToItem(ext_item)
            self.ext_table.setCurrentCell(row, 0)
            self.ext_table.editItem(ext_item)
        self._log_file_types(f"add row {row}; {self._file_types_snapshot()}")

    def _on_remove_ext_clicked(self):
        selected = sorted({
            index.row() for index in self.ext_table.selectedIndexes()
            if not self.ext_table.isRowHidden(index.row())
        })
        self._log_file_types(f"remove clicked rows={selected}")
        self._remove_ext_mapping_row()
        self._log_file_types(f"remove done; {self._file_types_snapshot()}")

    def _on_reset_ext_clicked(self):
        self._log_file_types("reset clicked")
        self._reset_ext_mappings()
        self._log_file_types(f"reset done; {self._file_types_snapshot()}")

    def _load_extension_mappings(self):
        self.ext_table.setRowCount(0)
        mappings = self.mgr.get("core/extension_mapping", self.mgr.get_default("core/extension_mapping"))
        if not isinstance(mappings, dict):
            mappings = self.mgr.get_default("core/extension_mapping")
        for ext, dtype in mappings.items():
            self._add_ext_mapping_row(ext, dtype)
        self._apply_ext_filter()

    def _add_ext_mapping_row(self, ext="", dtype="complex64"):
        row = self.ext_table.rowCount()
        self.ext_table.insertRow(row)
        
        ext_item = QTableWidgetItem(ext)
        self.ext_table.setItem(row, 0, ext_item)
        
        canon_dtype = canonicalize_type_str(dtype) or "complex64"
        if canon_dtype not in FILE_TYPE_CHOICES:
            canon_dtype = "complex64"

        dtype_combo = QComboBox()
        dtype_combo.addItems(FILE_TYPE_CHOICES)
        dtype_combo.setCurrentText(canon_dtype)
        dtype_combo.currentTextChanged.connect(
            lambda new_type, combo=dtype_combo: self._on_ext_row_type_changed(combo, new_type)
        )
        self.ext_table.setCellWidget(row, 1, dtype_combo)

        spec = TYPE_SPECS.get(canon_dtype, {})
        desc = spec.get('description', '')
        desc_item = QTableWidgetItem(desc)
        desc_item.setFlags(desc_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        desc_item.setToolTip(f"{spec.get('category', '')}: {desc}" if spec else "")
        if hasattr(self, 'p'):
            desc_item.setForeground(QColor(self.p.text_dim))
        self.ext_table.setItem(row, 2, desc_item)

    def _on_ext_row_type_changed(self, combo, new_type):
        spec = TYPE_SPECS.get(new_type, {})
        desc = spec.get('description', '')
        for row in range(self.ext_table.rowCount()):
            if self.ext_table.cellWidget(row, 1) is combo:
                desc_item = self.ext_table.item(row, 2)
                if desc_item is not None:
                    desc_item.setText(desc)
                    desc_item.setToolTip(f"{spec.get('category', '')}: {desc}" if spec else "")
                break

    def _update_ext_count_label(self):
        if not hasattr(self, 'ext_count_label'):
            return
        total = self.ext_table.rowCount()
        visible = sum(1 for r in range(total) if not self.ext_table.isRowHidden(r))
        if visible == total:
            self.ext_count_label.setText(f"{total} types")
        else:
            self.ext_count_label.setText(f"{visible} / {total}")

    def _apply_ext_filter(self, *_args):
        query = self.ext_search_edit.text().strip().lower() if hasattr(self, 'ext_search_edit') else ""
        tokens = query.split() if query else []
        selected_cat = (
            self.ext_category_combo.currentText()
            if hasattr(self, 'ext_category_combo') else "All Categories"
        )

        for row in range(self.ext_table.rowCount()):
            ext_item = self.ext_table.item(row, 0)
            combo = self.ext_table.cellWidget(row, 1)
            ext_text = (ext_item.text() if ext_item is not None else "").strip().lower()
            dtype_text = (combo.currentText() if combo is not None else "").strip().lower()
            spec = TYPE_SPECS.get(dtype_text, {})
            cat = spec.get('category', '')
            desc = spec.get('description', '').lower()
            kw = spec.get('keywords', '').lower()

            cat_ok = (selected_cat == "All Categories") or (cat == selected_cat)
            if tokens:
                haystack = f"{ext_text} {dtype_text} {cat.lower()} {desc} {kw}"
                search_ok = all(tok in haystack for tok in tokens)
            else:
                search_ok = True

            self.ext_table.setRowHidden(row, not (cat_ok and search_ok))

        self._update_ext_count_label()

    def _remove_ext_mapping_row(self):
        selected_rows = {
            index.row() for index in self.ext_table.selectedIndexes()
            if not self.ext_table.isRowHidden(index.row())
        }
        for row in sorted(selected_rows, reverse=True):
            self.ext_table.removeRow(row)
        self._update_ext_count_label()
            
    def _reset_ext_mappings(self):
        self.ext_table.setRowCount(0)
        defaults = self.mgr.get_default("core/extension_mapping")
        for ext, dtype in defaults.items():
            self._add_ext_mapping_row(ext, dtype)
        self._apply_ext_filter()
