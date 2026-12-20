from PyQt6.QtCore import Qt, QRectF, pyqtSignal
from PyQt6.QtGui import QAction, QKeySequence, QImage, QPainter
from PyQt6.QtWidgets import QWidget, QGridLayout, QScrollBar, QSizePolicy
from pyqtgraph.widgets.ColorMapMenu import ColorMapMenu
from pyqtgraph.graphicsItems.GradientPresets import Gradients
import pyqtgraph as pg
from PyQt6 import QtGui
import numpy as np
import copy
from .themes import get_palette, get_scrollbar_stylesheet
from .widgets import PeakImageItem

class ColorbarAxisItem(pg.AxisItem):
    """Vertical AxisItem aligned to the top and bottom of a GradientEditorItem's color bar."""
    def __init__(self, gradient_item, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._gradient_item = gradient_item

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.picture = None
        self.update()

    def generateDrawSpecs(self, p):
        specs = super().generateDrawSpecs(p)
        if specs is None or self._gradient_item is None:
            return specs
        axisSpec, tickSpecs, textSpecs = specs
        H = self.geometry().height()
        if H <= 0:
            return specs
        gr = self._gradient_item.mapRectToParent(self._gradient_item.gradRect.rect())
        gr_local = self.mapRectFromParent(gr)
        y_top = gr_local.top()
        y_bot = gr_local.bottom()
        span_h = y_bot - y_top
        if span_h <= 0:
            return specs

        def map_y(y):
            return y_top + (y / H) * span_h

        pen, a1, a2 = axisSpec
        axisSpec = (pen, pg.Point(a1.x(), y_top), pg.Point(a2.x(), y_bot))

        new_ticks = []
        for t_pen, p1, p2 in tickSpecs:
            ny = map_y(p1.y())
            new_ticks.append((t_pen, pg.Point(p1.x(), ny), pg.Point(p2.x(), ny)))

        new_texts = []
        for rect, flags, vstr in textSpecs:
            cy = map_y(rect.center().y())
            new_rect = QRectF(rect.x(), cy - rect.height() / 2.0, rect.width(), rect.height())
            new_texts.append((new_rect, flags, vstr))

        return axisSpec, new_ticks, new_texts


class SpectrogramView(QWidget):
    def __init__(self, parent_window):
        super().__init__()
        self.parent_window = parent_window
        
        self.layout = QGridLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(0)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        
        # Internal Graphics Layout for Plot
        self.glw_plot = pg.GraphicsLayoutWidget()
        # Initial theme applied at end of __init__
        self.glw_plot.setContentsMargins(0, 0, 0, 0)
        self.glw_plot.setMouseTracking(True)
        self.layout.addWidget(self.glw_plot, 0, 1)
        
        # Scrollbars
        self.x_scroll = QScrollBar(Qt.Orientation.Horizontal)
        self.y_scroll = QScrollBar(Qt.Orientation.Vertical)
        
        scrollbar_style = get_scrollbar_stylesheet(get_palette(self.parent_window.settings_mgr.get("ui/theme", "Dark")))
        self.x_scroll.setStyleSheet(scrollbar_style)
        self.y_scroll.setStyleSheet(scrollbar_style)
        
        # Add scrollbars to grid
        self.layout.addWidget(self.y_scroll, 0, 0) # Left side
        self.layout.addWidget(self.x_scroll, 1, 1) # Under the plot
        
        # Internal Graphics Layout for Histogram -> Now Spectrum Envelope + Colorbar
        self.glw_hist = pg.GraphicsLayoutWidget()
        # Background set in refresh_theme
        self.glw_hist.setFixedWidth(225)
        self.glw_hist.ci.layout.setHorizontalSpacing(0)
        self.layout.addWidget(self.glw_hist, 0, 2)
        
        # 1. Spectrum Plot (Min/Max Envelope)
        self.spectrum_plot = self.glw_hist.addPlot(row=0, col=0)
        self.spectrum_plot.setLabel('left', '')
        self.spectrum_plot.setLabel('bottom', '')
        self.spectrum_plot.showGrid(x=True, y=True, alpha=0.1)
        self.spectrum_plot.setMenuEnabled(False)
        self.spectrum_plot.setMouseEnabled(x=False, y=False)
        self.spectrum_plot.getAxis('left').setStyle(showValues=False)
        self.spectrum_plot.getAxis('bottom').setStyle(showValues=False)
        self.spectrum_plot.getAxis('left').setWidth(8) # Reduce width since numbers are gone
        self.spectrum_plot.hideButtons()
        
        self.min_env_curve = pg.PlotDataItem(pen=pg.mkPen('#555', width=1)) # Noise Floor (Gray)
        self.max_env_curve = pg.PlotDataItem(pen=pg.mkPen('#00aaff', width=1.5)) # Signal Peaks (Blue)
        self.spectrum_plot.addItem(self.min_env_curve)
        self.spectrum_plot.addItem(self.max_env_curve)
        
        # 2. Level Region (Clipping Controls) - Now horizontal mapping Signal Level to Y
        self.level_region = pg.LinearRegionItem(orientation='horizontal', brush=pg.mkBrush(0, 170, 255, 30))
        # Style the lines to be dashed
        for line in self.level_region.lines:
            line.setPen(pg.mkPen('#fff', style=Qt.PenStyle.DashLine, width=1.5))
            line.setHoverPen(pg.mkPen('#00aaff', width=2))
        
        self.spectrum_plot.addItem(self.level_region)
        
        # 3. Gradient Editor (Vertical, handles on left so flat colorbar edge meets axis on right)
        self.gradient = pg.GradientEditorItem(orientation='left')
        self.glw_hist.addItem(self.gradient, row=0, col=1)

        # 4. Dynamic Colorbar dB/Hz Axis (attached to right edge of colorbar)
        self.colorbar_axis = ColorbarAxisItem(self.gradient, orientation='right')
        self.colorbar_axis.enableAutoSIPrefix(False)
        self.colorbar_axis.setLabel('dB/Hz')
        self.colorbar_axis.setRange(-100.0, 0.0)
        self.glw_hist.addItem(self.colorbar_axis, row=0, col=2)
        
        # Stretch factors for the GLW
        self.glw_hist.ci.layout.setColumnStretchFactor(0, 1)
        self.glw_hist.ci.layout.setColumnStretchFactor(1, 0)
        self.glw_hist.ci.layout.setColumnStretchFactor(2, 0)

        # Stretch factors for main layout
        self.layout.setColumnStretch(0, 0)
        self.layout.setColumnStretch(1, 1) # Plot takes remaining space
        self.layout.setColumnStretch(2, 0) # Fixed width for histogram area
        
        # Initially hide or disable scrollbars if not zoomed
        self.x_scroll.hide()
        self.y_scroll.hide()

        # Plot Item with Custom ViewBox
        from .widgets import CustomViewBox
        self.view_box = CustomViewBox(ui_controller=parent_window)
        self.plot_item = self.glw_plot.addPlot(viewBox=self.view_box)
        self.plot_item.setContentsMargins(0, 0, 0, 0)
        self.plot_item.getViewBox().setDefaultPadding(0)
        
        # Modern Plot Styling
        self.plot_item.showGrid(x=False, y=False)
        self.plot_item.setLabel('bottom', "Time", units='s')
        self.plot_item.setLabel('left', "Frequency", units='Hz')
        
        self.plot_item.setMouseEnabled(x=True, y=True)
        self.plot_item.hideButtons()
        
        self.img = PeakImageItem(axisOrder='row-major')
        self.img.setZValue(-100) # Ensure image is always behind markers and grid
        self.plot_item.addItem(self.img)

        # Initialize sensible empty-state axes (avoid -400..400 ms / mHz defaults)
        init_fc = float(getattr(parent_window, 'fc', 0.0) or 0.0)
        init_rate = float(getattr(parent_window, 'rate', 1e6) or 1e6)
        if init_rate <= 0:
            init_rate = 1e6
        self.plot_item.setXRange(0.0, 1.0, padding=0)
        self.plot_item.setYRange(init_fc - init_rate / 2.0, init_fc + init_rate / 2.0, padding=0)

        # Centered onboarding prompt inside the plot scene (works with software & OpenGL)
        self._empty_text_item = pg.TextItem(anchor=(0.5, 0.5))
        self._empty_text_item.setZValue(50)
        self.plot_item.addItem(self._empty_text_item, ignoreBounds=True)
        has_initial_data = bool(
            parent_window is not None and (
                getattr(parent_window, 'data_source', None) is not None
                or getattr(parent_window, 'file_path', None)
            )
        )
        self._empty_text_item.setVisible(not has_initial_data)
        self._empty_text_item.setPos(0.5, init_fc)
        self.plot_item.sigRangeChanged.connect(self._recenter_empty_prompt)
        
        # Initialize Colormap
        self.apply_colormap(
            self.parent_window.settings_mgr.get("ui/colormap", "turbo"),
            bool(self.parent_window.settings_mgr.get("ui/colormap_reversed", False))
        )
        
        # Connections
        self.level_region.sigRegionChanged.connect(self.on_levels_changed)
        self.gradient.sigGradientChanged.connect(self.on_gradient_changed)
        self.gradient.mouseClickEvent = self.custom_gradient_menu

        # Synchronization State
        self._block_signals = False
        self.full_t_range = (0, 1)
        self.full_f_range = (0, 1)

        # Cache of the last raw spectrogram data so we can re-render on orientation change
        self._last_spectrogram = None
        self._last_fc = None
        self._last_rate = None
        self._last_t_start = None  # for lazy tiles
        self._last_t_end = None    # for lazy tiles
        self._last_auto_range = False

        # Session-specific waterfall override (None = fallback to Settings default)
        self._session_waterfall = None
        self._applied_waterfall = self.is_waterfall

        # Connect signals
        self.view_box.sigRangeChanged.connect(self.update_scrollbars)
        self.view_box.sigRangeChanged.connect(lambda: self.parent_window.update_grid('TIME'))
        self.view_box.sigRangeChanged.connect(lambda: self.parent_window.update_grid('FREQ'))
        self.view_box.sigRangeChanged.connect(self._on_range_changed_lazy)
        self.x_scroll.valueChanged.connect(self.scroll_view)
        self.y_scroll.valueChanged.connect(self.scroll_view)

        self.refresh_theme()

    # ---- Waterfall helpers ----

    @property
    def is_waterfall(self):
        """True when waterfall mode is enabled (Freq→X, Time→Y)."""
        if self._session_waterfall is not None:
            return self._session_waterfall
        if self.parent_window and hasattr(self.parent_window, 'settings_mgr'):
            return bool(self.parent_window.settings_mgr.get("ui/waterfall", False))
        return False

    def set_waterfall_mode(self, enabled):
        """Set waterfall mode for current session and re-render."""
        self._session_waterfall = bool(enabled)
        self.apply_waterfall_mode()

    def _axis_labels_for_mode(self):
        """Return (bottom_label, left_label) appropriate for current mode."""
        if self.is_waterfall:
            return ("Frequency", "Hz"), ("Time", "s")
        else:
            return ("Time", "s"), ("Frequency", "Hz")

    def _apply_axis_labels(self):
        (bl, bu), (ll, lu) = self._axis_labels_for_mode()
        self.plot_item.setLabel('bottom', bl, units=bu)
        self.plot_item.setLabel('left', ll, units=lu)

    def update_view_limits(self):
        """Constrain ViewBox panning and scaling to the full signal extent."""
        t0, t1 = self.full_t_range
        f0, f1 = self.full_f_range
        if t1 > t0 and f1 > f0:
            if self.is_waterfall:
                self.view_box.setLimits(xMin=f0, xMax=f1, yMin=t0, yMax=t1)
            else:
                self.view_box.setLimits(xMin=t0, xMax=t1, yMin=f0, yMax=f1)

    def apply_waterfall_mode(self, force=False):
        """Re-render the current cached image in the new orientation and update all
        axis labels, scrollbars, and the spectrum envelope sync.
        Called from on_settings_applied() after the user changes the waterfall checkbox."""
        current_waterfall = self.is_waterfall
        prev_was_waterfall = getattr(self, '_applied_waterfall', current_waterfall)

        if not force and (prev_was_waterfall == current_waterfall):
            # Waterfall orientation has not changed; do not swap axes or viewport bounds
            return

        # 1. Capture current viewport bounds before orientation toggle
        xr, yr = self.view_box.viewRange()
        if prev_was_waterfall:
            f_min, f_max = xr[0], xr[1]
            t_min, t_max = yr[0], yr[1]
        else:
            t_min, t_max = xr[0], xr[1]
            f_min, f_max = yr[0], yr[1]

        self._applied_waterfall = current_waterfall

        # Transpose cached zoom QRectF entries when X/Y axes swap so Ctrl+Z
        # undo zoom continues restoring valid (time, freq) regions after toggling Waterfall.
        if prev_was_waterfall != current_waterfall and self.parent_window is not None:
            hist = getattr(self.parent_window, 'zoom_history', None)
            if isinstance(hist, list) and hist:
                self.parent_window.zoom_history = [
                    QRectF(r.y(), r.x(), r.height(), r.width()) if isinstance(r, QRectF) else r
                    for r in hist
                ]
            undo_stack = getattr(self.parent_window, '_undo_stack', None)
            if isinstance(undo_stack, list) and undo_stack:
                for entry in undo_stack:
                    if isinstance(entry, dict) and entry.get("type") == "zoom_1row":
                        r = entry.get("rect")
                        if isinstance(r, QRectF):
                            entry["rect"] = QRectF(r.y(), r.x(), r.height(), r.width())

        self.view_box.setLimits(xMin=None, xMax=None, yMin=None, yMax=None)
        self._apply_axis_labels()

        # In waterfall mode time is on the Y axis; invert it so t=0 is at the top
        # (newest data scrolls down, matching the conventional waterfall direction).
        self.view_box.invertY(self.is_waterfall)

        # Re-render using cached data if available (with auto_range=False to preserve zoom)
        if self._last_spectrogram is not None and self._last_fc is not None:
            if self._last_t_start is not None:
                # lazy tile path
                self.update_lazy_tile(
                    self._last_spectrogram,
                    self._last_fc,
                    self._last_rate,
                    self._last_t_start,
                    self._last_t_end,
                    auto_range=False,
                )
            else:
                # full spectrogram path
                self.update_spectrogram(
                    self._last_spectrogram,
                    self._last_fc,
                    self._last_rate,
                    self.full_t_range[0],
                    self.full_t_range[1],
                    auto_range=False,
                )

        # Restore the exact zoomed range in the new orientation
        self.view_box.setLimits(xMin=None, xMax=None, yMin=None, yMax=None)
        if (t_max > t_min) and (f_max > f_min):
            if self.is_waterfall:
                self.plot_item.setXRange(f_min, f_max, padding=0)
                self.plot_item.setYRange(t_min, t_max, padding=0)
            else:
                self.plot_item.setXRange(t_min, t_max, padding=0)
                self.plot_item.setYRange(f_min, f_max, padding=0)
        self.update_view_limits()

        self.update_scrollbars()
        # Update angles of any already-placed markers
        if hasattr(self.parent_window, 'refresh_spectrogram_markers'):
            self.parent_window.refresh_spectrogram_markers()
        # Rebuild shadow continuation grid lines with the new orientation
        if hasattr(self.parent_window, 'update_grid'):
            self.parent_window.update_grid('TIME', force=True)
            self.parent_window.update_grid('FREQ', force=True)
        # Update filter region and filter line orientation (preserving visibility)
        if hasattr(self.parent_window, 'restore_1row_filter_ui'):
            self.parent_window.restore_1row_filter_ui()
        # Update custom overlays for the new orientation
        if hasattr(self.parent_window, 'refresh_overlays_theme'):
            self.parent_window.refresh_overlays_theme()
        # Re-render Multi-Row view if currently active so its axes match Waterfall mode
        if hasattr(self.parent_window, 'multi_row_view') and hasattr(self.parent_window, 'spectrogram_stack'):
            if self.parent_window.spectrogram_stack.currentIndex() == 1:
                self.parent_window.multi_row_view.apply_waterfall_mode()
        # Update marker button icons/tooltips in the panel
        if hasattr(self.parent_window, 'marker_panel'):
            self.parent_window.marker_panel.refresh_waterfall_ui()
        # Sync sidebar checkbox
        if hasattr(self.parent_window, 'sidebar') and hasattr(self.parent_window.sidebar, 'update_waterfall_checkbox'):
            self.parent_window.sidebar.update_waterfall_checkbox()

    # ---- Level / Gradient ----

    def on_levels_changed(self):
        low, high = self.level_region.getRegion()
        self.img.setLevels([low, high])
        if hasattr(self, 'colorbar_axis'):
            self.colorbar_axis.setRange(low, high)
        if hasattr(self.parent_window, 'multi_row_view') and hasattr(self.parent_window, 'spectrogram_stack'):
            if self.parent_window.spectrogram_stack.currentIndex() == 1:
                self.parent_window.multi_row_view.apply_levels_and_colormap()

    def on_gradient_changed(self):
        # Simply apply the current state of the gradient editor to the image
        self.img.setColorMap(self.gradient.colorMap())
        if hasattr(self.parent_window, 'multi_row_view') and hasattr(self.parent_window, 'spectrogram_stack'):
            if self.parent_window.spectrogram_stack.currentIndex() == 1:
                self.parent_window.multi_row_view.apply_levels_and_colormap()

    def apply_colormap(self, cmap_name, reversed_mode):
        """Apply a named colormap to the gradient editor and image."""
        self._cmap_reversed = reversed_mode
        if not cmap_name:
            cmap_name = "turbo"
            
        try:
            self.gradient.loadPreset(cmap_name)
        except Exception:
            self.gradient.loadPreset("turbo")
            
        self._current_cmap = self.gradient.colorMap()
        
        display_cmap = copy.deepcopy(self._current_cmap)
        if self._cmap_reversed:
            display_cmap.reverse()
        self.gradient.setColorMap(display_cmap)
        self.img.setColorMap(display_cmap)
        if hasattr(self.parent_window, 'multi_row_view') and hasattr(self.parent_window, 'spectrogram_stack'):
            if self.parent_window.spectrogram_stack.currentIndex() == 1:
                self.parent_window.multi_row_view.apply_levels_and_colormap()

    def custom_gradient_menu(self, ev):
        if ev.button() != Qt.MouseButton.RightButton:
            return
            
        if ColorMapMenu is None:
            print("Warning: pyqtgraph.widgets.ColorMapMenu not found. Please upgrade pyqtgraph to >= 0.13.0")
            return

        presets = [(name, 'preset-gradient') for name in Gradients.keys()]
        menu = ColorMapMenu(userList=presets, showColorMapSubMenus=False, showGradientSubMenu=False)
        
        for action in menu.actions():
            if action.text() == "None":
                menu.removeAction(action)
                break
                
        menu.addSeparator()
        reverse_act = QAction("Reverse Colormap", menu)
        reverse_act.setCheckable(True)
        reverse_act.setChecked(self._cmap_reversed)
        menu.addAction(reverse_act)

        def handle_cmap_triggered(cmap):
            self._current_cmap = cmap
            display_cmap = copy.deepcopy(cmap)
            if self._cmap_reversed:
                display_cmap.reverse()
            self.gradient.setColorMap(display_cmap)
            
        def toggle_reverse(checked):
            self._cmap_reversed = checked
            if hasattr(self, '_current_cmap'):
                handle_cmap_triggered(self._current_cmap)
                
        reverse_act.toggled.connect(toggle_reverse)
        menu.sigColorMapTriggered.connect(handle_cmap_triggered)
        
        menu.exec(ev.screenPos().toPoint())
        ev.accept()

    def keyPressEvent(self, ev):
        # Defer to SpectrogramWindow.keyPressEvent via normal Qt event propagation
        # so shortcuts, modifier-aware keybinds, and Space/Ctrl mode stacks run once.
        super().keyPressEvent(ev)

    def keyReleaseEvent(self, ev):
        # Defer to SpectrogramWindow.keyReleaseEvent via normal Qt event propagation.
        super().keyReleaseEvent(ev)

    # ---- Lazy render helpers ----

    def _on_range_changed_lazy(self):
        """Forward viewport changes to the data handler for lazy re-rendering."""
        if hasattr(self.parent_window, 'on_viewport_changed'):
            self.parent_window.on_viewport_changed()

    def get_pixel_width(self):
        """Return the current plot pixel size along the *time* axis (integer).

        In standard mode (X=time) this is the ViewBox width in pixels.
        In waterfall mode (Y=time) this is the ViewBox height in pixels.
        Used by ViewportAwareReader to compute how many FFT rows are needed.
        """
        try:
            rect = self.view_box.screenGeometry()
            if rect:
                if self.is_waterfall:
                    dim = rect.height()
                else:
                    dim = rect.width()
                if dim > 0:
                    return int(dim)
        except Exception:
            pass
        # Fallback
        if self.is_waterfall:
            return max(1, self.glw_plot.height())
        return max(1, self.glw_plot.width())

    # ---- Image display helpers ----

    def _compute_auto_levels(self, spectrogram):
        """Compute sensible (min_v, max_v) in dB/Hz from spectrogram data."""
        finite_mask = np.isfinite(spectrogram)
        if np.any(finite_mask):
            max_all = float(np.max(spectrogram[finite_mask]))
            # Exclude digital-zero epsilon floor (which sits >200 dB below raw 1.0)
            valid_data = spectrogram[finite_mask & (spectrogram > max_all - 180.0)]
        else:
            valid_data = np.array([], dtype=np.float32)

        if len(valid_data) > 0:
            max_v = float(np.max(valid_data))
            p5 = float(np.percentile(valid_data, 5))
            if max_v - p5 < 20.0:
                min_v = max_v - 80.0
            else:
                min_v = p5
            min_v = max(min_v, max_v - 120.0)
        else:
            max_v = 0.0
            min_v = -100.0
        return min_v, max_v

    def _set_image_and_rect(self, spectrogram, fc, rate, t_start, t_end, levels):
        """Place the image on the plot in either standard or waterfall orientation.

        spectrogram shape is always (N_freq, N_time).
        Standard  → image as-is,   rect = (t_start, f_min, duration, bandwidth)
        Waterfall → transposed,     rect = (f_min, t_start, bandwidth, duration)
        """
        f_min = fc - rate / 2
        duration = t_end - t_start

        if self.is_waterfall:
            # Transpose: rows become columns; the image will be (N_time, N_freq)
            display_data = np.ascontiguousarray(spectrogram.T)
            self.img.setImage(display_data, autoLevels=False, levels=levels,
                              autoDownsample=True)
            # rect: (x_left, y_bottom, width_x, height_y) = (f_min, t_start, bw, duration)
            self.img.setRect(QRectF(f_min, t_start, rate, duration))
        else:
            self.img.setImage(spectrogram, autoLevels=False, levels=levels,
                              autoDownsample=True)
            self.img.setRect(QRectF(t_start, f_min, duration, rate))

    def _update_spectrum_envelope(self, spectrogram, fc, rate, min_v, max_v, auto_range):
        """Refresh the right-side spectrum envelope panel.

        The envelope always shows Frequency on its X axis and dB/Hz on its Y axis,
        regardless of the main plot orientation.
        """
        # full_spectrogram shape: (Freq, Time) — statistics across Time (axis 1)
        min_env = np.min(spectrogram, axis=1)
        max_env = np.max(spectrogram, axis=1)
        freqs = np.linspace(fc - rate / 2, fc + rate / 2, len(min_env))

        self.min_env_curve.setData(freqs, min_env)
        self.max_env_curve.setData(freqs, max_env)
        self.spectrum_plot.setXRange(fc - rate / 2, fc + rate / 2, padding=0)

        if auto_range:
            pad = max((max_v - min_v) * 0.1, 1.0)
            self.spectrum_plot.setYRange(min_v, max_v, padding=0.1)
            self.level_region.setBounds([min_v - pad, max_v + pad])
        else:
            cur_low, cur_high = self.level_region.getRegion()
            env_lo = min(min_v, cur_low)
            env_hi = max(max_v, cur_high)
            pad = max((env_hi - env_lo) * 0.1, 1.0)
            self.spectrum_plot.setYRange(env_lo, env_hi, padding=0.1)
            self.level_region.setBounds([env_lo - pad, env_hi + pad])

    def shift_level_scale(self, delta_db: float):
        """Shift level_region, spectrum_plot Y-axis, envelope curves, and colorbar by delta_db."""
        if not delta_db or not np.isfinite(delta_db):
            return
        low, high = self.level_region.getRegion()
        new_low = low + delta_db
        new_high = high + delta_db

        # Shift existing envelope curves so the visual reference moves with level_region
        for curve in (self.min_env_curve, self.max_env_curve):
            x_d, y_d = curve.getData()
            if x_d is not None and y_d is not None and len(y_d) > 0:
                curve.setData(x_d, np.asarray(y_d, dtype=np.float64) + delta_db)

        # Shift level_region bounds and spectrum_plot Y-range so handles never move off-screen
        new_bounds = None
        if hasattr(self.level_region, 'lines') and len(self.level_region.lines) > 0:
            bounds = self.level_region.lines[0].bounds()
            if bounds and bounds[0] is not None and bounds[1] is not None:
                new_bounds = [bounds[0] + delta_db, bounds[1] + delta_db]
                self.level_region.setBounds(new_bounds)

        yr = self.spectrum_plot.viewRange()[1]
        y0 = min(yr[0] + delta_db, new_low)
        y1 = max(yr[1] + delta_db, new_high)
        if new_bounds is not None:
            y0 = min(y0, new_bounds[0])
            y1 = max(y1, new_bounds[1])
        self.spectrum_plot.setYRange(y0, y1, padding=0)
        self.level_region.setRegion([new_low, new_high])
        if hasattr(self, 'colorbar_axis'):
            self.colorbar_axis.setRange(new_low, new_high)

    # ---- Public update methods ----

    def update_lazy_tile(self, spectrogram, fc, rate, t_start, t_end,
                         auto_range=False):
        """
        Like update_spectrogram() but positions the image at [t_start, t_end]
        instead of always starting at 0.  Used by the lazy renderer.
        """
        duration = t_end - t_start
        if duration <= 0:
            return

        if hasattr(self, '_empty_text_item'):
            self._empty_text_item.setVisible(False)
        min_v, max_v = self._compute_auto_levels(spectrogram)

        if not auto_range:
            levels = self.img.levels if self.img.levels is not None else [min_v, max_v]
        else:
            levels = [min_v, max_v]
            pad = max((max_v - min_v) * 0.1, 1.0)
            self.level_region.setBounds([min_v - pad, max_v + pad])
            self.level_region.setRegion([min_v, max_v])

        if hasattr(self, 'colorbar_axis') and levels is not None:
            self.colorbar_axis.setRange(float(levels[0]), float(levels[1]))

        # Cache for orientation re-renders
        self._last_spectrogram = spectrogram
        self._last_fc = fc
        self._last_rate = rate
        self._last_t_start = t_start
        self._last_t_end = t_end

        self.view_box.setLimits(xMin=None, xMax=None, yMin=None, yMax=None)
        self._set_image_and_rect(spectrogram, fc, rate, t_start, t_end, levels)

        if auto_range:
            # Use the full file extent set by display_lazy_tile before calling us
            t0, t1 = self.full_t_range
            f0, f1 = self.full_f_range
            if t1 > t0 and f1 > f0:
                if self.is_waterfall:
                    self.plot_item.setXRange(f0, f1, padding=0)
                    self.plot_item.setYRange(t0, t1, padding=0)
                else:
                    self.plot_item.setXRange(t0, t1, padding=0)
                    self.plot_item.setYRange(f0, f1, padding=0)
            else:
                self.plot_item.autoRange()
        self.update_view_limits()

        self._update_spectrum_envelope(spectrogram, fc, rate, min_v, max_v, auto_range)

    def update_spectrogram(self, full_spectrogram, fc, rate, t_start, t_end=None, auto_range=True, total_duration=None):
        if t_end is None:
            t_end = t_start
            t_start = 0.0
        if hasattr(self, '_empty_text_item'):
            self._empty_text_item.setVisible(False)
        min_v, max_v = self._compute_auto_levels(full_spectrogram)
        
        # Current levels
        if not auto_range:
            levels = self.img.levels if self.img.levels is not None else [min_v, max_v]
        else:
            levels = [min_v, max_v]
            pad = max((max_v - min_v) * 0.1, 1.0)
            self.level_region.setBounds([min_v - pad, max_v + pad])
            self.level_region.setRegion([min_v, max_v])

        if hasattr(self, 'colorbar_axis') and levels is not None:
            self.colorbar_axis.setRange(float(levels[0]), float(levels[1]))

        # Cache for orientation re-renders
        self._last_spectrogram = full_spectrogram
        self._last_fc = fc
        self._last_rate = rate
        self._last_t_start = t_start
        self._last_t_end = t_end

        self.view_box.setLimits(xMin=None, xMax=None, yMin=None, yMax=None)
        self._set_image_and_rect(full_spectrogram, fc, rate, t_start, t_end, levels)

        parent_dur = getattr(self.parent_window, 'time_duration', 0.0) if self.parent_window is not None else 0.0
        if total_duration is not None and total_duration > 0:
            full_t_end = max(float(total_duration), float(t_end))
        elif parent_dur and parent_dur > 0:
            full_t_end = max(float(parent_dur), float(t_end))
        else:
            full_t_end = float(t_end)
        self.full_t_range = (0.0, full_t_end)
        self.full_f_range = (fc - rate/2, fc + rate/2)
        
        if auto_range:
            t0, t1 = self.full_t_range
            f0, f1 = self.full_f_range
            if t1 > t0 and f1 > f0:
                if self.is_waterfall:
                    self.plot_item.setXRange(f0, f1, padding=0)
                    self.plot_item.setYRange(t0, t1, padding=0)
                else:
                    self.plot_item.setXRange(t0, t1, padding=0)
                    self.plot_item.setYRange(f0, f1, padding=0)
            else:
                self.plot_item.autoRange()
        self.update_view_limits()

        self._update_spectrum_envelope(full_spectrogram, fc, rate, min_v, max_v, auto_range)

    # ---- Scrollbars ----

    def update_scrollbars(self):
        if self._block_signals: return
        if (
            self.parent_window is not None
            and hasattr(self.parent_window, 'spectrogram_stack')
            and self.parent_window.spectrogram_stack.currentIndex() == 1
        ):
            self.x_scroll.hide()
            self.y_scroll.hide()
            return
        self._block_signals = True
        
        xr, yr = self.view_box.viewRange()
        waterfall = self.is_waterfall

        # In waterfall mode: X = freq, Y = time
        # In standard mode:  X = time, Y = freq
        if waterfall:
            t_visible_range = yr   # time is on Y
            f_visible_range = xr   # freq is on X
        else:
            t_visible_range = xr   # time is on X
            f_visible_range = yr   # freq is on Y

        t_total = self.full_t_range[1] - self.full_t_range[0]
        if t_total > 0:
            visible_ratio_t = (t_visible_range[1] - t_visible_range[0]) / t_total
            if visible_ratio_t < 0.999:
                self.x_scroll.show() if not waterfall else self.y_scroll.show()
                page_step = max(1, min(1000, int(visible_ratio_t * 1000)))
                scroll = self.x_scroll if not waterfall else self.y_scroll
                scroll.setRange(0, max(0, 1000 - page_step))
                scroll.setPageStep(page_step)
                pos = (t_visible_range[0] - self.full_t_range[0]) / t_total * 1000
                scroll.setValue(int(np.clip(pos, 0, max(0, 1000 - page_step))))
            else:
                if waterfall:
                    self.y_scroll.hide()
                else:
                    self.x_scroll.hide()

        f_total = self.full_f_range[1] - self.full_f_range[0]
        if f_total > 0:
            visible_ratio_f = (f_visible_range[1] - f_visible_range[0]) / f_total
            if visible_ratio_f < 0.999:
                scroll = self.y_scroll if not waterfall else self.x_scroll
                scroll.show()
                page_step = max(1, min(1000, int(visible_ratio_f * 1000)))
                scroll.setRange(0, max(0, 1000 - page_step))
                scroll.setPageStep(page_step)

                if not waterfall:
                    # Standard: Y scroll, 0 = top = f_max (inverted)
                    pos_from_bottom = (f_visible_range[0] - self.full_f_range[0]) / f_total * 1000
                    inv_pos = 1000 - page_step - int(pos_from_bottom)
                    scroll.setValue(int(np.clip(inv_pos, 0, max(0, 1000 - page_step))))
                else:
                    # Waterfall: X scroll tracks freq which is on X
                    pos = (f_visible_range[0] - self.full_f_range[0]) / f_total * 1000
                    scroll.setValue(int(np.clip(pos, 0, max(0, 1000 - page_step))))
            else:
                if waterfall:
                    self.x_scroll.hide()
                else:
                    self.y_scroll.hide()
                    
        self._block_signals = False

    def scroll_view(self):
        if self._block_signals: return
        self._block_signals = True
        
        waterfall = self.is_waterfall
        xr, yr = self.view_box.viewRange()

        if waterfall:
            # X = freq (x_scroll), Y = time (y_scroll)
            # Y axis is inverted so scrollbar 0 = top = t_min
            val_f = self.x_scroll.value()
            val_t = self.y_scroll.value()

            f_total = self.full_f_range[1] - self.full_f_range[0]
            t_total = self.full_t_range[1] - self.full_t_range[0]
            f_width = xr[1] - xr[0]
            t_height = yr[1] - yr[0]

            new_f_left = self.full_f_range[0] + (val_f / 1000.0) * f_total
            new_t_bottom = self.full_t_range[0] + (val_t / 1000.0) * t_total

            if self.x_scroll.isVisible():
                self.plot_item.setXRange(new_f_left, new_f_left + f_width, padding=0)
            if self.y_scroll.isVisible():
                self.plot_item.setYRange(new_t_bottom, new_t_bottom + t_height, padding=0)
        else:
            # X = time (x_scroll), Y = freq (y_scroll, inverted)
            val_x = self.x_scroll.value()
            val_y = self.y_scroll.value()  # 0 = top

            t_total = self.full_t_range[1] - self.full_t_range[0]
            f_total = self.full_f_range[1] - self.full_f_range[0]
            width = xr[1] - xr[0]
            height = yr[1] - yr[0]

            new_left = self.full_t_range[0] + (val_x / 1000.0) * t_total

            inv_val_y = 1000 - self.y_scroll.pageStep() - val_y
            new_bottom = self.full_f_range[0] + (inv_val_y / 1000.0) * f_total

            if self.x_scroll.isVisible():
                self.plot_item.setXRange(new_left, new_left + width, padding=0)
            if self.y_scroll.isVisible():
                self.plot_item.setYRange(new_bottom, new_bottom + height, padding=0)
            
        self._block_signals = False
        
    def refresh_theme(self):
        theme = self.parent_window.settings_mgr.get("ui/theme", "Dark")
        p = get_palette(theme)
        
        self.setStyleSheet(f"background-color: {p.bg_main};")
        self.glw_plot.setBackground(p.plot_bg)
        self.glw_hist.setBackground(p.plot_bg)
        
        # Update colormap from settings
        self.apply_colormap(
            self.parent_window.settings_mgr.get("ui/colormap", "turbo"),
            bool(self.parent_window.settings_mgr.get("ui/colormap_reversed", False))
        )
        
        # Axis labels and orientation
        self._apply_axis_labels()
        # Ensure Y-axis inversion matches the current mode (important on startup)
        self.view_box.invertY(self.is_waterfall)
        self.view_box.refresh_theme()
        
        # Update spectrum plot lines
        if hasattr(self, 'min_env_curve'):
            self.min_env_curve.setPen(pg.mkPen(p.text_dim, width=1))
            self.max_env_curve.setPen(pg.mkPen(p.accent, width=1.5))
            
            # Update level region
            for line in self.level_region.lines:
                line.setPen(pg.mkPen(p.text_header, style=Qt.PenStyle.DashLine, width=1.5))
                line.setHoverPen(pg.mkPen(p.accent, width=2))
            
            # Update spectrum plot grid and axes
            from PyQt6.QtGui import QFont
            font = QFont()
            font.setPointSize(int(self.parent_window.settings_mgr.get("ui/axis_font_size", 10)))
            
            grid_enabled = bool(self.parent_window.settings_mgr.get("ui/grid_enabled", True))
            grid_alpha = int(self.parent_window.settings_mgr.get("ui/grid_alpha", 30)) / 100.0
            
            self.spectrum_plot.getAxis('left').setTickFont(font)
            self.spectrum_plot.getAxis('bottom').setTickFont(font)
            self.spectrum_plot.showGrid(x=grid_enabled, y=grid_enabled, alpha=grid_alpha)
            
            self.spectrum_plot.getAxis('left').setPen(p.text_dim)
            self.spectrum_plot.getAxis('bottom').setPen(p.text_dim)

            if hasattr(self, 'colorbar_axis'):
                self.colorbar_axis.setTickFont(font)
                self.colorbar_axis.setPen(p.text_dim)
                self.colorbar_axis.setTextPen(p.text_dim)
                self.colorbar_axis.setLabel('dB/Hz', color=p.text_dim, **{'font-size': f'{font.pointSize()}pt'})
            
            # Update main plot axes
            self.plot_item.getAxis('left').setTickFont(font)
            self.plot_item.getAxis('bottom').setTickFont(font)
            self.plot_item.showGrid(x=grid_enabled, y=grid_enabled, alpha=grid_alpha)
            
            self.plot_item.getAxis('left').setPen(p.text_dim)
            self.plot_item.getAxis('bottom').setPen(p.text_dim)
            
        # Update scrollbars
        sb_style = get_scrollbar_stylesheet(p)
        self.x_scroll.setStyleSheet(sb_style)
        self.y_scroll.setStyleSheet(sb_style)

        if hasattr(self, '_empty_text_item'):
            self._empty_text_item.fill = pg.mkBrush(p.bg_widget)
            self._empty_text_item.border = pg.mkPen(p.border, width=1)
            self._empty_text_item.setHtml(
                f"<div style='text-align:center; padding:10px 16px; font-family:Segoe UI, sans-serif;'>"
                f"<div style='font-size:15px; font-weight:bold; color:{p.text_header}; margin-bottom:4px;'>"
                f"No IQ File Loaded</div>"
                f"<div style='font-size:11px; color:{p.text_dim};'>"
                f"Drop an IQ, WAV, MAT, or R3F file here &mdash; or press <b style='color:{p.text_main};'>Ctrl+O</b> to open"
                f"</div></div>"
            )
            self._recenter_empty_prompt()

    def _recenter_empty_prompt(self, *_args):
        if not hasattr(self, '_empty_text_item') or not self._empty_text_item.isVisible():
            return
        try:
            vr = self.plot_item.viewRange()
            cx = 0.5 * (vr[0][0] + vr[0][1])
            cy = 0.5 * (vr[1][0] + vr[1][1])
            self._empty_text_item.setPos(cx, cy)
        except Exception:
            pass

    def capture_raw_image(self):
        """Captures only the spectrogram image data as a QImage, matching on-screen orientation and aspect ratio."""
        pix = self.img.getPixmap()
        if pix is None or pix.isNull():
            return QtGui.QImage()
            
        raw_img = pix.toImage()

        # With imageAxisOrder='row-major', QImage pixel y=0 corresponds to array row=0.
        # In Standard mode (invertY=False), row=0 (f_min) renders at the bottom of the screen,
        # so flip vertically to match what the user sees. In Waterfall mode (invertY=True),
        # row=0 (t=0) renders at the top, so no vertical flip is needed.
        flip_x = bool(self.view_box.xInverted())
        flip_y = not bool(self.view_box.yInverted())
        if flip_x or flip_y:
            raw_img = raw_img.mirrored(flip_x, flip_y)
        
        # Get the visual size of the ViewBox (the actual screen area)
        # This determines the aspect ratio the user sees.
        view_size = self.view_box.size()
        w, h = int(view_size.width()), int(view_size.height())
        if w <= 0 or h <= 0:
            return raw_img
        
        # Rescale the raw image to match the visual proportions
        return raw_img.scaled(
            w,
            h,
            Qt.AspectRatioMode.IgnoreAspectRatio, 
            Qt.TransformationMode.SmoothTransformation
        )

    def capture_plot_with_axes(self):
        """Captures the entire plot area including axes and markers."""
        # QWidget.grab() returns a blank image for OpenGL-backed GraphicsLayoutWidgets.
        # Use pyqtgraph's ImageExporter which renders via the scene painter instead.
        from pyqtgraph.exporters import ImageExporter
        exporter = ImageExporter(self.glw_plot.scene())
        # export() with no filename returns a QImage directly
        return exporter.export(toBytes=True)
