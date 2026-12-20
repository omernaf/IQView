import os
import numpy as np
import scipy.io
from PyQt6 import QtWidgets, QtCore, QtGui
from PyQt6.QtCore import Qt, pyqtSlot
import pyqtgraph as pg

from .dialog_utils import auto_fit_dialog, configure_splitter, enable_resizable_dialog

class PreviewLabel(QtWidgets.QLabel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._pixmap = None

    def setPixmap(self, pixmap):
        self._pixmap = pixmap
        if pixmap and not pixmap.isNull():
            super().setText("")  # Clear placeholder text
        self.update()

    def setText(self, text):
        if text:
            self._pixmap = None
        super().setText(text)

    def sizeHint(self):
        return QtCore.QSize(360, 170)

    def minimumSizeHint(self):
        return QtCore.QSize(160, 100)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._pixmap and not self._pixmap.isNull():
            painter = QtGui.QPainter(self)
            rect = self.contentsRect()
            scaled = self._pixmap.scaled(
                rect.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation
            )
            x = rect.left() + (rect.width() - scaled.width()) // 2
            y = rect.top() + (rect.height() - scaled.height()) // 2
            painter.drawPixmap(x, y, scaled)

class ExportDialog(QtWidgets.QDialog):
    def __init__(self, ui_controller, parent=None):
        super().__init__(parent)
        self.ui_controller = ui_controller
        # Identify the controller type
        class_name = ui_controller.__class__.__name__
        self.is_spectrogram = (class_name == "SpectrogramWindow")
        self.is_time_domain = (class_name == "TimeDomainView")
        self.is_freq_domain = (class_name == "FrequencyDomainView")
        self.is_plugin_plot = (class_name == "PluginPlotView")
        self.setWindowTitle("Export Data & Image")
        enable_resizable_dialog(self)
        
        self.layout = QtWidgets.QVBoxLayout(self)
        self.layout.setContentsMargins(8, 8, 8, 8)
        self.layout.setSpacing(6)
        
        # Tabs
        self.tabs = QtWidgets.QTabWidget()
        self.layout.addWidget(self.tabs, 1)
        
        self.setup_image_tab()
        self.setup_data_tab()
        self.setup_metadata_tab()
        
        # Bottom Buttons
        self.btn_layout = QtWidgets.QHBoxLayout()
        self.btn_close = QtWidgets.QPushButton("Close")
        self.btn_close.clicked.connect(self.accept)
        self.btn_layout.addStretch()
        self.btn_layout.addWidget(self.btn_close)
        self.layout.addLayout(self.btn_layout)
        
        self.refresh_theme()
        auto_fit_dialog(self, preferred_size=(460, 540), min_size=(380, 420))
        # Cache the window snapshot once using a parented timer so closing early cancels it safely
        self._window_snapshot = None
        self._snapshot_timer = QtCore.QTimer(self)
        self._snapshot_timer.setSingleShot(True)
        self._snapshot_timer.timeout.connect(self._cache_window_snapshot)
        self._snapshot_timer.start(50)

        self._copy_reset_timer = QtCore.QTimer(self)
        self._copy_reset_timer.setSingleShot(True)
        self._copy_reset_timer.timeout.connect(self._reset_copy_btn_text)

    def setup_image_tab(self):
        tab = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab)
        layout.setSpacing(8)

        # Resizable vertical splitter: Scope | Preview | Format & Actions
        self.image_splitter = QtWidgets.QSplitter(Qt.Orientation.Vertical, tab)

        # Scope Group
        scope_group = QtWidgets.QGroupBox("Image Scope")
        scope_layout = QtWidgets.QVBoxLayout(scope_group)
        self.radio_raw = QtWidgets.QRadioButton("Raw Image")
        self.radio_axes = QtWidgets.QRadioButton("Plot with Axes and Markers")
        self.radio_window = QtWidgets.QRadioButton("Entire Window")
        self.radio_axes.setChecked(True)
        scope_layout.addWidget(self.radio_raw)
        scope_layout.addWidget(self.radio_axes)
        scope_layout.addWidget(self.radio_window)
        self.image_splitter.addWidget(scope_group)

        # Wire radios to update preview
        self.radio_raw.toggled.connect(self._on_scope_changed)
        self.radio_axes.toggled.connect(self._on_scope_changed)
        self.radio_window.toggled.connect(self._on_scope_changed)

        # Preview Group
        preview_group = QtWidgets.QGroupBox("Preview")
        preview_layout = QtWidgets.QVBoxLayout(preview_group)
        preview_layout.setContentsMargins(8, 16, 8, 8)

        self.preview_label = PreviewLabel()
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setObjectName("previewLabel")
        self.preview_label.setText("Loading preview…")
        preview_layout.addWidget(self.preview_label, 1)

        # Pixel-size hint label
        self.preview_size_label = QtWidgets.QLabel()
        self.preview_size_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_size_label.setObjectName("previewSizeLabel")
        preview_layout.addWidget(self.preview_size_label)

        self.image_splitter.addWidget(preview_group)

        # Format + Actions bottom container
        bottom_pane = QtWidgets.QWidget()
        bottom_lay = QtWidgets.QVBoxLayout(bottom_pane)
        bottom_lay.setContentsMargins(0, 0, 0, 0)
        bottom_lay.setSpacing(8)

        fmt_group = QtWidgets.QGroupBox("Format")
        fmt_layout = QtWidgets.QHBoxLayout(fmt_group)
        self.combo_img_fmt = QtWidgets.QComboBox()
        self.combo_img_fmt.addItems(["PNG", "JPG", "BMP"])
        fmt_layout.addWidget(QtWidgets.QLabel("Format:"))
        fmt_layout.addWidget(self.combo_img_fmt, 1)
        bottom_lay.addWidget(fmt_group)

        actions_group = QtWidgets.QGroupBox("Actions")
        actions_layout = QtWidgets.QHBoxLayout(actions_group)
        self.btn_save_img = QtWidgets.QPushButton("Save to File…")
        self.btn_copy_img = QtWidgets.QPushButton("Copy to Clipboard")
        self.btn_save_img.clicked.connect(self.export_image_file)
        self.btn_copy_img.clicked.connect(self.export_image_clipboard)
        actions_layout.addWidget(self.btn_save_img)
        actions_layout.addWidget(self.btn_copy_img)
        bottom_lay.addWidget(actions_group)

        self.image_splitter.addWidget(bottom_pane)
        configure_splitter(self.image_splitter, sizes=[98, 210, 138], stretch_factors=[0, 3, 0])
        layout.addWidget(self.image_splitter, 1)
        self.tabs.addTab(tab, "Image")

    def setup_data_tab(self):
        tab = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab)

        if self.is_time_domain:
            # ---- Time Domain data export ----
            fmt_group = QtWidgets.QGroupBox("Data Format")
            fmt_layout = QtWidgets.QVBoxLayout(fmt_group)
            self.radio_mat = QtWidgets.QRadioButton("MATLAB (.mat)  —  complex IQ struct")
            self.radio_npy = QtWidgets.QRadioButton("NumPy (.npy)  —  complex64 array")
            self.radio_bin = QtWidgets.QRadioButton("Raw Binary (.32fc)  —  interleaved float32")
            self.radio_mat.setChecked(True)
            fmt_layout.addWidget(self.radio_mat)
            fmt_layout.addWidget(self.radio_npy)
            fmt_layout.addWidget(self.radio_bin)
            layout.addWidget(fmt_group)

            range_group = QtWidgets.QGroupBox("Data Range")
            range_layout = QtWidgets.QVBoxLayout(range_group)
            self.radio_full = QtWidgets.QRadioButton("Full Segment")
            self.radio_visible = QtWidgets.QRadioButton("Visible View")
            self.radio_markers = QtWidgets.QRadioButton("Between Time Markers (M1/M2)")
            self.radio_full.setChecked(True)
            has_two_markers = len(getattr(self.ui_controller, 'markers_time', [])) == 2
            self.radio_markers.setEnabled(has_two_markers)
            if not has_two_markers:
                self.radio_markers.setToolTip("Place two time markers to enable this option.")
            range_layout.addWidget(self.radio_full)
            range_layout.addWidget(self.radio_visible)
            range_layout.addWidget(self.radio_markers)
            layout.addWidget(range_group)
        elif self.is_freq_domain:
            # ---- Frequency Domain data export ----
            fmt_group = QtWidgets.QGroupBox("Data Format")
            fmt_layout = QtWidgets.QVBoxLayout(fmt_group)
            self.radio_mat = QtWidgets.QRadioButton("MATLAB (.mat)  —  struct with Freq/Amp/IQ")
            self.radio_npy = QtWidgets.QRadioButton("NumPy (.npy)  —  (N, 2) array [Freq, Amp]")
            self.radio_csv = QtWidgets.QRadioButton("CSV/Text (.csv)  —  comma-separated table")
            self.radio_mat.setChecked(True)
            fmt_layout.addWidget(self.radio_mat)
            fmt_layout.addWidget(self.radio_npy)
            fmt_layout.addWidget(self.radio_csv)
            layout.addWidget(fmt_group)

            range_group = QtWidgets.QGroupBox("Data Range")
            range_layout = QtWidgets.QVBoxLayout(range_group)
            self.radio_full = QtWidgets.QRadioButton("Full Spectrum")
            self.radio_visible = QtWidgets.QRadioButton("Visible Frequencies")
            self.radio_markers = QtWidgets.QRadioButton("Between Frequency Markers (M1/M2)")
            self.radio_full.setChecked(True)
            has_two_markers = len(getattr(self.ui_controller, 'markers_freq', [])) == 2
            self.radio_markers.setEnabled(has_two_markers)
            if not has_two_markers:
                self.radio_markers.setToolTip("Place two frequency markers to enable this option.")
            range_layout.addWidget(self.radio_full)
            range_layout.addWidget(self.radio_visible)
            range_layout.addWidget(self.radio_markers)
            layout.addWidget(range_group)
        elif self.is_plugin_plot:
            # ---- Plugin 1D Plot export ----
            fmt_group = QtWidgets.QGroupBox("Data Format")
            fmt_layout = QtWidgets.QVBoxLayout(fmt_group)
            self.radio_mat = QtWidgets.QRadioButton("MATLAB (.mat)")
            self.radio_npy = QtWidgets.QRadioButton("NumPy (.npy)  —  [X, Y] array")
            self.radio_csv = QtWidgets.QRadioButton("CSV (.csv)  —  X, Y")
            self.radio_csv.setChecked(True)
            fmt_layout.addWidget(self.radio_mat)
            fmt_layout.addWidget(self.radio_npy)
            fmt_layout.addWidget(self.radio_csv)
            layout.addWidget(fmt_group)

            range_group = QtWidgets.QGroupBox("Data Range")
            range_layout = QtWidgets.QVBoxLayout(range_group)
            self.radio_full = QtWidgets.QRadioButton("Full Plot Trace")
            self.radio_visible = QtWidgets.QRadioButton("Visible Range")
            self.radio_markers = QtWidgets.QRadioButton("Between Markers (M1/M2)")
            self.radio_full.setChecked(True)
            has_two_markers = len(getattr(self.ui_controller, 'markers_time', [])) == 2
            self.radio_markers.setEnabled(has_two_markers)
            if not has_two_markers:
                self.radio_markers.setToolTip("Place two X-axis markers to enable this option.")
            range_layout.addWidget(self.radio_full)
            range_layout.addWidget(self.radio_visible)
            range_layout.addWidget(self.radio_markers)
            layout.addWidget(range_group)
        else:
            # ---- Spectrogram / IQ data export ----
            fmt_group = QtWidgets.QGroupBox("Data Format")
            fmt_layout = QtWidgets.QVBoxLayout(fmt_group)
            self.radio_mat = QtWidgets.QRadioButton("MATLAB (.mat)")
            _is_cplx = bool(getattr(self.ui_controller, 'is_complex', True))
            _dt = np.dtype(getattr(self.ui_controller, 'data_type', np.float32))
            _is_f64 = (_dt.kind == 'f' and _dt.itemsize == 8)
            if not _is_cplx:
                _npy_label = "float64" if _is_f64 else "float32"
            else:
                _npy_label = "complex128" if _is_f64 else "complex64"
            self.radio_npy = QtWidgets.QRadioButton(f"NumPy (.npy)  —  {_npy_label} array")
            s = self.ui_controller
            bin_ext = "." + self._raw_bin_ext(s.data_type, s.is_complex)
            bin_label = (
                f"Raw Binary IQ (Complex, {bin_ext})" if s.is_complex
                else f"Raw Binary (Real, {bin_ext})"
            )
            self.radio_bin = QtWidgets.QRadioButton(bin_label)
            self.radio_mat.setChecked(True)
            fmt_layout.addWidget(self.radio_mat)
            fmt_layout.addWidget(self.radio_npy)
            fmt_layout.addWidget(self.radio_bin)
            layout.addWidget(fmt_group)

            range_group = QtWidgets.QGroupBox("Data Range")
            range_layout = QtWidgets.QVBoxLayout(range_group)
            self.radio_full = QtWidgets.QRadioButton("Full Loaded Data")
            self.radio_visible = QtWidgets.QRadioButton("Visible View")
            range_layout.addWidget(self.radio_full)
            range_layout.addWidget(self.radio_visible)
            
            self.radio_filter = QtWidgets.QRadioButton("Between Filter Bounds")
            has_filter = len(getattr(self.ui_controller, 'filter_bounds', [])) == 2
            self.radio_filter.setEnabled(has_filter)
            if not has_filter:
                self.radio_filter.setToolTip("Place two filter bounds to enable this option.")
            range_layout.addWidget(self.radio_filter)
            
            self.radio_markers = QtWidgets.QRadioButton("Between Time Markers (M1/M2)")
            self.radio_full.setChecked(True)
            has_two_markers = len(getattr(self.ui_controller, 'markers_time', [])) == 2
            self.radio_markers.setEnabled(has_two_markers)
            if not has_two_markers:
                self.radio_markers.setToolTip("Place two time markers to enable this option.")
            range_layout.addWidget(self.radio_markers)
            layout.addWidget(range_group)

        self.chk_auto_metadata = QtWidgets.QCheckBox("Also save metadata JSON")
        self.chk_auto_metadata.setChecked(True)
        layout.addWidget(self.chk_auto_metadata)

        # Export Button (shared)
        self.btn_export_data = QtWidgets.QPushButton("Export Data...")
        self.btn_export_data.clicked.connect(self.export_data)
        layout.addWidget(self.btn_export_data)

        layout.addStretch()
        self.tabs.addTab(tab, "Data")

    def _get_source_name(self):
        s = self.ui_controller
        parent_obj = getattr(s, 'parent_window', None) if (self.is_time_domain or self.is_freq_domain or self.is_plugin_plot) else s
        if parent_obj is None:
            return 'N/A'
        fp = getattr(parent_obj, 'file_path', None)
        if fp:
            return str(fp)
        src = getattr(parent_obj, 'data_source', 'N/A')
        if isinstance(src, (bytes, bytearray)):
            return "<stdin>"
        return str(src)

    @staticmethod
    def _format_data_type(s) -> str:
        """Return a clean human-friendly dtype name (never raw `<class 'numpy...'>`)."""
        type_str = getattr(s, 'current_type_str', None)
        if type_str:
            return str(type_str)
        dt = getattr(s, 'data_type', None)
        if dt is None:
            return "unknown"
        try:
            name = np.dtype(dt).name
        except Exception:
            name = getattr(dt, '__name__', str(dt))
        if getattr(s, 'is_complex', False):
            if name == 'float32':
                return 'complex64'
            if name == 'float64':
                return 'complex128'
        return name

    @staticmethod
    def _safe_rate(rate) -> float:
        """Return a positive finite sample rate, or 0.0 if non-positive/non-finite."""
        try:
            r = float(rate)
        except (TypeError, ValueError):
            return 0.0
        return r if (np.isfinite(r) and r > 0.0) else 0.0

    @classmethod
    def _safe_duration(cls, num_samples: int, rate) -> float:
        r = cls._safe_rate(rate)
        return float(num_samples) / r if r > 0.0 else 0.0

    @classmethod
    def _safe_xdelta(cls, rate) -> float:
        r = cls._safe_rate(rate)
        return 1.0 / r if r > 0.0 else 0.0

    def setup_metadata_tab(self):
        tab = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab)

        info = QtWidgets.QTextEdit()
        info.setReadOnly(True)

        s = self.ui_controller
        src_str = self._get_source_name()
        
        if self.is_time_domain:
            duration = self._safe_duration(len(s.samples), s.rate)
            md = [
                f"Source: {src_str}",
                f"Sample Rate: {s.rate / 1e6:.3f} MHz",
                f"Segment Start: {s.start_time:.6f} s",
                f"Segment Duration: {duration:.6f} s",
                f"Samples: {len(s.samples)}",
            ]
        elif self.is_freq_domain:
            duration = self._safe_duration(len(s.samples), s.rate)
            md = [
                f"Source: {src_str}",
                f"Center Freq: {s.center_freq / 1e6:.3f} MHz",
                f"Sample Rate: {s.rate / 1e6:.3f} MHz",
                f"Segment Duration: {duration:.6f} s",
                f"Samples: {len(s.samples)}",
                f"Plot Mode: {s.y_label_text}",
            ]
        elif self.is_plugin_plot:
            n_pts = len(getattr(s, 'current_plot_data', []))
            x_lbl = getattr(s, 'x_label_text', 'X')
            x_units = getattr(s, 'x_units_text', '')
            y_lbl = getattr(s, 'y_label_text', 'Y')
            md = [
                f"Plugin: {getattr(s, '_plugin_name', 'Plugin')}",
                f"Plot Tab: {getattr(s, '_custom_tab_title', 'Plots')}",
                f"Source: {src_str}",
                f"X-Axis: {x_lbl}" + (f" ({x_units})" if x_units else ""),
                f"Y-Axis: {y_lbl}",
                f"Points: {n_pts}",
            ]
        else:
            md = [
                f"Source: {src_str}",
                f"Center Freq: {s.fc / 1e6:.3f} MHz",
                f"Sample Rate: {s.rate / 1e6:.3f} MHz",
                f"FFT Size: {s.fft_size}",
                f"Overlap: {'MAX' if getattr(s, 'overlap_percent', 0) >= 100.0 else f'{s.overlap_percent}%'}",
                f"Duration: {s.time_duration:.3f} s",
                f"Data Type: {self._format_data_type(s)}"
            ]
        info.setText("\n".join(md))
        layout.addWidget(QtWidgets.QLabel("Signal Metadata Overview:"))
        layout.addWidget(info, 1)

        self.btn_save_json = QtWidgets.QPushButton("Save Metadata JSON...")
        self.btn_save_json.clicked.connect(self.export_metadata_json)
        layout.addWidget(self.btn_save_json)

        self.tabs.addTab(tab, "Metadata")

    # ------------------------------------------------------------------ preview
    def _cache_window_snapshot(self):
        """Grab a clean snapshot of the target widget for the preview pane
        without capturing this export dialog on top of it."""
        self._window_snapshot = self.ui_controller.grab()
        self.refresh_preview()

    def _on_scope_changed(self, checked):
        """Triggered when a radio button is toggled. Only react when a button
        becomes checked (not when it becomes unchecked)."""
        if checked:
            self.refresh_preview()

    def _capture_td_raw(self):
        """Capture the raw plot curves without axes, labels, grid lines, or markers."""
        s = self.ui_controller
        plot_item = s.plot_widget.plotItem
        view_box = plot_item.vb
        
        # Identify and temporarily hide non-curve items (markers, regions, stats dots/lines)
        hidden_items = []
        for item in plot_item.items:
            if isinstance(item, (pg.InfiniteLine, pg.LinearRegionItem, pg.ScatterPlotItem)) or \
               item is getattr(s, 'stats_p10_line', None) or item is getattr(s, 'stats_p90_line', None):
                if item.isVisible():
                    item.hide()
                    hidden_items.append(item)
                    
        try:
            from pyqtgraph.exporters import ImageExporter
            exporter = ImageExporter(view_box)
            img = exporter.export(toBytes=True)
        finally:
            # Restore visibility
            for item in hidden_items:
                item.show()
                
        return QtGui.QPixmap.fromImage(img)

    def _capture_td_axes(self):
        """Capture the TimeDomainView plot including axes and markers."""
        from pyqtgraph.exporters import ImageExporter
        exporter = ImageExporter(self.ui_controller.plot_widget.scene())
        return QtGui.QPixmap.fromImage(exporter.export(toBytes=True))

    def _is_multi_row_active(self) -> bool:
        """Return True when the main SpectrogramWindow is currently showing Multi-Row mode."""
        if self.is_time_domain or self.is_freq_domain or self.is_plugin_plot:
            return False
        s = self.ui_controller
        stack = getattr(s, 'spectrogram_stack', None)
        mrv = getattr(s, 'multi_row_view', None)
        return bool(stack is not None and stack.currentIndex() == 1 and mrv is not None and getattr(mrv, 'rows', None))

    def refresh_preview(self):
        """Render the currently-selected export type and show a thumbnail."""
        if not hasattr(self, 'preview_label'):
            return
        try:
            if self.radio_raw.isChecked():
                if self.is_time_domain or self.is_freq_domain or self.is_plugin_plot:
                    pix = self._capture_td_raw()
                elif self._is_multi_row_active():
                    img = self.ui_controller.multi_row_view.capture_raw_image()
                    pix = QtGui.QPixmap.fromImage(img)
                else:
                    img = self.ui_controller.spectrogram_view.capture_raw_image()
                    pix = QtGui.QPixmap.fromImage(img)
            elif self.radio_axes.isChecked():
                if self.is_time_domain or self.is_freq_domain or self.is_plugin_plot:
                    pix = self._capture_td_axes()
                elif self._is_multi_row_active():
                    img = self.ui_controller.multi_row_view.capture_plot_with_axes()
                    pix = QtGui.QPixmap.fromImage(img)
                else:
                    img = self.ui_controller.spectrogram_view.capture_plot_with_axes()
                    pix = QtGui.QPixmap.fromImage(img)
            else:  # Entire Window
                if self._window_snapshot is not None:
                    pix = self._window_snapshot
                else:
                    pix = self.ui_controller.grab()

            if pix.isNull():
                self.preview_label.setText("Preview unavailable")
                self.preview_size_label.setText("")
                return

            # Record original pixel dims for the size hint
            orig_w, orig_h = pix.width(), pix.height()

            self.preview_label.setPixmap(pix)
            self.preview_size_label.setText(f"{orig_w} × {orig_h} px")
        except Exception as e:
            self.preview_label.setText(f"Preview error: {e}")
            self.preview_size_label.setText("")

    def get_selected_image(self, fresh_window: bool = False):
        if self.radio_raw.isChecked():
            if self.is_time_domain or self.is_freq_domain or self.is_plugin_plot:
                return self._capture_td_raw().toImage()
            if self._is_multi_row_active():
                return self.ui_controller.multi_row_view.capture_raw_image()
            return self.ui_controller.spectrogram_view.capture_raw_image()
        elif self.radio_axes.isChecked():
            if self.is_time_domain or self.is_freq_domain or self.is_plugin_plot:
                return self._capture_td_axes().toImage()
            if self._is_multi_row_active():
                return self.ui_controller.multi_row_view.capture_plot_with_axes()
            return self.ui_controller.spectrogram_view.capture_plot_with_axes()
        else:
            # Entire Window — bypass cached preview snapshot when capturing live export
            if not fresh_window and self._window_snapshot is not None:
                return self._window_snapshot.toImage()
            screen = QtWidgets.QApplication.primaryScreen()
            if screen and hasattr(self.ui_controller, 'winId'):
                pixmap = screen.grabWindow(self.ui_controller.winId())
                if not pixmap.isNull():
                    self._window_snapshot = pixmap
                    return pixmap.toImage()
            pixmap = self.ui_controller.grab()
            self._window_snapshot = pixmap
            return pixmap.toImage()

    def _capture_with_hidden_dialog(self):
        """Capture the selected image, safely hiding/restoring the dialog for full-window captures."""
        is_window_capture = self.radio_window.isChecked()
        if not is_window_capture:
            return self.get_selected_image(fresh_window=False)

        self.ui_controller.raise_()
        self.ui_controller.activateWindow()
        self.hide()
        try:
            # Give WM/DWM time to hide and redraw the composite buffer
            for _ in range(3):
                QtWidgets.QApplication.processEvents()
            QtCore.QThread.msleep(300)
            return self.get_selected_image(fresh_window=True)
        finally:
            self.show()
            self.raise_()
            self.activateWindow()

    def export_image_file(self):
        img = self._capture_with_hidden_dialog()
        fmt = self.combo_img_fmt.currentText().lower()
        
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Image", "", f"{fmt.upper()} Files (*.{fmt})"
        )
        if path:
            if not path.lower().endswith(f".{fmt}"):
                path += f".{fmt}"
            if not img.save(path):
                QtWidgets.QMessageBox.critical(self, "Export Error", f"Failed to save image to {os.path.basename(path)}.")

    def _reset_copy_btn_text(self):
        try:
            self.btn_copy_img.setText("Copy to Clipboard")
        except RuntimeError:
            pass

    def export_image_clipboard(self):
        img = self._capture_with_hidden_dialog()
        QtWidgets.QApplication.clipboard().setImage(img)
        self.btn_copy_img.setText("Copied!")
        self._copy_reset_timer.start(2000)

    def export_data(self):
        s = self.ui_controller

        if self.is_time_domain:
            # ---- Time Domain export ----
            # 1. Determine sample range
            safe_rate = self._safe_rate(s.rate)
            t_start_seg = s.start_time
            t_end_seg = s.start_time + self._safe_duration(len(s.samples), safe_rate)

            if self.radio_visible.isChecked():
                xr, _ = s.view_box.viewRange()
                t_start_seg, t_end_seg = min(float(xr[0]), float(xr[1])), max(float(xr[0]), float(xr[1]))
                t0 = s.start_time
                i_start = max(0, int(round((t_start_seg - t0) * safe_rate)))
                i_end = min(len(s.samples), int(round((t_end_seg - t0) * safe_rate)))
            elif self.radio_markers.isChecked():
                m1 = float(s.markers_time[0].value())
                m2 = float(s.markers_time[1].value())
                t_start_seg, t_end_seg = min(m1, m2), max(m1, m2)
                t0 = s.start_time
                i_start = max(0, int(round((t_start_seg - t0) * safe_rate)))
                i_end = min(len(s.samples), int(round((t_end_seg - t0) * safe_rate)))
            else:
                i_start = 0
                i_end = len(s.samples)

            data = s.samples[i_start:i_end]
            if len(data) == 0:
                QtWidgets.QMessageBox.warning(self, "Export Failed", "No samples in selected range.")
                return

            is_mat = self.radio_mat.isChecked()
            is_npy = self.radio_npy.isChecked()
            td_pw = getattr(s, 'parent_window', None)
            td_is_complex = bool(getattr(s, 'is_complex', getattr(td_pw, 'is_complex', np.iscomplexobj(data))))
            td_norm_db = float(getattr(s, 'norm_db', getattr(td_pw, 'norm_db', 0.0)) or 0.0)
            if is_mat:
                ext, filter_str = "mat", "MATLAB Files (*.mat)"
            elif is_npy:
                ext, filter_str = "npy", "NumPy Files (*.npy)"
            elif td_is_complex:
                ext, filter_str = "32fc", "Raw Binary Files (*.32fc)"
            else:
                ext, filter_str = "32f", "Raw Binary Files (*.32f)"

            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Export Data", "", filter_str)
            if not path: return
            if not path.lower().endswith(f".{ext}"): path += f".{ext}"

            try:
                out_arr = data.astype(np.complex64) if td_is_complex else np.asarray(data.real, dtype=np.float32)
                if is_mat:
                    fc_val = float(getattr(
                        s, 'center_freq',
                        getattr(td_pw, 'fc', 0.0),
                    ))
                    scipy.io.savemat(path, {
                        "Y": (out_arr / np.sqrt(10)).astype(np.complex64 if td_is_complex else np.float32),
                        "XDelta": self._safe_xdelta(s.rate),
                        "InputCenter": fc_val,
                        "t_start": t_start_seg,
                        "t_end": t_end_seg,
                        "is_complex": td_is_complex,
                        "norm_db": td_norm_db,
                        "source": self._get_source_name(),
                    })
                elif is_npy:
                    np.save(path, out_arr)
                else:  # raw binary .32fc / .32f
                    out_arr.tofile(path)
                
                if self.chk_auto_metadata.isChecked():
                    json_path = os.path.splitext(path)[0] + '.json'
                    self.export_metadata_json(auto_path=json_path)

                QtWidgets.QMessageBox.information(self, "Export Successful", f"Data exported to {os.path.basename(path)}")
            except Exception as e:
                QtWidgets.QMessageBox.critical(self, "Export Error", f"Failed to export data: {str(e)}")
            return

        elif self.is_freq_domain:
            # ---- Frequency Domain export ----
            if getattr(s, 'freq_axis', None) is None or len(s.freq_axis) == 0:
                QtWidgets.QMessageBox.warning(self, "Export Failed", "No spectrum data available to export.")
                return

            f_start = float(s.freq_axis[0])
            f_end = float(s.freq_axis[-1])

            if self.radio_visible.isChecked():
                xr, _ = s.view_box.viewRange()
                f_start, f_end = float(xr[0]), float(xr[1])
            elif self.radio_markers.isChecked():
                m1 = float(s.markers_freq[0].value())
                m2 = float(s.markers_freq[1].value())
                f_start, f_end = m1, m2

            f_start, f_end = min(f_start, f_end), max(f_start, f_end)
            i_start = int(np.searchsorted(s.freq_axis, f_start, side='left'))
            i_end = int(np.searchsorted(s.freq_axis, f_end, side='right'))
            i_start, i_end = max(0, i_start), min(len(s.freq_axis), i_end)

            export_freqs = s.freq_axis[i_start:i_end]
            export_data = s.current_plot_data[i_start:i_end]

            if len(export_freqs) == 0:
                QtWidgets.QMessageBox.warning(self, "Export Failed", "No data in selected range.")
                return

            is_mat = self.radio_mat.isChecked()
            is_npy = self.radio_npy.isChecked()
            if is_mat:
                ext, filter_str = "mat", "MATLAB Files (*.mat)"
            elif is_npy:
                ext, filter_str = "npy", "NumPy Files (*.npy)"
            else:  # CSV
                ext, filter_str = "csv", "CSV Files (*.csv)"

            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Export Data", "", filter_str)
            if not path: return
            if not path.lower().endswith(f".{ext}"): path += f".{ext}"

            try:
                if is_mat:
                    scipy.io.savemat(path, {
                        "frequency_hz": export_freqs,
                        "magnitude": export_data,
                        "y_label": s.y_label_text,
                        "raw_iq_samples": s.samples,
                        "center_freq_hz": s.center_freq,
                        "sample_rate_hz": s.rate,
                    })
                elif is_npy:
                    np.save(path, np.column_stack((export_freqs, export_data)))
                else:  # CSV
                    np.savetxt(
                        path, 
                        np.column_stack((export_freqs, export_data)), 
                        delimiter=",", 
                        header=f"Frequency_Hz,Magnitude_{s.y_label_text.replace(' ', '_')}", 
                        comments=""
                    )
                
                if self.chk_auto_metadata.isChecked():
                    json_path = os.path.splitext(path)[0] + '.json'
                    self.export_metadata_json(auto_path=json_path)

                QtWidgets.QMessageBox.information(self, "Export Successful", f"Data exported to {os.path.basename(path)}")
            except Exception as e:
                QtWidgets.QMessageBox.critical(self, "Export Error", f"Failed to export data: {str(e)}")
            return

        elif self.is_plugin_plot:
            # ---- Plugin 1D Plot export ----
            x_axis = np.asarray(getattr(s, 'time_axis', []), dtype=np.float64)
            y_vals = np.asarray(getattr(s, 'current_plot_data', []), dtype=np.float64)
            n = min(len(x_axis), len(y_vals))
            if n == 0:
                QtWidgets.QMessageBox.warning(self, "Export Failed", "No plot data available to export.")
                return
            x_axis = x_axis[:n]
            y_vals = y_vals[:n]

            x_lo, x_hi = float(np.min(x_axis)), float(np.max(x_axis))
            if self.radio_visible.isChecked():
                xr, _ = s.view_box.viewRange()
                x_lo, x_hi = min(float(xr[0]), float(xr[1])), max(float(xr[0]), float(xr[1]))
            elif self.radio_markers.isChecked() and len(getattr(s, 'markers_time', [])) >= 2:
                m1 = float(s.markers_time[0].value())
                m2 = float(s.markers_time[1].value())
                x_lo, x_hi = min(m1, m2), max(m1, m2)

            mask = (x_axis >= x_lo) & (x_axis <= x_hi)
            x_slice = x_axis[mask]
            y_slice = y_vals[mask]
            if len(y_slice) == 0:
                QtWidgets.QMessageBox.warning(self, "Export Failed", "No points in selected range.")
                return

            is_mat = self.radio_mat.isChecked()
            is_npy = self.radio_npy.isChecked()
            if is_mat:
                ext, filter_str = "mat", "MATLAB Files (*.mat)"
            elif is_npy:
                ext, filter_str = "npy", "NumPy Files (*.npy)"
            else:
                ext, filter_str = "csv", "CSV Files (*.csv)"

            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Export Plot Data", "", filter_str)
            if not path:
                return
            if not path.lower().endswith(f".{ext}"):
                path += f".{ext}"

            try:
                x_hdr = str(getattr(s, 'x_label_text', 'X')).replace(' ', '_')
                y_hdr = str(getattr(s, 'y_label_text', 'Y')).replace(' ', '_')
                if is_mat:
                    scipy.io.savemat(path, {
                        "X": x_slice,
                        "Y": y_slice,
                        "x_label": getattr(s, 'x_label_text', 'X'),
                        "x_units": getattr(s, 'x_units_text', ''),
                        "y_label": getattr(s, 'y_label_text', 'Y'),
                    })
                elif is_npy:
                    np.save(path, np.column_stack((x_slice, y_slice)))
                else:
                    np.savetxt(
                        path,
                        np.column_stack((x_slice, y_slice)),
                        delimiter=",",
                        header=f"{x_hdr},{y_hdr}",
                        comments="",
                    )
                if self.chk_auto_metadata.isChecked():
                    json_path = os.path.splitext(path)[0] + '.json'
                    self.export_metadata_json(auto_path=json_path)
                QtWidgets.QMessageBox.information(self, "Export Successful", f"Data exported to {os.path.basename(path)}")
            except Exception as e:
                QtWidgets.QMessageBox.critical(self, "Export Error", f"Failed to export data: {str(e)}")
            return

        # ---- Spectrogram / IQ export ----
        start_sec, end_sec = 0, s.time_duration
        apply_filter_export = False
        
        if self.radio_visible.isChecked():
            is_wf = getattr(s.spectrogram_view, 'is_waterfall', False)
            if self._is_multi_row_active():
                t_mins, t_maxs = [], []
                for row in s.multi_row_view.rows:
                    xr, yr = row['plot'].viewRange()
                    tr = yr if is_wf else xr
                    t_mins.append(min(float(tr[0]), float(tr[1])))
                    t_maxs.append(max(float(tr[0]), float(tr[1])))
                if t_mins and t_maxs:
                    start_sec, end_sec = min(t_mins), max(t_maxs)
            else:
                xr, yr = s.spectrogram_view.view_box.viewRange()
                t_range = yr if is_wf else xr
                start_sec, end_sec = min(float(t_range[0]), float(t_range[1])), max(float(t_range[0]), float(t_range[1]))
        elif getattr(self, 'radio_filter', None) and self.radio_filter.isChecked():
            # Export data for the whole segment but explicitly run the filter on it
            start_sec, end_sec = 0, s.time_duration
            apply_filter_export = True
        elif self.radio_markers.isChecked():
            m1 = s.markers_time[0].value()
            m2 = s.markers_time[1].value()
            start_sec, end_sec = min(m1, m2), max(m1, m2)

        if apply_filter_export:
            data = s.extract_iq_segment(start_sec, end_sec, _apply_filter=False)
        else:
            data = s.extract_iq_segment(start_sec, end_sec)
        if data is None:
            QtWidgets.QMessageBox.warning(self, "Export Failed", "Could not extract data for the selected range.")
            return

        if apply_filter_export:
            from iqview.dsp import apply_filter
            bounds = getattr(s, 'filter_bounds', [])
            if len(bounds) < 2:
                QtWidgets.QMessageBox.warning(self, "Export Failed", "Two filter bounds are required for filtered export.")
                return
            f_low, f_high = min(float(bounds[0]), float(bounds[1])), max(float(bounds[0]), float(bounds[1]))
            try:
                filter_type = str(s.settings_mgr.get('core/filter_type', 'Elliptic'))
                filter_order = int(s.settings_mgr.get('core/filter_order', 8))
                filter_ripple = float(s.settings_mgr.get('core/filter_ripple', 0.1))
                filter_stopband = float(s.settings_mgr.get('core/filter_stopband', 60.0))
                filter_taps = int(s.settings_mgr.get('core/filter_taps', 101))
                fir_window = str(s.settings_mgr.get('core/fir_window', 'Hamming'))
                bessel_norm = str(s.settings_mgr.get('core/filter_bessel_norm', 'phase'))

                data = apply_filter(
                    data, s.rate, f_low - s.fc, f_high - s.fc,
                    filter_type=filter_type, order=filter_order,
                    rp=filter_ripple, rs=filter_stopband,
                    filter_taps=filter_taps, fir_window=fir_window,
                    mode='bpf', bessel_norm=bessel_norm
                )
            except Exception as e:
                QtWidgets.QMessageBox.critical(self, "Export Error", f"Filter failed: {str(e)}")
                return

        is_mat = self.radio_mat.isChecked()
        is_npy = self.radio_npy.isChecked()
        if is_mat:
            ext = "mat"
            filter_str = "MATLAB Files (*.mat)"
        elif is_npy:
            ext = "npy"
            filter_str = "NumPy Files (*.npy)"
        else:
            ext = self._raw_bin_ext(s.data_type, s.is_complex)
            filter_str = f"Binary Files (*.{ext})"

        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Export Data", "", filter_str)
        if not path: return
        if not path.lower().endswith(f".{ext}"): path += f".{ext}"

        try:
            dt = np.dtype(s.data_type)
            is_f64 = (dt.kind == 'f' and dt.itemsize == 8)
            if is_mat:
                source_str = self._get_source_name()
                scipy.io.savemat(path, {
                    "Y": data / np.sqrt(10),
                    "XDelta": self._safe_xdelta(s.rate),
                    "InputCenter": s.fc,
                    "t_start": start_sec,
                    "t_end": end_sec,
                    "source": source_str
                })
            elif is_npy:
                if not s.is_complex:
                    out_dtype = np.float64 if is_f64 else np.float32
                    np.save(path, data.real.astype(out_dtype, copy=False))
                else:
                    out_dtype = np.complex128 if is_f64 else np.complex64
                    np.save(path, data.astype(out_dtype, copy=False))
            else:
                if not s.is_complex:
                    self._quantize_to_dtype(data.real, dt).tofile(path)
                else:
                    if dt.kind in ('i', 'u'):
                        interleaved = np.empty(len(data) * 2, dtype=dt)
                        interleaved[0::2] = self._quantize_to_dtype(data.real, dt)
                        interleaved[1::2] = self._quantize_to_dtype(data.imag, dt)
                        interleaved.tofile(path)
                    else:
                        interleaved = np.empty(len(data) * 2, dtype=dt)
                        interleaved[0::2] = data.real.astype(dt, copy=False)
                        interleaved[1::2] = data.imag.astype(dt, copy=False)
                        interleaved.tofile(path)
                        
            if self.chk_auto_metadata.isChecked():
                json_path = os.path.splitext(path)[0] + '.json'
                self.export_metadata_json(auto_path=json_path)
                
            QtWidgets.QMessageBox.information(self, "Export Successful", f"Data exported to {os.path.basename(path)}")
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Export Error", f"Failed to export data: {str(e)}")

    @staticmethod
    def _raw_bin_ext(data_type, is_complex: bool) -> str:
        dt = np.dtype(data_type)
        key = (bool(is_complex), dt.kind, dt.itemsize)
        return {
            (True,  'f', 4): 'cf32',
            (True,  'f', 8): 'cf64',
            (True,  'i', 4): 'cs32',
            (True,  'i', 2): 'cs16',
            (True,  'i', 1): 'cs8',
            (True,  'u', 1): 'cu8',
            (False, 'f', 4): 'f32',
            (False, 'f', 8): 'f64',
            (False, 'i', 2): 's16',
            (False, 'i', 1): 's8',
            (False, 'u', 1): 'u8',
        }.get(key, 'cf32' if is_complex else 'f32')

    @staticmethod
    def _quantize_to_dtype(values: np.ndarray, dt: np.dtype) -> np.ndarray:
        dt = np.dtype(dt)
        if dt.kind == 'i':
            if dt.itemsize == 1:
                return np.clip(np.round(values * 128.0), -128, 127).astype(dt)
            if dt.itemsize == 2:
                return np.clip(np.round(values * 32768.0), -32768, 32767).astype(dt)
            if dt.itemsize == 4:
                return np.clip(np.round(values.astype(np.float64) * 2147483648.0), -2147483648, 2147483647).astype(dt)
        elif dt.kind == 'u':
            if dt.itemsize == 1:
                return np.clip(np.round(values * 127.5 + 127.5), 0, 255).astype(dt)
            if dt.itemsize == 2:
                return np.clip(np.round(values.astype(np.float64) * 32767.5 + 32767.5), 0, 65535).astype(dt)
            if dt.itemsize == 4:
                return np.clip(np.round(values.astype(np.float64) * 2147483647.5 + 2147483647.5), 0, 4294967295).astype(dt)
        return values.astype(dt, copy=False)

    def export_metadata_json(self, auto_path=None):
        import json
        if auto_path is not None:
            path = auto_path
        else:
            path, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Save Metadata", "", "JSON Files (*.json)"
            )
            if not path: return
        if not path.lower().endswith(".json"): path += ".json"

        s = self.ui_controller
        src_str = self._get_source_name()
        
        if self.is_time_domain:
            pw = getattr(s, 'parent_window', None)
            meta = {
                "source": src_str,
                "sample_rate_hz": s.rate,
                "segment_start_s": s.start_time,
                "segment_duration_s": self._safe_duration(len(s.samples), s.rate),
                "num_samples": len(s.samples),
                "is_complex": bool(getattr(s, 'is_complex', getattr(pw, 'is_complex', np.iscomplexobj(s.samples)))),
                "norm_db": float(getattr(s, 'norm_db', getattr(pw, 'norm_db', 0.0)) or 0.0),
            }
            if len(s.markers_time) >= 1: meta["marker_1_s"] = s.markers_time[0].value()
            if len(s.markers_time) >= 2: meta["marker_2_s"] = s.markers_time[1].value()
        elif self.is_freq_domain:
            pw = getattr(s, 'parent_window', None)
            meta = {
                "source": src_str,
                "center_freq_hz": s.center_freq,
                "sample_rate_hz": s.rate,
                "segment_duration_s": self._safe_duration(len(s.samples), s.rate),
                "num_samples": len(s.samples),
                "plot_mode": s.y_label_text,
                "is_complex": bool(getattr(s, 'is_complex', getattr(pw, 'is_complex', np.iscomplexobj(s.samples)))),
                "norm_db": float(getattr(s, 'norm_db', getattr(pw, 'norm_db', 0.0)) or 0.0),
            }
            if len(s.markers_freq) >= 1: meta["freq_marker_1_hz"] = s.markers_freq[0].value()
            if len(s.markers_freq) >= 2: meta["freq_marker_2_hz"] = s.markers_freq[1].value()
        elif self.is_plugin_plot:
            meta = {
                "plugin": getattr(s, '_plugin_name', 'Plugin'),
                "plot_tab": getattr(s, '_custom_tab_title', 'Plots'),
                "source": src_str,
                "x_label": getattr(s, 'x_label_text', 'X'),
                "x_units": getattr(s, 'x_units_text', ''),
                "y_label": getattr(s, 'y_label_text', 'Y'),
                "num_points": len(getattr(s, 'current_plot_data', [])),
            }
            if len(getattr(s, 'markers_time', [])) >= 1: meta["marker_1"] = s.markers_time[0].value()
            if len(getattr(s, 'markers_time', [])) >= 2: meta["marker_2"] = s.markers_time[1].value()
        else:
            meta = {
                "source": src_str,
                "center_freq_hz": s.fc,
                "sample_rate_hz": s.rate,
                "fft_size": s.fft_size,
                "overlap_percent": s.overlap_percent,
                "duration_s": s.time_duration,
                "data_type": self._format_data_type(s),
                "is_complex": bool(getattr(s, 'is_complex', True)),
                "norm_db": float(getattr(s, 'norm_db', 0.0) or 0.0),
            }
            if len(s.markers_time) >= 1: meta["time_marker_1_s"] = s.markers_time[0].value()
            if len(s.markers_time) >= 2: meta["time_marker_2_s"] = s.markers_time[1].value()
            if len(s.markers_freq) >= 1: meta["freq_marker_1_hz"] = s.markers_freq[0].value()
            if len(s.markers_freq) >= 2: meta["freq_marker_2_hz"] = s.markers_freq[1].value()
            if len(getattr(s, 'filter_bounds', [])) == 2:
                meta["filter_low_hz"] = s.filter_bounds[0]
                meta["filter_high_hz"] = s.filter_bounds[1]
        
        try:
            with open(path, 'w') as f:
                json.dump(meta, f, indent=4)
            if auto_path is None:
                QtWidgets.QMessageBox.information(self, "Export Successful", f"Metadata saved to {os.path.basename(path)}")
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Export Error", f"Failed to save metadata: {str(e)}")

    def refresh_theme(self):
        from .themes import (
            get_compact_dialog_stylesheet,
            get_palette,
            get_scrollbar_stylesheet,
            get_splitter_stylesheet,
        )
        sm = getattr(self.ui_controller, 'settings_mgr', None)
        theme = sm.get("ui/theme", "Dark") if sm is not None else "Dark"
        p = get_palette(theme)
        
        self.setStyleSheet(f"""
            QDialog {{ background-color: {p.bg_main}; color: {p.text_main}; }}
            QTabWidget::pane {{ border: 1px solid {p.border}; background: {p.bg_sidebar}; }}
            QTabBar::tab {{ background: {p.bg_main}; color: {p.text_dim}; padding: 5px 12px; border: 1px solid {p.border}; }}
            QTabBar::tab:selected {{ background: {p.bg_sidebar}; color: {p.text_main}; border-bottom-color: {p.bg_sidebar}; }}
            QGroupBox {{ font-weight: bold; border: 1px solid {p.border}; margin-top: 10px; padding: 8px; color: {p.text_header}; }}
            QGroupBox::title {{ subcontrol-origin: margin; left: 8px; padding: 0 3px 0 3px; }}
            QLabel {{ color: {p.text_main}; }}
            QPushButton {{ background-color: {p.bg_main}; border: 1px solid {p.border}; padding: 3px 10px; border-radius: 4px; color: {p.text_main}; }}
            QPushButton:hover {{ background-color: {p.accent_dim}; border-color: {p.accent}; }}
            QComboBox, QLineEdit, QTextEdit {{ background-color: {p.bg_main}; color: {p.text_main}; border: 1px solid {p.border}; padding: 2px 6px; border-radius: 4px; }}
            QRadioButton {{ color: {p.text_main}; spacing: 5px; }}
            QRadioButton::indicator {{ width: 13px; height: 13px; }}
            QLabel#previewLabel {{
                background-color: {p.bg_main};
                border: 1px solid {p.border};
                border-radius: 6px;
                color: {p.text_dim};
                padding: 4px;
            }}
            QLabel#previewSizeLabel {{
                color: {p.text_dim};
                font-size: 10px;
                padding: 0px;
                border: none;
                background: transparent;
            }}
            {get_splitter_stylesheet(p)}
            {get_scrollbar_stylesheet(p)}
            {get_compact_dialog_stylesheet()}
        """)

