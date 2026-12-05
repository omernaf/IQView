import io
import os
import numpy as np
from PyQt6.QtCore import QThread, pyqtSignal
from scipy import signal
from .dsp import preprocess_chunk, postprocess_fft, apply_filter, design_filter, compute_psd_norm_db

class FileReaderThread(QThread):
    """
    Worker thread that reads the entire IQ data source, processes it via DSP module,
    and emits the static spectrogram.  Supports overlapping windows and Band-Pass filtering.

    `source` can be either:
      - str  : path to a binary IQ file on disk
      - bytes: raw IQ bytes already loaded in memory (e.g. piped from stdin)
    """
    progress = pyqtSignal(int, int)
    finished_processing = pyqtSignal(np.ndarray, float, float)
    
    def __init__(self, source, dtype, fft_size, overlap_percent, sample_rate, 
                 profile_enabled=False, window_type="Hanning",
                 filter_mode=None, f_min=None, f_max=None, is_complex=True,
                 window_size=None, norm_db=0.0, **kwargs):
        super().__init__()
        self.source = source
        self.dtype = dtype
        self.is_complex = is_complex
        self.fft_size = fft_size
        self.window_size = window_size if window_size is not None else fft_size
        self.sample_rate = sample_rate
        self.norm_db = float(norm_db)
        self.norm_factor = np.float32(10.0 ** (-self.norm_db / 20.0))
        self.profile_enabled = profile_enabled
        self.running = True
        
        self.filter_bessel_norm = kwargs.get('filter_bessel_norm', 'phase')
        
        # Precompute frequency-domain BPF/BSF response mask
        self.freq_mask = None
        if filter_mode in ['bpf', 'bsf'] and f_min is not None and f_max is not None:
            filter_data, f_center, is_fir = design_filter(sample_rate, f_min, f_max, **kwargs)
            if filter_data is not None:
                bin_freqs = np.fft.fftshift(np.fft.fftfreq(fft_size, 1.0 / sample_rate))
                f_eval = bin_freqs - f_center
                
                if is_fir:
                    # filter_data contains taps
                    _, h = signal.freqz(filter_data, [1.0], f_eval, fs=sample_rate)
                else:
                    # filter_data contains SOS
                    _, h = signal.sosfreqz(filter_data, f_eval, fs=sample_rate)
                    
                h_abs = np.abs(h).astype(np.float32)
                if filter_mode == 'bsf':
                    self.freq_mask = 1.0 - h_abs
                else:
                    self.freq_mask = h_abs
        
        # Select Window Function
        if window_type == "Hanning":
            self.window = np.hanning(self.window_size).astype(np.float32)
        elif window_type == "Hamming":
            self.window = np.hamming(self.window_size).astype(np.float32)
        elif window_type == "Blackman":
            self.window = np.blackman(self.window_size).astype(np.float32)
        elif window_type == "Bartlett":
            self.window = np.bartlett(self.window_size).astype(np.float32)
        else: # Rectangular / None
            self.window = np.ones(self.window_size, dtype=np.float32)
        self.psd_norm_db = compute_psd_norm_db(self.window, self.sample_rate)
        
        # Calculate step size based on requested overlap (100% / MAX = 1 new sample per window)
        if overlap_percent >= 100.0:
            req_step_size = 1
        else:
            req_step_size = int(self.window_size * (1.0 - overlap_percent / 100.0))
            req_step_size = max(1, req_step_size)
        
        item_size = np.dtype(self.dtype).itemsize
        # Determine data size — works for both file paths and in-memory bytes
        if isinstance(source, (bytes, bytearray)):
            file_size = len(source)
        else:
            file_size = os.path.getsize(source)
        num_items = file_size // item_size
        self.total_samples = num_items // 2 if self.is_complex else num_items
        self.complex_samples = self.total_samples # Alias for backwards compatibility in logic
        
        # We want to cover the whole file. 
        # Calculate how many rows would be needed with requested step_size
        if self.complex_samples >= self.window_size:
            requested_rows = (self.complex_samples - self.window_size) // req_step_size + 1
        elif self.complex_samples > 0:
            requested_rows = 1
        else:
            requested_rows = 0
            
        # Memory/Performance Cap: Limit to ~20,000 rows for the "Static" view
        # If requested_rows exceeds this, we must increase step_size to cover the whole file
        max_rows_limit = 20000 
        
        if requested_rows > max_rows_limit and requested_rows > 0:
            # Choose the smallest integer step_size >= req_step_size such that
            # avail // step_size + 1 <= max_rows_limit, covering the full file
            # without truncating up to half the recording.
            avail = self.complex_samples - self.window_size
            self.step_size = max(req_step_size, avail // max_rows_limit + 1)
            self.num_rows = avail // self.step_size + 1
        else:
            self.num_rows = requested_rows
            self.step_size = req_step_size
            
        # Pre-allocate spectrogram
        self.spectrogram = np.zeros((self.num_rows, self.fft_size), dtype=np.float32)
        
    def run(self):
        if self.num_rows <= 0:
            self.finished_processing.emit(np.zeros((self.fft_size, 1), dtype=np.float32), 0.0, 0.0)
            return

        item_size = np.dtype(self.dtype).itemsize
        
        import time
        start_time = time.time()
        dsp_time = 0.0
        read_time = 0.0
        seek_time = 0.0
        overhead_time = 0.0
        
        # Batching parameters
        batch_size = 1000
        
        # Open the data source — both io.BytesIO and a real file support .read() / .seek()
        if isinstance(self.source, (bytes, bytearray)):
            data_file = io.BytesIO(self.source)
        else:
            data_file = open(self.source, 'rb')
        
        try:
            with data_file as f:
                row_idx = 0
                while self.running and row_idx < self.num_rows:
                    rows_to_process = min(batch_size, self.num_rows - row_idx)
                    
                    # Seek Time
                    t_seek_start = time.time()
                    read_multiplier = 2 if self.is_complex else 1
                    pos = row_idx * self.step_size * read_multiplier * item_size
                    f.seek(pos)
                    seek_time += (time.time() - t_seek_start)
                    
                    # Read Time (Batch)
                    t_read_start = time.time()
                    total_samples_to_read = (rows_to_process - 1) * self.step_size + self.window_size
                    data_bytes = f.read(total_samples_to_read * read_multiplier * item_size)
                    read_time += (time.time() - t_read_start)
                    
                    if not data_bytes:
                        break

                    elem_mult = read_multiplier * item_size
                    if len(data_bytes) % elem_mult != 0:
                        usable_len = (len(data_bytes) // elem_mult) * elem_mult
                        data_bytes = data_bytes[:usable_len]
                        if not data_bytes:
                            break

                    # DSP Time (Batch)
                    t_dsp_start = time.time()
                    # Convert raw bytes to complex array
                    raw_array = np.frombuffer(data_bytes, dtype=self.dtype).astype(np.float32)

                    if self.dtype == np.int16:
                        raw_array /= 32768.0

                    if self.norm_factor != 1.0:
                        raw_array *= self.norm_factor

                    if self.is_complex:
                        # Real/Imag de-interleave
                        full_complex = raw_array[0::2] + 1j * raw_array[1::2]
                    else:
                        # Already real samples, just treat as complex with 0 imag
                        full_complex = raw_array.astype(np.complex64)
                    
                    # Extract windows into a 2D array for vectorized processing
                    # We use stride_tricks to avoid copying data where possible
                    from numpy.lib.stride_tricks import as_strided
                    itemsize = full_complex.itemsize
                    
                    # SAFETY CHECK: Ensure we don't stride past the end of full_complex
                    # The last element accessed is (rows_to_process - 1) * step_size + (window_size - 1)
                    required_samples = (rows_to_process - 1) * self.step_size + self.window_size
                    if len(full_complex) < required_samples:
                        # Pad with zeros if we under-read (should be rare with fixed step_size)
                        padded = np.zeros(required_samples, dtype=full_complex.dtype)
                        padded[:len(full_complex)] = full_complex
                        full_complex = padded

                    complex_batch = as_strided(
                        full_complex,
                        shape=(rows_to_process, self.window_size),
                        strides=(self.step_size * itemsize, itemsize),
                        writeable=False
                    )
                    
                    # Apply window (vectorized across all rows)
                    windowed_batch = complex_batch * self.window
                    
                    # FFT (vectorized across all rows) zero-padded to self.fft_size
                    fft_batch = np.fft.fft(windowed_batch, n=self.fft_size, axis=1)
                    
                    # Post-process (vectorized)
                    shifted_batch = np.fft.fftshift(fft_batch, axes=1)
                    
                    # Apply frequency-domain BPF response mask
                    if self.freq_mask is not None:
                        shifted_batch *= self.freq_mask # broadcast across batch, zero-cost
                        
                    mag_batch = np.abs(shifted_batch)
                    epsilon = np.float32(1e-12)
                    mag_batch = np.maximum(mag_batch, epsilon)
                    db_batch = 20.0 * np.log10(mag_batch) - self.psd_norm_db
                    
                    self.spectrogram[row_idx : row_idx + rows_to_process, :] = db_batch
                    dsp_time += (time.time() - t_dsp_start)
                    
                    row_idx += rows_to_process
                    
                    # Overhead
                    overhead_start = time.time()
                    if row_idx == self.num_rows or row_idx % max(1, self.num_rows // 20) == 0:
                        self.progress.emit(row_idx, self.num_rows)
                    overhead_time += (time.time() - overhead_start)
                    
                total_time = time.time() - start_time
                if self.running:
                    actual_rows = row_idx
                    if self.complex_samples < self.window_size and actual_rows > 0:
                        actual_t_start = 0.0
                        actual_t_end = self.complex_samples / self.sample_rate
                    else:
                        actual_t_start = (self.window_size / 2 - self.step_size / 2) / self.sample_rate
                        if actual_rows > 0:
                            actual_t_end = (self.window_size / 2 - self.step_size / 2 + actual_rows * self.step_size) / self.sample_rate
                        else:
                            actual_t_end = actual_t_start
                    
                    io_time = seek_time + read_time
                    other_time = total_time - (io_time + dsp_time + overhead_time)
                    
                    if self.profile_enabled:
                        print(f"\n" + "-"*30)
                        print(f"Processing Complete (BATCHED):")
                        print(f" - Total Time:    {total_time:.3f}s (100.0%)")
                        print(f" - DSP Time:      {dsp_time:.3f}s ({(dsp_time/total_time)*100:.1f}%)")
                        print(f" - I/O Time:      {io_time:.3f}s ({((io_time)/total_time)*100:.1f}%)")
                        print(f"   - f.seek:      {seek_time:.3f}s")
                        print(f"   - f.read:      {read_time:.3f}s")
                        print(f" - UI/Overhead:   {overhead_time:.3f}s ({(overhead_time/total_time)*100:.1f}%)")
                        print(f" - Other/Python:  {other_time:.3f}s ({(other_time/total_time)*100:.1f}%)")
                        print("-"*30 + "\n")
                    
                    self.finished_processing.emit(self.spectrogram[:actual_rows, :].T, actual_t_start, actual_t_end)
                    
        except Exception as e:
            print(f"Error reading IQ source: {e}")
            
    def stop(self):
        self.running = False
        self.wait()


class ViewportAwareReader(QThread):
    """
    On-demand / lazy spectrogram renderer.

    Instead of processing the entire file, this thread only reads the file
    slice that corresponds to [t_start, t_end] seconds and computes exactly
    `pixel_width` FFT rows — one per horizontal pixel available in the plot.

    This means:
     - Initial load is nearly instant (only the visible portion is computed).
     - Zooming in re-renders at higher resolution automatically.
     - Very large files that cannot fit in RAM work correctly.

    Signals
    -------
    progress(current, total)
    finished_processing(spectrogram_2d, t_start, t_end)
        spectrogram_2d : np.ndarray, shape (fft_size, num_rows)  — same
                         orientation as FileReaderThread so the display code
                         is identical.
        t_start, t_end : float — the time range this render covers in seconds.
    """

    progress = pyqtSignal(int, int)
    finished_processing = pyqtSignal(np.ndarray, float, float)

    # Number of extra samples added on each side of the slice before the BPF
    # is applied.  These samples are processed but the resulting FFT rows
    # that fall entirely within the guard are discarded.  This avoids filter
    # transient artefacts at both edges.
    BPF_GUARD_SAMPLES = 4096

    def __init__(self, source, dtype, fft_size, sample_rate, t_start, t_end,
                 pixel_width, is_complex=True, window_type="Hanning",
                 overlap_percent=0.0,
                 filter_mode=None, f_min=None, f_max=None,
                 window_size=None, norm_db=0.0,
                 **kwargs):
        super().__init__()
        self.source        = source
        self.dtype         = dtype
        self.fft_size      = fft_size
        self.window_size   = window_size if window_size is not None else fft_size
        self.sample_rate   = sample_rate
        self.t_start       = t_start
        self.t_end         = t_end
        self.pixel_width   = max(1, int(pixel_width))
        self.is_complex    = is_complex
        self.norm_db       = float(norm_db)
        self.norm_factor   = np.float32(10.0 ** (-self.norm_db / 20.0))
        self.running       = True

        # Filter settings
        self.filter_mode      = filter_mode
        self.f_min            = f_min
        self.f_max            = f_max
        self.filter_type      = kwargs.get('filter_type', 'Elliptic')
        self.filter_order     = kwargs.get('filter_order', 8)
        self.filter_ripple    = kwargs.get('filter_ripple', 0.1)
        self.filter_stopband  = kwargs.get('filter_stopband', 60.0)
        self.filter_bessel_norm = kwargs.get('filter_bessel_norm', 'phase')

        # Window function
        if window_type == "Hanning":
            self.window = np.hanning(self.window_size).astype(np.float32)
        elif window_type == "Hamming":
            self.window = np.hamming(self.window_size).astype(np.float32)
        elif window_type == "Blackman":
            self.window = np.blackman(self.window_size).astype(np.float32)
        elif window_type == "Bartlett":
            self.window = np.bartlett(self.window_size).astype(np.float32)
        else:
            self.window = np.ones(self.window_size, dtype=np.float32)
        self.psd_norm_db = compute_psd_norm_db(self.window, self.sample_rate)

        # --- Derive sample indices ---
        item_size = np.dtype(dtype).itemsize
        if isinstance(source, (bytes, bytearray)):
            file_size = len(source)
        else:
            file_size = os.path.getsize(source)

        read_multiplier = 2 if is_complex else 1
        num_items = file_size // item_size
        total_samples = num_items // read_multiplier

        # Clamp requested range to file bounds, then pad by ±window_size//2 so that
        # FFT window centers (located at s_start + window_size/2) span the entire
        # requested viewport even when zoomed tighter than window_size samples.
        req_s_start = max(0, int(round(t_start * sample_rate)))
        req_s_end   = min(total_samples, int(round(t_end   * sample_rate)))

        if req_s_end <= req_s_start:
            self.s_start = req_s_start
            self.s_end = req_s_end
            self.num_rows = 0
            return

        half_win = self.window_size // 2
        self.s_start = max(0, req_s_start - half_win)
        self.s_end   = min(total_samples, req_s_end + half_win)

        view_samples = self.s_end - self.s_start
        if view_samples <= 0:
            self.num_rows = 0
            return

        # --- Row count & step size ---
        # Goal: produce multiple rows per pixel width — enough to make the image perceptually
        # richer and detailed via automatic downsampling, but keeping runtime strictly bounded.
        #
        # By targeting ~4x pixel_width rows, we rely on the Qt backend's autoDownsample
        # to compress fine signal components visually, delivering excellent "overlap"
        # appearance while completely dodging the 20,000+ row read bottlenecks.
        target_rows = max(1, self.pixel_width * 4)

        if overlap_percent >= 100.0:
            req_step = 1
        else:
            req_step = max(1, int(self.window_size * (1.0 - overlap_percent / 100.0)))
        avail_view = max(0, view_samples - self.window_size)
        avail_file = max(0, total_samples - self.s_start - self.window_size)
        if target_rows > 1:
            natural_step = avail_view // target_rows + 1
        else:
            natural_step = max(1, avail_view)
        self.step_size = max(req_step, natural_step)

        desired_rows = (avail_view + self.step_size - 1) // self.step_size + 1 if avail_view > 0 else 1
        max_file_rows = avail_file // self.step_size + 1
        self.num_rows = min(desired_rows, max_file_rows, target_rows)

        # Precompute frequency-domain BPF response
        self.freq_mask = None
        if filter_mode in ['bpf', 'bsf'] and f_min is not None and f_max is not None:
            filter_data, f_center, is_fir = design_filter(sample_rate, f_min, f_max, **kwargs)
            if filter_data is not None:
                # Get bins relative to fc (baseband)
                bin_freqs = np.fft.fftshift(np.fft.fftfreq(fft_size, 1.0 / sample_rate))
                # Evaluate at (bin_freq - f_center) because the filter is designed as a low-pass 
                # on a signals that was shifted by -f_center in the time domain.
                f_eval = bin_freqs - f_center
                
                if is_fir:
                    # filter_data contains taps
                    _, h = signal.freqz(filter_data, [1.0], f_eval, fs=sample_rate)
                else:
                    # filter_data contains SOS
                    _, h = signal.sosfreqz(filter_data, f_eval, fs=sample_rate)
                    
                h_abs = np.abs(h).astype(np.float32)
                if filter_mode == 'bsf':
                    self.freq_mask = 1.0 - h_abs
                else:
                    self.freq_mask = h_abs

        # No guard region needed — we no longer filter in time-domain
        self.s_read_start = self.s_start
        self.s_read_end   = self.s_end

    # ------------------------------------------------------------------
    def run(self):
        if self.num_rows <= 0:
            self.finished_processing.emit(
                np.zeros((self.fft_size, 1), dtype=np.float32),
                self.t_start, self.t_end)
            return

        item_size   = np.dtype(self.dtype).itemsize
        read_mult   = 2 if self.is_complex else 1

        if isinstance(self.source, (bytes, bytearray)):
            data_file = io.BytesIO(self.source)
        else:
            data_file = open(self.source, 'rb')

        try:
            with data_file as f:
                spectrogram = np.zeros((self.num_rows, self.fft_size), dtype=np.float32)
                row_idx = 0
                max_read_samples = 1_000_000  # Cap memory usage per batch to ~8MB (1M complex64)
                
                while self.running and row_idx < self.num_rows:
                    batch_now = self.num_rows - row_idx
                    
                    # Logic: If step_size >= window_size, we just read one row at a time.
                    if self.step_size >= self.window_size:
                        batch_now = 1
                    else:
                        # Limit batch size to keep reads under max_read_samples
                        span_samples = (batch_now - 1) * self.step_size + self.window_size
                        if span_samples > max_read_samples:
                            batch_now = max(1, (max_read_samples - self.window_size) // self.step_size + 1)
                            
                    samples_to_read = (batch_now - 1) * self.step_size + self.window_size
                    
                    # Read directly into buffer
                    start_sample = self.s_read_start + row_idx * self.step_size
                    offset_bytes = start_sample * read_mult * item_size
                    
                    f.seek(offset_bytes)
                    raw_bytes = f.read(samples_to_read * read_mult * item_size)

                    if not raw_bytes:
                        break

                    elem_mult = read_mult * item_size
                    if len(raw_bytes) % elem_mult != 0:
                        usable_len = (len(raw_bytes) // elem_mult) * elem_mult
                        raw_bytes = raw_bytes[:usable_len]
                        if not raw_bytes:
                            break

                    raw_array = np.frombuffer(raw_bytes, dtype=self.dtype).astype(np.float32)
                    if self.dtype == np.int16:
                        raw_array /= 32768.0

                    if self.norm_factor != 1.0:
                        raw_array *= self.norm_factor

                    if self.is_complex:
                        valid_complex = raw_array[0::2] + 1j * raw_array[1::2]
                    else:
                        valid_complex = raw_array.astype(np.complex64)

                    if len(valid_complex) < self.window_size:
                        padded = np.zeros(self.window_size, dtype=np.complex64)
                        padded[:len(valid_complex)] = valid_complex
                        valid_complex = padded

                    if batch_now == 1:
                        # Single row
                        windowed  = valid_complex[:self.window_size] * self.window
                        # Expand dimensions to make it 2D so fft functions behave like batch processing
                        windowed  = windowed[np.newaxis, :]
                        fft_out   = np.fft.fft(windowed, n=self.fft_size, axis=1)
                        shifted   = np.fft.fftshift(fft_out, axes=1)
                        if self.freq_mask is not None:
                            shifted *= self.freq_mask
                        mag       = np.abs(shifted)
                        mag       = np.maximum(mag, np.float32(1e-12))
                        db        = 20.0 * np.log10(mag) - self.psd_norm_db
                        spectrogram[row_idx] = db[0]
                    else:
                        # Batch rows using as_strided
                        from numpy.lib.stride_tricks import as_strided
                        itemsize_c = valid_complex.itemsize
                        
                        required = (batch_now - 1) * self.step_size + self.window_size
                        if len(valid_complex) < required:
                            padded = np.zeros(required, dtype=valid_complex.dtype)
                            padded[:len(valid_complex)] = valid_complex
                            valid_complex = padded
                            
                        batch = as_strided(
                            valid_complex,
                            shape=(batch_now, self.window_size),
                            strides=(self.step_size * itemsize_c, itemsize_c),
                            writeable=False
                        )
                        
                        windowed  = batch * self.window
                        fft_out   = np.fft.fft(windowed, n=self.fft_size, axis=1)
                        shifted   = np.fft.fftshift(fft_out, axes=1)
                        if self.freq_mask is not None:
                            shifted *= self.freq_mask  # broadcast across rows, zero-cost
                        mag       = np.abs(shifted)
                        mag       = np.maximum(mag, np.float32(1e-12))
                        db        = 20.0 * np.log10(mag) - self.psd_norm_db
                        spectrogram[row_idx:row_idx + batch_now] = db

                    row_idx += batch_now
                    if row_idx == self.num_rows or row_idx % max(1, self.num_rows // 20) == 0:
                        self.progress.emit(row_idx, self.num_rows)

            if self.running:
                actual_t_start = (self.s_start + self.window_size / 2 - self.step_size / 2) / self.sample_rate
                if row_idx > 0:
                    actual_t_end = (self.s_start + self.window_size / 2 - self.step_size / 2 + row_idx * self.step_size) / self.sample_rate
                else:
                    actual_t_end = actual_t_start
                self.finished_processing.emit(
                    spectrogram[:row_idx].T,  # (fft_size, num_rows)
                    actual_t_start,
                    actual_t_end
                )

        except Exception as e:
            print(f"[ViewportAwareReader] Error: {e}")

    def stop(self):
        self.running = False
        self.wait()


class MultiRowProcessor(QThread):
    """Compute spectrograms for multiple row segments of an IQ file.

    Each row covers the sample range
        [start_sample + i * period,  start_sample + i * period + samples_per_row]

    Signals
    -------
    progress(current_row, total_rows)
    finished(list_of_ndarrays)
        Each element has shape (fft_size, num_time_cols).
    """

    progress = pyqtSignal(int, int)
    finished = pyqtSignal(list)

    MAX_COLS = 2000  # cap time-bins per row to prevent memory blowup

    def __init__(self, source, dtype, fft_size, sample_rate, num_rows,
                 start_sample, samples_per_row, period,
                 is_complex=True, window_type="Hanning", overlap_percent=100.0,
                 window_size=None, filter_mode=None, f_min=None, f_max=None,
                 norm_db=0.0,
                 **kwargs):
        super().__init__()
        self.source         = source
        self.dtype          = dtype
        self.fft_size       = fft_size
        self.sample_rate    = sample_rate
        self.num_rows       = int(num_rows)
        self.start_sample   = int(start_sample)
        self.samples_per_row = int(max(1, samples_per_row))
        self.period         = int(max(1, period))
        self.is_complex     = is_complex
        self.window_size    = window_size if window_size is not None else fft_size
        self.norm_db        = float(norm_db)
        self.norm_factor    = np.float32(10.0 ** (-self.norm_db / 20.0))
        self.running        = True

        # Window function
        if window_type == "Hanning":
            self.window = np.hanning(self.window_size).astype(np.float32)
        elif window_type == "Hamming":
            self.window = np.hamming(self.window_size).astype(np.float32)
        elif window_type == "Blackman":
            self.window = np.blackman(self.window_size).astype(np.float32)
        elif window_type == "Bartlett":
            self.window = np.bartlett(self.window_size).astype(np.float32)
        else:
            self.window = np.ones(self.window_size, dtype=np.float32)
        self.psd_norm_db = compute_psd_norm_db(self.window, self.sample_rate)

        # Compute step size, capping time columns to MAX_COLS
        if overlap_percent >= 100.0:
            req_step = 1
        else:
            req_step = max(1, int(self.window_size * (1.0 - overlap_percent / 100.0)))
        if self.samples_per_row > self.window_size:
            natural_cols = (self.samples_per_row - self.window_size) // req_step + 1
        else:
            natural_cols = 1

        if natural_cols > self.MAX_COLS:
            # Scale step up so we get at most MAX_COLS columns while covering the full row
            avail = self.samples_per_row - self.window_size
            self.step_size = max(req_step, avail // self.MAX_COLS + 1)
            self.num_cols = max(1, avail // self.step_size + 1)
        else:
            self.step_size = req_step
            self.num_cols  = max(1, natural_cols)

        # Precompute frequency-domain BPF/BSF mask
        self.freq_mask = None
        if filter_mode in ['bpf', 'bsf'] and f_min is not None and f_max is not None:
            filter_data, f_center, is_fir = design_filter(sample_rate, f_min, f_max, **kwargs)
            if filter_data is not None:
                bin_freqs = np.fft.fftshift(np.fft.fftfreq(fft_size, 1.0 / sample_rate))
                f_eval    = bin_freqs - f_center
                if is_fir:
                    _, h = signal.freqz(filter_data, [1.0], f_eval, fs=sample_rate)
                else:
                    _, h = signal.sosfreqz(filter_data, f_eval, fs=sample_rate)
                h_abs = np.abs(h).astype(np.float32)
                self.freq_mask = (1.0 - h_abs) if filter_mode == 'bsf' else h_abs

    # ------------------------------------------------------------------
    def run(self):
        try:
            item_size  = np.dtype(self.dtype).itemsize
            read_mult  = 2 if self.is_complex else 1

            # Total samples available in the source
            if isinstance(self.source, (bytes, bytearray)):
                file_size = len(self.source)
            else:
                file_size = os.path.getsize(self.source)
            total_samples = (file_size // item_size) // read_mult

            if isinstance(self.source, (bytes, bytearray)):
                data_file = io.BytesIO(self.source)
            else:
                data_file = open(self.source, 'rb')

            results = []
            with data_file as f:
                for row_i in range(self.num_rows):
                    if not self.running:
                        return

                    seg_start = self.start_sample + row_i * self.period
                    seg_end   = seg_start + self.samples_per_row

                    # Clamp to file bounds
                    actual_start = max(0, seg_start)
                    actual_end   = min(total_samples, seg_end)

                    if actual_end <= actual_start or self.num_cols <= 0:
                        results.append(
                            np.full((self.fft_size, 1), -100.0 - self.psd_norm_db - self.norm_db, dtype=np.float32)
                        )
                        self.progress.emit(row_i + 1, self.num_rows)
                        continue

                    # Read segment bytes
                    offset_bytes = actual_start * read_mult * item_size
                    f.seek(offset_bytes)
                    raw_bytes = f.read((actual_end - actual_start) * read_mult * item_size)

                    # Truncate to a whole number of complete samples (including I/Q pairs)
                    elem_mult = read_mult * item_size
                    usable    = (len(raw_bytes) // elem_mult) * elem_mult
                    raw_bytes = raw_bytes[:usable]

                    if len(raw_bytes) == 0:
                        results.append(
                            np.full((self.fft_size, 1), -100.0 - self.psd_norm_db - self.norm_db, dtype=np.float32)
                        )
                        self.progress.emit(row_i + 1, self.num_rows)
                        continue

                    raw_array = np.frombuffer(raw_bytes, dtype=self.dtype).astype(np.float32)
                    if self.dtype == np.int16:
                        raw_array /= 32768.0

                    if self.norm_factor != 1.0:
                        raw_array *= self.norm_factor

                    if self.is_complex:
                        complex_data = raw_array[0::2] + 1j * raw_array[1::2]
                    else:
                        complex_data = raw_array.astype(np.complex64)

                    # Zero-pad if shorter than samples_per_row
                    if len(complex_data) < self.samples_per_row:
                        padded    = np.zeros(self.samples_per_row, dtype=np.complex64)
                        lead_pad  = max(0, -seg_start)          # zeros before file
                        end_idx   = lead_pad + len(complex_data)
                        if end_idx > self.samples_per_row:
                            complex_data = complex_data[: self.samples_per_row - lead_pad]
                            end_idx      = self.samples_per_row
                        padded[lead_pad:end_idx] = complex_data
                        complex_data = padded

                    # Compute spectrogram — shape (num_cols, fft_size)
                    spec = np.zeros((self.num_cols, self.fft_size), dtype=np.float32)
                    for col_i in range(self.num_cols):
                        s     = col_i * self.step_size
                        chunk = complex_data[s: s + self.window_size]
                        if len(chunk) < self.window_size:
                            pad   = np.zeros(self.window_size, dtype=np.complex64)
                            pad[:len(chunk)] = chunk
                            chunk = pad
                        windowed = chunk * self.window
                        fft_out  = np.fft.fft(windowed, n=self.fft_size)
                        shifted  = np.fft.fftshift(fft_out)
                        if self.freq_mask is not None:
                            shifted *= self.freq_mask
                        mag       = np.abs(shifted)
                        mag       = np.maximum(mag, np.float32(1e-12))
                        spec[col_i] = 20.0 * np.log10(mag) - self.psd_norm_db

                    # Transpose to (fft_size, num_cols) — matches SpectrogramView convention
                    results.append(spec.T)
                    self.progress.emit(row_i + 1, self.num_rows)

            if self.running:
                self.finished.emit(results)

        except Exception as e:
            print(f"[MultiRowProcessor] Error: {e}")
            import traceback
            traceback.print_exc()

    def stop(self):
        self.running = False
        self.wait()
