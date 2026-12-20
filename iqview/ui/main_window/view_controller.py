import os
import pyqtgraph as pg
import numpy as np
from PyQt6.QtCore import Qt, QTimer, QObject
from PyQt6.QtWidgets import QFileDialog, QMessageBox
from iqview.utils.helpers import (
    DTYPE_MAP, AUDIO_EXTENSIONS, SIGMF_EXTENSIONS,
    canonicalize_type_str, resolve_binary_type,
    detect_type_from_ext, detect_params_from_filename,
    load_mat_file, load_audio_file, MatFileFormatError,
    load_r3f_file, R3FFileFormatError,
    load_sigmf_file, SigMFFileFormatError,
)
from ..detached_window import DetachedViewWindow

class ViewControllerMixin:
    def on_parameters_changed(self, params):
        old_rate, old_fc = self.rate, self.fc
        old_norm_db = getattr(self, 'norm_db', 0.0)

        try:
            new_rate = float(params['fs'])
            new_fc = float(params['fc'])
            new_norm_db = float(params.get('norm_db', 0.0))
        except (KeyError, TypeError, ValueError):
            if hasattr(self, 'sidebar'):
                self.sidebar.update_params(fs=old_rate, fc=old_fc, norm_db=old_norm_db)
            return

        if not np.isfinite(new_rate) or new_rate <= 0.0 or not np.isfinite(new_fc) or not np.isfinite(new_norm_db):
            if hasattr(self, 'sidebar'):
                self.sidebar.update_params(fs=old_rate, fc=old_fc, norm_db=old_norm_db)
            return

        rate_changed = (old_rate != new_rate)
        fc_changed = (old_fc != new_fc)
        norm_changed = (old_norm_db != new_norm_db)
        in_multirow = (
            getattr(self, '_multirow_num_rows', 1) > 1
            or (hasattr(self, 'spectrogram_stack') and self.spectrogram_stack.currentIndex() == 1)
        )

        needs_reprocess = (self.fft_size != params['fft_size'] or 
                           self.overlap_percent != params['overlap_percent'] or
                           self.window_type != params['window_type'] or
                           getattr(self, 'window_size', None) != params.get('window_size', params['fft_size']) or
                           norm_changed or
                           (in_multirow and (rate_changed or fc_changed)))
        
        self.rate, self.fc = new_rate, new_fc
        self.norm_db = new_norm_db
        self.fft_size, self.window_type, self.overlap_percent = params['fft_size'], params['window_type'], params['overlap_percent']
        self.window_size = params.get('window_size', params['fft_size'])

        # Invalidate cached baseband IQ on all overlays when fs, fc, or norm_db changes
        if rate_changed or fc_changed or norm_changed:
            for ov in getattr(self, 'overlays', []):
                ov.iq = None
                ov.fs = None
        
        if hasattr(self, '_add_recent_file') and getattr(self, 'file_path', None):
            self._add_recent_file(self.file_path, type_str=getattr(self, 'current_type_str', None), fs=self.rate, fc=self.fc)

        # When sample rate (fs) changes, PSD (dB/Hz) shifts by -10*log10(new_fs / old_fs)
        delta_psd = 0.0
        if old_rate > 0 and self.rate > 0 and old_rate != self.rate:
            delta_psd = float(-10.0 * np.log10(self.rate / old_rate))
        
        # When normalization factor changes, dB values shift by -(new_norm_db - old_norm_db)
        delta_norm = float(new_norm_db - old_norm_db)
        total_delta_db = delta_psd - delta_norm

        if total_delta_db != 0.0:
            if hasattr(self, 'spectrogram_view') and hasattr(self.spectrogram_view, 'shift_level_scale'):
                self.spectrogram_view.shift_level_scale(total_delta_db)
            
        # Remap current view, markers, endless markers, and filter bounds BEFORE reprocessing
        # so lazy/viewport/filter workers read the updated coordinates.
        old_duration = getattr(self, 'time_duration', 0.0)
        waterfall = self.spectrogram_view.is_waterfall
        scale_t = 1.0
        if old_duration > 0 and old_rate > 0:
            old_bottom = old_fc - old_rate / 2

            # Recompute duration: sample count stays the same, only rate changed
            if hasattr(self, 'total_samples_in_cache') and self.total_samples_in_cache:
                self.time_duration = self.total_samples_in_cache / self.rate
            else:
                self.time_duration = (old_duration * old_rate) / self.rate
            scale_t = self.time_duration / old_duration

            # Also update the viewport full-range records used by zoom-out
            self.spectrogram_view.full_t_range = (0.0, self.time_duration)
            self.spectrogram_view.full_f_range = (self.fc - self.rate / 2,
                                                   self.fc + self.rate / 2)

            vr = self.spectrogram_view.plot_item.viewRange()
            if waterfall:
                # X = freq, Y = time
                rel_f_min = (vr[0][0] - (old_fc - old_rate/2)) / old_rate
                rel_f_max = (vr[0][1] - (old_fc - old_rate/2)) / old_rate
                rel_t_min, rel_t_max = vr[1][0] / old_duration, vr[1][1] / old_duration
            else:
                rel_t_min, rel_t_max = vr[0][0] / old_duration, vr[0][1] / old_duration
                rel_f_min = (vr[1][0] - old_bottom) / old_rate
                rel_f_max = (vr[1][1] - old_bottom) / old_rate

            new_bottom = self.fc - self.rate / 2
            self.spectrogram_view.view_box.setLimits(xMin=None, xMax=None, yMin=None, yMax=None)
            if waterfall:
                self.spectrogram_view.plot_item.setXRange(
                    new_bottom + rel_f_min * self.rate,
                    new_bottom + rel_f_max * self.rate, padding=0)
                self.spectrogram_view.plot_item.setYRange(
                    rel_t_min * self.time_duration,
                    rel_t_max * self.time_duration, padding=0)
            else:
                self.spectrogram_view.plot_item.setXRange(
                    rel_t_min * self.time_duration, rel_t_max * self.time_duration, padding=0)
                self.spectrogram_view.plot_item.setYRange(
                    new_bottom + rel_f_min * self.rate,
                    new_bottom + rel_f_max * self.rate, padding=0)
            self.spectrogram_view.update_view_limits()

            if rate_changed or fc_changed:
                for marker in self.markers_time:
                    marker.setPos(marker.value() * scale_t)
                for marker in getattr(self, 'markers_time_endless', []):
                    marker.setPos(marker.value() * scale_t)
                for marker in self.markers_freq:
                    rel_f = (marker.value() - old_bottom) / old_rate
                    marker.setPos(new_bottom + rel_f * self.rate)
                for marker in getattr(self, 'markers_freq_endless', []):
                    rel_f = (marker.value() - old_bottom) / old_rate
                    marker.setPos(new_bottom + rel_f * self.rate)

                # Keep endless-marker backing overlays aligned with remapped markers
                for ov in getattr(self, 'overlays', []):
                    if getattr(ov, 'shape', None) == 'LINE' and getattr(ov, 't_start', None) is not None:
                        ov.t_start = float(ov.t_start) * scale_t
                        if getattr(ov, 't_end', None) is not None:
                            ov.t_end = float(ov.t_end) * scale_t
                    elif getattr(ov, 'shape', None) == 'HLINE' and getattr(ov, 'f_start', None) is not None:
                        rel_f = (float(ov.f_start) - old_bottom) / old_rate
                        ov.f_start = new_bottom + rel_f * self.rate
                        if getattr(ov, 'f_end', None) is not None:
                            rel_fe = (float(ov.f_end) - old_bottom) / old_rate
                            ov.f_end = new_bottom + rel_fe * self.rate

                # Remap active filter bounds and visuals so BPF/BSF stays locked to the same relative band
                if getattr(self, 'filter_bounds', None):
                    self.filter_bounds = [
                        new_bottom + ((b - old_bottom) / old_rate) * self.rate
                        for b in self.filter_bounds
                    ]
                    if len(self.filter_bounds) == 2 and getattr(self, 'filter_region', None):
                        self.filter_region.setRegion(sorted(self.filter_bounds))
                    elif len(self.filter_bounds) == 1 and getattr(self, 'filter_line', None):
                        self.filter_line.setPos(self.filter_bounds[0])

                if in_multirow and hasattr(self, 'multi_row_view'):
                    f_cur = getattr(self.multi_row_view, '_current_freq_range', None)
                    if f_cur is not None:
                        self.multi_row_view._current_freq_range = (
                            new_bottom + ((f_cur[0] - old_bottom) / old_rate) * self.rate,
                            new_bottom + ((f_cur[1] - old_bottom) / old_rate) * self.rate,
                        )

        if needs_reprocess:
            self.full_spectrogram_cache = None
            self._full_spec_t_range = None
            self.start_processing()
        elif old_duration > 0 and old_rate > 0:
            if getattr(self, 'full_spectrogram_cache', None) is not None:
                if total_delta_db != 0.0:
                    self.full_spectrogram_cache = self.full_spectrogram_cache + np.float32(total_delta_db)
                cached_tr = getattr(self, '_full_spec_t_range', None)
                if cached_tr is not None:
                    t0, t1 = cached_tr[0] * scale_t, cached_tr[1] * scale_t
                    self._full_spec_t_range = (t0, t1)
                else:
                    t0, t1 = 0.0, self.time_duration
                self.spectrogram_view.update_spectrogram(
                    self.full_spectrogram_cache, self.fc, self.rate, t0, t1,
                    auto_range=False, total_duration=self.time_duration
                )
            elif getattr(self.spectrogram_view, '_last_spectrogram', None) is not None:
                if total_delta_db != 0.0:
                    self.spectrogram_view._last_spectrogram = self.spectrogram_view._last_spectrogram + np.float32(total_delta_db)
                t0 = (self.spectrogram_view._last_t_start or 0.0) * scale_t
                t1 = (self.spectrogram_view._last_t_end or old_duration) * scale_t
                self.spectrogram_view.update_lazy_tile(
                    self.spectrogram_view._last_spectrogram, self.fc, self.rate, t0, t1, auto_range=False
                )

        if in_multirow and hasattr(self, 'sync_multi_row_markers'):
            self.sync_multi_row_markers()
        self.update_marker_info()

    def set_interaction_mode(self, mode):
        self.interaction_mode = mode
        self.zoom_mode = (mode == 'ZOOM')
        if mode not in ('ZOOM', 'MOVE'):
            self._prev_interaction_mode = mode
            self._zoom_key_held = False
            self._move_key_held = False
        
        self.refresh_cursor()
        self.marker_panel.update_headers(mode)
        self.update_marker_info()
        
        # Handle Filter Region Toggle Visibility
        if hasattr(self.marker_panel, 'filter_container'):
            self.marker_panel.filter_container.setVisible(mode == 'FILTER')

        # Handle Filter Region Visibility & Interaction
        b_len = len(getattr(self, 'filter_bounds', []))
        if self.filter_region:
            if mode == 'FILTER' and (getattr(self, 'filter_placed', False) or b_len == 1):
                self.filter_region.show()
                # Use our custom hit-testing and dragging logic instead of pg regional movement
                self.filter_region.setMovable(False)
            else:
                self.filter_region.hide()
                self.filter_region.setMovable(False)
        
        if hasattr(self, 'filter_line') and self.filter_line:
            if mode == 'FILTER' and b_len == 1 and not self.filter_region.isVisible():
                self.filter_line.show()
            else:
                self.filter_line.hide()

    def on_filter_changed(self, mode):
        self.filter_mode = mode
        self.full_spectrogram_cache = None
        if self.filter_region:
            if mode and getattr(self, 'filter_placed', False):
                self.filter_region.show()
            elif not mode and getattr(self, 'interaction_mode', None) != 'FILTER':
                self.filter_region.hide()
        
        # Trigger reprocessing if we have data
        if self._has_data():
            self.start_processing()

    def on_filter_region_changed(self):
        # Update marker table in real-time when the region is dragged
        self.update_marker_info()

    def on_filter_region_finished(self):
        # Sync bounds if region exists
        if self.filter_region:
            new_bounds = sorted(list(self.filter_region.getRegion()))
            
            # Map old values to new ones in the order list
            if hasattr(self, 'filter_marker_order') and len(self.filter_marker_order) == 2:
                old_sorted = sorted(self.filter_bounds)
                for i in range(2):
                    if i < len(old_sorted) and i < len(new_bounds):
                        old_v = old_sorted[i]
                        new_v = new_bounds[i]
                        if old_v in self.filter_marker_order:
                            oidx = self.filter_marker_order.index(old_v)
                            self.filter_marker_order[oidx] = new_v
            
            self.filter_bounds = new_bounds
            
        # Trigger reprocessing when the user finishes dragging the region
        if getattr(self, 'filter_mode', None) and self._has_data():
            self.start_processing()

    def on_multirow_changed(self, params):
        """Slot for SidePanel.multirowChanged signal.

        Validates / auto-computes missing values, stores them, and triggers
        reprocessing.  Also switches the QStackedWidget back to the standard
        view when num_rows <= 1.
        """
        num_rows     = max(1, params.get('num_rows', 1))
        start_sample = max(0, params.get('start_sample', 0))
        spr          = max(0, params.get('samples_per_row', 0))
        period       = max(0, params.get('period', 0))

        # Clamp/validate frequency boundaries to [fc - fs/2, fc + fs/2]
        f_min_def = self.fc - self.rate / 2.0
        f_max_def = self.fc + self.rate / 2.0

        f_min = params.get('freq_min', f_min_def)
        f_max = params.get('freq_max', f_max_def)

        f_min = float(np.clip(f_min, f_min_def, f_max_def - 1.0))
        f_max = float(np.clip(f_max, f_min + 1.0, f_max_def))

        # Push back validated bounds to sidebar inputs
        if hasattr(self, 'sidebar') and hasattr(self.sidebar, 'freq_min_edit'):
            self.sidebar.freq_min_edit.set_hz(f_min)
            self.sidebar.freq_max_edit.set_hz(f_max)

        prev_num_rows = getattr(self, '_multirow_num_rows', 1)

        if num_rows <= 1:
            # Return to single-row / standard mode
            was_multirow = (prev_num_rows > 1) or (
                hasattr(self, 'spectrogram_stack') and self.spectrogram_stack.currentIndex() == 1
            )
            self._multirow_num_rows = 1
            if was_multirow and hasattr(self, '_stop_all_workers'):
                self._stop_all_workers()
            if hasattr(self, 'spectrogram_stack'):
                self.spectrogram_stack.setCurrentIndex(0)
            if was_multirow and hasattr(self, 'restore_1row_filter_ui'):
                self.restore_1row_filter_ui()
            if hasattr(self, 'spectrogram_view') and self.spectrogram_view:
                waterfall = self.spectrogram_view.is_waterfall
                rate = max(getattr(self, 'rate', 1.0), 1.0)
                if spr > 0:
                    t_min = start_sample / rate
                    t_max = (start_sample + spr) / rate
                    if waterfall:
                        self.spectrogram_view.plot_item.setXRange(f_min, f_max, padding=0)
                        self.spectrogram_view.plot_item.setYRange(t_min, t_max, padding=0)
                    else:
                        self.spectrogram_view.plot_item.setXRange(t_min, t_max, padding=0)
                        self.spectrogram_view.plot_item.setYRange(f_min, f_max, padding=0)
                else:
                    if waterfall:
                        self.spectrogram_view.plot_item.setXRange(f_min, f_max, padding=0)
                    else:
                        self.spectrogram_view.plot_item.setYRange(f_min, f_max, padding=0)
            if was_multirow:
                if hasattr(self, 'update_grid'):
                    self.update_grid('TIME', force=True)
                    self.update_grid('FREQ', force=True)
                if self._has_data():
                    self.start_processing()
            return

        prev_start    = getattr(self, '_multirow_start_sample', 0)
        prev_spr      = getattr(self, '_multirow_samples_per_row', 0)
        prev_period   = getattr(self, '_multirow_period', 0)

        entering_multi_row = (prev_num_rows <= 1 and num_rows > 1)

        if entering_multi_row:
            # Transitioning from 1-row mode to multi-row mode:
            # Preserve an intentional zoomed-in window when subsequent rows still
            # have data, but when unzoomed (or when Row 1 alone reaches EOF) split
            # the visible span evenly across num_rows so Rows 2..N are populated.
            total = self.get_total_samples() if self._has_data() else 0
            if hasattr(self, 'spectrogram_view') and hasattr(self.spectrogram_view, 'plot_item'):
                vr = self.spectrogram_view.plot_item.viewRange()
                waterfall = self.spectrogram_view.is_waterfall
                axis_vr = vr[1] if waterfall else vr[0]
                full_dur = float(getattr(self, 'time_duration', 1.0))
                t_min = max(0.0, float(axis_vr[0]))
                t_max = min(full_dur, float(axis_vr[1]))
                start_sample = max(0, int(round(t_min * self.rate)))
                vis_samples = max(1, int(round((t_max - t_min) * self.rate)))
                remaining = max(0, total - start_sample) if total > 0 else 0
                is_full_view = full_dur > 0 and (t_max - t_min) >= 0.98 * full_dur
                if is_full_view and total > 0:
                    start_sample = 0
                    spr = max(1, total // num_rows)
                elif remaining > 0 and vis_samples >= remaining:
                    spr = max(1, remaining // num_rows)
                else:
                    spr = vis_samples
            elif spr <= 0 and total > 0:
                start_sample = 0
                spr = max(1, total // num_rows)
            elif spr <= 0:
                start_sample = 0
                spr = 100000

            # Only period changes when switching from 1 row to multiple (period = spr)
            period = spr

            if hasattr(self, 'sidebar'):
                self.sidebar.update_multirow_defaults(spr, period, start_sample=start_sample)
        else:
            # Transitioning between multi-row counts (N1 > 1 -> N2 > 1):
            # If changing row count, start_sample, spr, and period stay the same!
            if num_rows != prev_num_rows:
                start_sample = prev_start
                spr = prev_spr if prev_spr > 0 else (self.get_total_samples() // num_rows if self._has_data() else 100000)
                period = prev_period if prev_period > 0 else spr
            else:
                if spr <= 0:
                    spr = prev_spr if prev_spr > 0 else (self.get_total_samples() // num_rows if self._has_data() else 100000)
                if period <= 0:
                    period = prev_period if prev_period > 0 else spr

            if hasattr(self, 'sidebar'):
                self.sidebar.update_multirow_defaults(spr, period, start_sample=start_sample)

        # Check if processing parameters changed
        needs_reprocess = (
            num_rows != prev_num_rows or
            start_sample != prev_start or
            spr != prev_spr or
            period != prev_period
        )

        self._multirow_num_rows       = num_rows
        self._multirow_start_sample   = start_sample
        self._multirow_samples_per_row = spr
        self._multirow_period         = period

        if hasattr(self, 'multi_row_view'):
            if needs_reprocess:
                self.multi_row_view._current_rel_time = (0.0, 1.0)
            self.multi_row_view.set_freq_range(f_min, f_max)

        if needs_reprocess and self._has_data():
            self.full_spectrogram_cache = None
            self.start_processing()

    def refresh_cursor(self):
        active_tab = self.tabs.currentWidget()
        if active_tab and active_tab != self.spectrogram_view:
            if hasattr(active_tab, 'refresh_cursor'):
                active_tab.refresh_cursor()
                return # Active tab handles its own cursor
        
        if hasattr(self, 'zoom_mode') and self.zoom_mode:
            self.spectrogram_view.setCursor(Qt.CursorShape.CrossCursor)
        elif self.interaction_mode in ['TIME', 'FREQ', 'FILTER']:
            self.spectrogram_view.setCursor(Qt.CursorShape.CrossCursor)
        elif self.interaction_mode == 'OVERLAY':
            self.spectrogram_view.setCursor(Qt.CursorShape.CrossCursor)
        elif self.interaction_mode == 'MOVE':
            self.spectrogram_view.setCursor(Qt.CursorShape.SizeAllCursor)
        else:
            self.spectrogram_view.setCursor(Qt.CursorShape.ArrowCursor)

    def _confirm_large_segment(self, start_t, end_t, tab_name) -> bool:
        """
        Warns the user if they are trying to open a large segment in a popup tab.
        Returns True if it's safe/approved to proceed, False otherwise.
        """
        num_samples = int(round(abs(end_t - start_t) * self.rate))
        # Warn if segment is larger than 10 million samples
        WARNING_THRESHOLD = 10_000_000
        if num_samples > WARNING_THRESHOLD:
            from PyQt6.QtWidgets import QMessageBox
            reply = QMessageBox.question(
                self, "Large Segment Warning",
                f"You are opening a segment with {num_samples:,} samples in the {tab_name} tab.\n\n"
                "Opening segments larger than 10,000,000 samples can cause significant lag or crash the application.\n\n"
                "Do you want to proceed?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No
            )
            return reply == QMessageBox.StandardButton.Yes
        return True

    def _get_analysis_segment_range(self):
        """Return clamped (start_t, end_t) for opening analysis tabs, or None if no data is loaded."""
        if not self._has_data():
            return None
        markers = self.markers_time
        if len(markers) >= 2:
            sorted_m = sorted(markers, key=lambda m: m.value())
            start_t, end_t = float(sorted_m[0].value()), float(sorted_m[1].value())
        elif (
            hasattr(self, 'spectrogram_stack')
            and self.spectrogram_stack.currentIndex() == 1
            and hasattr(self, 'multi_row_view')
            and getattr(self.multi_row_view, 'rows', None)
        ):
            t_mins = [float(r['t_start']) for r in self.multi_row_view.rows]
            t_maxs = [float(r['t_end']) for r in self.multi_row_view.rows]
            start_t, end_t = min(t_mins), max(t_maxs)
        else:
            xr, yr = self.spectrogram_view.view_box.viewRange()
            time_range = yr if self.spectrogram_view.is_waterfall else xr
            start_t, end_t = min(float(time_range[0]), float(time_range[1])), max(float(time_range[0]), float(time_range[1]))
        full_dur = float(getattr(self, 'time_duration', 0.0) or 0.0)
        start_t = max(0.0, start_t)
        if full_dur > 0.0:
            end_t = min(full_dur, end_t)
            start_t = min(start_t, end_t)
        return start_t, end_t

    def open_time_domain_tab(self):
        """Extracts the IQ data between the two time markers (or active view range) and opens it in a new tab."""
        bounds = self._get_analysis_segment_range()
        if bounds is None:
            return
        start_t, end_t = bounds
        
        if not self._confirm_large_segment(start_t, end_t, "Time Domain"):
            return

        segment = self.extract_iq_segment(start_t, end_t)
        if segment is not None:
            from ..time_domain.view import TimeDomainView
            view = TimeDomainView(segment, start_t, self.rate, parent_window=self)
            self.tabs.addTab(view, "Time Domain")
            self.tabs.setCurrentWidget(view)
            self.update_tab_names()

    def open_frequency_domain_tab(self):
        """Extracts IQ data for the selected time range and opens a Frequency Domain analysis tab."""
        bounds = self._get_analysis_segment_range()
        if bounds is None:
            return
        start_t, end_t = bounds
            
        if not self._confirm_large_segment(start_t, end_t, "Frequency Domain"):
            return

        segment = self.extract_iq_segment(start_t, end_t)
        if segment is not None:
            from ..frequency_domain.view import FrequencyDomainView
            view = FrequencyDomainView(segment, self.fc, self.rate, parent_window=self)
            self.tabs.addTab(view, "Freq Domain")
            self.tabs.setCurrentWidget(view)
            self.update_tab_names()

    def open_eye_diagram_tab(self):
        """Extracts IQ data for the selected time range and opens an Eye Diagram tab."""
        bounds = self._get_analysis_segment_range()
        if bounds is None:
            return
        start_t, end_t = bounds

        if not self._confirm_large_segment(start_t, end_t, "Eye Diagram"):
            return

        segment = self.extract_iq_segment(start_t, end_t)
        if segment is not None:
            from ..eye_diagram_dialog import EyeDiagramView
            view = EyeDiagramView(segment, self.rate, parent_window=self)
            self.tabs.addTab(view, "Eye Diagram")
            self.tabs.setCurrentWidget(view)
            self.update_tab_names()

    def open_constellation_tab(self):
        """Extracts IQ data for the selected time range and opens a Constellation / Scatter Plot tab."""
        bounds = self._get_analysis_segment_range()
        if bounds is None:
            return
        start_t, end_t = bounds

        if not self._confirm_large_segment(start_t, end_t, "Scatter Plot"):
            return

        segment = self.extract_iq_segment(start_t, end_t)
        if segment is not None:
            from ..constellation_dialog import ConstellationView
            view = ConstellationView(segment, self.rate, parent_window=self)
            self.tabs.addTab(view, "Scatter Plot")
            self.tabs.setCurrentWidget(view)
            self.update_tab_names()

    def undock_tab(self, index, initial_pos=None):
        """Moves a tab from the QTabWidget to a standalone window.
        
        Args:
            index:       Tab index to undock (must be > 0).
            initial_pos: Optional QPoint for the new window's top-left corner.
                         When provided the window is positioned before show() so
                         it appears exactly where the user released the drag.
        """
        if index <= 0: return  # Don't undock spectrogram

        widget = self.tabs.widget(index)
        if not widget: return

        # Remove from tabs without deleting
        self.tabs.removeTab(index)

        # Create detached window — position is applied inside __init__ before show()
        dv = DetachedViewWindow(widget, self, initial_pos=initial_pos)
        self.detached_views.append(dv)

        self.update_tab_names()

    def dock_view(self, widget):
        """Moves a view from a standalone window back to the QTabWidget."""
        # Find the detached window containing this widget
        target_dv = None
        for dv in self.detached_views:
            if dv.view == widget:
                target_dv = dv
                break

        if not target_dv: return

        # IMPORTANT: reparent the widget away from the detached window BEFORE
        # closing it.  QMainWindow takes ownership of its central widget, so
        # calling close() (or setCentralWidget(None)) would delete the widget.
        # setParent(None) breaks the parent-child link so Qt won't destroy it.
        widget.hide()
        widget.setParent(None)
        if hasattr(target_dv, '_orig_object_name'):
            widget.setObjectName(target_dv._orig_object_name)
        target_dv.view = None

        # Close the now-empty detached window (closeEvent is a no-op because
        # we already removed it from detached_views before close()).
        self.detached_views.remove(target_dv)
        target_dv.close()

        # Add back to tabs
        from ..time_domain.view import TimeDomainView
        from ..frequency_domain.view import FrequencyDomainView
        from ..eye_diagram_dialog import EyeDiagramView
        from ..constellation_dialog import ConstellationView
        from ..plugin_plot_view import PluginPlotView

        if isinstance(widget, TimeDomainView):
            label = "Time Domain"
        elif isinstance(widget, FrequencyDomainView):
            label = "Freq Domain"
        elif isinstance(widget, EyeDiagramView):
            label = "Eye Diagram"
        elif isinstance(widget, ConstellationView):
            label = "Scatter Plot"
        elif isinstance(widget, PluginPlotView):
            label = getattr(widget, '_custom_tab_title', None) or "Plugin Plot"
        else:
            label = getattr(widget, '_custom_tab_title', None) or "Plot"
        self.tabs.addTab(widget, label)
        self.tabs.setCurrentWidget(widget)
        self.update_tab_names()

    def reset_zoom(self):
        active_tab = self.tabs.currentWidget()
        if active_tab and active_tab != self.spec_tab_page and hasattr(active_tab, 'reset_zoom'):
            active_tab.reset_zoom()
        elif hasattr(self, 'spectrogram_stack') and self.spectrogram_stack.currentIndex() == 1:
            self.multi_row_view.reset_zoom()
        else:
            self.push_zoom_state()
            self._zoom_to_full_range()

    def reset_zoom_x(self):
        active_tab = self.tabs.currentWidget()
        if active_tab and active_tab != self.spec_tab_page and hasattr(active_tab, 'reset_zoom_x'):
            active_tab.reset_zoom_x()
        elif hasattr(self, 'spectrogram_stack') and self.spectrogram_stack.currentIndex() == 1:
            self.multi_row_view.reset_zoom_x()
        else:
            self.push_zoom_state()
            sv = self.spectrogram_view
            if sv.is_waterfall:
                # In waterfall, X=freq — reset the freq axis
                f0, f1 = sv.full_f_range
                if f1 > f0:
                    sv.plot_item.setXRange(f0, f1, padding=0)
                else:
                    sv.plot_item.enableAutoRange(axis='x')
            else:
                t0, t1 = sv.full_t_range
                if t1 > t0:
                    sv.plot_item.setXRange(t0, t1, padding=0)
                else:
                    sv.plot_item.enableAutoRange(axis='x')

    def reset_zoom_y(self):
        active_tab = self.tabs.currentWidget()
        if active_tab and active_tab != self.spec_tab_page and hasattr(active_tab, 'reset_zoom_y'):
            active_tab.reset_zoom_y()
        elif hasattr(self, 'spectrogram_stack') and self.spectrogram_stack.currentIndex() == 1:
            self.multi_row_view.reset_zoom_y()
        else:
            self.push_zoom_state()
            sv = self.spectrogram_view
            if sv.is_waterfall:
                # In waterfall, Y=time — reset the time axis
                t0, t1 = sv.full_t_range
                if t1 > t0:
                    sv.plot_item.setYRange(t0, t1, padding=0)
                else:
                    sv.plot_item.enableAutoRange(axis='y')
            else:
                f0, f1 = sv.full_f_range
                if f1 > f0:
                    sv.plot_item.setYRange(f0, f1, padding=0)
                else:
                    sv.plot_item.enableAutoRange(axis='y')

    def _zoom_to_full_range(self):
        """Zoom to the full file extent using full_t_range / full_f_range.
        Falls back to autoRange() if the ranges aren't set yet."""
        sv = self.spectrogram_view
        t0, t1 = sv.full_t_range
        f0, f1 = sv.full_f_range
        if t1 > t0 and f1 > f0:
            if sv.is_waterfall:
                sv.plot_item.setXRange(f0, f1, padding=0)
                sv.plot_item.setYRange(t0, t1, padding=0)
            else:
                sv.plot_item.setXRange(t0, t1, padding=0)
                sv.plot_item.setYRange(f0, f1, padding=0)
        else:
            sv.plot_item.autoRange()

    def handle_zoom_rectangle(self, rect, zoom_type='BOTH', source_vb=None, **kwargs):
        active_tab = self.tabs.currentWidget()
        if active_tab and active_tab != self.spec_tab_page and hasattr(active_tab, 'handle_zoom_rectangle'):
            active_tab.handle_zoom_rectangle(rect, zoom_type, source_vb=source_vb)
        elif hasattr(self, 'spectrogram_stack') and self.spectrogram_stack.currentIndex() == 1:
            self.multi_row_view.handle_zoom_rectangle(rect, zoom_type, source_vb=source_vb)
        else:
            if rect.width() <= 0 and zoom_type != 'Y_ONLY': return
            if rect.height() <= 0 and zoom_type != 'X_ONLY': return
            self.push_zoom_state()
            if zoom_type == 'Y_ONLY': self.spectrogram_view.plot_item.setYRange(rect.top(), rect.bottom(), padding=0)
            elif zoom_type == 'X_ONLY': self.spectrogram_view.plot_item.setXRange(rect.left(), rect.right(), padding=0)
            else: self.spectrogram_view.plot_item.setRange(rect, padding=0)

    def fit_to_markers(self):
        active_tab = self.tabs.currentWidget()
        if active_tab and active_tab != self.spec_tab_page and hasattr(active_tab, 'fit_to_markers'):
            active_tab.fit_to_markers()
            return

        is_freq = (self.interaction_mode in ['FREQ', 'FREQ_ENDLESS'])
        is_endless = 'ENDLESS' in self.interaction_mode
        if is_endless:
            active_markers = self.markers_freq_endless if is_freq else self.markers_time_endless
        else:
            active_markers = self.markers_freq if is_freq else self.markers_time

        if hasattr(self, 'spectrogram_stack') and self.spectrogram_stack.currentIndex() == 1:
            self.multi_row_view.fit_to_markers(active_markers)
            return

        if len(active_markers) >= 2:
            vals = [float(m.value()) for m in active_markers]
            v_min, v_max = min(vals), max(vals)
            if v_max <= v_min:
                return
            self.push_zoom_state()
            waterfall = self.spectrogram_view.is_waterfall
            if is_freq:
                # freq axis: Y in standard, X in waterfall
                if waterfall:
                    self.spectrogram_view.plot_item.setXRange(v_min, v_max, padding=0)
                else:
                    self.spectrogram_view.plot_item.setYRange(v_min, v_max, padding=0)
            else:
                # time axis: X in standard, Y in waterfall
                if waterfall:
                    self.spectrogram_view.plot_item.setYRange(v_min, v_max, padding=0)
                else:
                    self.spectrogram_view.plot_item.setXRange(v_min, v_max, padding=0)

    def clear_all_markers(self, _checked=False, *, _reprocess=True):
        # Clear time / freq markers (regular and endless)
        all_markers = self.markers_time + self.markers_freq + self.markers_time_endless + self.markers_freq_endless
        for m in all_markers:
            self.spectrogram_view.plot_item.removeItem(m)
        self.markers_time.clear()
        self.markers_freq.clear()
        # Endless markers are now overlay-backed; clear_overlays handles list cleanup
        self.markers_time_endless.clear()
        self.markers_freq_endless.clear()

        # Disable shadow grids when clearing all markers
        self.grid_time_enabled = False
        self.grid_freq_enabled = False

        # Clear all marker locks across TIME, FREQ, and FILTER modes
        if hasattr(self.marker_panel, '_clear_marker_locks'):
            for lock_mode in ('TIME', 'FREQ', 'FILTER'):
                self.marker_panel._clear_marker_locks(lock_mode)

        # Clear user overlays (includes endless markers that were backed by overlays)
        if hasattr(self, 'clear_overlays'):
            self.clear_overlays(source='user')
        
        # Remove filter graphics items completely so stale-orientation items are not kept alive
        if self.filter_region is not None:
            try:
                self.spectrogram_view.plot_item.removeItem(self.filter_region)
            except Exception:
                pass
            self.filter_region = None
        if getattr(self, 'filter_line', None) is not None:
            try:
                self.spectrogram_view.plot_item.removeItem(self.filter_line)
            except Exception:
                pass
            self.filter_line = None

        was_filtered = bool(getattr(self, 'filter_mode', None))
        self.filter_mode    = None
        self.filter_placed  = False
        self.filter_placing = False
        self.filter_bounds  = []
        self.filter_marker_order = []
        if hasattr(self.marker_panel, 'cb_bpf'):
            self.marker_panel.cb_bpf.blockSignals(True)
            self.marker_panel.cb_bsf.blockSignals(True)
            self.marker_panel.cb_bpf.setChecked(False)
            self.marker_panel.cb_bsf.setChecked(False)
            self.marker_panel.cb_bpf.blockSignals(False)
            self.marker_panel.cb_bsf.blockSignals(False)
            self.marker_panel.cb_bpf.setEnabled(False)
            self.marker_panel.cb_bsf.setEnabled(False)

        # Update displays & Multi-Row markers
        self.marker_panel.update_headers(self.interaction_mode)
        self.update_marker_info()
        self.update_grid('TIME', force=True)
        self.update_grid('FREQ', force=True)
        if hasattr(self, 'sync_multi_row_markers'):
            self.sync_multi_row_markers()
        
        # Refresh processing only if an active filter was removed
        if _reprocess and was_filtered and self._has_data():
            self.start_processing()

    def toggle_grid(self, axis, enabled):
        if axis == 'TIME': self.grid_time_enabled = enabled
        else: self.grid_freq_enabled = enabled
        self.update_grid(axis, force=True)

    def toggle_tracking(self, axis, enabled):
        if axis == 'TIME': self.grid_time_tracking = enabled
        else: self.grid_freq_tracking = enabled
        self.update_grid(axis, force=True)

    def update_grid(self, axis, force=False):
        if not hasattr(self, '_grid_timer'):
            self._grid_timer = QTimer(self if isinstance(self, QObject) else None)
            self._grid_timer.setSingleShot(True)
            self._grid_timer.timeout.connect(self._do_update_grid)
            self._grid_pending_axes = set()

        if force:
            self._do_update_grid(axis, force=True)
        else:
            self._grid_pending_axes.add(axis)
            if not self._grid_timer.isActive():
                self._grid_timer.start(50) # 50ms throttle

    def _do_update_grid(self, axis=None, force=False):
        if axis is None:
            axes_to_update = list(self._grid_pending_axes)
            self._grid_pending_axes.clear()
            for a in axes_to_update:
                self._do_update_grid(a, force=force)
            return
        
        waterfall = self.spectrogram_view.is_waterfall
        is_freq = (axis == 'FREQ')
        enabled = self.grid_freq_enabled if is_freq else self.grid_time_enabled
        tracking = self.grid_freq_tracking if is_freq else self.grid_time_tracking
        active_markers = self.markers_freq if is_freq else self.markers_time
        grid_lines = self.grid_lines_freq if is_freq else self.grid_lines_time
        
        is_multirow = hasattr(self, 'spectrogram_stack') and self.spectrogram_stack.currentIndex() == 1 and hasattr(self, 'multi_row_view') and len(self.multi_row_view.rows) > 0
        if not enabled:
            for line in grid_lines: self.spectrogram_view.plot_item.removeItem(line)
            grid_lines.clear()
            self.sync_multi_row_markers()
            return
        if not tracking and not force and grid_lines and (is_multirow or grid_lines[0].scene() is not None):
            return
        for line in grid_lines: self.spectrogram_view.plot_item.removeItem(line)
        grid_lines.clear()
        if len(active_markers) != 2:
            self.sync_multi_row_markers()
            return
        p1, p2 = active_markers[0].value(), active_markers[1].value()
        delta = abs(p2 - p1)
        if delta <= 0:
            self.sync_multi_row_markers()
            return

        if is_multirow:
            if is_freq:
                vr = self.multi_row_view.rows[0]['plot'].viewRange()
                axis_range = vr[0] if waterfall else vr[1]
            else:
                t_start_min = min(r['t_start'] for r in self.multi_row_view.rows)
                t_end_max = max(r['t_end'] for r in self.multi_row_view.rows)
                axis_range = [t_start_min, t_end_max]
            line_angle = (90 if is_freq else 0) if waterfall else (0 if is_freq else 90)
        else:
            vr = self.spectrogram_view.plot_item.viewRange()
            if waterfall:
                axis_range = vr[0] if is_freq else vr[1]
                line_angle = 90 if is_freq else 0
            else:
                axis_range = vr[1] if is_freq else vr[0]
                line_angle = 0 if is_freq else 90
        v_min_visible, v_max_visible = axis_range

        # Guard against too many markers
        if (v_max_visible - v_min_visible) / delta > 2000:
            self.sync_multi_row_markers()
            return

        theme = self.settings_mgr.get("ui/theme", "Dark").lower()
        color = self.settings_mgr.get(f"ui/{theme}/marker_grid_color", "#c8c8ff")
        style_name = self.settings_mgr.get(f"ui/{theme}/marker_grid_style", "SolidLine")
        alpha = int(self.settings_mgr.get("ui/marker_grid_alpha", 50))
        width = int(self.settings_mgr.get("ui/marker_grid_width", 1))
        
        style_map = {
            "SolidLine": Qt.PenStyle.SolidLine,
            "DashLine": Qt.PenStyle.DashLine,
            "DotLine": Qt.PenStyle.DotLine,
            "DashDotLine": Qt.PenStyle.DashDotLine
        }
        style = style_map.get(str(style_name), Qt.PenStyle.SolidLine)
        
        # Convert hex color to QColor and set alpha
        from PyQt6.QtGui import QColor
        qcolor = QColor(color)
        qcolor.setAlphaF(alpha / 100.0)
        
        pen = pg.mkPen(qcolor, width=width, style=style)
        
        # Start from first visible multiple of delta relative to p1
        start_count = np.ceil((v_min_visible - p1) / delta)
        curr = p1 + start_count * delta
        
        count = 0
        while curr <= v_max_visible + 1e-9 and count < 2000:
            line = pg.InfiniteLine(pos=curr, angle=line_angle, pen=pen, movable=False)
            line.setZValue(5)
            if not is_multirow:
                self.spectrogram_view.plot_item.addItem(line, ignoreBounds=True)
            grid_lines.append(line)
            curr += delta
            count += 1
        self.sync_multi_row_markers()

    def push_zoom_state(self, rect=None):
        """Save a 1-row spectrogram zoom rect onto the unified Ctrl+Z undo stack."""
        if rect is None and hasattr(self, 'spectrogram_view'):
            rect = self.spectrogram_view.plot_item.viewRect()
        if rect is None:
            return
        if hasattr(self, '_push_undo_entry'):
            self._push_undo_entry({"type": "zoom_1row", "rect": rect})
        else:
            self.zoom_history.append(rect)

    def push_multirow_zoom_state(self):
        """Save current multi-row zoom parameters onto the unified Ctrl+Z undo stack."""
        if not hasattr(self, 'multirow_zoom_history'):
            self.multirow_zoom_history = []
        
        start_sample = getattr(self, '_multirow_start_sample', 0)
        spr          = getattr(self, '_multirow_samples_per_row', 0)
        f_lo, f_hi   = 0.0, 1.0
        if hasattr(self, 'multi_row_view') and len(self.multi_row_view.rows) > 0:
            row0 = self.multi_row_view.rows[0]
            xr, yr = row0['plot'].viewRange()
            f_lo, f_hi = xr if self.spectrogram_view.is_waterfall else yr

        state = {
            'start_sample':    start_sample,
            'samples_per_row': spr,
            'freq_min':        f_lo,
            'freq_max':        f_hi,
        }
        if hasattr(self, '_push_undo_entry'):
            stack = getattr(self, '_undo_stack', [])
            if not (stack and stack[-1].get("type") == "zoom_multirow" and stack[-1].get("state") == state):
                self._push_undo_entry({"type": "zoom_multirow", "state": state})
        elif not self.multirow_zoom_history or self.multirow_zoom_history[-1] != state:
            self.multirow_zoom_history.append(state)

    def undo_zoom(self):
        active_tab = self.tabs.currentWidget()
        spec_page = getattr(self, 'spec_tab_page', getattr(self, 'spectrogram_view', None))
        if active_tab and active_tab != spec_page and hasattr(active_tab, 'undo_zoom'):
            active_tab.undo_zoom()
            return

        is_multirow = (
            hasattr(self, 'spectrogram_stack')
            and self.spectrogram_stack.currentIndex() == 1
        )
        stack = getattr(self, '_undo_stack', None)

        if isinstance(stack, list):
            idx = len(stack) - 1
            while idx >= 0:
                entry = stack[idx]
                etype = entry.get("type")

                if etype == "overlay_add":
                    stack.pop(idx)
                    idx -= 1
                    ids = entry.get("overlay_ids") or []
                    removed = 0
                    for oid in ids:
                        if self._get_overlay_by_id(oid) is not None:
                            self.remove_overlay(oid, _refresh_ui=False, _record_undo=False)
                            removed += 1
                    if removed > 0:
                        self.refresh_overlays_ui()
                        if hasattr(self, 'statusBar'):
                            msg = "Undid overlay placement." if removed == 1 else f"Undid {removed} overlay placements."
                            self.statusBar().showMessage(msg, 2000)
                        return
                    continue

                if etype == "overlay_modify":
                    stack.pop(idx)
                    idx -= 1
                    oid = entry.get("overlay_id")
                    before = entry.get("before")
                    if oid and isinstance(before, dict) and self._restore_modified_overlay(oid, before):
                        if hasattr(self, 'statusBar'):
                            self.statusBar().showMessage("Undid overlay edit.", 2000)
                        return
                    continue

                if etype == "overlay_delete":
                    stack.pop(idx)
                    idx -= 1
                    items = entry.get("items") or []
                    restored = self._restore_deleted_overlays(items)
                    if restored > 0:
                        if hasattr(self, 'statusBar'):
                            msg = "Restored deleted overlay." if restored == 1 else f"Restored {restored} deleted overlays."
                            self.statusBar().showMessage(msg, 2000)
                        return
                    continue

                if etype == "zoom_multirow":
                    if not is_multirow:
                        idx -= 1
                        continue
                    stack.pop(idx)
                    prev_state = entry["state"]
                    self._multirow_start_sample   = prev_state['start_sample']
                    self._multirow_samples_per_row = prev_state['samples_per_row']
                    if hasattr(self, 'multi_row_view'):
                        self.multi_row_view._current_rel_time = (0.0, 1.0)
                        self.multi_row_view.set_freq_range(prev_state['freq_min'], prev_state['freq_max'])
                    if hasattr(self, 'sidebar') and hasattr(self.sidebar, 'start_sample_edit'):
                        self.sidebar.start_sample_edit.setText(str(prev_state['start_sample']))
                        self.sidebar.samples_per_row_edit.setText(str(prev_state['samples_per_row']))
                    self._do_multirow_rerender()
                    return

                if etype == "zoom_1row":
                    if is_multirow:
                        idx -= 1
                        continue
                    stack.pop(idx)
                    prev_rect = entry["rect"]
                    self.spectrogram_view.plot_item.setRange(rect=prev_rect, padding=0)
                    return

                stack.pop(idx)
                idx -= 1

        if is_multirow:
            if hasattr(self, 'multirow_zoom_history') and self.multirow_zoom_history:
                prev_state = self.multirow_zoom_history.pop()
                self._multirow_start_sample   = prev_state['start_sample']
                self._multirow_samples_per_row = prev_state['samples_per_row']
                if hasattr(self, 'multi_row_view'):
                    self.multi_row_view._current_rel_time = (0.0, 1.0)
                    self.multi_row_view.set_freq_range(prev_state['freq_min'], prev_state['freq_max'])
                if hasattr(self, 'sidebar') and hasattr(self.sidebar, 'start_sample_edit'):
                    self.sidebar.start_sample_edit.setText(str(prev_state['start_sample']))
                    self.sidebar.samples_per_row_edit.setText(str(prev_state['samples_per_row']))
                self._do_multirow_rerender()
            elif hasattr(self, 'multi_row_view'):
                self.multi_row_view.reset_zoom()
            return

        if self.zoom_history:
            prev_rect = self.zoom_history.pop()
            self.spectrogram_view.plot_item.setRange(rect=prev_rect, padding=0)
        else:
            # No history: zoom to the full file range
            self._zoom_to_full_range()

    def handle_move_drag(self, scene_pos, is_start=False, is_finish=False, source_vb=None):
        if hasattr(self, 'spectrogram_stack') and self.spectrogram_stack.currentIndex() == 1:
            if is_start:
                self.last_move_scene_pos = scene_pos
                return
            if is_finish:
                self.last_move_scene_pos = None
                if hasattr(self, 'multi_row_view') and getattr(self.multi_row_view, 'rows', None):
                    is_waterfall = self.spectrogram_view.is_waterfall
                    row0_plot = self.multi_row_view.rows[0]['plot']
                    row0_time_vr = row0_plot.viewRange()[1] if is_waterfall else row0_plot.viewRange()[0]
                    self._multirow_start_sample = max(0, int(round(row0_time_vr[0] * self.rate)))
                    self._multirow_samples_per_row = max(
                        1, int(round((row0_time_vr[1] - row0_time_vr[0]) * self.rate))
                    )
                    self.multi_row_view._current_rel_time = (0.0, 1.0)
                if hasattr(self, '_schedule_multirow_rerender'):
                    self._schedule_multirow_rerender()
                return
            if getattr(self, 'last_move_scene_pos', None) is None:
                return

            vb = source_vb if source_vb is not None else (self.multi_row_view.rows[0]['plot'].getViewBox() if len(self.multi_row_view.rows) > 0 else self.spectrogram_view.plot_item.vb)
            
            p1 = vb.mapSceneToView(self.last_move_scene_pos)
            p2 = vb.mapSceneToView(scene_pos)
            dx = p2.x() - p1.x()
            dy = p2.y() - p1.y()

            if hasattr(self, 'multi_row_view'):
                self.multi_row_view.pan_view_view_units(dx, dy)

            self.last_move_scene_pos = scene_pos
            return

        if is_start:
            self.last_move_scene_pos = scene_pos
            return
        if is_finish:
            self.last_move_scene_pos = None
            return
        if self.last_move_scene_pos is None: return
        xr_curr, yr_curr = self.spectrogram_view.view_box.viewRange()
        waterfall = self.spectrogram_view.is_waterfall
        if waterfall:
            visible_ratio_x = (xr_curr[1] - xr_curr[0]) / self.rate
            visible_ratio_y = (yr_curr[1] - yr_curr[0]) / self.time_duration
        else:
            visible_ratio_x = (xr_curr[1] - xr_curr[0]) / self.time_duration
            visible_ratio_y = (yr_curr[1] - yr_curr[0]) / self.rate
        if visible_ratio_x > 0.999 and visible_ratio_y > 0.999: return
        p1 = self.spectrogram_view.view_box.mapSceneToView(self.last_move_scene_pos)
        p2 = self.spectrogram_view.view_box.mapSceneToView(scene_pos)
        dx, dy = p2.x() - p1.x(), p2.y() - p1.y()
        new_xr = [xr_curr[0] - dx, xr_curr[1] - dx]
        new_yr = [yr_curr[0] - dy, yr_curr[1] - dy]
        if waterfall:
            # X = freq, Y = time
            f_min, f_max = self.fc - self.rate/2, self.fc + self.rate/2
            if new_xr[0] < f_min: new_xr = [f_min, new_xr[1] - new_xr[0] + f_min]
            elif new_xr[1] > f_max: new_xr = [new_xr[0] - (new_xr[1] - f_max), f_max]
            if new_yr[0] < 0: new_yr = [0, new_yr[1] - new_yr[0]]
            elif new_yr[1] > self.time_duration: new_yr = [new_yr[0] - (new_yr[1] - self.time_duration), self.time_duration]
        else:
            # X = time, Y = freq
            if new_xr[0] < 0: new_xr = [0, new_xr[1] - new_xr[0]]
            elif new_xr[1] > self.time_duration: new_xr = [new_xr[0] - (new_xr[1] - self.time_duration), self.time_duration]
            f_min, f_max = self.fc - self.rate/2, self.fc + self.rate/2
            if new_yr[0] < f_min: new_yr = [f_min, new_yr[1] + (f_min - new_yr[0])]
            elif new_yr[1] > f_max: new_yr = [new_yr[0] - (new_yr[1] - f_max), f_max]
        self.spectrogram_view.plot_item.setXRange(*new_xr, padding=0)
        self.spectrogram_view.plot_item.setYRange(*new_yr, padding=0)
        self.last_move_scene_pos = scene_pos

    def open_file_dialog(self):
        """Show a native Open File dialog and load the selected IQ file."""
        mapping = self.settings_mgr.get("core/extension_mapping", {})
        all_exts_set = set(mapping.keys()) | AUDIO_EXTENSIONS | SIGMF_EXTENSIONS | {'.mat', '.r3f'}
        all_exts = " ".join(f"*{ext}" for ext in sorted(all_exts_set))

        iq_exts_list = [
            f"*{ext}" for ext, t in sorted(mapping.items())
            if canonicalize_type_str(t) not in ('audio', 'caudio', 'sigmf', 'mat', 'r3f')
        ]
        iq_exts = " ".join(iq_exts_list) or "*.cf32 *.fc32 *.cfile *.32fc *.cs16 *.sc16 *.16tc *.cs8 *.cu8 *.f32 *.f64 *.s16 *.s8 *.u8 *.bin *.iq"
        audio_exts_str = " ".join([f"*{e}" for e in sorted(AUDIO_EXTENSIONS)])

        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open IQ / SigMF / Audio / Hardware File",
            os.path.dirname(self.file_path) if isinstance(self.file_path, str) else "",
            f"All Supported Files ({all_exts});;"
            f"IQ Binary Files ({iq_exts});;"
            f"SigMF Recordings (*.sigmf-meta *.sigmf-data);;"
            f"MATLAB Files (*.mat);;"
            f"Tektronix Files (*.r3f);;"
            f"Audio Files ({audio_exts_str});;"
            f"All Files (*)"
        )
        if path:
            self.load_new_file(path)

    def update_sidebar_file_info(self, source, type_str=None):
        if not hasattr(self, 'sidebar'): return
        
        # Determine type string if not provided
        if type_str is None:
            if isinstance(source, str):
                auto_type = detect_type_from_ext(source)
                type_str = auto_type if auto_type else str(self.settings_mgr.get("core/type", "complex64"))
            elif isinstance(source, (bytes, bytearray)):
                type_str = "stdin (pipe)"
            else:
                type_str = "N/A"

        # Determine display filename and size
        src_path = getattr(self, 'file_path', None) or (source if isinstance(source, str) else None)
        if isinstance(src_path, str) and src_path:
            disp_name = os.path.basename(src_path)
            full_p = src_path
        elif isinstance(source, (bytes, bytearray)):
            disp_name = "<stdin>"
            full_p = "<stdin>"
        else:
            disp_name = None
            full_p = None

        try:
            if isinstance(source, str) and os.path.isfile(source):
                file_size = os.path.getsize(source)
            elif isinstance(source, (bytes, bytearray)):
                file_size = len(source)
            else:
                file_size = None
            self.sidebar.set_file_info(type_str, file_size, file_name=disp_name, full_path=full_p)
        except Exception:
            self.sidebar.set_file_info(type_str, None, file_name=disp_name, full_path=full_p)

    def load_new_file(self, path, type_str=None, fs=None, fc=None):
        """Swap the data source to a new file and reprocess everything."""
        if not path or not isinstance(path, str):
            return
        path = os.path.normpath(os.path.abspath(path))
        if not os.path.isfile(path):
            QMessageBox.warning(self, "File Not Found", f"The file could not be found:\n{path}")
            if hasattr(self, '_remove_recent_file'):
                self._remove_recent_file(path)
            return

        new_data_source = None
        new_file_path = None
        new_rate = self.rate
        new_fc = self.fc
        new_is_complex = self.is_complex
        new_data_type = self.data_type
        new_type_str = type_str

        ext = os.path.splitext(path)[1].lower()
        effective_type = (
            canonicalize_type_str(type_str) if type_str is not None else detect_type_from_ext(path)
        )

        # 1. SigMF recordings (.sigmf-meta / .sigmf-data)
        if effective_type == 'sigmf' or ext == '.sigmf-meta':
            try:
                sigmf_data = load_sigmf_file(path)
            except SigMFFileFormatError as exc:
                QMessageBox.critical(
                    self,
                    "Unsupported SigMF Recording",
                    f"<b>{exc}</b><br><br><pre style='font-family:Consolas;'>{exc.detail}</pre>",
                )
                return
            data_path, comp_dtype, display_type, loaded_fs, loaded_fc, is_complex, _meta = sigmf_data
            new_data_source = data_path
            new_file_path = path
            new_rate = fs if fs is not None else (loaded_fs if loaded_fs is not None else self.rate)
            new_fc = fc if fc is not None else (loaded_fc if loaded_fc is not None else self.fc)
            new_is_complex = is_complex
            new_data_type = comp_dtype
            new_type_str = display_type

        # 2. Audio files (mono real or interleaved IQ via 'caudio')
        elif effective_type in ('audio', 'caudio') or (type_str is None and ext in AUDIO_EXTENSIONS):
            is_caudio = (effective_type == 'caudio')
            data_bytes, err_or_type, loaded_fs, loaded_fc, is_complex = load_audio_file(
                path, complex_iq=is_caudio
            )
            if data_bytes is not None:
                new_data_source = data_bytes
                new_file_path = path
                new_rate = fs if fs is not None else loaded_fs
                new_fc = fc if fc is not None else loaded_fc
                new_is_complex = is_complex
                new_data_type = np.float32
                new_type_str = err_or_type
            else:
                QMessageBox.critical(
                    self,
                    "Unsupported Audio Format",
                    f"<b>Could not load audio file:</b><br>{os.path.basename(path)}<br><br>"
                    f"<pre style='font-family:Consolas;'>{err_or_type}</pre>"
                    f"<br>Supported formats: WAV, FLAC, OGG, AIFF, AU, W64, CAF, RF64, SD2"
                )
                return

        # 3. MATLAB / Keysight .mat file
        elif effective_type == 'mat' or ext == '.mat':
            try:
                mat_data = load_mat_file(path)
            except MatFileFormatError as exc:
                QMessageBox.critical(
                    self,
                    "Unsupported .mat File Format",
                    f"<b>{exc}</b><br><br><pre style='font-family:Consolas;'>{exc.detail}</pre>",
                )
                return
            if mat_data:
                data_source, loaded_type_str, loaded_fs, loaded_fc, is_complex = mat_data
                new_data_source = data_source
                new_file_path = path
                new_rate = fs if fs is not None else loaded_fs
                new_fc = fc if fc is not None else loaded_fc
                new_is_complex = is_complex
                new_type_str = loaded_type_str
                try:
                    comp_dtype, _c, _canon = resolve_binary_type(new_type_str)
                    new_data_type = comp_dtype
                except KeyError:
                    new_data_type = np.float32
            else:
                return

        # 4. Tektronix .r3f file
        elif effective_type == 'r3f' or ext == '.r3f':
            try:
                r3f_data = load_r3f_file(path)
            except R3FFileFormatError as exc:
                QMessageBox.critical(
                    self,
                    "Unsupported .r3f File Format",
                    f"<b>{exc}</b><br><br><pre style='font-family:Consolas;'>{exc.detail}</pre>",
                )
                return
            if r3f_data:
                data_source, loaded_type_str, loaded_fs, loaded_fc, is_complex = r3f_data
                new_data_source = data_source
                new_file_path = path
                new_rate = fs if fs is not None else loaded_fs
                new_fc = fc if fc is not None else loaded_fc
                new_is_complex = is_complex
                new_type_str = loaded_type_str
                new_data_type = np.float32
            else:
                return

        # 5. Raw binary IQ / real files
        else:
            new_data_source = path
            new_file_path   = path
            
            # Detect fs and fc from filename if possible
            params = detect_params_from_filename(path)
            fs_detected = fs if fs is not None else params.get('fs')
            fc_detected = fc if fc is not None else params.get('fc')
            if fs_detected is not None:
                new_rate = fs_detected
            if fc_detected is not None:
                new_fc = fc_detected

            # Priority: 1. Argument, 2. Auto-detection from filename, 3. App Settings
            raw_type_key = effective_type or str(self.settings_mgr.get("core/type", "complex64"))
            try:
                new_data_type, new_is_complex, new_type_str = resolve_binary_type(raw_type_key)
            except KeyError:
                new_data_type, new_is_complex, new_type_str = np.float32, True, 'complex64'

        # Stop any active render workers and running plugins before replacing data source
        if hasattr(self, '_stop_all_workers'):
            self._stop_all_workers()
        if hasattr(self, 'stop_plugin_threads'):
            self.stop_plugin_threads()

        # Clear ALL overlays (both user and plugin overlays, releasing cached o.iq)
        if hasattr(self, 'clear_overlays'):
            self.clear_overlays(source=None)

        # Close docked analysis tabs from the previous capture so stale Time/Freq/Eye/Const
        # tabs don't linger alongside the newly loaded file (detached windows stay for comparison)
        if hasattr(self, 'tabs'):
            for idx in range(self.tabs.count() - 1, 0, -1):
                self.close_tab(idx)
            self.tabs.setCurrentIndex(0)

        # Apply loaded parameters to state
        self.data_source = new_data_source
        self.file_path = new_file_path
        self.rate = new_rate
        self.fc = new_fc
        self.is_complex = new_is_complex
        self.data_type = new_data_type
        self.current_type_str = new_type_str

        # Reset normalization factor, caches, and zoom histories for the new file
        self.norm_db = 0.0
        self.full_spectrogram_cache = None
        self._full_spec_t_range = None
        self.zoom_history = []
        self.multirow_zoom_history = []
        self._undo_stack = []

        # Update sidebar parameters
        if hasattr(self, 'sidebar'):
            self.sidebar.update_params(fs=self.rate, fc=self.fc, norm_db=0.0)

        # Update window title
        if getattr(self, 'custom_window_name', None):
            self.setWindowTitle(f"IQView - {self.custom_window_name}")
        elif self.file_path:
            self.setWindowTitle(f"IQView - {self.file_path}")
        else:
            self.setWindowTitle("IQView - No File Loaded")
        
        # Save to recent files list
        if hasattr(self, '_add_recent_file') and self.file_path:
            self._add_recent_file(self.file_path, new_type_str, self.rate, self.fc)

        # Force spectrogram auto_range and scaling to reset
        self.is_first_load = True

        # Reset multi-row state before clearing markers and reprocessing
        self._multirow_num_rows        = 1
        self._multirow_start_sample    = 0
        self._multirow_samples_per_row = 0
        self._multirow_period          = 0
        if hasattr(self, 'sidebar') and hasattr(self.sidebar, 'num_rows_edit'):
            self.sidebar.num_rows_edit.setText('1')
        if hasattr(self, 'spectrogram_stack'):
            self.spectrogram_stack.setCurrentIndex(0)
        if hasattr(self, 'multi_row_view') and hasattr(self.multi_row_view, '_ensure_rows'):
            self.multi_row_view._ensure_rows(0)

        # Clear all markers without spawning a premature duplicate worker
        self.clear_all_markers(_reprocess=False)

        # Update sidebar file info
        self.update_sidebar_file_info(self.data_source or self.file_path, new_type_str)

        # Reprocess with the new file
        self.start_processing()

