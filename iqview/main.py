# Support running as a script without installation
if __name__ == "__main__" and __package__ is None:
    import os, sys
    parent_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if parent_dir not in sys.path:
        sys.path.insert(0, parent_dir)
    __package__ = "iqview"

import sys
import os
import argparse
import numpy as np
import pyqtgraph as pg
from PyQt6.QtWidgets import QApplication
from iqview.ui import SpectrogramWindow
from iqview.utils.settings_manager import SettingsManager
from iqview.utils.helpers import (
    DTYPE_MAP, RAW_BINARY_TYPES, AUDIO_EXTENSIONS, SIGMF_EXTENSIONS,
    canonicalize_type_str, resolve_binary_type,
    detect_type_from_ext, detect_params_from_filename,
    load_mat_file, load_audio_file, MatFileFormatError,
    load_r3f_file, R3FFileFormatError,
    load_sigmf_file, SigMFFileFormatError,
)

# Canonical AppUserModelID — must match exactly across main.py, main_window, and any .lnk shortcut
APP_USER_MODEL_ID = "OmerNaf.IQView.0.8.1"

# Fix taskbar grouping on Windows (must be done before creating QApplication)
if sys.platform == "win32":
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def parse_byte_value(val_str):
    """Parse byte value supporting decimal integers, signed/unsigned hex (0x..), and finite scientific notation (1e6)."""
    import math
    if val_str is None:
        return None
    raw = str(val_str).strip()
    cleaned = raw.replace('_', '')
    if not cleaned:
        return None
    low = cleaned.lower()
    if low.startswith(('0x', '+0x', '-0x')):
        return int(cleaned, 16)
    try:
        return int(cleaned)
    except ValueError:
        f = float(cleaned)
        if not math.isfinite(f):
            raise ValueError(f"Byte offset must be finite (got {raw!r}).")
        return int(f)


def parse_args():
    sm = SettingsManager()
    parser = argparse.ArgumentParser(
        description="IQView - High-performance Static RF Spectrogram Viewer",
        allow_abbrev=False
    )
    
    # Positional path to load a file by dragging and dropping or double clicking
    parser.add_argument('path', nargs='?', default=None, help='Positional path to the binary IQ file')
    
    src = parser.add_mutually_exclusive_group(required=False)
    src.add_argument('-f', '--file', default=None, help='Path to the binary IQ file (legacy/optional)')
    src.add_argument('--stdin', action='store_true', help='Read IQ data from stdin (binary pipe)')
    
    parser.add_argument(
        '-t', '--type', default=None, type=str,
        help='Data type (complex64/cf32, complex128/cf64, cs32, cs16/int16, cs8, cu8, float32/f32, float64/f64, s16, s8, u8, audio, caudio, sigmf)'
    )
    parser.add_argument('-r', '--rate', type=float, default=None, help='Sample rate in Hz')
    parser.add_argument('-c', '--fc', type=float, default=None, help='Center frequency in Hz')
    parser.add_argument('-s', '--fft', type=int, default=int(sm.get("core/fft_size", 1024)), help='FFT bin size')
    parser.add_argument('--norm', '--normalization', dest='norm_db', type=float, default=0.0, help='Normalization factor in dB (default: 0.0)')
    parser.add_argument('--debug', action='store_true', help='Enable verbose debug logging')
    parser.add_argument('--profile', action='store_true', help='Enable cProfile profiling')
    parser.add_argument('-n', '--name', type=str, default=None, help='Custom window name')
    parser.add_argument('--delete-on-exit', action='store_true',
                        help='Delete the opened temporary input file when IQView exits')

    # Byte slicing flags
    parser.add_argument(
        '--start-byte', '--start-index', '--start-offset', '--byte-start', '-b',
        dest='start_byte', default=None, type=str,
        help='Starting byte offset in the file (0-indexed, default: 0). Supports decimal, hex (0x..), and scientific (1e6).'
    )
    parser.add_argument(
        '--stop-byte', '--stop-index', '--stop-offset', '--end-byte', '--end-index', '--end-offset', '--byte-stop', '--byte-end',
        dest='stop_byte', default=None, type=str,
        help='Stopping byte offset in the file (exclusive, default: EOF). Supports decimal, hex (0x..), and scientific (1e6).'
    )
    parser.add_argument(
        '--bytes', '--byte-range',
        dest='bytes_range', default=None, type=str,
        help='Byte range to read as START:STOP (e.g. 3:10000, 1024:, :50000, default: 0:EOF).'
    )

    # Desktop integration flags
    parser.add_argument('--install-desktop', action='store_true', help='Install Start Menu shortcut and File associations')
    parser.add_argument('--uninstall-desktop', action='store_true', help='Remove Start Menu shortcut and File associations')
    parser.add_argument('--install-mat', action='store_true', help='Associate .mat files with IQView')
    parser.add_argument('--uninstall-mat', action='store_true', help='Remove .mat file association')

    # Rendering mode (overrides the settings default for this session)
    render_group = parser.add_mutually_exclusive_group()
    render_group.add_argument(
        '--lazy', dest='lazy_rendering', action='store_const', const=True, default=None,
        help='Enable on-demand (lazy) rendering — only process the visible file slice'
    )
    render_group.add_argument(
        '--full', dest='lazy_rendering', action='store_const', const=False,
        help='Disable lazy rendering — process the entire file upfront (classic mode)'
    )

    args = parser.parse_args()
    if args.path is not None and args.stdin:
        parser.error("Positional path cannot be used together with --stdin.")
    if args.path is not None and args.file is not None:
        parser.error("Positional path cannot be used together with -f/--file.")
    return args

