import io
import os
import numpy as np
from PyQt6.QtCore import pyqtSlot, QObject, QTimer
from iqview.dsp import FileReaderThread, ViewportAwareReader, MultiRowProcessor

_ZOOM_RERENDER_THRESHOLD = 0.5   # re-render when viewing <= 50% of the file

class DataHandlerMixin:
    # ------------------------------------------------------------------
    # Full-file processing (stdin / bytes sources, or lazy mode disabled)
    # ------------------------------------------------------------------

    def _has_data(self):
        """True when a data source has been loaded (works in both lazy and full-file modes)."""
        return self.data_source is not None

    def _is_zoomed_in(self):
        """Check if the viewport is zoomed in past the rerender threshold."""
        if not hasattr(self, 'spectrogram_view'):
            return False
        xr, yr = self.spectrogram_view.view_box.viewRange()
        time_range = yr if self.spectrogram_view.is_waterfall else xr
        visible_duration = max(time_range[1] - time_range[0], 0.0)
        total_duration = getattr(self, 'time_duration', 1.0)
        if total_duration <= 0:
            return False
        return (visible_duration / total_duration) < _ZOOM_RERENDER_THRESHOLD

    @property
    def _lazy_enabled(self):
        """Per-instance lazy mode flag.
        Priority: CLI override stored in self._lazy_rendering_override
                  > QSettings 'core/lazy_rendering'
        Using a property (not a cached value) so Settings-dialog changes take effect
        immediately without restarting, while CLI flags still win."""
        override = getattr(self, '_lazy_rendering_override', None)
        if override is not None:
            return bool(override)
        return bool(self.settings_mgr.get("core/lazy_rendering", True))

    def get_total_samples(self):
        """Return the total IQ sample count for the current data source."""
        try:
            item_size = np.dtype(self.data_type).itemsize
            read_mult = 2 if self.is_complex else 1
            if isinstance(self.data_source, (bytes, bytearray)):
                file_size = len(self.data_source)
            else:
                file_size = os.path.getsize(self.data_source)
            return (file_size // item_size) // read_mult
        except Exception:
            return 0

    def get_active_filter_bounds(self):
        """Return (f_min, f_max) absolute frequency bounds if filter_mode is active, else (None, None)."""
        if not getattr(self, 'filter_mode', None):
            return None, None
        bounds = getattr(self, 'filter_bounds', None)
        if bounds and len(bounds) == 2:
            return float(min(bounds)), float(max(bounds))
        fr = getattr(self, 'filter_region', None)
        if fr:
            try:
                v_lo, v_hi = fr.getRegion()
                return float(min(v_lo, v_hi)), float(max(v_lo, v_hi))
            except Exception:
                pass
        return None, None

    def start_processing(self):
        """Main entry point to start file/data processing and display."""
        if self.data_source is None:
            return  # nothing loaded yet — waiting for user to open a file

        # Stop any running workers
        self._stop_all_workers()

        # ---- Multi-row mode check ----
        num_rows = getattr(self, '_multirow_num_rows', 1)
        if num_rows > 1 and isinstance(self.data_source, (str, bytes, bytearray)):
            self._start_multirow_processing()
            return

        # Single-row: ensure standard view is shown
        if hasattr(self, 'spectrogram_stack'):
            self.spectrogram_stack.setCurrentIndex(0)
        if hasattr(self, 'restore_1row_filter_ui'):
            self.restore_1row_filter_ui()

        self.progress_bar.setValue(0)
        self.progress_bar.setStyleSheet(
            "QProgressBar { background-color: transparent; border: none; } "
            "QProgressBar::chunk { background-color: #00aaff; }"
        )

        f_min, f_max = self.get_active_filter_bounds()

        # Make frequencies relative to Fc for the baseband DSP filter
        f_min_rel = (f_min - self.fc) if f_min is not None else None
        f_max_rel = (f_max - self.fc) if f_max is not None else None

        lazy_enabled = self._lazy_enabled

        # Lazy mode only applies to file-path sources, not in-memory bytes
        if lazy_enabled and isinstance(self.data_source, str):
            # NOTE: do NOT set is_first_load here — that is only set by
            # load_new_file() / __init__ for genuine new-file loads.
            # Re-processing due to parameter/filter changes must NOT reset the zoom.
            self._schedule_lazy_render()
        else:
            # Fallback: traditional full-file processing
            self.worker = FileReaderThread(
                self.data_source, self.data_type, self.fft_size, self.overlap_percent,
                self.rate, self.profile_enabled, self.window_type,
                filter_mode=self.filter_mode, f_min=f_min_rel, f_max=f_max_rel,
                is_complex=self.is_complex,
                window_size=getattr(self, 'window_size', None),
                norm_db=getattr(self, 'norm_db', 0.0),
                filter_type=str(self.settings_mgr.get("core/filter_type", "Elliptic")),
                filter_order=int(self.settings_mgr.get("core/filter_order", 8)),
                filter_ripple=float(self.settings_mgr.get("core/filter_ripple", 0.1)),
                filter_stopband=float(self.settings_mgr.get("core/filter_stopband", 60.0)),
                filter_taps=int(self.settings_mgr.get("core/filter_taps", 101)),
                fir_window=str(self.settings_mgr.get("core/fir_window", "Hamming")),
                filter_bessel_norm=str(self.settings_mgr.get("core/filter_bessel_norm", "phase"))
            )
            w = self.worker
            w.progress.connect(lambda c, t, _w=w: self.update_progress(c, t, _worker=_w))
            w.finished_processing.connect(lambda s, ts, te, _w=w: self.display_spectrogram(s, ts, te, _worker=_w))
            w.start()

    # ------------------------------------------------------------------
    # Lazy / viewport-aware rendering
    # ------------------------------------------------------------------

    def _stop_worker_attr(self, attr_name):
        """Disconnect, stop, and clear a worker QThread stored on `self.<attr_name>`."""
        w = getattr(self, attr_name, None)
        if w is None:
            return
        setattr(self, attr_name, None)
        for sig_name in ('progress', 'finished_processing', 'finished'):
            sig = getattr(w, sig_name, None)
            if sig is not None:
                try:
                    sig.disconnect()
                except Exception:
                    pass
        try:
            if w.isRunning():
                w.stop()
        except RuntimeError:
            pass

    def _stop_all_workers(self):
        """Stop any running full-file, lazy, or multi-row workers."""
        self._stop_worker_attr('worker')
        self._stop_worker_attr('lazy_worker')
        self._stop_worker_attr('_multirow_worker')
        # Cancel all pending debounced re-render timers
        for timer_attr in ('_zoom_rerender_timer', '_lazy_timer', '_multirow_rerender_timer'):
            t = getattr(self, timer_attr, None)
            if t is not None:
                try:
                    if t.isActive():
                        t.stop()
                except RuntimeError:
                    pass

    def _get_lazy_debounce_timer(self):
        """Return (creating if needed) the debounce timer for lazy renders."""
        if not hasattr(self, '_lazy_timer'):
            self._lazy_timer = QTimer(self if isinstance(self, QObject) else None)
            self._lazy_timer.setSingleShot(True)
            self._lazy_timer.timeout.connect(self._do_lazy_render)
        return self._lazy_timer

    def _update_sidebar_from_single_view(self):
        """Update sidebar inputs (samples_per_row, start_sample, freq_max, freq_min) in default 1-row mode."""
        sb = getattr(self, 'sidebar', None)
        if not sb or not hasattr(self, 'spectrogram_view'):
            return

        xr, yr = self.spectrogram_view.view_box.viewRange()
        waterfall = self.spectrogram_view.is_waterfall
        freq_range = xr if waterfall else yr
        time_range = yr if waterfall else xr

        f_lo, f_hi = freq_range[0], freq_range[1]
        t_min, t_max = max(0.0, time_range[0]), max(0.0, time_range[1])

        fs = max(getattr(self, 'rate', 1.0), 1.0)
        start_sample = int(round(t_min * fs))
        spr          = int(round((t_max - t_min) * fs))

        if hasattr(sb, 'freq_min_edit') and hasattr(sb, 'freq_max_edit'):
            sb.freq_min_edit.set_hz(f_lo)
            sb.freq_max_edit.set_hz(f_hi)

        if hasattr(sb, 'start_sample_edit') and hasattr(sb, 'samples_per_row_edit'):
            sb.start_sample_edit.blockSignals(True)
            sb.samples_per_row_edit.blockSignals(True)
            sb.start_sample_edit.setText(str(start_sample))
            sb.samples_per_row_edit.setText(str(spr))
            sb.start_sample_edit.blockSignals(False)
            sb.samples_per_row_edit.blockSignals(False)

    def on_viewport_changed(self):
        """Called by SpectrogramView whenever the visible range changes."""
        if self.data_source is None:
            return
        if hasattr(self, 'spectrogram_stack') and self.spectrogram_stack.currentIndex() == 1:
            return

        self._update_sidebar_from_single_view()

        if self._lazy_enabled and isinstance(self.data_source, str):
            self._schedule_lazy_render()
            return

        # Full mode: trigger high-res zoom re-render when sufficiently zoomed in
        if getattr(self, 'full_spectrogram_cache', None) is None:
            return   # no full render done yet
        self._schedule_zoom_rerender()

    def _schedule_multirow_rerender(self, delay_ms=250):
        """Debounced high-res re-render for multi-row view when time-zoomed."""
        if not hasattr(self, '_multirow_rerender_timer'):
            self._multirow_rerender_timer = QTimer(self if isinstance(self, QObject) else None)
            self._multirow_rerender_timer.setSingleShot(True)
            self._multirow_rerender_timer.timeout.connect(self._do_multirow_rerender)
        if self._multirow_rerender_timer.isActive():
            self._multirow_rerender_timer.stop()
        self._multirow_rerender_timer.start(delay_ms)

    def _do_multirow_rerender(self):
        """Re-run MultiRowProcessor for the active zoomed time window."""
        if self.data_source is None or not hasattr(self, 'multi_row_view'):
            return
        if not hasattr(self, 'spectrogram_stack') or self.spectrogram_stack.currentIndex() != 1:
            return

        num_rows     = getattr(self, '_multirow_num_rows', 1)
        base_start   = getattr(self, '_multirow_start_sample', 0)
        base_spr     = getattr(self, '_multirow_samples_per_row', 0)
        base_period  = getattr(self, '_multirow_period', base_spr)

        if base_spr <= 0:
            total = self.get_total_samples()
            base_spr = max(1, total // max(num_rows, 1))
        if base_period <= 0:
            base_period = base_spr

        # Check relative time bounds from multi_row_view
        rel_start, rel_end = getattr(self.multi_row_view, '_current_rel_time', (0.0, 1.0))

        total_samples = max(0, int(self.get_total_samples()))
        zoomed_start_sample = max(0, base_start + int(round(rel_start * base_spr)))
        if total_samples > 0:
            zoomed_start_sample = min(zoomed_start_sample, total_samples - 1)
        zoomed_spr          = max(1, int(round((rel_end - rel_start) * base_spr)))

        self._multirow_start_sample   = zoomed_start_sample
        self._multirow_samples_per_row = zoomed_spr

        # 300% buffer (100% left, 100% visible, 100% right) for seamless dragging
        read_start_sample = max(0, zoomed_start_sample - zoomed_spr)
        read_spr          = max(1, min(max(0, total_samples - read_start_sample), zoomed_spr * 3))

        # Filter frequencies
        f_min, f_max = self.get_active_filter_bounds()
        f_min_rel = (f_min - self.fc) if f_min is not None else None
        f_max_rel = (f_max - self.fc) if f_max is not None else None

        self._stop_worker_attr('_multirow_worker')

        self._multirow_worker = MultiRowProcessor(
            self.data_source, self.data_type, self.fft_size, self.rate,
            num_rows, read_start_sample, read_spr, base_period,
            is_complex=self.is_complex,
            window_type=self.window_type,
            overlap_percent=self.overlap_percent,
            window_size=getattr(self, 'window_size', None),
            norm_db=getattr(self, 'norm_db', 0.0),
            filter_mode=self.filter_mode,
            f_min=f_min_rel,
            f_max=f_max_rel,
            filter_type=str(self.settings_mgr.get("core/filter_type", "Elliptic")),
            filter_order=int(self.settings_mgr.get("core/filter_order", 8)),
            filter_ripple=float(self.settings_mgr.get("core/filter_ripple", 0.1)),
            filter_stopband=float(self.settings_mgr.get("core/filter_stopband", 60.0)),
            filter_taps=int(self.settings_mgr.get("core/filter_taps", 101)),
            fir_window=str(self.settings_mgr.get("core/fir_window", "Hamming")),
            filter_bessel_norm=str(self.settings_mgr.get("core/filter_bessel_norm", "phase")),
        )
        mw = self._multirow_worker
        mw.progress.connect(lambda c, t, _w=mw: self.update_progress(c, t, _worker=_w))
        mw.finished.connect(lambda sl, _w=mw: self.display_multi_row(sl, _worker=_w))
        mw.start()

        self._multirow_display_params = {
            'start_sample':        zoomed_start_sample,
            'samples_per_row':     zoomed_spr,
            'period':              base_period,
            'read_start_sample':   read_start_sample,
            'read_samples_per_row': read_spr,
        }

    def _schedule_lazy_render(self, delay_ms=80):
        """Debounce repeated viewport changes — fire the actual render after a short pause."""
        timer = self._get_lazy_debounce_timer()
        if timer.isActive():
            timer.stop()
        timer.start(delay_ms)

    def _schedule_zoom_rerender(self, delay_ms=80):
        """Debounced zoom-aware re-render for full mode."""
        if not hasattr(self, '_zoom_rerender_timer'):
            self._zoom_rerender_timer = QTimer(self if isinstance(self, QObject) else None)
            self._zoom_rerender_timer.setSingleShot(True)
            self._zoom_rerender_timer.timeout.connect(self._do_zoom_rerender)
        if self._zoom_rerender_timer.isActive():
            self._zoom_rerender_timer.stop()
        self._zoom_rerender_timer.start(delay_ms)

    def _do_zoom_rerender(self):
        """In full mode: re-render at high res when zoomed in, restore cache when zoomed out."""
        if getattr(self, 'full_spectrogram_cache', None) is None:
            return

        if self._is_zoomed_in():
            # Zoomed in past threshold — launch a viewport-aware high-res render
            self._do_lazy_render()   # reuses all existing lazy machinery
        else:
            # Zoomed out enough — stop any in-flight high-res lazy render so it
            # cannot overwrite the restored full cached spectrogram, and preserve
            # the original DSP window-center aligned (t_start, t_end) bounds.
            self._stop_worker_attr('lazy_worker')
            cached_t0, cached_t1 = getattr(self, '_full_spec_t_range', (0.0, self.time_duration))
            self.spectrogram_view.update_spectrogram(
                self.full_spectrogram_cache, self.fc, self.rate,
                cached_t0, cached_t1, auto_range=False,
                total_duration=self.time_duration,
            )

    def _do_lazy_render(self):
        """Build and launch a ViewportAwareReader for the current viewport."""
        if self.data_source is None:
            return

        # Stop any still-running lazy worker
        self._stop_worker_attr('lazy_worker')

        # Determine the time range to render
        if self.is_first_load:
            # Before the first render we don't know the duration; use the whole file
            t_start, t_end = 0.0, self._estimate_file_duration()
            pixel_width = self.spectrogram_view.get_pixel_width()
        else:
            xr, yr = self.spectrogram_view.view_box.viewRange()
            # In standard mode: X=time, Y=freq.  In waterfall mode: X=freq, Y=time.
            time_range = yr if self.spectrogram_view.is_waterfall else xr
            view_width = max(time_range[1] - time_range[0], 1.0 / max(self.rate, 1))
            
            # Pre-generate exactly another screen width in each direction (3x total)
            file_duration = getattr(self, 'time_duration', self._estimate_file_duration())
            
            ideal_start = time_range[0] - view_width
            ideal_end = time_range[1] + view_width
            
            t_start = max(0.0, ideal_start)
            t_end = min(file_duration, ideal_end)
            
            # Scale pixel width proportionally so resolution remains constant
            base_pixel_width = self.spectrogram_view.get_pixel_width()
            rendered_width = t_end - t_start
            
            if rendered_width > 0 and view_width > 0:
                pixel_width = int(base_pixel_width * (rendered_width / view_width))
            else:
                pixel_width = base_pixel_width

        f_min, f_max = self.get_active_filter_bounds()
        f_min_rel = (f_min - self.fc) if f_min is not None else None
        f_max_rel = (f_max - self.fc) if f_max is not None else None

        self.lazy_worker = ViewportAwareReader(
            self.data_source, self.data_type, self.fft_size, self.rate,
            t_start, t_end, pixel_width,
            is_complex=self.is_complex,
            window_type=self.window_type,
            overlap_percent=self.overlap_percent,
            filter_mode=self.filter_mode,
            f_min=f_min_rel, f_max=f_max_rel,
            window_size=getattr(self, 'window_size', None),
            norm_db=getattr(self, 'norm_db', 0.0),
            filter_type=str(self.settings_mgr.get("core/filter_type", "Elliptic")),
            filter_order=int(self.settings_mgr.get("core/filter_order", 8)),
            filter_ripple=float(self.settings_mgr.get("core/filter_ripple", 0.1)),
            filter_stopband=float(self.settings_mgr.get("core/filter_stopband", 60.0)),
            filter_taps=int(self.settings_mgr.get("core/filter_taps", 101)),
            fir_window=str(self.settings_mgr.get("core/fir_window", "Hamming")),
            filter_bessel_norm=str(self.settings_mgr.get("core/filter_bessel_norm", "phase"))
        )
        lw = self.lazy_worker
        lw.progress.connect(lambda c, t, _w=lw: self.update_progress(c, t, _worker=_w))
        lw.finished_processing.connect(lambda s, ts, te, _w=lw: self.display_lazy_tile(s, ts, te, _worker=_w))
        lw.start()

        self.progress_bar.setValue(0)
        self.progress_bar.setStyleSheet(
            "QProgressBar { background-color: transparent; border: none; } "
            "QProgressBar::chunk { background-color: #00aaff; }"
        )

    def _estimate_file_duration(self):
        """Quick, cheap estimate of file duration before any processing is done."""
        try:
            item_size = np.dtype(self.data_type).itemsize
            read_mult = 2 if self.is_complex else 1
            if isinstance(self.data_source, (bytes, bytearray)):
                file_size = len(self.data_source)
            else:
                file_size = os.path.getsize(self.data_source)
            total_samples = (file_size // item_size) // read_mult
            return total_samples / max(self.rate, 1)
        except Exception:
            return 1.0

    # ------------------------------------------------------------------
    # Display slots
    # ------------------------------------------------------------------

    def update_progress(self, current, total, _worker=None):
        sender = _worker if _worker is not None else (self.sender() if hasattr(self, 'sender') else None)
        if sender is not None and sender not in (
            getattr(self, 'worker', None),
            getattr(self, 'lazy_worker', None),
            getattr(self, '_multirow_worker', None),
        ):
            return
        self.progress_bar.setMaximum(total)
        self.progress_bar.setValue(current)

    def display_spectrogram(self, full_spectrogram, t_start, t_end, _worker=None):
        """Slot for the legacy full-file FileReaderThread."""
        sender = _worker if _worker is not None else (self.sender() if hasattr(self, 'sender') else None)
        if sender is not None and sender is not getattr(self, 'worker', None):
            return
        was_first = self.is_first_load
        self.progress_bar.setValue(0)
        self.progress_bar.setStyleSheet(
            "QProgressBar { background-color: transparent; border: none; } "
            "QProgressBar::chunk { background-color: transparent; }"
        )
        self.full_spectrogram_cache = full_spectrogram
        self._full_spec_t_range = (t_start, t_end)
        total_duration = self._estimate_file_duration()
        self.time_duration = total_duration
        self.total_samples_in_cache = int(round(total_duration * self.rate))

        zoomed_in = not was_first and self._is_zoomed_in()

        if zoomed_in:
            # Zoomed in during a reprocess (filter/FFT/window change):
            # Do NOT overwrite the visible image with the low-res full-file
            # spectrogram.  Just update the backing cache and full ranges so
            # scrollbars and zoom-out work, then immediately launch a hi-res
            # viewport render.
            self.spectrogram_view.full_t_range = (0.0, total_duration)
            self.spectrogram_view.full_f_range = (
                self.fc - self.rate / 2, self.fc + self.rate / 2)
            self.spectrogram_view.update_view_limits()
            self._do_lazy_render()
        else:
            self.spectrogram_view.update_spectrogram(
                full_spectrogram, self.fc, self.rate, t_start, t_end,
                auto_range=self.is_first_load,
                total_duration=total_duration,
            )

        self.is_first_load = False
        self.update_marker_info()


    def display_lazy_tile(self, spectrogram, t_start, t_end, _worker=None):
        """Slot for ViewportAwareReader — updates only the visible image."""
        sender = _worker if _worker is not None else (self.sender() if hasattr(self, 'sender') else None)
        if sender is not None and sender is not getattr(self, 'lazy_worker', None):
            return
        self.progress_bar.setValue(0)
        self.progress_bar.setStyleSheet(
            "QProgressBar { background-color: transparent; border: none; } "
            "QProgressBar::chunk { background-color: transparent; }"
        )

        duration = t_end - t_start
        if duration <= 0 or spectrogram is None or getattr(spectrogram, 'size', 0) == 0:
            if self.is_first_load:
                self.time_duration = 0.0
                self.total_samples_in_cache = 0
                self.full_spectrogram_cache = None
                sv = getattr(self, 'spectrogram_view', None)
                if sv is not None:
                    sv._last_spectrogram = None
                    sv.full_t_range = (0.0, 0.0)
                    sv.full_f_range = (self.fc - self.rate / 2, self.fc + self.rate / 2)
                    if hasattr(sv, 'img'):
                        sv.img.clear()
                    if hasattr(sv, '_empty_text_item'):
                        sv._empty_text_item.setVisible(True)
                        if hasattr(sv, '_recenter_empty_prompt'):
                            sv._recenter_empty_prompt()
                self.is_first_load = False
                self.update_marker_info()
            return

        # On first load: store the full file duration so markers/scrollbars work
        if self.is_first_load:
            total_duration = self._estimate_file_duration()
            self.time_duration = total_duration
            self.total_samples_in_cache = int(round(total_duration * self.rate))
            # Set full ranges on the view but show only the computed tile
            self.spectrogram_view.full_t_range = (0.0, total_duration)
            self.spectrogram_view.full_f_range = (self.fc - self.rate / 2,
                                                   self.fc + self.rate / 2)

        # Update the image for the rendered tile
        self.spectrogram_view.update_lazy_tile(
            spectrogram, self.fc, self.rate, t_start, t_end,
            auto_range=self.is_first_load
        )
        self.is_first_load = False
        self.update_marker_info()

    # ------------------------------------------------------------------
    # Multi-row processing
    # ------------------------------------------------------------------

    def _start_multirow_processing(self):
        """Create and launch a MultiRowProcessor for the current params."""
        # Switch to the multi-row view widget
        if hasattr(self, 'spectrogram_stack'):
            self.spectrogram_stack.setCurrentIndex(1)

        num_rows      = getattr(self, '_multirow_num_rows', 2)
        start_sample  = getattr(self, '_multirow_start_sample', 0)
        spr           = getattr(self, '_multirow_samples_per_row', 0)
        period        = getattr(self, '_multirow_period', 0)

        total_samples = max(0, int(self.get_total_samples()))
        # Guard: auto-compute missing values
        if spr <= 0:
            spr   = max(1, total_samples // max(num_rows, 1))
        if period <= 0:
            period = spr

        start_sample = max(0, int(start_sample))
        if total_samples > 0:
            start_sample = min(start_sample, total_samples - 1)
        self._multirow_start_sample = start_sample

        read_start_sample = max(0, start_sample - spr)
        read_spr          = max(1, min(max(0, total_samples - read_start_sample), spr * 3))

        # Filter frequency offsets (relative to fc)
        f_min, f_max = self.get_active_filter_bounds()
        f_min_rel = (f_min - self.fc) if f_min is not None else None
        f_max_rel = (f_max - self.fc) if f_max is not None else None

        self._multirow_worker = MultiRowProcessor(
            self.data_source, self.data_type, self.fft_size, self.rate,
            num_rows, read_start_sample, read_spr, period,
            is_complex=self.is_complex,
            window_type=self.window_type,
            overlap_percent=self.overlap_percent,
            window_size=getattr(self, 'window_size', None),
            norm_db=getattr(self, 'norm_db', 0.0),
            filter_mode=self.filter_mode,
            f_min=f_min_rel,
            f_max=f_max_rel,
            filter_type=str(self.settings_mgr.get("core/filter_type", "Elliptic")),
            filter_order=int(self.settings_mgr.get("core/filter_order", 8)),
            filter_ripple=float(self.settings_mgr.get("core/filter_ripple", 0.1)),
            filter_stopband=float(self.settings_mgr.get("core/filter_stopband", 60.0)),
            filter_taps=int(self.settings_mgr.get("core/filter_taps", 101)),
            fir_window=str(self.settings_mgr.get("core/fir_window", "Hamming")),
            filter_bessel_norm=str(self.settings_mgr.get("core/filter_bessel_norm", "phase")),
        )
        mw = self._multirow_worker
        mw.progress.connect(lambda c, t, _w=mw: self.update_progress(c, t, _worker=_w))
        mw.finished.connect(lambda sl, _w=mw: self.display_multi_row(sl, _worker=_w))
        mw.start()

        # Stash params so display_multi_row can build start_samples list
        self._multirow_display_params = {
            'start_sample':        start_sample,
            'samples_per_row':     spr,
            'period':              period,
            'read_start_sample':   read_start_sample,
            'read_samples_per_row': read_spr,
        }

        self.progress_bar.setValue(0)
        self.progress_bar.setStyleSheet(
            "QProgressBar { background-color: transparent; border: none; } "
            "QProgressBar::chunk { background-color: #00aaff; }"
        )

    def display_multi_row(self, spectra_list, _worker=None):
        """Slot called when MultiRowProcessor finishes. Renders all rows."""
        sender = _worker if _worker is not None else (self.sender() if hasattr(self, 'sender') else None)
        if sender is not None and sender is not getattr(self, '_multirow_worker', None):
            return
        self.progress_bar.setValue(0)
        self.progress_bar.setStyleSheet(
            "QProgressBar { background-color: transparent; border: none; } "
            "QProgressBar::chunk { background-color: transparent; }"
        )

        p = getattr(self, '_multirow_display_params', {})
        vis_start_sample  = p.get('start_sample',    0)
        vis_spr           = max(1, p.get('samples_per_row', 1))
        period            = p.get('period',          0)
        if period <= 0:
            period = vis_spr

        read_start_sample = p.get('read_start_sample', vis_start_sample)
        read_spr          = p.get('read_samples_per_row', vis_spr)

        read_start_samples = [read_start_sample + i * period for i in range(len(spectra_list))]
        vis_start_samples  = [vis_start_sample + i * period for i in range(len(spectra_list))]

        worker = sender if sender is not None else getattr(self, '_multirow_worker', None)
        self.multi_row_view.update_spectrograms(
            spectra_list, self.fc, self.rate, read_start_samples, read_spr,
            vis_start_samples, vis_spr,
            window_size=getattr(worker, 'window_size', None),
            step_size=getattr(worker, 'step_size', None),
        )
        self.update_marker_info()
        if hasattr(self, 'sync_multi_row_overlays'):
            self.sync_multi_row_overlays()

    # ------------------------------------------------------------------
    # IQ extraction (unchanged — reads directly from file)
    # ------------------------------------------------------------------

    def snapshot_filter_config(self) -> dict:
        """Capture active filter parameters on the GUI thread for thread-safe worker extraction."""
        f_mode = getattr(self, 'filter_mode', None)
        f_min, f_max = self.get_active_filter_bounds()
        if not (f_mode and f_min is not None and f_max is not None):
            return {"active": False}
        sm = getattr(self, 'settings_mgr', None)
        return {
            "active": True,
            "mode": f_mode,
            "f_min": float(f_min),
            "f_max": float(f_max),
            "filter_type": str(sm.get("core/filter_type", "Elliptic")) if sm else "Elliptic",
            "order": int(sm.get("core/filter_order", 8)) if sm else 8,
            "rp": float(sm.get("core/filter_ripple", 0.1)) if sm else 0.1,
            "rs": float(sm.get("core/filter_stopband", 60.0)) if sm else 60.0,
            "filter_taps": int(sm.get("core/filter_taps", 101)) if sm else 101,
            "fir_window": str(sm.get("core/fir_window", "Hamming")) if sm else "Hamming",
            "bessel_norm": str(sm.get("core/filter_bessel_norm", "phase")) if sm else "phase",
        }

    def extract_iq_segment(self, start_sec, end_sec, _prompt_large=True, _apply_filter=True, _filter_snapshot=None):
        """
        Extracts raw complex IQ samples from the data source for a given time range.
        Works with both file paths (on-disk) and in-memory bytes buffers (stdin mode).
        """
        try:
            start_sample = int(round(start_sec * self.rate))
            end_sample = int(round(end_sec * self.rate))
            if start_sample > end_sample: start_sample, end_sample = end_sample, start_sample
            start_sample = max(0, start_sample)
            total_samples = self.get_total_samples()
            if total_samples <= 0:
                return None
            end_sample = min(total_samples, end_sample)

            num_samples = end_sample - start_sample
            if num_samples <= 0: return None

            # Safety Check: Warn if selection is exceptionally large (> 500 million samples)
            # 500M complex64 samples ≈ 4GB RAM.
            if _prompt_large and num_samples > 500_000_000:
                from PyQt6.QtWidgets import QMessageBox
                reply = QMessageBox.question(
                    self, "Large Data Extraction",
                    f"The selected range contains {num_samples:,} samples.\n\n"
                    "Extracting this many samples may consume significant memory and make the UI unresponsive.\n\n"
                    "Do you want to proceed?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No
                )
                if reply == QMessageBox.StandardButton.No:
                    return None

            dt = np.dtype(self.data_type)
            item_size = dt.itemsize
            read_multiplier = 2 if self.is_complex else 1
            offset = start_sample * read_multiplier * item_size
            is_f64 = (dt.kind == 'f' and dt.itemsize == 8)
            target_float = np.float64 if is_f64 else np.float32

            # Open the source — either an in-memory BytesIO or a real file
            elem_mult = read_multiplier * item_size
            if isinstance(self.data_source, (bytes, bytearray)):
                f = io.BytesIO(self.data_source)
                f.seek(offset)
                chunk_bytes = f.read(num_samples * elem_mult)
                if len(chunk_bytes) % elem_mult != 0:
                    chunk_bytes = chunk_bytes[:(len(chunk_bytes) // elem_mult) * elem_mult]
                if not chunk_bytes:
                    return None
                raw_buf = np.frombuffer(chunk_bytes, dtype=dt)
            else:
                with open(self.data_source, 'rb') as f:
                    f.seek(offset)
                    raw_buf = np.fromfile(f, dtype=dt, count=num_samples * read_multiplier)
                if self.is_complex and (len(raw_buf) % 2 != 0):
                    raw_buf = raw_buf[:-1]
                if len(raw_buf) == 0:
                    return None

            from iqview.utils.helpers import normalize_raw_samples
            raw_data = normalize_raw_samples(raw_buf, dt, target_float=target_float)

            norm_db = float(getattr(self, 'norm_db', 0.0))
            if np.isfinite(norm_db) and norm_db != 0.0:
                max_abs_db = 6000.0 if target_float is np.float64 else 600.0
                safe_norm_db = float(np.clip(norm_db, -max_abs_db, max_abs_db))
                raw_data = raw_data * target_float(10.0 ** (-safe_norm_db / 20.0))

            if self.is_complex:
                if is_f64:
                    complex_data = raw_data[0::2] + 1j * raw_data[1::2]
                else:
                    complex_data = raw_data[0::2].astype(np.float32) + 1j * raw_data[1::2].astype(np.float32)
            else:
                out_cplx = np.complex128 if is_f64 else np.complex64
                complex_data = raw_data.astype(out_cplx)

            # Apply Filter if enabled (uses pre-captured _filter_snapshot on worker threads)
            if _apply_filter:
                fcfg = _filter_snapshot if _filter_snapshot is not None else self.snapshot_filter_config()
                if fcfg.get("active"):
                    from iqview.dsp import apply_filter
                    complex_data = apply_filter(
                        complex_data,
                        self.rate,
                        fcfg["f_min"] - self.fc,
                        fcfg["f_max"] - self.fc,
                        filter_type=fcfg["filter_type"],
                        order=fcfg["order"],
                        rp=fcfg["rp"],
                        rs=fcfg["rs"],
                        filter_taps=fcfg["filter_taps"],
                        fir_window=fcfg["fir_window"],
                        mode=fcfg["mode"],
                        bessel_norm=fcfg["bessel_norm"],
                    )

            return complex_data
        except Exception as e:
            print(f"Error extracting IQ segment: {e}")
            return None
