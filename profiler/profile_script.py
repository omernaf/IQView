import os
import sys

# Disable Numba JIT so line_profiler can see inside the functions
os.environ['NUMBA_DISABLE_JIT'] = '1'

# Add repository root to path so iqview package imports cleanly
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import numpy as np
try:
    from line_profiler import LineProfiler
except ImportError:
    LineProfiler = None

from iqview.dsp import dsp, utils


def _resolve_sample_file() -> str | None:
    """Locate an existing .32fc test recording in iqview_testdata/."""
    testdata_dir = os.path.normpath(os.path.join(BASE_DIR, "iqview_testdata"))
    preferred = os.path.join(testdata_dir, "bursts_10Msps_100MHz.32fc")
    if os.path.isfile(preferred):
        return preferred
    if os.path.isdir(testdata_dir):
        for entry in sorted(os.listdir(testdata_dir)):
            if entry.lower().endswith(".32fc"):
                return os.path.join(testdata_dir, entry)
    return None


def profile_dsp():
    print("Profiling DSP functions (JIT disabled)...")
    fft_size = 1024
    window = np.hanning(fft_size).astype(np.float32)
    data_array = np.random.randn(fft_size * 2).astype(np.float32)
    fft_input = np.fft.fft(dsp.preprocess_chunk(data_array, window, fft_size))

    if LineProfiler is None:
        for _ in range(100):
            dsp.preprocess_chunk(data_array, window, fft_size)
            dsp.postprocess_fft(fft_input, fft_size)
        print("line_profiler is not installed; executed DSP benchmark without line stats.")
        return

    lp = LineProfiler()
    lp.add_function(dsp.preprocess_chunk)
    lp.add_function(dsp.postprocess_fft)

    lp_wrapper = lp(lambda: [dsp.preprocess_chunk(data_array, window, fft_size) for _ in range(100)])
    lp_wrapper()
    lp_wrapper = lp(lambda: [dsp.postprocess_fft(fft_input, fft_size) for _ in range(100)])
    lp_wrapper()

    print("\n--- DSP Line Profiling Details ---")
    lp.print_stats()


def profile_file_reader():
    print("Profiling Optimized FileReaderThread.run (JIT disabled, BATCHED)...")
    filename = _resolve_sample_file()
    if filename is None:
        print(
            "Error: No .32fc sample found in iqview_testdata/. "
            "Run `python testing/make_iqview_testdata.py` first."
        )
        return

    # Pass component dtype np.float32 with is_complex=True for interleaved .32fc files
    # (never np.complex64 with is_complex=True, and never mutate reader.num_rows post-init).
    reader = utils.FileReaderThread(
        filename,
        np.float32,
        1024,
        50.0,
        10e6,
        profile_enabled=True,
        is_complex=True,
    )

    if LineProfiler is None:
        reader.run()
        print("line_profiler is not installed; executed FileReaderThread.run() without line stats.")
        return

    lp = LineProfiler()
    lp.add_function(reader.run)
    lp_wrapper = lp(reader.run)
    lp_wrapper()

    print("\n--- Optimized FileReaderThread.run Line Profiling ---")
    lp.print_stats()


if __name__ == "__main__":
    profile_dsp()
    profile_file_reader()