def main():
    args = parse_args()

    if getattr(args, "debug", False):
        from iqview.utils.helpers import set_debug
        set_debug(True)
    
    if args.install_desktop:
        from iqview.utils.desktop import install_desktop_integration
        install_desktop_integration()
        sys.exit(0)
        
    if args.uninstall_desktop:
        from iqview.utils.desktop import uninstall_desktop_integration
        uninstall_desktop_integration()
        sys.exit(0)

    if args.install_mat:
        from iqview.utils.desktop import install_mat_integration
        install_mat_integration()
        sys.exit(0)

    if args.uninstall_mat:
        from iqview.utils.desktop import uninstall_mat_integration
        uninstall_mat_integration()
        sys.exit(0)
        
    sm = SettingsManager()
    
    # Priority for file path: mutually exclusive positional 'path' or '-f'/'--file' (never with --stdin)
    raw_path = None if args.stdin else (args.path or args.file)
    file_path = os.path.normpath(os.path.abspath(raw_path)) if raw_path else None
    
    # Priority: 1. User Input, 2. Auto-detection from filename, 3. App Settings
    type_str = args.type
    user_type = args.type is not None
    user_rate = args.rate is not None
    user_fc = args.fc is not None
    fs = args.rate if user_rate else float(sm.get("core/fs", 1e6))
    fc = args.fc if user_fc else float(sm.get("core/fc", 0.0))

    if file_path:
        if not type_str:
            auto_type = detect_type_from_ext(file_path)
            if auto_type:
                type_str = auto_type
                print(f"Auto-detected data type from file extension: {type_str}")
        
        # Detect fs and fc
        if not user_rate or not user_fc:
            params = detect_params_from_filename(file_path)
            
            if not user_rate and params.get('fs') is not None:
                fs = params['fs']
                print(f"Auto-detected sample rate from filename: {fs/1e6:g} MHz")
                
            if not user_fc and params.get('fc') is not None:
                fc = params['fc']
                print(f"Auto-detected center frequency from filename: {fc/1e6:g} MHz")
                
    if not type_str:
        type_str = sm.get("core/type", "complex64")

    canon_type = canonicalize_type_str(type_str)
    if canon_type is None:
        print(f"Error: Unsupported data type '{type_str}'. "
              f"Valid binary types: {', '.join(RAW_BINARY_TYPES)} "
              f"(aliases: cf32, fc32, cfile, cf64, sc32, c32, int16, sc16, c16, sc8, c8, uc8, f32, f64, etc.), "
              f"'sigmf' for SigMF recordings, "
              f"'aud'/'audio' for audio files, or "
              f"'caud'/'caudio' for audio files with interleaved IQ data.")
        sys.exit(1)

    type_str  = canon_type
    is_audio  = (type_str == 'audio')
    is_caudio = (type_str == 'caudio')
    is_sigmf  = (type_str == 'sigmf')
    is_mat    = (type_str == 'mat')
    is_r3f    = (type_str == 'r3f')

    if is_audio or is_caudio or is_sigmf or is_mat or is_r3f:
        dtype = np.float32
        is_complex = bool(is_caudio or is_mat or is_r3f)
    else:
        dtype, is_complex, type_str = resolve_binary_type(type_str)

    # Resolve byte slicing flags
    start_byte_raw = args.start_byte
    stop_byte_raw = args.stop_byte
    bytes_range_raw = args.bytes_range

    # Validation: at most 2 slicing arguments and --bytes is mutually exclusive with start/stop
    if bytes_range_raw is not None and (start_byte_raw is not None or stop_byte_raw is not None):
        print("Error: --bytes/--byte-range cannot be used together with --start-byte or --stop-byte.", file=sys.stderr)
        sys.exit(1)

    start_byte = None
    stop_byte = None

    try:
        if bytes_range_raw is not None:
            parts = bytes_range_raw.split(':')
            if len(parts) == 2:
                if parts[0].strip():
                    start_byte = parse_byte_value(parts[0])
                if parts[1].strip():
                    stop_byte = parse_byte_value(parts[1])
            elif len(parts) == 1:
                start_byte = parse_byte_value(parts[0])
            else:
                print(f"Error: Invalid --bytes format '{bytes_range_raw}'. Expected START:STOP (e.g. 3:10000, 1024:, :50000).", file=sys.stderr)
                sys.exit(1)
        else:
            if start_byte_raw is not None:
                start_byte = parse_byte_value(start_byte_raw)
            if stop_byte_raw is not None:
                stop_byte = parse_byte_value(stop_byte_raw)
    except (ValueError, OverflowError) as exc:
        print(f"Error: Invalid byte offset value: {exc}", file=sys.stderr)
        sys.exit(1)

    if start_byte is not None and start_byte < 0:
        print(f"Error: Start byte must be non-negative (got {start_byte}).", file=sys.stderr)
        sys.exit(1)

    if stop_byte is not None and stop_byte < 0:
        print(f"Error: Stop byte must be non-negative (got {stop_byte}).", file=sys.stderr)
        sys.exit(1)

    sb = start_byte if start_byte is not None else 0

    if stop_byte is not None and stop_byte <= sb:
        print(f"Error: Stop byte ({stop_byte}) must be greater than start byte ({sb}).", file=sys.stderr)
        sys.exit(1)

    has_byte_slice = (start_byte is not None and start_byte > 0) or (stop_byte is not None)

    startup_error = None

    # Resolve the data source: file path (str), in-memory bytes from stdin, or None (open empty)
    if args.stdin:
        print("Reading IQ data from stdin...", flush=True)
        raw_stdin = sys.stdin.buffer.read()
        if is_audio or is_caudio:
            data_bytes, err_or_type, loaded_fs, loaded_fc, loaded_complex = load_audio_file(
                raw_stdin, complex_iq=is_caudio
            )
            if data_bytes is not None:
                if has_byte_slice:
                    audio_size = len(data_bytes)
                    if sb >= audio_size:
                        print(f"Error: Start byte ({sb:,}) exceeds audio data size ({audio_size:,} bytes).", file=sys.stderr)
                        sys.exit(1)
                    if stop_byte is not None and stop_byte > audio_size:
                        print(f"Warning: Requested stop byte ({stop_byte:,}) exceeds audio data size ({audio_size:,} bytes). Reading to end of data.", file=sys.stderr)
                    data_source = data_bytes[sb:stop_byte]
                else:
                    data_source = data_bytes
                type_str = err_or_type
                fs = args.rate if user_rate else loaded_fs
                fc = args.fc if user_fc else loaded_fc
                is_complex = loaded_complex
                dtype = np.float32
            else:
                startup_error = {
                    "title": "Unsupported Audio Format",
                    "message": f"<b>Could not decode audio stream from stdin:</b><br><br>"
                               f"<pre style='font-family:Consolas;'>{err_or_type}</pre><br>"
                               f"Supported formats: WAV, FLAC, OGG, AIFF, AU, W64, CAF, RF64, SD2"
                }
                data_source = None
        elif has_byte_slice:
            stdin_size = len(raw_stdin)
            if sb >= stdin_size:
                print(f"Error: Start byte ({sb:,}) exceeds stdin data size ({stdin_size:,} bytes).", file=sys.stderr)
                sys.exit(1)
            if stop_byte is not None and stop_byte > stdin_size:
                print(f"Warning: Requested stop byte ({stop_byte:,}) exceeds stdin data size ({stdin_size:,} bytes). Reading to end of data.", file=sys.stderr)
            data_source = raw_stdin[sb:stop_byte]
            stop_str = f"{min(stop_byte, stdin_size):,}" if stop_byte is not None else "EOF"
            print(f"Read byte slice [{sb:,} : {stop_str}] ({len(data_source):,} bytes) from stdin.", flush=True)
        else:
            data_source = raw_stdin
            print(f"Read {len(data_source):,} bytes from stdin.", flush=True)
    elif file_path and (is_sigmf or file_path.lower().endswith('.sigmf-meta')):
        try:
            sigmf_data = load_sigmf_file(file_path)
        except SigMFFileFormatError as exc:
            startup_error = {
                "title": "Unsupported SigMF Recording",
                "message": f"<b>{exc}</b><br><br><pre style='font-family:Consolas;'>{exc.detail}</pre>"
            }
            data_source = None
            file_path = None
        else:
            sigmf_data_path, comp_dtype, display_type, loaded_fs, loaded_fc, loaded_complex, _meta = sigmf_data
            dtype = comp_dtype
            is_complex = loaded_complex
            type_str = display_type
            if not user_rate and loaded_fs is not None:
                fs = loaded_fs
            if not user_fc and loaded_fc is not None:
                fc = loaded_fc
            if has_byte_slice:
                file_size = os.path.getsize(sigmf_data_path)
                if sb >= file_size:
                    print(f"Error: Start byte ({sb:,}) exceeds SigMF data size ({file_size:,} bytes).", file=sys.stderr)
                    sys.exit(1)
                if stop_byte is not None and stop_byte > file_size:
                    print(f"Warning: Requested stop byte ({stop_byte:,}) exceeds SigMF data size ({file_size:,} bytes). Reading to end of file.", file=sys.stderr, flush=True)
                read_len = (stop_byte - sb) if stop_byte is not None else -1
                with open(sigmf_data_path, 'rb') as f:
                    f.seek(sb)
                    data_source = f.read(read_len)
                stop_str = f"{min(stop_byte, file_size):,}" if stop_byte is not None else "EOF"
                print(f"Loaded byte slice [{sb:,} : {stop_str}] ({len(data_source):,} bytes) from '{sigmf_data_path}'.", flush=True)
            else:
                data_source = sigmf_data_path
    elif file_path and (is_audio or is_caudio or (not user_type and os.path.splitext(file_path)[1].lower() in AUDIO_EXTENSIONS)):
        data_bytes, err_or_type, loaded_fs, loaded_fc, loaded_complex = load_audio_file(
            file_path, complex_iq=is_caudio
        )
        if data_bytes is not None:
            if has_byte_slice:
                audio_size = len(data_bytes)
                if sb >= audio_size:
                    print(f"Error: Start byte ({sb:,}) exceeds audio data size ({audio_size:,} bytes).", file=sys.stderr)
                    sys.exit(1)
                if stop_byte is not None and stop_byte > audio_size:
                    print(f"Warning: Requested stop byte ({stop_byte:,}) exceeds audio data size ({audio_size:,} bytes). Reading to end of data.", file=sys.stderr)
                data_source = data_bytes[sb:stop_byte]
            else:
                data_source = data_bytes
            type_str = err_or_type  # 'float32'
            fs = loaded_fs
            fc = loaded_fc
            is_complex = loaded_complex
            dtype = np.float32
            # CLI flags take priority over values read from the file
            if user_rate:
                fs = args.rate
                print(f"Sample rate overridden by -r: {fs/1e3:g} kHz")
            if user_fc:
                fc = args.fc
        else:
            startup_error = {
                "title": "Unsupported Audio Format",
                "message": f"<b>Could not load audio file:</b><br>{os.path.basename(file_path)}<br><br>"
                           f"<pre style='font-family:Consolas;'>{err_or_type}</pre><br>"
                           f"Supported formats: WAV, FLAC, OGG, AIFF, AU, W64, CAF, RF64, SD2"
            }
            data_source = None
            file_path = None
    elif file_path and (is_mat or file_path.lower().endswith('.mat')):
        try:
            mat_data = load_mat_file(file_path)
        except MatFileFormatError as exc:
            startup_error = {
                "title": "Unsupported .mat File Format",
                "message": f"<b>{exc}</b><br><br><pre style='font-family:Consolas;'>{exc.detail}</pre>"
            }
            data_source = None
            file_path = None
        else:
            if mat_data:
                data_source, type_str, fs, fc, is_complex = mat_data
                try:
                    dtype, _c, _canon = resolve_binary_type(type_str)
                except KeyError:
                    dtype = np.float32
                if has_byte_slice and isinstance(data_source, (bytes, bytearray)):
                    mat_size = len(data_source)
                    if sb >= mat_size:
                        print(f"Error: Start byte ({sb:,}) exceeds .mat data size ({mat_size:,} bytes).", file=sys.stderr)
                        sys.exit(1)
                    if stop_byte is not None and stop_byte > mat_size:
                        print(f"Warning: Requested stop byte ({stop_byte:,}) exceeds .mat data size ({mat_size:,} bytes). Reading to end of data.", file=sys.stderr)
                    data_source = data_source[sb:stop_byte]
                # CLI flags take priority over values read from the file
                if user_rate:
                    fs = args.rate
                    print(f"Sample rate overridden by -r: {fs/1e6:g} MHz")
                if user_fc:
                    fc = args.fc
                    print(f"Center frequency overridden by -c: {fc/1e6:g} MHz")
            else:
                data_source = None
                file_path = None
    elif file_path and (is_r3f or file_path.lower().endswith('.r3f')):
        try:
            r3f_data = load_r3f_file(file_path)
        except R3FFileFormatError as exc:
            startup_error = {
                "title": "Unsupported .r3f File Format",
                "message": f"<b>{exc}</b><br><br><pre style='font-family:Consolas;'>{exc.detail}</pre>"
            }
            data_source = None
            file_path = None
        else:
            if r3f_data:
                data_source, type_str, fs, fc, is_complex = r3f_data
                dtype = np.float32
                if has_byte_slice and isinstance(data_source, (bytes, bytearray)):
                    r3f_size = len(data_source)
                    if sb >= r3f_size:
                        print(f"Error: Start byte ({sb:,}) exceeds .r3f IQ data size ({r3f_size:,} bytes).", file=sys.stderr)
                        sys.exit(1)
                    if stop_byte is not None and stop_byte > r3f_size:
                        print(f"Warning: Requested stop byte ({stop_byte:,}) exceeds .r3f IQ data size ({r3f_size:,} bytes). Reading to end of data.", file=sys.stderr)
                    data_source = data_source[sb:stop_byte]
                # CLI flags take priority over values read from the file
                if user_rate:
                    fs = args.rate
                    print(f"Sample rate overridden by -r: {fs/1e6:g} MHz")
                if user_fc:
                    fc = args.fc
                    print(f"Center frequency overridden by -c: {fc/1e6:g} MHz")
            else:
                data_source = None
                file_path = None
    elif file_path:
        if not os.path.exists(file_path):
            print(f"Error: File not found: '{file_path}'", file=sys.stderr)
            sys.exit(1)
        if not os.path.isfile(file_path):
            print(f"Error: Path is not a regular file: '{file_path}'", file=sys.stderr)
            sys.exit(1)
        if has_byte_slice:
            file_size = os.path.getsize(file_path)
            if sb >= file_size:
                print(f"Error: Start byte ({sb:,}) exceeds file size ({file_size:,} bytes).", file=sys.stderr)
                sys.exit(1)
            if stop_byte is not None and stop_byte > file_size:
                print(f"Warning: Requested stop byte ({stop_byte:,}) exceeds file size ({file_size:,} bytes). Reading to end of file.", file=sys.stderr, flush=True)
            read_len = (stop_byte - sb) if stop_byte is not None else -1
            with open(file_path, 'rb') as f:
                f.seek(sb)
                data_bytes = f.read(read_len)
            data_source = data_bytes
            stop_str = f"{min(stop_byte, file_size):,}" if stop_byte is not None else "EOF"
            print(f"Loaded byte slice [{sb:,} : {stop_str}] ({len(data_source):,} bytes) from '{file_path}'.", flush=True)
        else:
            data_source = file_path
    else:
        data_source = None

    window_name = args.name
    if window_name is None and file_path and has_byte_slice:
        if stop_byte is not None and 'file_size' in locals():
            actual_stop = min(stop_byte, file_size)
        elif stop_byte is not None and isinstance(data_source, (bytes, bytearray)):
            actual_stop = min(stop_byte, sb + len(data_source))
        else:
            actual_stop = stop_byte
        stop_str = f"{actual_stop}" if actual_stop is not None else "EOF"
        window_name = f"{os.path.basename(file_path)} [{sb}:{stop_str}]"


    pg.setConfigOptions(useOpenGL=True, enableExperimental=True, imageAxisOrder='row-major')
    
    # Resolve rendering mode: CLI flag > settings default.
    # NOTE: do NOT write this back to QSettings — that would affect every other
    # open window since QSettings is shared process-wide. Instead we pass the
    # resolved value directly to SpectrogramWindow as an in-memory override.
    lazy_override = None   # None = use whatever QSettings says
    if args.lazy_rendering is not None:
        lazy_override = args.lazy_rendering
        mode_label = "lazy" if args.lazy_rendering else "full-file"
        print(f"Rendering mode forced by CLI: {mode_label}")
    
    app = QApplication(sys.argv)
    from iqview.ui.dialog_utils import install_selectable_message_boxes
    install_selectable_message_boxes(app)
    # Fix taskbar/dock grouping on Linux
    app.setDesktopFileName("iqview")

    # Set the application-level icon so the taskbar always uses it (not just the window icon)
    from PyQt6.QtGui import QIcon, QPixmap
    try:
        from importlib.resources import files
        logo_resource = files("iqview.resources").joinpath("logo.png")
        with logo_resource.open("rb") as _f:
            _px = QPixmap()
            _px.loadFromData(_f.read())
        if not _px.isNull():
            app.setWindowIcon(QIcon(_px))
    except Exception:
        _base = os.path.dirname(os.path.abspath(__file__))
        _local_logo = os.path.join(_base, "resources", "logo.png")
        _px = QPixmap(_local_logo)
        if not _px.isNull():
            app.setWindowIcon(QIcon(_px))
    
    if data_source is None:
        dtype = np.float32
        is_complex = True

    window = SpectrogramWindow(data_source, dtype, fs, fc, args.fft, args.profile,
                               is_complex=is_complex, window_name=window_name,
                               lazy_rendering=lazy_override, file_path=file_path,
                               type_str=type_str, norm_db=getattr(args, 'norm_db', 0.0))
    window.show()
    
    if startup_error:
        from PyQt6.QtWidgets import QMessageBox
        from PyQt6.QtCore import QTimer
        QTimer.singleShot(50, lambda: QMessageBox.critical(
            window,
            startup_error["title"],
            startup_error["message"]
        ))
    
    def _cleanup_temp_input():
        if getattr(args, 'delete_on_exit', False) and file_path and not args.stdin:
            try:
                norm_tmp = os.path.normpath(os.path.abspath(file_path))
                if os.path.isfile(norm_tmp):
                    os.remove(norm_tmp)
            except OSError:
                pass

    if getattr(args, 'delete_on_exit', False) and file_path and not args.stdin:
        import atexit
        atexit.register(_cleanup_temp_input)

    if args.profile:
        import cProfile
        import pstats
        import io
        
        # Ensure profiler directory exists
        os.makedirs("profiler", exist_ok=True)
        
        print("\n" + "="*40)
        print("PROFILING ENABLED")
        print("="*40 + "\n")
        
        pr = cProfile.Profile()
        pr.enable()
        
        exit_code = app.exec()
        
        pr.disable()
        
        # 1. Print to console (Top 30)
        sortby = 'cumulative'
        ps = pstats.Stats(pr).sort_stats(sortby)
        ps.print_stats(30)
        
        # 2. Save human-readable summary to disk
        summary_path = os.path.join("profiler", "profile_summary.txt")
        with open(summary_path, "w") as f:
            f.write("IQView Execution Profile Summary\n")
            f.write("="*40 + "\n\n")
            ps_file = pstats.Stats(pr, stream=f).sort_stats(sortby)
            ps_file.print_stats() # Save ALL stats to file
            
        # 3. Save binary data to disk
        prof_path = os.path.join("profiler", "profile_results.prof")
        pr.dump_stats(prof_path)
        
        print(f"\nDetailed profile (binary) saved to: {prof_path}")
        print(f"Human-readable summary saved to:    {summary_path}\n")
        
        sys.exit(exit_code)
    else:
        sys.exit(app.exec())

if __name__ == '__main__':
    main()
