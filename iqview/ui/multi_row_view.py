"""Multi-row stacked spectrogram view for periodic signal analysis."""
import numpy as np
import pyqtgraph as pg
from PyQt6 import QtGui
from PyQt6.QtCore import Qt, QRectF
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QScrollArea, QLabel,
                              QSizePolicy)
from .widgets import PeakImageItem


class MultiRowSpectrogramView(QWidget):
    """Displays N spectrogram rows stacked vertically, each showing a
    different time segment of the same IQ file.

    Design notes
    ------------
    * Frequency axis zoom is **synchronized** across all rows (same absolute
      Hz range for all rows) via a ``sigRangeChanged`` handler with a
      ``_syncing`` boolean guard to prevent recursive feedback loops.
    * Time axis is **not** synchronized — each row covers its own absolute
      time segment, so time zoom is per-row.
    * pyqtgraph widgets do NOT inherit Qt stylesheets.  All theming is done
      via explicit pyqtgraph API calls (``setBackground``, ``setPen``, etc.)
      inside ``refresh_theme()``.
    """

    def __init__(self, parent_window):
        super().__init__()
        self.parent_window = parent_window
        # Pool of row dicts: {widget, plot, img, label, t_start, t_end, marker_items}
        self.rows = []
        # Guard that prevents recursive sigRangeChanged loops during freq sync
        self._syncing = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._outer_layout = outer

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self._scroll)

        self._inner = QWidget()
        self._inner_layout = QVBoxLayout(self._inner)
        self._inner_layout.setContentsMargins(0, 2, 0, 2)
        self._inner_layout.setSpacing(2)
        self._scroll.setWidget(self._inner)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _palette(self):
        """Return the current theme Palette object."""
        theme = self.parent_window.settings_mgr.get("ui/theme", "Dark")
        from .themes import get_palette
        return get_palette(theme)

    def _make_range_handler(self, row_idx):
        """Return a slot that syncs the freq axis when row *row_idx* changes."""
        def _handler(*args):
            self._on_row_range_changed(row_idx)
        return _handler

    def get_viewbox_for_scene_pos(self, scene_pos):
        """Return (viewbox, row_idx) for the row whose scene contains *scene_pos*.

        Used by place_marker() to identify which row was clicked.
        Returns (None, -1) if no row matches.
        """
        for i, row in enumerate(self.rows):
            if row['plot'].sceneBoundingRect().contains(scene_pos):
                return row['plot'].vb, i
        return None, -1

    # ------------------------------------------------------------------
    # Row widget pool
    # ------------------------------------------------------------------

    def _ensure_rows(self, n):
        """Grow or shrink the pool so exactly *n* row widgets exist."""
        p = self._palette()
        from .widgets import CustomViewBox

        while len(self.rows) < n:
            idx = len(self.rows)

            # -- Row title label --
            label = QLabel()
            label.setFixedHeight(20)
            border_top = f"border-top: 1px solid {p.border};" if idx > 0 else "border-top: none;"
            label.setStyleSheet(
                f"color: {p.text_dim}; font-size: 10px; font-weight: bold; "
                f"background-color: {p.plot_bg}; {border_top} padding: 2px 6px 0px 50px;"
            )

            # -- PlotWidget with CustomViewBox so all interactions match the main view --
            vb = CustomViewBox(ui_controller=self.parent_window)
            pw = pg.PlotWidget(viewBox=vb)
            pw.setBackground(p.plot_bg)   # explicit theme — CSS doesn't reach pyqtgraph
            pw.setMenuEnabled(False)       # CustomViewBox provides its own right-click menu
            pw.hideButtons()
            # Enable right-click drag scaling and middle-click drag panning; CustomViewBox intercepts LeftButton
            pw.setMouseEnabled(x=True, y=True)
            pi = pw.getPlotItem()
            pi.setContentsMargins(0, 0, 0, 0)
            pi.getViewBox().setDefaultPadding(0)
            pi.showGrid(x=False, y=False)

            # Axis pen / text pen (pyqtgraph API — CSS doesn't work here)
            for ax_name in ('left', 'bottom'):
                ax = pi.getAxis(ax_name)
                ax.setPen(p.text_dim)
                ax.setTextPen(p.text_dim)

            pi.setLabel('bottom', "Time",      units='s')
            pi.setLabel('left',   "Frequency", units='Hz')

            img = PeakImageItem(axisOrder='row-major')
            img.setZValue(-100)
            pw.addItem(img)

            pw.setMinimumHeight(100)
            pw.setSizePolicy(QSizePolicy.Policy.Expanding,
                             QSizePolicy.Policy.Expanding)

            self._inner_layout.addWidget(label)
            self._inner_layout.addWidget(pw)

            # Connect freq-range sync — use factory to avoid late-binding
            range_handler = self._make_range_handler(idx)
            pi.getViewBox().sigRangeChanged.connect(range_handler)

            self.rows.append({
                'widget': pw,
                'plot':   pi,
                'img':    img,
                'label':  label,
                't_start': 0.0,
                't_end':   1.0,
                'marker_items': [],
                'overlay_items': [],
                'range_handler': range_handler,
            })

        # Remove excess row widgets (pop from tail)
        while len(self.rows) > n:
            row = self.rows.pop()
            self._clear_row_markers(row)
            self._clear_row_overlays(row)
            handler = row.get('range_handler')
            if handler is not None:
                try:
                    row['plot'].getViewBox().sigRangeChanged.disconnect(handler)
                except (TypeError, RuntimeError):
                    pass
            for w in (row['label'], row['widget']):
                self._inner_layout.removeWidget(w)
                w.hide()
                w.setParent(None)
                w.deleteLater()

    # ------------------------------------------------------------------
    # Zoom controls (delegated from view_controller)
    # ------------------------------------------------------------------

    def reset_zoom(self):
        """Reset multi-row view and sidebar inputs back to full default extent."""
        self._current_rel_time = (0.0, 1.0)
        fc = self.parent_window.fc
        rate = self.parent_window.rate
        f_lo = fc - rate / 2.0
        f_hi = fc + rate / 2.0
        self._current_freq_range = (f_lo, f_hi)

        # Calculate default multi-row sample parameters
        total = self.parent_window.get_total_samples() if hasattr(self.parent_window, 'get_total_samples') else 0
        num_rows = max(1, len(self.rows))
        default_spr = max(1, total // num_rows) if total > 0 else 0
        default_period = default_spr

        self.parent_window._multirow_start_sample   = 0
        self.parent_window._multirow_samples_per_row = default_spr
        self.parent_window._multirow_period         = default_period

        sb = getattr(self.parent_window, 'sidebar', None)
        if sb:
            if hasattr(sb, 'start_sample_edit'):
                sb.start_sample_edit.blockSignals(True)
                sb.start_sample_edit.setText("0")
                sb.start_sample_edit.blockSignals(False)
            if hasattr(sb, 'samples_per_row_edit'):
                sb.samples_per_row_edit.blockSignals(True)
                sb.samples_per_row_edit.setText(str(default_spr))
                sb.samples_per_row_edit.blockSignals(False)
            if hasattr(sb, 'period_edit'):
                sb.period_edit.blockSignals(True)
                sb.period_edit.setText(str(default_period))
                sb.period_edit.blockSignals(False)
            if hasattr(sb, 'freq_min_edit') and hasattr(sb, 'freq_max_edit'):
                sb.freq_min_edit.set_hz(f_lo)
                sb.freq_max_edit.set_hz(f_hi)

        if self.parent_window._has_data():
            self.parent_window.start_processing()
        else:
            self.set_freq_range(f_lo, f_hi)

    def reset_zoom_x(self):
        is_waterfall = self.parent_window.spectrogram_view.is_waterfall
        if is_waterfall:
            # X is freq
            fc = self.parent_window.fc
            rate = self.parent_window.rate
            self.set_freq_range(fc - rate / 2.0, fc + rate / 2.0)
        else:
            # X is time — reset each row's visible time span without cascading sync loops
            self._syncing = True
            try:
                for row in self.rows:
                    t0 = row.get('t_vis_start', row['t_start'])
                    t1 = row.get('t_vis_end', row['t_end'])
                    row['plot'].setXRange(t0, t1, padding=0)
                self._current_rel_time = (0.0, 1.0)
            finally:
                self._syncing = False
            self._update_sidebar_inputs()

    def reset_zoom_y(self):
        is_waterfall = self.parent_window.spectrogram_view.is_waterfall
        if is_waterfall:
            # Y is time — reset each row's visible time span without cascading sync loops
            self._syncing = True
            try:
                for row in self.rows:
                    t0 = row.get('t_vis_start', row['t_start'])
                    t1 = row.get('t_vis_end', row['t_end'])
                    row['plot'].setYRange(t0, t1, padding=0)
                self._current_rel_time = (0.0, 1.0)
            finally:
                self._syncing = False
            self._update_sidebar_inputs()
        else:
            # Y is freq
            fc = self.parent_window.fc
            rate = self.parent_window.rate
            self.set_freq_range(fc - rate / 2.0, fc + rate / 2.0)

    def handle_zoom_rectangle(self, rect, zoom_type='BOTH', source_vb=None):
        """Handle rubberband zoom box on multi-row view."""
        is_waterfall = self.parent_window.spectrogram_view.is_waterfall

        # Determine frequency and time components of rect
        if is_waterfall:
            # X = freq, Y = time
            f_lo, f_hi = min(rect.left(), rect.right()), max(rect.left(), rect.right())
            t_lo, t_hi = min(rect.top(), rect.bottom()), max(rect.top(), rect.bottom())
            zoom_freq = (zoom_type in ['BOTH', 'X_ONLY']) and (abs(f_hi - f_lo) > 0)
            zoom_time = (zoom_type in ['BOTH', 'Y_ONLY']) and (abs(t_hi - t_lo) > 0)
        else:
            # X = time, Y = freq
            t_lo, t_hi = min(rect.left(), rect.right()), max(rect.left(), rect.right())
            f_lo, f_hi = min(rect.top(), rect.bottom()), max(rect.top(), rect.bottom())
            zoom_freq = (zoom_type in ['BOTH', 'Y_ONLY']) and (abs(f_hi - f_lo) > 0)
            zoom_time = (zoom_type in ['BOTH', 'X_ONLY']) and (abs(t_hi - t_lo) > 0)

        if zoom_freq:
            self.set_freq_range(f_lo, f_hi)

        if zoom_time and source_vb:
            if is_waterfall:
                source_vb.setYRange(t_lo, t_hi, padding=0)
            else:
                source_vb.setXRange(t_lo, t_hi, padding=0)

    def fit_to_markers(self, active_markers):
        """Zoom to fit the given pair of active markers."""
        if len(active_markers) != 2:
            return

        v1, v2 = active_markers[0].value(), active_markers[1].value()
        v_min, v_max = min(v1, v2), max(v1, v2)
        if v_min == v_max:
            return

        is_freq = (self.parent_window.interaction_mode in ['FREQ', 'FREQ_ENDLESS'])
        if is_freq:
            self.set_freq_range(v_min, v_max)
        else:
            is_waterfall = self.parent_window.spectrogram_view.is_waterfall
            self._syncing = True
            try:
                for row in self.rows:
                    # Clamp to row's visible time segment (not the 300% overlapping buffer)
                    t_s = row.get('t_vis_start', row['t_start'])
                    t_e = row.get('t_vis_end', row['t_end'])
                    t_lo = max(v_min, t_s)
                    t_hi = min(v_max, t_e)
                    if t_hi > t_lo:
                        if is_waterfall:
                            row['plot'].setYRange(t_lo, t_hi, padding=0)
                        else:
                            row['plot'].setXRange(t_lo, t_hi, padding=0)
            finally:
                self._syncing = False
            self._update_sidebar_inputs()

    # ------------------------------------------------------------------
    # Marker synchronization across all rows
    # ------------------------------------------------------------------

    def _clear_row_markers(self, row):
        """Remove all synced InfiniteLines from *row*."""
        for item in row.get('marker_items', []):
            try:
                row['plot'].removeItem(item)
            except Exception:
                pass
        row['marker_items'] = []

    def sync_markers(self, markers_time, markers_freq, is_waterfall, theme, settings_mgr, grid_time=None, grid_freq=None, filter_bounds=None, filter_line_pos=None):
        """Re-render all time, frequency, grid markers, and filter region/bound markers across all rows."""
        style_map = {
            "SolidLine": Qt.PenStyle.SolidLine,
            "DashLine": Qt.PenStyle.DashLine,
            "DotLine": Qt.PenStyle.DotLine,
            "DashDotLine": Qt.PenStyle.DashDotLine
        }
        t_color = settings_mgr.get(f"ui/{theme}/time_marker_color")
        t_style = style_map.get(str(settings_mgr.get(f"ui/{theme}/time_marker_style")), Qt.PenStyle.DashLine)
        t_angle = 0 if is_waterfall else 90

        f_color = settings_mgr.get(f"ui/{theme}/freq_marker_color")
        f_style = style_map.get(str(settings_mgr.get(f"ui/{theme}/freq_marker_style")), Qt.PenStyle.DashLine)
        f_angle = 90 if is_waterfall else 0

        t_pen = pg.mkPen(t_color, width=2.5, style=t_style)
        f_pen = pg.mkPen(f_color, width=2.5, style=f_style)

        # Grid line styling
        g_color = settings_mgr.get(f"ui/{theme}/marker_grid_color", "#c8c8ff")
        g_style_name = settings_mgr.get(f"ui/{theme}/marker_grid_style", "SolidLine")
        g_style = style_map.get(str(g_style_name), Qt.PenStyle.SolidLine)
        g_alpha = int(settings_mgr.get("ui/marker_grid_alpha", 50))
        g_width = int(settings_mgr.get("ui/marker_grid_width", 1))

        qg_color = pg.mkColor(g_color)
        qg_color.setAlphaF(max(0.0, min(1.0, g_alpha / 100.0)))
        g_pen = pg.mkPen(qg_color, width=g_width, style=g_style)

        filter_pen = pg.mkPen('#ff6400', width=2, style=Qt.PenStyle.DashLine)

        grid_time = grid_time or []
        grid_freq = grid_freq or []

        for row in self.rows:
            self._clear_row_markers(row)
            items = []

            # 1. Frequency markers — appear on ALL rows at position F
            for m in markers_freq:
                f_val = m.value()
                line = pg.InfiniteLine(pos=f_val, angle=f_angle, movable=False, pen=f_pen)
                line.setZValue(10)
                row['plot'].addItem(line, ignoreBounds=True)
                items.append(line)

            # 2. Time markers — appear on row IF time T is inside [row['t_start'], row['t_end']]
            for m in markers_time:
                t_val = m.value()
                if row['t_start'] <= t_val <= row['t_end']:
                    line = pg.InfiniteLine(pos=t_val, angle=t_angle, movable=False, pen=t_pen)
                    line.setZValue(10)
                    row['plot'].addItem(line, ignoreBounds=True)
                    items.append(line)

            # 3. Frequency Grid lines (Shadow Markers) — appear on ALL rows
            for gl in grid_freq:
                f_val = gl.value()
                line = pg.InfiniteLine(pos=f_val, angle=f_angle, movable=False, pen=g_pen)
                line.setZValue(5)
                row['plot'].addItem(line, ignoreBounds=True)
                items.append(line)

            # 4. Time Grid lines (Shadow Markers) — appear on row IF time T is inside [row['t_start'], row['t_end']]
            for gl in grid_time:
                t_val = gl.value()
                if row['t_start'] <= t_val <= row['t_end']:
                    line = pg.InfiniteLine(pos=t_val, angle=t_angle, movable=False, pen=g_pen)
                    line.setZValue(5)
                    row['plot'].addItem(line, ignoreBounds=True)
                    items.append(line)

            # 5. Filter preview line (1 bound marker placed) — appear on ALL rows
            if filter_line_pos is not None:
                line = pg.InfiniteLine(pos=filter_line_pos, angle=f_angle, movable=False, pen=filter_pen)
                line.setZValue(9)
                row['plot'].addItem(line, ignoreBounds=True)
                items.append(line)

            # 6. Filter region and bound markers (2 bound markers placed) — appear on ALL rows
            if filter_bounds is not None and len(filter_bounds) == 2:
                f1, f2 = filter_bounds[0], filter_bounds[1]
                region = pg.LinearRegionItem(
                    values=[f1, f2],
                    orientation=(0 if is_waterfall else 1),
                    brush=pg.mkBrush(255, 100, 0, 40),
                    pen=pg.mkPen('#ff6400', width=2),
                    movable=False
                )
                region.setZValue(9)
                row['plot'].addItem(region)
                items.append(region)

            row['marker_items'] = items

    def _clear_row_overlays(self, row):
        """Remove all synced overlay items from *row*."""
        for item in row.get('overlay_items', []):
            try:
                if hasattr(item, 'detach_from_plot'):
                    item.detach_from_plot()
                row['plot'].removeItem(item)
            except Exception:
                pass
        row['overlay_items'] = []

    def sync_overlays(self, overlays, is_waterfall):
        """Re-render all overlays across all rows."""
        from .overlay import OverlayItem, OverlayShape, _BORDER_STYLE_MAP

        selected_id = getattr(self.parent_window, 'selected_overlay_id', None)
        label_opts = {
            'position': 0.1,
            'color': '#f5f7fa',
            'fill': pg.mkBrush(18, 18, 22, 200),
            'anchors': [(0, 0), (0, 0)],
        }

        for row in self.rows:
            self._clear_row_overlays(row)
            items = []
            t_s, t_e = row['t_start'], row['t_end']

            for o in overlays:
                if not getattr(o, 'visible', True):
                    continue

                shape = getattr(o, 'shape', None)
                z_ord = getattr(o, 'z_order', 8)
                bc = getattr(o, 'border_color', None) or o.color
                b_style = _BORDER_STYLE_MAP.get(getattr(o, 'border_style', 'solid'), Qt.PenStyle.SolidLine)
                line_pen = pg.mkPen(bc, width=o.border_width, style=b_style)
                disp_str = getattr(o, 'display_str', '') or ''

                hover_tip = o.get_truncated_hover() if hasattr(o, 'get_truncated_hover') else (getattr(o, 'hover_str', '') or '')

                if shape in [OverlayShape.LINE, "LINE"]:
                    t_val = o.points[0][0] if o.points else (o.center[0] if o.center else 0.0)
                    is_last_row = (row is self.rows[-1])
                    in_row = (t_s <= t_val <= t_e) if is_last_row else (t_s <= t_val < t_e)
                    if in_row:
                        line = pg.InfiniteLine(
                            pos=t_val,
                            angle=(0 if is_waterfall else 90),
                            movable=False,
                            pen=line_pen,
                            label=disp_str or None,
                            labelOpts=label_opts if disp_str else {},
                        )
                        line.setZValue(z_ord)
                        if hover_tip:
                            line.setToolTip(hover_tip)
                        row['plot'].addItem(line, ignoreBounds=True)
                        items.append(line)

                elif shape in [OverlayShape.HLINE, "HLINE"]:
                    f_val = o.points[0][1] if o.points else (o.center[1] if o.center else 0.0)
                    line = pg.InfiniteLine(
                        pos=f_val,
                        angle=(90 if is_waterfall else 0),
                        movable=False,
                        pen=line_pen,
                        label=disp_str or None,
                        labelOpts=label_opts if disp_str else {},
                    )
                    line.setZValue(z_ord)
                    if hover_tip:
                        line.setToolTip(hover_tip)
                    row['plot'].addItem(line, ignoreBounds=True)
                    items.append(line)

                elif shape in [OverlayShape.X_REGION, "X_REGION"]:
                    t_min_o = min(o.points[0][0], o.points[1][0]) if len(o.points) >= 2 else 0.0
                    t_max_o = max(o.points[0][0], o.points[1][0]) if len(o.points) >= 2 else 0.0
                    is_last_row = (row is self.rows[-1])
                    if t_max_o > t_min_o:
                        overlaps = (t_max_o > t_s and t_min_o < t_e)
                    else:
                        overlaps = (t_s <= t_min_o <= t_e) if is_last_row else (t_s <= t_min_o < t_e)
                    if overlaps:
                        c = pg.mkColor(o.color)
                        c.setAlphaF(getattr(o, 'alpha', 0.25))
                        reg = pg.LinearRegionItem(values=[t_min_o, t_max_o], orientation=('horizontal' if is_waterfall else 'vertical'), brush=pg.mkBrush(c), pen=line_pen, movable=False)
                        reg.setZValue(z_ord)
                        if hover_tip:
                            reg.setToolTip(hover_tip)
                        row['plot'].addItem(reg)
                        items.append(reg)

                elif shape in [OverlayShape.Y_REGION, "Y_REGION"]:
                    f_min_o = min(o.points[0][1], o.points[1][1]) if len(o.points) >= 2 else 0.0
                    f_max_o = max(o.points[0][1], o.points[1][1]) if len(o.points) >= 2 else 0.0
                    c = pg.mkColor(o.color)
                    c.setAlphaF(getattr(o, 'alpha', 0.25))
                    reg = pg.LinearRegionItem(values=[f_min_o, f_max_o], orientation=('vertical' if is_waterfall else 'horizontal'), brush=pg.mkBrush(c), pen=line_pen, movable=False)
                    reg.setZValue(z_ord)
                    if hover_tip:
                        reg.setToolTip(hover_tip)
                    row['plot'].addItem(reg)
                    items.append(reg)

                else:
                    t_min_o, t_max_o = -1e9, 1e9
                    if o.points:
                        t_coords = [p[0] for p in o.points]
                        t_min_o, t_max_o = min(t_coords), max(t_coords)
                    elif o.center:
                        t_min_o = t_max_o = o.center[0]

                    is_last_row = (row is self.rows[-1])
                    if t_max_o > t_min_o:
                        overlaps = (t_max_o > t_s and t_min_o < t_e)
                    else:
                        overlaps = (t_s <= t_min_o <= t_e) if is_last_row else (t_s <= t_min_o < t_e)
                    if overlaps:
                        item = OverlayItem(
                            o,
                            waterfall=is_waterfall,
                            on_geometry_changed=getattr(self.parent_window, '_persist_overlay_drag', None),
                            on_selected=getattr(self.parent_window, 'select_overlay', None),
                            on_double_clicked=getattr(self.parent_window, '_on_overlay_item_double_clicked', None),
                        )
                        item._selected = (getattr(o, 'id', None) == selected_id)
                        item.setZValue(z_ord)
                        item.setVisible(getattr(o, 'visible', True))
                        row['plot'].addItem(item)
                        item.attach_to_plot(row['plot'])
                        items.append(item)

            row['overlay_items'] = items

    # ------------------------------------------------------------------
    # Main display update
    # ------------------------------------------------------------------

    def update_spectrograms(self, spectra, fc, rate,
                            read_start_samples, read_spr,
                            vis_start_samples=None, vis_spr=None,
                            window_size=None, step_size=None):
        """Render one spectrogram per row with 300% buffer for seamless dragging."""
        n = len(spectra)
        if n == 0:
            return

        self._ensure_rows(n)

        if vis_start_samples is None:
            vis_start_samples = read_start_samples
        if vis_spr is None:
            vis_spr = read_spr

        f_min = fc - rate / 2.0
        sr    = max(rate, 1.0)

        # Retrieve requested freq min / max from sidebar if custom range is set
        sb = getattr(self.parent_window, 'sidebar', None)
        custom_freq = False
        if sb and hasattr(sb, 'freq_min_edit') and hasattr(sb, 'freq_max_edit'):
            f_lo_req = sb.freq_min_edit.get_hz()
            f_hi_req = sb.freq_max_edit.get_hz()
            if f_lo_req < f_hi_req and (abs(f_lo_req - f_min) > 1.0 or abs(f_hi_req - (f_min + rate)) > 1.0):
                custom_freq = True

        # ---- Levels and colormap from the main spectrogram histogram ----
        sv     = self.parent_window.spectrogram_view
        levels = list(sv.level_region.getRegion())

        # Auto-initialize levels if they are still at default [0.0, 1.0]
        if abs(levels[0]) < 1e-6 and abs(levels[1] - 1.0) < 1e-6:
            valid_chunks = [
                s.ravel()[np.isfinite(s.ravel()) & (s.ravel() > float(np.nanmax(s)) - 180.0)]
                for s in spectra if s is not None and s.size > 0 and np.any(np.isfinite(s))
            ]
            valid_chunks = [c for c in valid_chunks if len(c) > 0]
            if valid_chunks:
                combined = np.concatenate(valid_chunks)
                lo = float(np.percentile(combined, 2))
                hi = float(np.percentile(combined, 98))
                levels = [lo, hi]
                sv.level_region.setRegion([lo, hi])

        if hasattr(sv, 'colorbar_axis') and len(levels) == 2:
            sv.colorbar_axis.setRange(float(levels[0]), float(levels[1]))

        cmap         = sv.gradient.colorMap()
        is_waterfall = sv.is_waterfall

        # Block range-changed callbacks during bulk image update
        self._syncing = True
        try:
            for i, (spec, row) in enumerate(zip(spectra, self.rows)):
                s_read = int(read_start_samples[i]) if i < len(read_start_samples) else 0
                t_read_start  = s_read / sr
                t_read_end    = (s_read + read_spr) / sr
                read_duration = max(t_read_end - t_read_start, 1.0 / sr)

                # Apply DSP window-center coordinate alignment offset (AGENTS.md Section 1.4)
                n_cols = spec.shape[1] if (spec is not None and spec.ndim == 2) else 0
                if window_size is not None and step_size is not None and n_cols > 1:
                    t_img_start  = (s_read + window_size / 2.0 - step_size / 2.0) / sr
                    img_duration = max((n_cols * step_size) / sr, 1.0 / sr)
                else:
                    t_img_start  = t_read_start
                    img_duration = read_duration

                s_vis = int(vis_start_samples[i]) if i < len(vis_start_samples) else s_read
                t_vis_start = s_vis / sr
                t_vis_end   = (s_vis + vis_spr) / sr

                row['t_start']     = t_read_start
                row['t_end']       = t_read_end
                row['t_vis_start'] = t_vis_start
                row['t_vis_end']   = t_vis_end

                # -- Label --
                if n > 1:
                    row['label'].setText(
                        f"Row {i + 1}  │  Samples {s_vis:,} – "
                        f"{s_vis + vis_spr:,}"
                        f"  │  {t_vis_start:.4f}s – {t_vis_end:.4f}s"
                    )
                    row['label'].setVisible(True)
                else:
                    row['label'].setVisible(False)

                # -- Image and axes --
                f_view_lo = f_lo_req if custom_freq else f_min
                f_view_hi = f_hi_req if custom_freq else (f_min + rate)

                vb_curr = row['plot'].getViewBox()
                vb_curr.blockSignals(True)
                try:
                    if is_waterfall:
                        display = np.ascontiguousarray(spec.T)
                        row['img'].setImage(display, autoLevels=False,
                                           levels=levels, autoDownsample=True)
                        row['img'].setRect(QRectF(f_min, t_img_start, rate, img_duration))
                        row['plot'].setLabel('bottom', "Frequency", units='Hz')
                        row['plot'].setLabel('left',   "Time",      units='s')
                        row['plot'].getViewBox().invertY(True)
                        row['plot'].setXRange(f_view_lo, f_view_hi, padding=0)
                        row['plot'].setYRange(t_vis_start, t_vis_end, padding=0)
                    else:
                        row['img'].setImage(spec, autoLevels=False,
                                           levels=levels, autoDownsample=True)
                        row['img'].setRect(QRectF(t_img_start, f_min, img_duration, rate))
                        row['plot'].setLabel('bottom', "Time",      units='s')
                        row['plot'].setLabel('left',   "Frequency", units='Hz')
                        row['plot'].getViewBox().invertY(False)
                        row['plot'].setXRange(t_vis_start, t_vis_end, padding=0)
                        row['plot'].setYRange(f_view_lo, f_view_hi, padding=0)
                finally:
                    vb_curr.blockSignals(False)

                row['img'].setColorMap(cmap)
                row['img'].setLevels(levels)

            self._current_rel_time = (0.0, 1.0)
            self._current_freq_range = (
                (f_lo_req, f_hi_req) if custom_freq else (f_min, f_min + rate)
            )

            # Sync right-side spectrum envelope & level_region Y-axis with Multi-Row data
            if sv is not None and hasattr(sv, '_update_spectrum_envelope'):
                valid_specs = [s for s in spectra if s is not None and s.size > 0]
                if valid_specs:
                    stacked_min = np.min([np.min(s, axis=1) for s in valid_specs], axis=0)
                    stacked_max = np.max([np.max(s, axis=1) for s in valid_specs], axis=0)
                    env_pair = np.stack([stacked_min, stacked_max], axis=1)
                    min_v, max_v = sv._compute_auto_levels(env_pair)
                    sv._update_spectrum_envelope(env_pair, fc, rate, min_v, max_v, auto_range=False)
        finally:
            self._syncing = False

    def apply_levels_and_colormap(self):
        """Copy levels and colormap from the main SpectrogramView to all rows."""
        sv = getattr(self.parent_window, 'spectrogram_view', None)
        if not sv:
            return
        try:
            levels = list(sv.level_region.getRegion())
        except Exception:
            levels = [-100.0, 0.0]
        try:
            cmap = sv.gradient.colorMap()
        except Exception:
            cmap = None

        for row in self.rows:
            if 'img' in row:
                row['img'].setLevels(levels)
                if cmap is not None:
                    row['img'].setColorMap(cmap)

    # ------------------------------------------------------------------
    # Single Source of Truth: Central Axis Update
    # ------------------------------------------------------------------

    def update_all_row_axes(self):
        """Update PlotItem XRange and YRange for all rows based on current state:
        _multirow_start_sample, _multirow_samples_per_row, _multirow_period,
        _current_rel_time, and _current_freq_range."""
        if not self.rows:
            return

        sr = max(getattr(self.parent_window, 'rate', 1.0), 1.0)
        fc = getattr(self.parent_window, 'fc', 0.0)

        start_s = getattr(self.parent_window, '_multirow_start_sample', 0)
        spr     = getattr(self.parent_window, '_multirow_samples_per_row', 0)
        period  = getattr(self.parent_window, '_multirow_period', spr)
        if spr <= 0:
            spr = 100000
        if period <= 0:
            period = spr

        rel_t0, rel_t1 = getattr(self, '_current_rel_time', (0.0, 1.0))
        f_min_default = fc - sr / 2.0
        f_max_default = fc + sr / 2.0
        f_lo, f_hi = getattr(self, '_current_freq_range', (f_min_default, f_max_default))

        is_waterfall = self.parent_window.spectrogram_view.is_waterfall

        self._syncing = True
        try:
            for i, row in enumerate(self.rows):
                row_start_s = start_s + i * period
                row_spr     = spr
                row_t0      = row_start_s / sr
                row_t_dur   = row_spr / sr

                t_vis_0 = row_t0 + rel_t0 * row_t_dur
                t_vis_1 = row_t0 + rel_t1 * row_t_dur

                row['t_vis_start'] = t_vis_0
                row['t_vis_end']   = t_vis_1

                if len(self.rows) > 1:
                    s_vis_0 = int(round(t_vis_0 * sr))
                    s_vis_1 = int(round(t_vis_1 * sr))
                    row['label'].setText(
                        f"Row {i + 1}  │  Samples {s_vis_0:,} – {s_vis_1:,}"
                        f"  │  {t_vis_0:.4f}s – {t_vis_1:.4f}s"
                    )

                if is_waterfall:
                    row['plot'].setXRange(f_lo, f_hi, padding=0)
                    row['plot'].setYRange(t_vis_0, t_vis_1, padding=0)
                else:
                    row['plot'].setXRange(t_vis_0, t_vis_1, padding=0)
                    row['plot'].setYRange(f_lo, f_hi, padding=0)
        finally:
            self._syncing = False

    # ------------------------------------------------------------------
    # Frequency axis synchronization & sidebar feedback
    # ------------------------------------------------------------------

    def _on_row_range_changed(self, source_idx):
        """Sync frequency and time zoom across all rows when one row changes."""
        if self._syncing:
            return
        if source_idx >= len(self.rows):
            return

        s_row = self.rows[source_idx]
        vb = s_row['plot'].getViewBox()
        xr, yr = vb.viewRange()

        is_waterfall = self.parent_window.spectrogram_view.is_waterfall
        freq_range = xr if is_waterfall else yr
        time_range = yr if is_waterfall else xr

        sr = max(getattr(self.parent_window, 'rate', 1.0), 1.0)
        fc = getattr(self.parent_window, 'fc', 0.0)
        f_min_def, f_max_def = fc - sr / 2.0, fc + sr / 2.0
        f_lo = float(np.clip(freq_range[0], f_min_def, f_max_def - 1.0))
        f_hi = float(np.clip(freq_range[1], f_lo + 1.0, f_max_def))

        start_s = getattr(self.parent_window, '_multirow_start_sample', 0)
        spr     = getattr(self.parent_window, '_multirow_samples_per_row', 0)
        period  = getattr(self.parent_window, '_multirow_period', spr)
        if spr <= 0: spr = 100000
        if period <= 0: period = spr

        row_t0    = (start_s + source_idx * period) / sr
        row_t_dur = max(1e-9, spr / sr)

        total_samples = self.parent_window.get_total_samples() if hasattr(self.parent_window, 'get_total_samples') else 0
        min_rel = -start_s / max(spr, 1)
        max_rel = ((total_samples - start_s) / max(spr, 1)) if total_samples > start_s else 1.0

        rel_t0 = float(np.clip((time_range[0] - row_t0) / row_t_dur, min_rel, max_rel - 1e-6))
        rel_t1 = float(np.clip((time_range[1] - row_t0) / row_t_dur, rel_t0 + 1e-6, max_rel))

        right_dragging = getattr(self.parent_window, '_multirow_right_dragging', False)

        # Push state to zoom history before updating (unless right-click drag already pushed at drag start)
        if not right_dragging and hasattr(self.parent_window, 'push_multirow_zoom_state'):
            self.parent_window.push_multirow_zoom_state()

        self._current_rel_time   = (rel_t0, rel_t1)
        self._current_freq_range = (f_lo, f_hi)

        # Central update of ALL row axes
        self.update_all_row_axes()

        # Update sidebar text inputs
        active_start_s = max(0, start_s + int(round(rel_t0 * spr)))
        active_spr     = max(1, int(round((rel_t1 - rel_t0) * spr)))
        self._update_sidebar_inputs(f_lo, f_hi, active_start_s, active_spr)

        # Sync markers & overlays across rows
        if hasattr(self.parent_window, 'sync_multi_row_markers'):
            self.parent_window.sync_multi_row_markers()
        if hasattr(self.parent_window, 'sync_multi_row_overlays'):
            self.parent_window.sync_multi_row_overlays()

        # Trigger resolution re-render for the zoomed time window (defer until mouse release if right-dragging)
        if not right_dragging and hasattr(self.parent_window, '_schedule_multirow_rerender'):
            self.parent_window._schedule_multirow_rerender()

    def _update_sidebar_inputs(self, f_lo=None, f_hi=None, base_start_sample=None, base_spr=None):
        """Update Freq Min, Freq Max, Start Sample, and Samples Per Row text fields in sidebar."""
        sb = getattr(self.parent_window, 'sidebar', None)
        if not sb:
            return

        if f_lo is None or f_hi is None:
            fc = getattr(self.parent_window, 'fc', 0.0)
            rate = getattr(self.parent_window, 'rate', 1.0)
            f_cur = getattr(self, '_current_freq_range', (fc - rate / 2.0, fc + rate / 2.0))
            if f_lo is None:
                f_lo = f_cur[0]
            if f_hi is None:
                f_hi = f_cur[1]

        if hasattr(sb, 'freq_min_edit') and hasattr(sb, 'freq_max_edit'):
            sb.freq_min_edit.set_hz(f_lo)
            sb.freq_max_edit.set_hz(f_hi)

        if hasattr(sb, 'start_sample_edit') and hasattr(sb, 'samples_per_row_edit'):
            if base_start_sample is None:
                base_start_sample = getattr(self.parent_window, '_multirow_start_sample', 0)
            if base_spr is None:
                base_spr = getattr(self.parent_window, '_multirow_samples_per_row', 0)

            sb.start_sample_edit.blockSignals(True)
            sb.samples_per_row_edit.blockSignals(True)
            sb.start_sample_edit.setText(str(base_start_sample))
            sb.samples_per_row_edit.setText(str(base_spr))
            sb.start_sample_edit.blockSignals(False)
            sb.samples_per_row_edit.blockSignals(False)

    def set_freq_range(self, f_lo, f_hi):
        """Programmatically zoom all rows to the given frequency range."""
        fc   = getattr(self.parent_window, 'fc', 0.0)
        rate = getattr(self.parent_window, 'rate', 1.0)
        f_min_def = fc - rate / 2.0
        f_max_def = fc + rate / 2.0

        f_lo = float(np.clip(f_lo, f_min_def, f_max_def - 1.0))
        f_hi = float(np.clip(f_hi, f_lo + 1.0, f_max_def))

        self._current_freq_range = (f_lo, f_hi)
        self.update_all_row_axes()
        sb = getattr(self.parent_window, 'sidebar', None)
        if sb and hasattr(sb, 'freq_min_edit') and hasattr(sb, 'freq_max_edit'):
            sb.freq_min_edit.set_hz(f_lo)
            sb.freq_max_edit.set_hz(f_hi)

    def pan_view_view_units(self, dx, dy):
        """Pan all multi-row plot axes using view-unit deltas (seconds, Hz)."""
        if len(self.rows) == 0:
            return

        is_waterfall = self.parent_window.spectrogram_view.is_waterfall
        fc   = self.parent_window.fc
        rate = max(self.parent_window.rate, 1.0)
        f_min_bounds = fc - rate / 2.0
        f_max_bounds = fc + rate / 2.0
        sr = max(self.parent_window.rate, 1.0)

        dt = dx if not is_waterfall else dy
        df = dy if not is_waterfall else dx

        curr_start = getattr(self.parent_window, '_multirow_start_sample', 0)
        delta_samples = int(round(dt * sr))
        base_spr = getattr(self.parent_window, '_multirow_samples_per_row', 100000)
        total_samples = self.parent_window.get_total_samples() if hasattr(self.parent_window, 'get_total_samples') else 0
        max_start = max(0, total_samples - base_spr) if total_samples > 0 else 1e9

        new_start = int(np.clip(curr_start - delta_samples, 0, max_start))
        self.parent_window._multirow_start_sample = new_start

        f0, f1 = getattr(self, '_current_freq_range', (f_min_bounds, f_max_bounds))
        f_span = f1 - f0
        new_f0 = float(np.clip(f0 - df, f_min_bounds, f_max_bounds - f_span))
        new_f1 = new_f0 + f_span
        self._current_freq_range = (new_f0, new_f1)

        self.update_all_row_axes()

        rel_t0, rel_t1 = getattr(self, '_current_rel_time', (0.0, 1.0))
        active_start_s = new_start + int(round(rel_t0 * base_spr))
        active_spr     = max(1, int(round((rel_t1 - rel_t0) * base_spr)))
        self._update_sidebar_inputs(new_f0, new_f1, active_start_s, active_spr)

        if hasattr(self.parent_window, 'sync_multi_row_markers'):
            self.parent_window.sync_multi_row_markers()
        if hasattr(self.parent_window, 'sync_multi_row_overlays'):
            self.parent_window.sync_multi_row_overlays()

    # ------------------------------------------------------------------
    # Theming
    # ------------------------------------------------------------------

    def refresh_theme(self):
        """Apply theme to all row widgets using pyqtgraph's native API."""
        p = self._palette()

        self._scroll.setStyleSheet(
            f"QScrollArea {{ background-color: {p.plot_bg}; border: none; }}"
        )
        self._inner.setStyleSheet(
            f"QWidget {{ background-color: {p.plot_bg}; }}"
        )

        for idx, row in enumerate(self.rows):
            row['widget'].setBackground(p.plot_bg)
            border_top = f"border-top: 1px solid {p.border};" if idx > 0 else "border-top: none;"
            row['label'].setStyleSheet(
                f"color: {p.text_dim}; font-size: 10px; font-weight: bold; "
                f"background-color: {p.plot_bg}; {border_top} padding: 2px 6px 0px 50px;"
            )
            vb = row['plot'].getViewBox()
            if hasattr(vb, 'refresh_theme'):
                vb.refresh_theme()
            for ax_name in ('left', 'bottom'):
                ax = row['plot'].getAxis(ax_name)
                ax.setPen(p.text_dim)
                ax.setTextPen(p.text_dim)

    # ------------------------------------------------------------------
    # Waterfall / orientation toggle
    # ------------------------------------------------------------------

    def apply_waterfall_mode(self):
        """Re-render multi-row view when waterfall mode changes."""
        if hasattr(self.parent_window, 'start_processing'):
            self.parent_window.start_processing()

    # ------------------------------------------------------------------
    # Image Export Helpers (Raw & With Axes)
    # ------------------------------------------------------------------

    @staticmethod
    def _stack_qimages_vertically(images):
        """Stack a non-empty list of QImages vertically into a single composite QImage."""
        valid = [im for im in images if im is not None and not im.isNull() and im.width() > 0 and im.height() > 0]
        if not valid:
            return QtGui.QImage()
        if len(valid) == 1:
            return valid[0]
        max_w = max(im.width() for im in valid)
        total_h = sum(im.height() for im in valid)
        composite = QtGui.QImage(max_w, total_h, QtGui.QImage.Format.Format_ARGB32)
        composite.fill(Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(composite)
        try:
            y = 0
            for im in valid:
                painter.drawImage(0, y, im)
                y += im.height()
        finally:
            painter.end()
        return composite

    def capture_raw_image(self):
        """Capture all active multi-row spectrogram images stacked vertically, matching screen orientation."""
        images = []
        for row in self.rows:
            img_item = row.get('img')
            plot_item = row.get('plot')
            if img_item is None or plot_item is None:
                continue
            pix = img_item.getPixmap()
            if pix is None or pix.isNull():
                continue
            raw_img = pix.toImage()
            vb = plot_item.getViewBox()
            flip_x = bool(vb.xInverted())
            flip_y = not bool(vb.yInverted())
            if flip_x or flip_y:
                raw_img = raw_img.mirrored(flip_x, flip_y)
            vsize = vb.size()
            w, h = int(vsize.width()), int(vsize.height())
            if w > 0 and h > 0:
                raw_img = raw_img.scaled(
                    w, h,
                    Qt.AspectRatioMode.IgnoreAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            images.append(raw_img)
        return self._stack_qimages_vertically(images)

    def capture_plot_with_axes(self):
        """Capture all active multi-row plots including axes and markers stacked vertically."""
        from pyqtgraph.exporters import ImageExporter
        images = []
        for row in self.rows:
            plot_item = row.get('plot')
            if plot_item is None or plot_item.scene() is None:
                continue
            exporter = ImageExporter(plot_item.scene())
            im = exporter.export(toBytes=True)
            if im is not None and not im.isNull():
                images.append(im)
        return self._stack_qimages_vertically(images)

    # ------------------------------------------------------------------
    # Key event forwarding
    # ------------------------------------------------------------------

    def keyPressEvent(self, ev):
        """Forward key presses to parent_window only when detached; otherwise let Qt propagate once."""
        if self.parent_window is not None and self.window() is not self.parent_window:
            self.parent_window.keyPressEvent(ev)
        else:
            super().keyPressEvent(ev)

    def keyReleaseEvent(self, ev):
        """Forward key releases to parent_window only when detached; otherwise let Qt propagate once."""
        if self.parent_window is not None and self.window() is not self.parent_window:
            self.parent_window.keyReleaseEvent(ev)
        else:
            super().keyReleaseEvent(ev)
