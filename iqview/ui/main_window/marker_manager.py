import pyqtgraph as pg
import numpy as np
from PyQt6.QtCore import Qt
from ..themes import get_palette

class MarkerManagerMixin:
    def place_marker(self, scene_pos, drag_mode=False, source_vb=None):
        if self.interaction_mode in ['ZOOM', 'MOVE']:
            return

        # In multi-row mode the click comes from a different QGraphicsScene,
        # so sceneBoundingRect() would always fail.  Use the calling viewbox
        # directly if provided.
        in_main_view = self.spectrogram_view.plot_item.sceneBoundingRect().contains(scene_pos)
        in_multirow   = (source_vb is not None)

        if not in_main_view and not in_multirow:
            return

        if in_multirow:
            vb = source_vb
        else:
            vb = self.spectrogram_view.plot_item.vb
        mouse_v = vb.mapSceneToView(scene_pos)
        waterfall = self.spectrogram_view.is_waterfall
        is_time = (self.interaction_mode in ['TIME', 'TIME_ENDLESS'])
        is_endless = 'ENDLESS' in self.interaction_mode
        
        if is_endless:
            active_markers = self.markers_time_endless if is_time else self.markers_freq_endless
        else:
            active_markers = self.markers_time if is_time else self.markers_freq
            
        curr_min, curr_max = (0.0, self.time_duration) if is_time else (self.fc - self.rate/2, self.fc + self.rate/2)

        # In standard mode: time markers are vertical (angle=90), placed on X.
        #                   freq markers are horizontal (angle=0), placed on Y.
        # In waterfall mode: time markers are horizontal (angle=0), placed on Y.
        #                    freq markers are vertical (angle=90), placed on X.
        if waterfall:
            angle = 0 if is_time else 90
        else:
            angle = 90 if is_time else 0
        
        # 1. Determine the target logical value
        if is_time:
            # Time value is always on X in standard, Y in waterfall
            raw_val = float(np.clip(
                mouse_v.y() if waterfall else mouse_v.x(), 0.0, self.time_duration))
            sample = int(round(raw_val * self.rate)) + 1
            val = (sample - 1.0) / self.rate
        else:
            f_min = self.fc - self.rate/2
            # Freq value is always on Y in standard, X in waterfall
            raw_val = float(np.clip(
                mouse_v.x() if waterfall else mouse_v.y(), f_min, self.fc + self.rate/2))
            rbw = self.rate / self.fft_size
            bin_idx = int(round((raw_val - f_min) / rbw)) + 1
            val = f_min + (bin_idx - 1.0) * rbw

        # 2. HIGHEST PRIORITY: Handle FILTER mode placement
        if self.interaction_mode == 'FILTER':
            filter_orient = 'vertical' if waterfall else 'horizontal'
            f_min, f_max = self.fc - self.rate/2, self.fc + self.rate/2

            # If 2 bounds exist and Delta or Center is locked:
            # Teleport nearest bound to mouse and keep locked relationship immediately!
            if len(self.filter_bounds) == 2 and (self.marker_panel.btn_lock_delta.isChecked() or self.marker_panel.btn_lock_center.isChecked()):
                sorted_bounds = sorted(self.filter_bounds)
                b0, b1 = sorted_bounds[0], sorted_bounds[1]
                
                if self.marker_panel.btn_lock_delta.isChecked():
                    delta = b1 - b0
                    dist0 = abs(val - b0)
                    dist1 = abs(val - b1)
                    if dist0 <= dist1:
                        new_b0 = val
                        new_b1 = val + delta
                        if new_b1 > f_max:
                            new_b1 = f_max
                            new_b0 = f_max - delta
                        if new_b0 < f_min:
                            new_b0 = f_min
                            new_b1 = f_min + delta
                        self.active_drag_filter_bound_idx = 0
                    else:
                        new_b1 = val
                        new_b0 = val - delta
                        if new_b0 < f_min:
                            new_b0 = f_min
                            new_b1 = f_min + delta
                        if new_b1 > f_max:
                            new_b1 = f_max
                            new_b0 = f_max - delta
                        self.active_drag_filter_bound_idx = 1
                    self.filter_bounds = [new_b0, new_b1]
                elif self.marker_panel.btn_lock_center.isChecked():
                    center = (b0 + b1) / 2
                    half_delta = abs(val - center)
                    max_half_delta = min(center - f_min, f_max - center)
                    half_delta = min(half_delta, max_half_delta)
                    new_b0 = center - half_delta
                    new_b1 = center + half_delta
                    self.filter_bounds = [new_b0, new_b1]
                    self.active_drag_filter_bound_idx = 0 if val < center else 1

                self.filter_marker_order = list(self.filter_bounds)
                self._ensure_filter_region(self.filter_bounds, waterfall)
                if self.filter_line: self.filter_line.hide()
                self.sync_multi_row_markers()
                self.update_marker_info()
                return

            # Hit-test for unlocked dragging
            if self.filter_bounds:
                hit_threshold = 20 # pixels
                best_idx = -1
                min_dist = hit_threshold

                lock_m1 = (len(self.filter_bounds) == 2 and self.marker_panel.btn_lock_m1.isChecked())
                lock_m2 = (len(self.filter_bounds) == 2 and self.marker_panel.btn_lock_m2.isChecked())
                for i, b_val in enumerate(self.filter_bounds):
                    if (lock_m1 and i == 0) or (lock_m2 and i == 1):
                        continue
                    if waterfall:
                        p_scene = vb.mapViewToScene(pg.Point(b_val, 0))
                        dist = abs(scene_pos.x() - p_scene.x())
                    else:
                        p_scene = vb.mapViewToScene(pg.Point(0, b_val))
                        dist = abs(scene_pos.y() - p_scene.y())
                    if dist < min_dist:
                        min_dist = dist
                        best_idx = i
                
                if best_idx != -1:
                    old_v = self.filter_bounds[best_idx]
                    crossed = False
                    if len(self.filter_bounds) == 2 and (lock_m1 or lock_m2):
                        other_v = self.filter_bounds[1 - best_idx]
                        crossed = (lock_m1 and best_idx == 1 and val < other_v) or (lock_m2 and best_idx == 0 and val > other_v)
                    self.filter_bounds[best_idx] = val
                    if old_v in self.filter_marker_order:
                        oidx = self.filter_marker_order.index(old_v)
                        self.filter_marker_order[oidx] = val
                    self.filter_bounds.sort()
                    if crossed:
                        self.marker_panel.flip_m_lock()
                    try:
                        self.active_drag_filter_bound_idx = self.filter_bounds.index(val)
                    except ValueError:
                        self.active_drag_filter_bound_idx = 0
                    if len(self.filter_bounds) == 1:
                        if self.filter_line: self.filter_line.setPos(val)
                    else:
                        if self.filter_region: self.filter_region.setRegion(self.filter_bounds)
                    self.sync_multi_row_markers()
                    self.update_marker_info()
                    return

            # 2. No hit - Place new bound or replace oldest in PLACEMENT ORDER (respecting M1/M2 locks)
            lock_m1 = (len(self.filter_bounds) == 2 and self.marker_panel.btn_lock_m1.isChecked())
            lock_m2 = (len(self.filter_bounds) == 2 and self.marker_panel.btn_lock_m2.isChecked())
            if lock_m1 or lock_m2:
                locked_v = self.filter_bounds[0] if lock_m1 else self.filter_bounds[1]
                crossed = (lock_m1 and val < locked_v) or (lock_m2 and val > locked_v)
                self.filter_bounds = sorted([locked_v, val])
                self.filter_marker_order = [locked_v, val]
                if crossed:
                    self.marker_panel.flip_m_lock()
            else:
                if len(self.filter_marker_order) >= 2:
                    oldest_v = self.filter_marker_order.pop(0)
                    if oldest_v in self.filter_bounds:
                        self.filter_bounds.remove(oldest_v)

                self.filter_marker_order.append(val)
                self.filter_bounds.append(val)
                self.filter_bounds.sort()
            self.active_drag_filter_bound_idx = self.filter_bounds.index(val)
            
            if len(self.filter_bounds) == 1:
                self._ensure_filter_line(val, waterfall)
            else:
                if self.filter_line: self.filter_line.hide()
                self._ensure_filter_region(self.filter_bounds, waterfall)
                self.filter_placed = True
            if hasattr(self.marker_panel, 'cb_bpf'):
                self.marker_panel.cb_bpf.setEnabled(True)
                self.marker_panel.cb_bsf.setEnabled(True)
                if not drag_mode and len(self.filter_bounds) == 2:
                    self.on_filter_region_finished()
            
            self.sync_multi_row_markers()
            self.update_marker_info()
            return

        # 3. SECOND PRIORITY: Hit-test for dragging a single marker or grid line
        hit_threshold = 20 # pixels
        best_marker = None
        min_dist = float('inf')
        
        for m in active_markers:
            m_pos = m.value()
            if waterfall:
                # time markers live on Y; freq markers live on X
                if is_time:
                    p_scene = vb.mapViewToScene(pg.Point(0, m_pos))
                    dist = abs(scene_pos.y() - p_scene.y())
                else:
                    p_scene = vb.mapViewToScene(pg.Point(m_pos, 0))
                    dist = abs(scene_pos.x() - p_scene.x())
            else:
                p_scene = vb.mapViewToScene(pg.Point(m_pos, 0)) if is_time else vb.mapViewToScene(pg.Point(0, m_pos))
                dist = abs(scene_pos.x() - p_scene.x()) if is_time else abs(scene_pos.y() - p_scene.y())
            
            # Skip the locked marker so only the free one is draggable
            if len(active_markers) == 2 and (
                self.marker_panel.btn_lock_m1.isChecked() or
                self.marker_panel.btn_lock_m2.isChecked()
            ):
                sorted_m = sorted(active_markers, key=lambda m: m.value())
                locked_marker = sorted_m[0] if self.marker_panel.btn_lock_m1.isChecked() else sorted_m[1]
                if m is locked_marker:
                    continue

            if dist < hit_threshold and dist < min_dist:
                min_dist = dist
                best_marker = m

        # If we hit a marker, move it and handle the logic (may move others if locked)
        if best_marker:
            is_drag_target = (self.active_drag_marker == best_marker)
            
            # If a lock is active, move the other marker too
            if len(active_markers) == 2 and (self.marker_panel.btn_lock_delta.isChecked() or self.marker_panel.btn_lock_center.isChecked()):
                other_marker = [m for m in active_markers if m is not best_marker][0]
                shift = val - best_marker.value()
                
                old_v1, old_v2 = best_marker.value(), other_marker.value()
                f_min, f_max = (0.0, self.time_duration) if is_time else (self.fc - self.rate/2, self.fc + self.rate/2)
                
                if self.marker_panel.btn_lock_delta.isChecked():
                    new_v1, new_v2 = self._clamp_delta_pair(old_v1, old_v2, val, f_min, f_max)
                    best_marker.setValue(new_v1)
                    other_marker.setValue(new_v2)
                elif self.marker_panel.btn_lock_center.isChecked():
                    new_v1, new_v2 = self._clamp_center_pair(old_v1, old_v2, val, f_min, f_max)
                    best_marker.setValue(new_v1)
                    other_marker.setValue(new_v2)
            else:
                best_marker.setValue(val)

            if drag_mode:
                self.active_drag_marker = best_marker
            self.update_marker_info()
            return

        # 4. THIRD PRIORITY: Hit-test for SHADOW MARKERS (grid lines)
        if is_time:
            grid_lines = getattr(self, 'grid_lines_time', [])
            grid_enabled = getattr(self, 'grid_time_enabled', False)
            grid_tracking = getattr(self, 'grid_time_tracking', False)
        else:
            grid_lines = getattr(self, 'grid_lines_freq', [])
            grid_enabled = getattr(self, 'grid_freq_enabled', False)
            grid_tracking = getattr(self, 'grid_freq_tracking', False)

        if grid_enabled and len(grid_lines) > 0:
            best_gl = None
            min_gl_dist = 20 # pixels
            for gl in grid_lines:
                gl_pos = gl.value()
                if waterfall:
                    if is_time:
                        p_scene = vb.mapViewToScene(pg.Point(0, gl_pos))
                        dist = abs(scene_pos.y() - p_scene.y())
                    else:
                        p_scene = vb.mapViewToScene(pg.Point(gl_pos, 0))
                        dist = abs(scene_pos.x() - p_scene.x())
                else:
                    p_scene = vb.mapViewToScene(pg.Point(gl_pos, 0)) if is_time else vb.mapViewToScene(pg.Point(0, gl_pos))
                    dist = abs(scene_pos.x() - p_scene.x()) if is_time else abs(scene_pos.y() - p_scene.y())
                
                if dist < min_gl_dist:
                    min_gl_dist = dist
                    best_gl = gl
            
            if best_gl and len(active_markers) == 2:
                # We hit a shadow marker! Calculate k and figure out which marker to move.
                sorted_m = sorted(active_markers, key=lambda m: m.value())
                p1, p2 = sorted_m[0].value(), sorted_m[1].value()
                delta = p2 - p1
                g_pos = best_gl.value()
                k = (g_pos - p1) / delta if delta != 0.0 else 1.0
                
                lock_m1 = self.marker_panel.btn_lock_m1.isChecked()
                lock_m2 = self.marker_panel.btn_lock_m2.isChecked()
                lock_delta = self.marker_panel.btn_lock_delta.isChecked()
                lock_center = self.marker_panel.btn_lock_center.isChecked()
                
                move_p1 = (k < 0.5)
                if lock_m1 and not lock_m2: move_p1 = False
                elif lock_m2 and not lock_m1: move_p1 = True
                
                if drag_mode:
                    self.active_drag_grid_info = {
                        'k': k,
                        'moving_marker': sorted_m[0] if move_p1 else sorted_m[1],
                        'fixed_marker': sorted_m[1] if move_p1 else sorted_m[0],
                        'is_p1': move_p1,
                        'is_time': is_time,
                        'lock_delta': lock_delta,
                        'lock_center': lock_center
                    }
                    self.active_drag_marker = None 
                return

        # 4. THIRD PRIORITY: If 2 markers exist and lock is on, shift/teleport the pair
        if len(active_markers) == 2 and (self.marker_panel.btn_lock_delta.isChecked() or self.marker_panel.btn_lock_center.isChecked()):
            m1_pos, m2_pos = active_markers[0].value(), active_markers[1].value()
            dist1 = abs(val - m1_pos)
            dist2 = abs(val - m2_pos)
            target = active_markers[0] if dist1 < dist2 else active_markers[1]
            other = active_markers[1] if dist1 < dist2 else active_markers[0]
            
            old_p = target.value()
            other_p = other.value()
            
            if self.marker_panel.btn_lock_delta.isChecked():
                new_target_p, new_other_p = self._clamp_delta_pair(old_p, other_p, val, curr_min, curr_max)
                target.setPos(new_target_p)
                other.setPos(new_other_p)
            elif self.marker_panel.btn_lock_center.isChecked():
                new_target_p, new_other_p = self._clamp_center_pair(old_p, other_p, val, curr_min, curr_max)
                target.setPos(new_target_p)
                other.setPos(new_other_p)
            
            if drag_mode: self.active_drag_marker = target
            self.update_marker_info()
            return

        # 5. LOWEST PRIORITY: Place brand new marker (and replace oldest if needed)
        if is_endless:
            from ..overlay import Overlay, OverlayShape
            theme = self.settings_mgr.get("ui/theme", "Dark").lower()
            color = self.settings_mgr.get(f"ui/{theme}/time_marker_color") if is_time else self.settings_mgr.get(f"ui/{theme}/freq_marker_color")

            m_count = len(active_markers)
            shape = OverlayShape.LINE if is_time else OverlayShape.HLINE
            pts   = [(val, 0.0)] if is_time else [(0.0, val)]
            overlay = Overlay(
                shape=shape,
                points=pts,
                color=color,
                alpha=0.0,           # lines have no fill
                border_width=2,
                border_style="solid",
                display_str=f"M{m_count + 1}",
                z_order=10,
                source='user',
            )
            self.add_overlay(overlay)
            marker = self._overlay_items[overlay.id]  # the pg.InfiniteLine
            active_markers.append(marker)
            if drag_mode: self.active_drag_marker = marker
        else:
            # If a marker position is locked and we have 2 markers, move only the free one.
            lock_m1 = self.marker_panel.btn_lock_m1.isChecked()
            lock_m2 = self.marker_panel.btn_lock_m2.isChecked()
            if len(active_markers) == 2 and (lock_m1 or lock_m2):
                sorted_m = sorted(active_markers, key=lambda m: m.value())
                free_m = sorted_m[1] if lock_m1 else sorted_m[0]
                locked_m = sorted_m[0] if lock_m1 else sorted_m[1]
                free_m.setPos(val)
                if drag_mode: self.active_drag_marker = free_m
                # Swap list order and lock if free marker crossed the locked one
                if (lock_m1 and val < locked_m.value()) or (lock_m2 and val > locked_m.value()):
                    active_markers[0], active_markers[1] = active_markers[1], active_markers[0]
                    self.marker_panel.flip_m_lock()
            else:
                if len(active_markers) >= 2:
                    old_marker = active_markers.pop(0)
                    self.spectrogram_view.plot_item.removeItem(old_marker)
                
                theme = self.settings_mgr.get("ui/theme", "Dark").lower()
                color = self.settings_mgr.get(f"ui/{theme}/time_marker_color") if is_time else self.settings_mgr.get(f"ui/{theme}/freq_marker_color")
                style_name = self.settings_mgr.get(f"ui/{theme}/time_marker_style") if is_time else self.settings_mgr.get(f"ui/{theme}/freq_marker_style")
                
                style_map = {
                    "SolidLine": Qt.PenStyle.SolidLine,
                    "DashLine": Qt.PenStyle.DashLine,
                    "DotLine": Qt.PenStyle.DotLine,
                    "DashDotLine": Qt.PenStyle.DashDotLine
                }
                style = style_map.get(str(style_name), Qt.PenStyle.DashLine)
                
                marker = pg.InfiniteLine(
                    pos=val,
                    angle=angle,
                    movable=False,
                    pen=pg.mkPen(color, width=2.5, style=style),
                    label="T1" if is_time else "F1",
                    labelOpts={
                        "position": 0.96 if is_time else 0.04,
                        "color": "#ffffff",
                        "fill": pg.mkBrush(16, 18, 24, 210),
                        "border": pg.mkPen(color, width=1.2),
                        "movable": False,
                    },
                )
                marker.setZValue(10)
                self.spectrogram_view.plot_item.addItem(marker, ignoreBounds=True)
                active_markers.append(marker)
                if drag_mode: self.active_drag_marker = marker

        self.update_marker_info()
        return

    def update_drag(self, scene_pos, source_vb=None):
        if source_vb is not None:
            vb = source_vb
        elif hasattr(self, 'spectrogram_stack') and self.spectrogram_stack.currentIndex() == 1 and hasattr(self, 'multi_row_view') and len(self.multi_row_view.rows) > 0:
            vb = self.multi_row_view.rows[0]['plot'].getViewBox()
        else:
            vb = self.spectrogram_view.plot_item.vb

        mouse_v = vb.mapSceneToView(scene_pos)
        waterfall = self.spectrogram_view.is_waterfall

        # 1. Handle explicit BPF bound dragging (highest priority)
        if self.interaction_mode == 'FILTER' and getattr(self, 'active_drag_filter_bound_idx', -1) != -1:
            idx = self.active_drag_filter_bound_idx
            f_min, f_max = self.fc - self.rate/2, self.fc + self.rate/2
            # In waterfall mode freq is on X axis; in standard it's on Y
            raw_val = float(np.clip(mouse_v.x() if waterfall else mouse_v.y(), f_min, f_max))
            rbw = self.rate / self.fft_size
            bin_idx = int(round((raw_val - f_min) / rbw)) + 1
            new_v = f_min + (bin_idx - 1.0) * rbw
            
            if len(self.filter_bounds) == 2:
                b0, b1 = self.filter_bounds[0], self.filter_bounds[1]
                if self.marker_panel.btn_lock_delta.isChecked():
                    delta = b1 - b0
                    if idx == 0:
                        new_b0 = new_v
                        new_b1 = new_b0 + delta
                        if new_b1 > f_max:
                            new_b1 = f_max
                            new_b0 = f_max - delta
                        if new_b0 < f_min:
                            new_b0 = f_min
                            new_b1 = f_min + delta
                        self.active_drag_filter_bound_idx = 0
                    else:
                        new_b1 = new_v
                        new_b0 = new_b1 - delta
                        if new_b0 < f_min:
                            new_b0 = f_min
                            new_b1 = f_min + delta
                        if new_b1 > f_max:
                            new_b1 = f_max
                            new_b0 = f_max - delta
                        self.active_drag_filter_bound_idx = 1
                    self.filter_bounds = [new_b0, new_b1]
                elif self.marker_panel.btn_lock_center.isChecked():
                    center = (b0 + b1) / 2
                    half_delta = abs(new_v - center)
                    max_half_delta = min(center - f_min, f_max - center)
                    half_delta = min(half_delta, max_half_delta)
                    new_b0 = center - half_delta
                    new_b1 = center + half_delta
                    self.filter_bounds = [new_b0, new_b1]
                    self.active_drag_filter_bound_idx = 0 if new_v < center else 1
                else:
                    lock_m1 = self.marker_panel.btn_lock_m1.isChecked()
                    lock_m2 = self.marker_panel.btn_lock_m2.isChecked()
                    if (lock_m1 and idx == 0) or (lock_m2 and idx == 1):
                        return
                    crossed = (lock_m1 and idx == 1 and new_v < b0) or (lock_m2 and idx == 0 and new_v > b1)
                    self.filter_bounds[idx] = new_v
                    self.filter_bounds.sort()
                    if crossed:
                        self.marker_panel.flip_m_lock()
                    try:
                        self.active_drag_filter_bound_idx = self.filter_bounds.index(new_v)
                    except ValueError:
                        pass
                
                self.filter_marker_order = list(self.filter_bounds)
                if self.filter_region: self.filter_region.setRegion(self.filter_bounds)
            elif len(self.filter_bounds) == 1:
                self.filter_bounds[0] = new_v
                if self.filter_line: self.filter_line.setPos(new_v)

            self.sync_multi_row_markers()
            self.update_marker_info()
            return

        # 2. Handle BPF placement preview (rubberband between first bound and mouse)
        if self.interaction_mode == 'FILTER' and len(self.filter_bounds) == 1:
            f_min, f_max = self.fc - self.rate/2, self.fc + self.rate/2
            # Read freq from the correct axis
            raw_val = float(np.clip(mouse_v.x() if waterfall else mouse_v.y(), f_min, f_max))
            rbw = self.rate / self.fft_size
            bin_idx = int(round((raw_val - f_min) / rbw)) + 1
            new_v = f_min + (bin_idx - 1.0) * rbw
            
            f1 = self.filter_bounds[0]
            if not self.filter_region:
                filter_orient = 'vertical' if waterfall else 'horizontal'
                self.filter_region = pg.LinearRegionItem(
                    values=[f1, new_v], orientation=filter_orient,
                    brush=pg.mkBrush(255, 100, 0, 40), pen=pg.mkPen('#ff6400', width=2),
                    movable=False
                )
                if self.filter_region not in self.spectrogram_view.plot_item.items:
                    self.spectrogram_view.plot_item.addItem(self.filter_region)
                self.filter_region.sigRegionChanged.connect(self.on_filter_region_changed)
                self.filter_region.sigRegionChangeFinished.connect(self.on_filter_region_finished)
            
            self.filter_region.setRegion([f1, new_v])
            self.filter_region.show()
            if self.filter_line: self.filter_line.hide()

            self.sync_multi_row_markers()
            self.update_marker_info()
            return

        # 1.5 Handle Shadow Marker (Grid Line) dragging
        if getattr(self, 'active_drag_grid_info', None):
            info = self.active_drag_grid_info
            is_time = info['is_time']
            k = info['k']
            m_move = info['moving_marker']
            m_fixed = info['fixed_marker']
            is_p1 = info['is_p1']
            p_fixed = m_fixed.value()
            lock_delta = info.get('lock_delta', False)
            lock_center = info.get('lock_center', False)
            
            if is_time:
                f_min, f_max = 0.0, self.time_duration
                # time axis: X in standard, Y in waterfall
                raw_val = float(np.clip(
                    mouse_v.y() if waterfall else mouse_v.x(), 0.0, self.time_duration))
                sample = int(round(raw_val * self.rate)) + 1
                g_prime = (sample - 1.0) / self.rate
            else:
                f_min, f_max = self.fc - self.rate/2, self.fc + self.rate/2
                # freq axis: Y in standard, X in waterfall
                raw_val = float(np.clip(
                    mouse_v.x() if waterfall else mouse_v.y(), f_min, f_max))
                rbw = self.rate / self.fft_size
                bin_idx = int(round((raw_val - f_min) / rbw)) + 1
                g_prime = f_min + (bin_idx - 1.0) * rbw
            
            active_markers = self.markers_time if is_time else self.markers_freq
            if len(active_markers) == 2:
                try:
                    if lock_delta:
                        sorted_m = sorted(active_markers, key=lambda m: m.value())
                        p1_orig, p2_orig = sorted_m[0].value(), sorted_m[1].value()
                        delta_orig = p2_orig - p1_orig
                        shift = g_prime - (p1_orig + k * delta_orig)
                        
                        shift_min = max(f_min - p1_orig, f_min - p2_orig)
                        shift_max = min(f_max - p1_orig, f_max - p2_orig)
                        shift_clamped = np.clip(shift, shift_min, shift_max)
                        sorted_m[0].setPos(p1_orig + shift_clamped); sorted_m[1].setPos(p2_orig + shift_clamped)
                    elif lock_center:
                        sorted_m = sorted(active_markers, key=lambda m: m.value())
                        p1_orig, p2_orig = sorted_m[0].value(), sorted_m[1].value()
                        center = (p1_orig + p2_orig) / 2
                        if abs(k - 0.5) > 1e-9:
                            new_delta = (g_prime - center) / (k - 0.5)
                            max_half_delta = min(center - f_min, f_max - center)
                            half_delta_clamped = np.clip(abs(new_delta / 2), 0.0, max_half_delta)
                            sorted_m[0].setPos(center - half_delta_clamped); sorted_m[1].setPos(center + half_delta_clamped)
                    else:
                        lock_m1 = self.marker_panel.btn_lock_m1.isChecked()
                        lock_m2 = self.marker_panel.btn_lock_m2.isChecked()
                        old_move_v = m_move.value()
                        if is_p1:
                            if abs(1 - k) > 1e-9:
                                new_v = (g_prime - k * p_fixed) / (1 - k)
                                if f_min <= new_v <= f_max: m_move.setPos(new_v)
                        else:
                            if abs(k) > 1e-9:
                                new_v = p_fixed + (g_prime - p_fixed) / k
                                if f_min <= new_v <= f_max: m_move.setPos(new_v)
                        cur_move_v = m_move.value()
                        crossed = (
                            (lock_m1 and old_move_v >= p_fixed and cur_move_v < p_fixed) or
                            (lock_m2 and old_move_v <= p_fixed and cur_move_v > p_fixed)
                        )
                        if crossed:
                            self.marker_panel.flip_m_lock()
                except ZeroDivisionError: pass
                
            self.update_marker_info()
            return

        if not self.active_drag_marker:
            return

        is_time_endless = self.active_drag_marker in self.markers_time_endless
        is_freq_endless = self.active_drag_marker in self.markers_freq_endless
        is_endless = is_time_endless or is_freq_endless
        
        if is_endless:
            is_time = is_time_endless
            active_markers = self.markers_time_endless if is_time else self.markers_freq_endless
        else:
            is_time = self.active_drag_marker in self.markers_time
            active_markers = self.markers_time if is_time else self.markers_freq
        
        if is_time:
            get_pos = lambda m: m.value()
            f_min, f_max = 0.0, self.time_duration
            # time value: X in standard, Y in waterfall
            raw_val = float(np.clip(
                mouse_v.y() if waterfall else mouse_v.x(), 0.0, self.time_duration))
            sample = int(round(raw_val * self.rate)) + 1
            new_v = (sample - 1.0) / self.rate
        else:
            f_min, f_max = self.fc - self.rate/2, self.fc + self.rate/2
            get_pos = lambda m: m.value()
            # freq value: Y in standard, X in waterfall
            raw_val = float(np.clip(
                mouse_v.x() if waterfall else mouse_v.y(), f_min, f_max))
            rbw = self.rate / self.fft_size
            bin_idx = int(round((raw_val - f_min) / rbw)) + 1
            new_v = f_min + (bin_idx - 1.0) * rbw

        if is_endless:
            self.active_drag_marker.setPos(new_v)
            oid = self._find_overlay_id_for_item(self.active_drag_marker)
            if oid:
                overlay = self._get_overlay_by_id(oid)
                if overlay:
                    if is_time:
                        overlay.points = [(new_v, 0.0)]
                    else:
                        overlay.points = [(0.0, new_v)]
        elif len(active_markers) == 2:
            other_marker = active_markers[0] if active_markers[1] == self.active_drag_marker else active_markers[1]
            old_v = get_pos(self.active_drag_marker)
            shift = new_v - old_v
            if self.marker_panel.btn_lock_delta.isChecked():
                potential_other = get_pos(other_marker) + shift
                potential_other_clamped = np.clip(potential_other, f_min, f_max)
                actual_shift = potential_other_clamped - get_pos(other_marker)
                self.active_drag_marker.setPos(old_v + actual_shift)
                other_marker.setPos(potential_other_clamped)
            elif self.marker_panel.btn_lock_center.isChecked():
                p1, p2 = get_pos(active_markers[0]), get_pos(active_markers[1])
                ct = (p1 + p2) / 2
                potential_other = 2 * ct - new_v
                potential_other_clamped = np.clip(potential_other, f_min, f_max)
                self.active_drag_marker.setPos(2 * ct - potential_other_clamped)
                other_marker.setPos(potential_other_clamped)
            else:
                other_v = get_pos(other_marker)
                self.active_drag_marker.setPos(new_v)
                # Flip lock ONLY when the free marker genuinely crosses the locked marker
                lock_m1 = self.marker_panel.btn_lock_m1.isChecked()
                lock_m2 = self.marker_panel.btn_lock_m2.isChecked()
                crossed = (
                    (lock_m1 and old_v >= other_v and new_v < other_v) or
                    (lock_m2 and old_v <= other_v and new_v > other_v)
                )
                if crossed:
                    self.marker_panel.flip_m_lock()
        else: self.active_drag_marker.setPos(new_v)
        self.update_marker_info()

    def update_marker_info(self):
        # Determine the display mode for the table (e.g. if we are panning/zooming, we still want to see the last marker mode's info)
        display_mode = self.interaction_mode
        if display_mode in ['ZOOM', 'MOVE']:
            display_mode = getattr(self.marker_panel, 'last_marker_mode', 'TIME')
            
        is_freq = (display_mode in ['FREQ', 'FREQ_ENDLESS'])
        is_time = (display_mode in ['TIME', 'TIME_ENDLESS'])
        is_endless = 'ENDLESS' in display_mode
        is_filter = (display_mode == 'FILTER')
        
        if display_mode == 'OVERLAY':
            overlays = getattr(self, 'overlays', [])
            if hasattr(self.marker_panel, 'update_overlay_list'):
                self.marker_panel.update_overlay_list(overlays)
            if self.interaction_mode not in ['ZOOM', 'MOVE']:
                return

        if is_endless:
            markers = self.markers_time_endless if is_time else self.markers_freq_endless
            self.marker_panel.update_endless_list(markers, display_mode)
            if self.interaction_mode not in ['ZOOM', 'MOVE']:
                self.sync_multi_row_markers()
                return

        if is_filter:
            fb = getattr(self, 'filter_bounds', []) or []
            if len(fb) == 2:
                active_values = sorted(fb)
            elif getattr(self, 'filter_region', None) and self.filter_region.isVisible():
                f1, f2 = self.filter_region.getRegion()
                active_values = sorted([f1, f2])
            elif len(fb) == 1:
                active_values = [fb[0]]
            elif getattr(self, 'filter_line', None) and self.filter_line.isVisible():
                active_values = [self.filter_line.value()]
            else:
                active_values = []
        else:
            active_markers = self.markers_freq if is_freq else self.markers_time
            get_pos = lambda m: m.value()
            active_values = sorted([get_pos(m) for m in active_markers])
        
        for widgets in self.marker_panel.widgets:
            widgets['sec'].clear()
            widgets['sam'].clear()
            widgets['inv'].clear()
        self.marker_panel.delta_sec.clear()
        self.marker_panel.delta_sam.clear()
        self.marker_panel.delta_inv.clear()
        self.marker_panel.center_sec.clear()
        self.marker_panel.center_sam.clear()
        self.marker_panel.center_inv.clear()

        for i, val in enumerate(active_values):
            if i >= 2: break
            self.marker_panel.widgets[i]['sec'].blockSignals(True)
            self.marker_panel.widgets[i]['sam'].blockSignals(True)
            if is_freq or is_filter:
                rbw = self.rate / self.fft_size
                label_val = int(round((val - (self.fc - self.rate/2)) / rbw)) + 1
                label_val = max(1, min(label_val, self.fft_size))
                inv_val = (1.0 / val) if abs(val) > 1e-12 else float('inf')
            else:
                sample = int(round(val * self.rate)) + 1
                label_val = max(1, min(sample, getattr(self, 'total_samples_in_cache', 1e9)))
                inv_val = (1.0 / val) if abs(val) > 1e-12 else float('inf')
                
            prec = int(self.settings_mgr.get("ui/label_precision", 6 if (is_freq or is_filter) else 9))
            self.marker_panel.widgets[i]['sec'].setText(f"{val:.{prec}f}")
            self.marker_panel.widgets[i]['sam'].setText(f"{label_val}")
            if inv_val == float('inf'): self.marker_panel.widgets[i]['inv'].setText("∞")
            else: self.marker_panel.widgets[i]['inv'].setText(f"{inv_val:.{prec}f}")
            self.marker_panel.widgets[i]['sec'].blockSignals(False)
            self.marker_panel.widgets[i]['sam'].blockSignals(False)

        if len(active_values) == 2:
            p1, p2 = active_values[0], active_values[1]
            self.marker_panel.delta_sec.blockSignals(True)
            self.marker_panel.delta_sam.blockSignals(True)
            self.marker_panel.center_sec.blockSignals(True)
            self.marker_panel.center_sam.blockSignals(True)

            prec = int(self.settings_mgr.get("ui/label_precision", 6 if (is_freq or is_filter) else 9))
            dt = abs(p2 - p1)
            self.marker_panel.delta_sec.setText(f"{dt:.{prec}f}")
            if dt > 1e-12: self.marker_panel.delta_inv.setText(f"{1.0/dt:.{prec}f}")
            else: self.marker_panel.delta_inv.setText("∞")
                
            cp = (p1 + p2) / 2
            self.marker_panel.center_sec.setText(f"{cp:.{prec}f}")
            if abs(cp) > 1e-12: self.marker_panel.center_inv.setText(f"{1.0/cp:.{prec}f}")
            else: self.marker_panel.center_inv.setText("∞")

            if is_freq or is_filter:
                f_min = self.fc - self.rate/2
                rbw = self.rate / self.fft_size
                s1 = int(round((p1 - f_min) / rbw)) + 1
                s2 = int(round((p2 - f_min) / rbw)) + 1
                s1, s2 = np.clip([s1, s2], 1, self.fft_size)
                ds = abs(s2 - s1) + 1
                cs = int(round((cp - f_min) / rbw)) + 1
                cs = max(1, min(cs, self.fft_size))
            else:
                s1 = int(round(p1 * self.rate)) + 1
                s2 = int(round(p2 * self.rate)) + 1
                limit = getattr(self, 'total_samples_in_cache', 1e9)
                s1, s2 = np.clip([s1, s2], 1, limit)
                ds = abs(s2 - s1) + 1
                cs = int(round(cp * self.rate)) + 1
                cs = max(1, min(cs, limit))

            self.marker_panel.delta_sam.setText(f"{ds}")
            self.marker_panel.center_sam.setText(f"{cs}")

            self.marker_panel.delta_sec.blockSignals(False)
            self.marker_panel.delta_sam.blockSignals(False)
            self.marker_panel.center_sec.blockSignals(False)
            self.marker_panel.center_sam.blockSignals(False)
        
        # Sync lock button availability conditionally (we shouldn't disable all locks just because we entered ZOOM)
        if self.interaction_mode in ['ZOOM', 'MOVE']:
            pass # Keep them as they are
        elif is_filter:
            m1_p, m2_p = (len(active_values) >= 1), (len(active_values) >= 2)
            self.marker_panel.set_locks_enabled(m1_p, m2_p)
        elif not is_endless:
            m1_p, m2_p = (len(active_values) >= 1), (len(active_values) >= 2)
            self.marker_panel.set_locks_enabled(m1_p, m2_p)

        # Keep T1/T2 and F1/F2 marker edge badges aligned with sorted M1/M2 order
        for prefix, mlist in (("T", self.markers_time), ("F", self.markers_freq)):
            for idx, m in enumerate(sorted(mlist, key=lambda item: item.value()), start=1):
                lbl = getattr(m, "label", None)
                if lbl is not None:
                    lbl.setFormat(f"{prefix}{idx}")

        self.update_grid('TIME')
        self.update_grid('FREQ')
        self.sync_multi_row_markers()

    def marker_edit_finished(self):
        sender = self.sender()
        name = sender.objectName()
        # Resolve effective mode: fall back to last_marker_mode when panning/zooming
        eff_mode = self.interaction_mode
        if eff_mode in ['ZOOM', 'MOVE']:
            eff_mode = getattr(self.marker_panel, 'last_marker_mode', 'TIME')
        is_freq = (eff_mode in ['FREQ', 'FREQ_ENDLESS'])
        is_filter = (eff_mode == 'FILTER')
        
        if is_filter:
            if not self.filter_region: return
            f1, f2 = self.filter_region.getRegion()
            active_values = sorted([f1, f2])
        else:
            active_markers = self.markers_freq if is_freq else self.markers_time
            get_pos = lambda m: m.value()
            active_values = sorted([get_pos(m) for m in active_markers])
            
        try:
            val = float(sender.text())
            f_min, f_max = self.fc - self.rate/2, self.fc + self.rate/2
            rbw = self.rate / self.fft_size
            curr_max = f_max if (is_freq or is_filter) else self.time_duration
            curr_min = f_min if (is_freq or is_filter) else 0
            
            if name.startswith('em_'):
                # Endless Marker Edit: em_{index}_{sec/sam}
                parts = name.split('_')
                idx = int(parts[1])
                unit = parts[2]
                
                active_list = self.markers_time_endless if not is_freq else self.markers_freq_endless
                if idx < len(active_list):
                    marker = active_list[idx]
                    if is_freq:
                        bin_val = max(1, min(val, self.fft_size))
                        new_p = np.clip(f_min + (bin_val - 1) * rbw if unit in ['sam', 'bin'] else val, f_min, f_max)
                    else:
                        max_s = getattr(self, 'total_samples_in_cache', 1e9)
                        s_val = np.clip(val if unit in ['sam', 'bin'] else val * self.rate + 1.0, 1, max_s)
                        new_p = np.clip((s_val - 1.0) / self.rate, 0.0, self.time_duration)
                    
                    marker.setPos(new_p)
                    oid = self._find_overlay_id_for_item(marker)
                    if oid:
                        overlay = self._get_overlay_by_id(oid)
                        if overlay:
                            if not is_freq:
                                overlay.points = [(new_p, 0.0)]
                            else:
                                overlay.points = [(0.0, new_p)]
                    self.update_marker_info()
                return

            lock_m1 = self.marker_panel.btn_lock_m1.isChecked()
            lock_m2 = self.marker_panel.btn_lock_m2.isChecked()

            if name.startswith('m') and len(active_values) > int(name[1]):
                idx, unit = int(name[1]), name[3:]
                # Respect M1/M2 locks on direct marker text edits
                if (idx == 0 and lock_m1) or (idx == 1 and lock_m2):
                    self.update_marker_info()
                    return
                if is_freq or is_filter:
                    bin_val = max(1, min(val, self.fft_size))
                    new_p = np.clip(f_min + (bin_val - 1) * rbw if unit == 'sam' else val, f_min, f_max)
                else:
                    max_s = getattr(self, 'total_samples_in_cache', 1e9)
                    s_val = np.clip(val if unit == 'sam' else val * self.rate + 1.0, 1, max_s)
                    new_p = np.clip((s_val - 1.0) / self.rate, 0.0, self.time_duration)
                
                if is_filter:
                    new_region = list(active_values)
                    old_v = new_region[idx]
                    
                    if len(new_region) == 2 and (self.marker_panel.btn_lock_delta.isChecked() or self.marker_panel.btn_lock_center.isChecked()):
                        other_idx = 1 - idx
                        other_old_v = new_region[other_idx]
                        
                        if self.marker_panel.btn_lock_delta.isChecked():
                            new_region[idx], new_region[other_idx] = self._clamp_delta_pair(
                                old_v, other_old_v, new_p, curr_min, curr_max
                            )
                        elif self.marker_panel.btn_lock_center.isChecked():
                            new_region[idx], new_region[other_idx] = self._clamp_center_pair(
                                old_v, other_old_v, new_p, curr_min, curr_max
                            )
                    else:
                        crossed = len(new_region) == 2 and (
                            (lock_m1 and idx == 1 and new_p < new_region[0]) or
                            (lock_m2 and idx == 0 and new_p > new_region[1])
                        )
                        new_region[idx] = new_p
                        if crossed:
                            self.marker_panel.flip_m_lock()
                        
                    self.filter_bounds = sorted(new_region)
                    self.filter_marker_order = list(self.filter_bounds)
                    self.filter_region.setRegion(self.filter_bounds)
                elif len(active_values) == 2:
                    sorted_markers = sorted(active_markers, key=get_pos)
                    other_idx = 1 - idx
                    old_p = active_values[idx]
                    shift = new_p - old_p
                    if self.marker_panel.btn_lock_delta.isChecked():
                        new_v_m, new_v_o = self._clamp_delta_pair(
                            old_p, active_values[other_idx], new_p, curr_min, curr_max
                        )
                        sorted_markers[idx].setPos(new_v_m)
                        sorted_markers[other_idx].setPos(new_v_o)
                    elif self.marker_panel.btn_lock_center.isChecked():
                        new_v_m, new_v_o = self._clamp_center_pair(
                            old_p, active_values[other_idx], new_p, curr_min, curr_max
                        )
                        sorted_markers[idx].setPos(new_v_m)
                        sorted_markers[other_idx].setPos(new_v_o)
                    else:
                        crossed = (
                            (lock_m1 and idx == 1 and new_p < active_values[0]) or
                            (lock_m2 and idx == 0 and new_p > active_values[1])
                        )
                        sorted_markers[idx].setPos(new_p)
                        if crossed:
                            self.marker_panel.flip_m_lock()
                else: 
                    sorted_markers = sorted(active_markers, key=get_pos)
                    sorted_markers[idx].setPos(new_p)
                    
            elif len(active_values) == 2:
                p1, p2 = active_values[0], active_values[1]
                dt_coords, ct_coords = abs(p2 - p1), (p1 + p2) / 2
                if 'delta' in name:
                    if is_freq or is_filter: new_dt_coords = np.clip((val - 1) * rbw if 'sam' in name else val, 0, self.rate)
                    else: new_dt_coords = np.clip((val - 1) / self.rate if 'sam' in name else val, 0, self.time_duration)
                    if lock_m1:
                        m1_new = p1
                        m2_new = float(np.clip(p1 + new_dt_coords, curr_min, curr_max))
                    elif lock_m2:
                        m2_new = p2
                        m1_new = float(np.clip(p2 - new_dt_coords, curr_min, curr_max))
                    else:
                        max_half = max(0.0, min(ct_coords - curr_min, curr_max - ct_coords))
                        half = min(new_dt_coords / 2.0, max_half)
                        m1_new, m2_new = ct_coords - half, ct_coords + half
                    if is_filter:
                        self.filter_bounds = sorted([m1_new, m2_new])
                        self.filter_marker_order = list(self.filter_bounds)
                        self.filter_region.setRegion(self.filter_bounds)
                    else:
                        sorted_markers = sorted(active_markers, key=get_pos)
                        sorted_markers[0].setPos(m1_new)
                        sorted_markers[1].setPos(m2_new)
                elif 'center' in name:
                    if is_freq or is_filter: new_ct_coords = np.clip((val - 1) * rbw + f_min if 'sam' in name else val, f_min, f_max)
                    else: new_ct_coords = np.clip((val - 1) / self.rate if 'sam' in name else val, 0.0, self.time_duration)
                    crossed = False
                    if lock_m1:
                        m1_new = p1
                        m2_new = float(np.clip(2 * new_ct_coords - p1, curr_min, curr_max))
                        crossed = (m2_new < m1_new)
                    elif lock_m2:
                        m2_new = p2
                        m1_new = float(np.clip(2 * new_ct_coords - p2, curr_min, curr_max))
                        crossed = (m1_new > m2_new)
                    else:
                        half = min(dt_coords / 2.0, max(0.0, (curr_max - curr_min) / 2.0))
                        clamped_ct = float(np.clip(new_ct_coords, curr_min + half, curr_max - half))
                        m1_new, m2_new = clamped_ct - half, clamped_ct + half
                    lo_v, hi_v = min(m1_new, m2_new), max(m1_new, m2_new)
                    if is_filter:
                        self.filter_bounds = [lo_v, hi_v]
                        self.filter_marker_order = list(self.filter_bounds)
                        self.filter_region.setRegion(self.filter_bounds)
                    else:
                        sorted_markers = sorted(active_markers, key=get_pos)
                        sorted_markers[0].setPos(m1_new)
                        sorted_markers[1].setPos(m2_new)
                    if crossed:
                        self.marker_panel.flip_m_lock()
            self.update_marker_info()
            if is_filter: self.on_filter_region_finished()
        except ValueError: self.update_marker_info()

    @staticmethod
    def _clamp_delta_pair(p_move, p_other, target, lo, hi):
        """Adaptively clamp a Delta-locked marker pair flush against [lo, hi]."""
        shift = target - p_move
        shift_min = max(lo - p_move, lo - p_other)
        shift_max = min(hi - p_move, hi - p_other)
        if shift_min > shift_max:
            return p_move, p_other
        actual = float(np.clip(shift, shift_min, shift_max))
        return p_move + actual, p_other + actual

    @staticmethod
    def _clamp_center_pair(p_move, p_other, target, lo, hi):
        """Adaptively clamp a Center-locked marker pair flush against [lo, hi]."""
        center = (p_move + p_other) / 2.0
        max_half = max(0.0, min(center - lo, hi - center))
        clamped_target = float(np.clip(target, center - max_half, center + max_half))
        return clamped_target, 2.0 * center - clamped_target

    def handle_lock_change(self, lock_type, checked):
        # Mutual exclusion between delta and center is already handled in the panel toggle handlers.
        # Nothing extra needed here for m1/m2 either — _clear_marker_locks does it.
        pass

    def handle_marker_clear(self, mode):
        if mode == 'FILTER':
            was_filtered = bool(getattr(self, 'filter_mode', None))
            # 1. Remove items from plot
            if self.filter_line:
                self.spectrogram_view.plot_item.removeItem(self.filter_line)
                self.filter_line = None
            if self.filter_region:
                self.spectrogram_view.plot_item.removeItem(self.filter_region)
                self.filter_region = None
            
            # 2. Reset internal state
            self.filter_bounds = []
            self.filter_marker_order = []
            self.filter_placed = False
            self.filter_placing = False
            self.filter_mode = None
            
            if hasattr(self.marker_panel, 'cb_bpf'):
                self.marker_panel.cb_bpf.blockSignals(True)
                self.marker_panel.cb_bsf.blockSignals(True)
                self.marker_panel.cb_bpf.setChecked(False)
                self.marker_panel.cb_bsf.setChecked(False)
                self.marker_panel.cb_bpf.blockSignals(False)
                self.marker_panel.cb_bsf.blockSignals(False)
                self.marker_panel.cb_bpf.setEnabled(False)
                self.marker_panel.cb_bsf.setEnabled(False)
            self.marker_panel._clear_marker_locks(mode)
            self.sync_multi_row_markers()
            if was_filtered and hasattr(self, 'start_processing'):
                self.start_processing()
        elif mode == 'TIME_ENDLESS':
            # go through the overlay system so the overlay list stays in sync
            for marker in list(self.markers_time_endless):
                # Find the matching overlay and remove it
                oid = self._find_overlay_id_for_item(marker)
                if oid:
                    self.remove_overlay(oid)
                else:
                    # Fallback: direct removal (pre-migration item)
                    self.spectrogram_view.plot_item.removeItem(marker)
            self.markers_time_endless.clear()
        elif mode == 'FREQ_ENDLESS':
            for marker in list(self.markers_freq_endless):
                oid = self._find_overlay_id_for_item(marker)
                if oid:
                    self.remove_overlay(oid)
                else:
                    self.spectrogram_view.plot_item.removeItem(marker)
            self.markers_freq_endless.clear()
        else:
            is_time = (mode == 'TIME')
            markers = self.markers_time if is_time else self.markers_freq
            for marker in markers:
                self.spectrogram_view.plot_item.removeItem(marker)
            markers.clear()
            # Disable grid when markers are cleared
            self.toggle_grid('TIME' if is_time else 'FREQ', False)
            self.marker_panel._clear_marker_locks(mode)
        self.update_marker_info()

    def remove_marker_item(self, marker, mode):
        """Remove a specific marker from the endless collections."""
        is_time = 'TIME' in mode
        active_markers = self.markers_time_endless if is_time else self.markers_freq_endless
        if marker in active_markers:
            oid = self._find_overlay_id_for_item(marker)
            if oid:
                self.remove_overlay(oid)
            else:
                self.spectrogram_view.plot_item.removeItem(marker)
                active_markers.remove(marker)
            # Renumber remaining labels and keep backing overlay display_str in sync
            for i, m in enumerate(active_markers):
                new_lbl = f"M{i+1}"
                lbl = getattr(m, 'label', None)
                if lbl is not None:
                    if hasattr(lbl, 'setFormat'):
                        lbl.setFormat(new_lbl)
                    else:
                        lbl.setText(new_lbl)
                m_oid = self._find_overlay_id_for_item(m)
                if m_oid and hasattr(self, '_get_overlay_by_id'):
                    ov = self._get_overlay_by_id(m_oid)
                    if ov is not None:
                        ov.display_str = new_lbl
            self.update_marker_info()

    def _find_overlay_id_for_item(self, item):
        """Return the overlay id whose graphics item matches *item*, or None."""
        for oid, gfx in getattr(self, '_overlay_items', {}).items():
            if gfx is item:
                return oid
        return None

    def refresh_spectrogram_markers(self):
        """Refresh pen styles and ensure line angles match the current orientation."""
        theme = self.settings_mgr.get("ui/theme", "Dark").lower()
        waterfall = self.spectrogram_view.is_waterfall
        
        style_map = {
            "SolidLine": Qt.PenStyle.SolidLine,
            "DashLine": Qt.PenStyle.DashLine,
            "DotLine": Qt.PenStyle.DotLine,
            "DashDotLine": Qt.PenStyle.DashDotLine
        }

        t_color = self.settings_mgr.get(f"ui/{theme}/time_marker_color")
        t_style = style_map.get(str(self.settings_mgr.get(f"ui/{theme}/time_marker_style")), Qt.PenStyle.DashLine)
        # Standard: time=vertical(90), waterfall: time=horizontal(0)
        t_angle = 0 if waterfall else 90
        
        f_color = self.settings_mgr.get(f"ui/{theme}/freq_marker_color")
        f_style = style_map.get(str(self.settings_mgr.get(f"ui/{theme}/freq_marker_style")), Qt.PenStyle.DashLine)
        # Standard: freq=horizontal(0), waterfall: freq=vertical(90)
        f_angle = 90 if waterfall else 0
        
        for m in list(self.markers_time) + list(getattr(self, 'markers_time_endless', [])):
            val = m.value()
            m.setPen(pg.mkPen(t_color, width=2.5, style=t_style))
            m.setAngle(t_angle)
            m.setPos(val)
            lbl = getattr(m, "label", None)
            if lbl is not None and m in self.markers_time:
                lbl.border = pg.mkPen(t_color, width=1.2)
                lbl.update()
        for m in list(self.markers_freq) + list(getattr(self, 'markers_freq_endless', [])):
            val = m.value()
            m.setPen(pg.mkPen(f_color, width=2.5, style=f_style))
            m.setAngle(f_angle)
            m.setPos(val)
            lbl = getattr(m, "label", None)
            if lbl is not None and m in self.markers_freq:
                lbl.border = pg.mkPen(f_color, width=1.2)
                lbl.update()
        self.sync_multi_row_markers()

    def sync_multi_row_markers(self):
        if hasattr(self, 'multi_row_view') and hasattr(self, 'spectrogram_stack') and self.spectrogram_stack.currentIndex() == 1:
            all_time = list(self.markers_time) + list(getattr(self, 'markers_time_endless', []))
            all_freq = list(self.markers_freq) + list(getattr(self, 'markers_freq_endless', []))

            filter_bounds_raw = getattr(self, 'filter_bounds', [])
            active_filter_region_bounds = None
            filter_line_pos = None

            if len(filter_bounds_raw) == 1:
                filter_line_pos = filter_bounds_raw[0]
                if hasattr(self, 'filter_region') and self.filter_region and self.filter_region.isVisible():
                    try:
                        active_filter_region_bounds = sorted(self.filter_region.getRegion())
                    except Exception:
                        pass
            elif len(filter_bounds_raw) == 2:
                active_filter_region_bounds = sorted(filter_bounds_raw)
            elif hasattr(self, 'filter_region') and self.filter_region and self.filter_region.isVisible():
                try:
                    active_filter_region_bounds = sorted(self.filter_region.getRegion())
                except Exception:
                    pass

            if filter_line_pos is None and hasattr(self, 'filter_line') and self.filter_line and self.filter_line.isVisible():
                try:
                    filter_line_pos = self.filter_line.value()
                except Exception:
                    pass

            self.multi_row_view.sync_markers(
                all_time, all_freq,
                self.spectrogram_view.is_waterfall,
                self.settings_mgr.get("ui/theme", "Dark").lower(),
                self.settings_mgr,
                grid_time=getattr(self, 'grid_lines_time', []) if getattr(self, 'grid_time_enabled', False) else [],
                grid_freq=getattr(self, 'grid_lines_freq', []) if getattr(self, 'grid_freq_enabled', False) else [],
                filter_bounds=active_filter_region_bounds,
                filter_line_pos=filter_line_pos
            )

    def _ensure_filter_line(self, val, waterfall, show=True):
        """Ensure `self.filter_line` exists with the angle matching `waterfall`, is attached, and positioned at `val`."""
        filter_line_angle = 90 if waterfall else 0
        if not getattr(self, 'filter_line', None):
            self.filter_line = pg.InfiniteLine(
                angle=filter_line_angle,
                pen=pg.mkPen('#ff6400', width=2, style=Qt.PenStyle.DashLine),
            )
            self.filter_line.setZValue(10)
        else:
            self.filter_line.setAngle(filter_line_angle)
        if self.filter_line not in self.spectrogram_view.plot_item.items:
            self.spectrogram_view.plot_item.addItem(self.filter_line)
        self.filter_line.setPos(val)
        if show:
            self.filter_line.show()
        else:
            self.filter_line.hide()

    def _ensure_filter_region(self, bounds, waterfall, show=True):
        """Ensure `self.filter_region` exists with the orientation matching `waterfall` and is attached."""
        filter_orient = 'vertical' if waterfall else 'horizontal'
        sorted_bounds = sorted(bounds)
        if getattr(self, 'filter_region', None) is not None:
            if getattr(self.filter_region, 'orientation', None) != filter_orient:
                if self.filter_region in self.spectrogram_view.plot_item.items:
                    self.spectrogram_view.plot_item.removeItem(self.filter_region)
                self.filter_region = None

        if not getattr(self, 'filter_region', None):
            self.filter_region = pg.LinearRegionItem(
                values=sorted_bounds, orientation=filter_orient,
                brush=pg.mkBrush(255, 100, 0, 40), pen=pg.mkPen('#ff6400', width=2),
                movable=False
            )
            self.filter_region.setZValue(9)
            self.filter_region.sigRegionChanged.connect(self.on_filter_region_changed)
            self.filter_region.sigRegionChangeFinished.connect(self.on_filter_region_finished)
        if self.filter_region not in self.spectrogram_view.plot_item.items:
            self.spectrogram_view.plot_item.addItem(self.filter_region)
        self.filter_region.setRegion(sorted_bounds)
        if show:
            self.filter_region.show()
        else:
            self.filter_region.hide()

    def restore_1row_filter_ui(self):
        """Ensure 1-row filter_region and filter_line match orientation; show only in FILTER mode."""
        bounds = getattr(self, 'filter_bounds', None) or []
        waterfall = self.spectrogram_view.is_waterfall
        in_filter_mode = (getattr(self, 'interaction_mode', None) == 'FILTER')

        if len(bounds) == 1:
            self._ensure_filter_line(bounds[0], waterfall, show=in_filter_mode)
            if getattr(self, 'filter_region', None):
                self.filter_region.hide()
        elif len(bounds) == 2:
            if getattr(self, 'filter_line', None):
                self.filter_line.hide()
            self._ensure_filter_region(bounds, waterfall, show=in_filter_mode)
        else:
            if getattr(self, 'filter_line', None):
                self.filter_line.hide()
            if getattr(self, 'filter_region', None):
                self.filter_region.hide()
