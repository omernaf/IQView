from PyQt6.QtWidgets import (QFrame, QGridLayout, QLabel, QLineEdit,
                              QVBoxLayout, QHBoxLayout, QComboBox,
                              QPushButton, QScrollArea, QTabWidget, QWidget,
                              QCheckBox)
from PyQt6.QtCore import pyqtSignal, Qt, QObject, QSize
from PyQt6.QtGui import QFont, QPixmap
from PyQt6 import QtGui
from .widgets import FormattedLineEdit, make_monochrome_svg_icon
import numpy as np
import importlib.resources
import os
import threading
import subprocess
import sys
import re


class FocusLineEdit(QLineEdit):
    """QLineEdit that displays a formatted string with units when unfocused
    and the raw Hz value when focused (for easy editing).

    Supports scientific notation such as ``1e5`` and unit suffixes such as
    ``433.92 MHz`` during input.
    """

    def __init__(self, default_hz=0.0, parent=None):
        super().__init__(parent)
        self._raw_hz = float(default_hz)
        self._refresh_display()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _format_hz(hz):
        """Format a Hz value with an appropriate unit suffix."""
        a = abs(hz)
        if a >= 1e9:
            return f"{hz / 1e9:.6f} GHz"
        if a >= 1e6:
            return f"{hz / 1e6:.6f} MHz"
        if a >= 1e3:
            return f"{hz / 1e3:.6f} kHz"
        return f"{hz:.2f} Hz"

    @staticmethod
    def _parse_hz(text):
        """Parse a frequency string (scientific notation or with units)."""
        import math
        text = text.strip()
        # Plain float / scientific notation ("1e5", "433920000")
        try:
            v = float(text)
            if not math.isfinite(v):
                raise ValueError(f"Non-finite frequency: {text!r}")
            return v
        except ValueError:
            pass
        # With unit suffix ("433.92 MHz", "100 kHz", "2.4 GHz")
        m = re.match(
            r'^\s*([0-9.eE+\-]+)\s*(GHz|MHz|kHz|Hz)?\s*$', text, re.IGNORECASE
        )
        if m:
            num  = float(m.group(1))
            unit = (m.group(2) or 'Hz').lower()
            mult = {'ghz': 1e9, 'mhz': 1e6, 'khz': 1e3, 'hz': 1.0}
            v = num * mult.get(unit, 1.0)
            if not math.isfinite(v):
                raise ValueError(f"Non-finite frequency: {text!r}")
            return v
        raise ValueError(f"Cannot parse frequency: {text!r}")

    def _refresh_display(self):
        self.setText(self._format_hz(self._raw_hz))

    def _commit_text(self):
        try:
            self._raw_hz = self._parse_hz(self.text())
        except ValueError:
            pass

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_hz(self):
        """Return the current frequency in Hz."""
        return self._raw_hz

    def set_hz(self, hz):
        """Set the frequency value (Hz); updates display if not focused."""
        self._raw_hz = float(hz)
        if not self.hasFocus():
            self._refresh_display()

    # ------------------------------------------------------------------
    # Events
    # ------------------------------------------------------------------

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._committed_on_return = False
        # Show raw value for editing
        self.setText(f"{self._raw_hz:g}")
        self.selectAll()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._commit_text()
            self._committed_on_return = True
        super().keyPressEvent(event)

    def focusOutEvent(self, event):
        old_hz = self._raw_hz
        changed = False
        try:
            self._raw_hz = self._parse_hz(self.text())
            changed = (self._raw_hz != old_hz)
        except ValueError:
            pass  # keep previous value
        # Block signals around super().focusOutEvent so Qt never double-emits editingFinished
        self._refresh_display()
        self.blockSignals(True)
        super().focusOutEvent(event)
        self.blockSignals(False)
        if changed and not getattr(self, '_committed_on_return', False):
            self.editingFinished.emit()
        self._committed_on_return = False


# ---------------------------------------------------------------------------


class VersionChecker(QObject):
    version_checked = pyqtSignal(str)

    def __init__(self, current_version):
        super().__init__()
        self.current_version = current_version

    def start(self):
        thread = threading.Thread(target=self._run, daemon=True)
        thread.start()

    def _run(self):
        try:
            # Run pip index versions iqview using the current python executable
            cmd = [sys.executable, "-m", "pip", "index", "versions", "iqview"]
            startupinfo = None
            if sys.platform == "win32":
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=8,
                startupinfo=startupinfo
            )
            
            if result.returncode == 0:
                output = result.stdout
                # Parse LATEST: x.y.z
                match = re.search(r'LATEST:\s+(\S+)', output)
                if not match:
                    # Fallback to package (x.y.z) parsing on first line
                    first_line = output.strip().split('\n')[0]
                    match = re.search(r'^[a-zA-Z0-9_-]+\s+\(([^)]+)\)', first_line)
                
                if match:
                    latest = match.group(1).strip()
                    if self._is_newer(latest, self.current_version):
                        self.version_checked.emit(latest)
                        return
        except Exception as e:
            # Fail silently to avoid interrupting the user
            print(f"Error checking version: {e}")
        
        self.version_checked.emit("")

    def _is_newer(self, latest, current):
        try:
            from packaging.version import parse as parse_version
            return parse_version(latest) > parse_version(current)
        except Exception:
            try:
                l_parts = [int(x) for x in re.findall(r'\d+', latest)]
                c_parts = [int(x) for x in re.findall(r'\d+', current)]
                return tuple(l_parts) > tuple(c_parts)
            except Exception:
                return latest != current


# ---------------------------------------------------------------------------


class SidePanel(QFrame):
    parametersChanged = pyqtSignal(dict)
    multirowChanged   = pyqtSignal(dict)

    def __init__(self, fs, fc, fft_size, window_type="Hamming",
                 overlap_percent=100.0, window_size=None, parent_window=None,
                 norm_db=0.0):
        super().__init__()
        self.parent_window   = parent_window
        self.fs              = fs
        self.fc              = fc
        self.norm_db         = float(norm_db)
        self.fft_size        = fft_size
        self.window_size     = window_size if window_size is not None else fft_size
        self.window_type     = window_type
        if str(overlap_percent).upper() == "MAX":
            self.overlap_percent = 100.0
        else:
            try:
                self.overlap_percent = float(overlap_percent)
            except Exception:
                self.overlap_percent = 100.0
        
        self.setup_ui()
        self.update_derived_values()
        
        # Start background version checker
        self.checker = VersionChecker(self.current_version)
        self.checker.version_checked.connect(self.on_version_checked)
        self.checker.start()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def setup_ui(self):
        self.setMinimumWidth(205)
        self.setMaximumWidth(320)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        
        # Root layout for the whole sidebar frame (avoid shadowing QWidget.layout())
        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(10, 8, 8, 8)
        self._root_layout.setSpacing(3)

        # ---- Title row (outside tabs) ----
        title_layout = QHBoxLayout()
        title_layout.setContentsMargins(0, 0, 0, 0)
        title = QLabel("IQView")
        title.setObjectName("title")
        title_layout.addWidget(title)

        try:
            from iqview import __version__ as ver
        except Exception:
            try:
                from importlib.metadata import version
                ver = version('iqview')
            except Exception:
                ver = "0.8.1"

        self.current_version = ver
        version_lbl = QLabel(f"v{ver}")
        version_lbl.setStyleSheet(
            "color: #888; font-size: 10px; margin-bottom: 4px; margin-left: 4px;"
        )
        title_layout.addWidget(version_lbl,
                               alignment=Qt.AlignmentFlag.AlignBottom)
        title_layout.addStretch()
        self._root_layout.addLayout(title_layout)

        # Update-available label (outside tabs)
        self.update_lbl = QLabel("")
        self.update_lbl.setTextFormat(Qt.TextFormat.RichText)
        self.update_lbl.setOpenExternalLinks(True)
        self.update_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update_lbl.setToolTip("Click to open IQView on PyPI (pip install -U iqview)")
        self._latest_version = None
        self.update_lbl.setVisible(False)
        self._root_layout.addWidget(self.update_lbl)

        # ---- Tab widget ----
        self.tab_widget = QTabWidget()
        self._root_layout.addWidget(self.tab_widget, 1)

        # -- Tab 1: Main --
        self._build_main_tab()

        # -- Tab 2: Multi-Row --
        self._build_multirow_tab()

        # ---- Settings & Logs buttons (compact side-by-side footer row) ----
        footer_btns = QHBoxLayout()
        footer_btns.setContentsMargins(0, 4, 0, 0)
        footer_btns.setSpacing(6)

        self.settings_btn = QPushButton("Settings")
        self.settings_btn.setIconSize(QSize(14, 14))
        self.settings_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.settings_btn.clicked.connect(self.open_settings)
        footer_btns.addWidget(self.settings_btn, 1)

        self.logs_btn = QPushButton("Logs")
        self.logs_btn.setIconSize(QSize(14, 14))
        self.logs_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.logs_btn.clicked.connect(self.open_logs)
        footer_btns.addWidget(self.logs_btn, 1)

        self._root_layout.addLayout(footer_btns)

        # Prevent sidebar buttons/checkboxes/combos from stealing Space/Backspace hotkeys
        from PyQt6.QtWidgets import QAbstractButton
        for ctrl in self.findChildren((QAbstractButton, QComboBox)):
            ctrl.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if hasattr(self, 'tabs') and self.tabs.tabBar() is not None:
            self.tabs.tabBar().setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self.update_button_tooltips()

    def refresh_theme(self):
        """Re-apply theme-aware styles to the sidebar."""
        theme = "Dark"
        if self.parent_window and hasattr(self.parent_window, "settings_mgr") and self.parent_window.settings_mgr:
            theme = str(self.parent_window.settings_mgr.get("ui/theme", "Dark"))
        self._apply_sidebar_theme(theme)

    def _apply_sidebar_theme(self, theme: str):
        from .themes import get_palette
        p = get_palette(theme)
        is_dark = str(theme).lower() == "dark"
        self.setStyleSheet(f"""
            SidePanel {{
                background-color: {p.bg_sidebar};
                border-right: 1px solid {p.border};
            }}
            SidePanel QTabBar::tab {{
                padding: 4px 10px;
                font-size: 10px;
            }}
            QLabel#section_header {{
                color: {p.accent};
                font-size: 10px;
                font-weight: bold;
                margin-top: 7px;
                margin-bottom: 2px;
                border-bottom: 1px solid {p.border};
                padding-bottom: 2px;
                text-transform: uppercase;
            }}
            QLabel#title {{
                color: {p.text_header};
                font-size: 14px;
                font-weight: bold;
                margin-bottom: 4px;
            }}
        """)
        if hasattr(self, 'update_lbl'):
            if is_dark:
                fg, bg, bdr = "#ffc107", "rgba(255, 193, 7, 0.14)", "rgba(255, 193, 7, 0.45)"
            else:
                fg, bg, bdr = "#9a3412", "#fef3c7", "#d97706"
            self._update_link_color = fg
            self.update_lbl.setStyleSheet(
                f"color: {fg}; background-color: {bg}; border: 1px solid {bdr}; "
                f"border-radius: 3px; padding: 3px 6px; font-size: 11px; "
                f"font-weight: bold; margin-bottom: 4px;"
            )
            if getattr(self, '_latest_version', None):
                self._render_update_banner(self._latest_version)

    def _render_update_banner(self, latest_version: str):
        fg = getattr(self, '_update_link_color', '#ffc107')
        self.update_lbl.setText(
            f'<a href="https://pypi.org/project/iqview/" '
            f'style="color: {fg}; text-decoration: underline;">'
            f'Update available: v{latest_version}</a>'
        )

    def update_button_tooltips(self):
        from .widgets import format_tooltip_with_keybind
        from .themes import get_palette
        s = getattr(self.parent_window, 'settings_mgr', None) if self.parent_window else None
        theme = s.get("ui/theme", "Dark") if s else "Dark"
        self._apply_sidebar_theme(theme)
        icon_col = get_palette(theme).text_main
        kb = s.get("keybinds/open_settings", "I") if s else "I"
        if hasattr(self, 'settings_btn'):
            self.settings_btn.setIcon(make_monochrome_svg_icon("gear", icon_col, 14))
            self.settings_btn.setToolTip(format_tooltip_with_keybind("Open Settings", kb))
        kb_logs = s.get("keybinds/open_logs", "L") if s else "L"
        if hasattr(self, 'logs_btn'):
            self.logs_btn.setIcon(make_monochrome_svg_icon("logs", icon_col, 14))
            self.logs_btn.setToolTip(format_tooltip_with_keybind("View Application Logs", kb_logs))

    def _add_section_header(self, parent_layout, text):
        """Helper: add a styled section header label to *parent_layout*."""
        header = QLabel(text)
        header.setObjectName("section_header")
        parent_layout.addWidget(header)

    def _wrap_tab_scroll(self, content: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setMinimumHeight(180)
        scroll.setWidget(content)
        return scroll

    # -- Tab 1 --

    @staticmethod
    def _fmt_num(val) -> str:
        """Format whole floats cleanly as integer strings for grouped display."""
        try:
            f = float(val)
            if np.isfinite(f) and f == int(f) and abs(f) < 1e15:
                return str(int(f))
            return f"{f:g}"
        except (ValueError, TypeError, OverflowError):
            return str(val)

    def _build_main_tab(self):
        tab = QWidget()
        lyt = QVBoxLayout(tab)
        lyt.setContentsMargins(0, 4, 4, 4)
        lyt.setSpacing(2)
        lyt.setAlignment(Qt.AlignmentFlag.AlignTop)

        # --- CORE SETTINGS ---
        self._add_section_header(lyt, "Core Settings")

        lyt.addWidget(QLabel("Sample Rate (Hz)"))
        self.fs_edit = FormattedLineEdit(self._fmt_num(self.fs))
        self.fs_edit.returnPressed.connect(self.on_edit_finished)
        lyt.addWidget(self.fs_edit)

        lyt.addWidget(QLabel("Center Freq (Hz)"))
        self.fc_edit = FormattedLineEdit(self._fmt_num(self.fc))
        self.fc_edit.returnPressed.connect(self.on_edit_finished)
        lyt.addWidget(self.fc_edit)

        lyt.addWidget(QLabel("Normalization (dB)"))
        self.norm_edit = QLineEdit(f"{self.norm_db:g}")
        self.norm_edit.setToolTip("Normalization factor in dB (e.g. 10 dB normalizes sample power by 10x / -10 dB)")
        self.norm_edit.returnPressed.connect(self.on_edit_finished)
        lyt.addWidget(self.norm_edit)

        # --- DSP SETTINGS ---
        self._add_section_header(lyt, "DSP Settings")

        lyt.addWidget(QLabel("FFT Size (bins)"))
        self.fft_combo = QComboBox()
        powers = [2**i for i in range(16, 4, -1)]
        self.fft_combo.addItems([str(p) for p in powers])
        idx = self.fft_combo.findText(str(self.fft_size))
        if idx < 0 and self.fft_size:
            self.fft_combo.addItem(str(self.fft_size))
            idx = self.fft_combo.findText(str(self.fft_size))
        if idx >= 0:
            self.fft_combo.setCurrentIndex(idx)
        self.fft_combo.currentIndexChanged.connect(self.on_fft_combo_changed)
        lyt.addWidget(self.fft_combo)

        lyt.addWidget(QLabel("Window Size (samples)"))
        self.window_size_edit = FormattedLineEdit(str(self.window_size))
        self.window_size_edit.returnPressed.connect(self.on_window_size_edited)
        lyt.addWidget(self.window_size_edit)

        lyt.addWidget(QLabel("Overlap (%)"))
        ov_str = "MAX" if (isinstance(self.overlap_percent, (int, float)) and self.overlap_percent >= 100.0) or str(self.overlap_percent).upper() == "MAX" else f"{float(self.overlap_percent):.1f}"
        self.overlap_edit = QLineEdit(ov_str)
        self.overlap_edit.returnPressed.connect(self.on_overlap_edited)
        lyt.addWidget(self.overlap_edit)

        lyt.addWidget(QLabel("Window Type"))
        self.window_type_combo = QComboBox()
        self.window_type_combo.addItems(
            ["Hanning", "Hamming", "Blackman", "Bartlett", "Rectangular"]
        )
        self.window_type_combo.setCurrentText(self.window_type)
        self.window_type_combo.currentIndexChanged.connect(
            self.on_window_type_changed
        )
        lyt.addWidget(self.window_type_combo)

        # --- DIAGNOSTICS ---
        self._add_section_header(lyt, "Diagnostics")

        lyt.addWidget(QLabel("Time Resolution (dt)"))
        self.dt_display = QLineEdit()
        self.dt_display.setReadOnly(True)
        lyt.addWidget(self.dt_display)

        lyt.addWidget(QLabel("Resolution Bandwidth (RBW)"))
        self.rbw_display = QLineEdit()
        self.rbw_display.setReadOnly(True)
        lyt.addWidget(self.rbw_display)

        # --- FILE INFORMATION ---
        self._add_section_header(lyt, "File Information")

        lyt.addWidget(QLabel("File Name"))
        self.filename_display = QLineEdit("N/A")
        self.filename_display.setReadOnly(True)
        lyt.addWidget(self.filename_display)

        lyt.addWidget(QLabel("File Type"))
        self.type_display = QLineEdit("N/A")
        self.type_display.setReadOnly(True)
        lyt.addWidget(self.type_display)

        lyt.addWidget(QLabel("File Size"))
        self.size_display = QLineEdit("N/A")
        self.size_display.setReadOnly(True)
        lyt.addWidget(self.size_display)

        lyt.addStretch()
        self.tab_widget.addTab(self._wrap_tab_scroll(tab), "Main")

    # -- Tab 2 --

    def _build_multirow_tab(self):
        tab = QWidget()
        lyt = QVBoxLayout(tab)
        lyt.setContentsMargins(0, 4, 4, 4)
        lyt.setSpacing(2)
        lyt.setAlignment(Qt.AlignmentFlag.AlignTop)

        # --- SPECTROGRAM SETTINGS ---
        self._add_section_header(lyt, "Spectrogram Settings")

        self.waterfall_cb = QCheckBox("Waterfall Mode")
        self.waterfall_cb.setToolTip("Toggle Waterfall Orientation for the current session (Freq → X, Time → Y)")
        self.waterfall_cb.toggled.connect(self.on_waterfall_toggled)
        lyt.addWidget(self.waterfall_cb)

        lyt.addWidget(QLabel("Number of Rows"))
        self.num_rows_edit = QLineEdit("1")
        self.num_rows_edit.returnPressed.connect(self.on_multirow_edit_finished)
        lyt.addWidget(self.num_rows_edit)

        lyt.addWidget(QLabel("Start Sample"))
        self.start_sample_edit = FormattedLineEdit("0")
        self.start_sample_edit.returnPressed.connect(
            self.on_multirow_edit_finished
        )
        lyt.addWidget(self.start_sample_edit)

        lyt.addWidget(QLabel("Samples Per Row"))
        self.samples_per_row_edit = FormattedLineEdit("0")
        self.samples_per_row_edit.returnPressed.connect(
            self.on_multirow_edit_finished
        )
        lyt.addWidget(self.samples_per_row_edit)

        lyt.addWidget(QLabel("Row Period (samples)"))
        self.period_edit = FormattedLineEdit("0")
        self.period_edit.returnPressed.connect(self.on_multirow_edit_finished)
        lyt.addWidget(self.period_edit)

        # --- FREQUENCY RANGE ---
        self._add_section_header(lyt, "Frequency Range")

        lyt.addWidget(QLabel("Freq Max"))
        self.freq_max_edit = FocusLineEdit(
            default_hz=self.fc + self.fs / 2.0
        )
        self.freq_max_edit.returnPressed.connect(self.on_multirow_edit_finished)
        lyt.addWidget(self.freq_max_edit)

        lyt.addWidget(QLabel("Freq Min"))
        self.freq_min_edit = FocusLineEdit(
            default_hz=self.fc - self.fs / 2.0
        )
        self.freq_min_edit.returnPressed.connect(self.on_multirow_edit_finished)
        lyt.addWidget(self.freq_min_edit)

        tip = QLabel(
            "Press Enter in any field to\n"
            "update view range & zoom.\n"
            "Set Rows > 1 for multi-row."
        )
        tip.setStyleSheet("color: #666; font-size: 10px; margin-top: 8px;")
        lyt.addWidget(tip)

        lyt.addStretch()
        self.tab_widget.addTab(self._wrap_tab_scroll(tab), "Spectrogram\nSettings")

    # ------------------------------------------------------------------
    # Settings dialog
    # ------------------------------------------------------------------

    def open_logs(self):
        if self.parent_window and hasattr(self.parent_window, "open_log_viewer"):
            self.parent_window.open_log_viewer()

    def open_settings(self):
        if self.parent_window:
            from .settings_dialog import SettingsDialog
            dialog = SettingsDialog(self.parent_window.settings_mgr,
                                    self.parent_window)
            dialog.settingsApplied.connect(
                self.parent_window.on_settings_applied
            )
            if dialog.exec():
                self.parent_window.apply_current_theme()

    # ------------------------------------------------------------------
    # File info
    # ------------------------------------------------------------------

    def set_file_info(self, file_type, size_bytes, file_name=None, full_path=None):
        if hasattr(self, 'filename_display'):
            if file_name:
                self.filename_display.setText(str(file_name))
                self.filename_display.setCursorPosition(0)
                self.filename_display.setToolTip(str(full_path or file_name))
            else:
                self.filename_display.setText("N/A")
                self.filename_display.setToolTip("")
        self.type_display.setText(str(file_type))
        if size_bytes is None:
            self.size_display.setText("N/A")
            return
        for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
            if size_bytes < 1024.0:
                self.size_display.setText(f"{size_bytes:.2f} {unit}")
                break
            size_bytes /= 1024.0
        else:
            self.size_display.setText(f"{size_bytes:.2f} PB")

    # ------------------------------------------------------------------
    # Derived-values display
    # ------------------------------------------------------------------

    def update_derived_values(self):
        # RBW = Fs / FFT
        rbw = self.fs / self.fft_size
        if rbw >= 1e6:
            self.rbw_display.setText(f"{rbw/1e6:.2f} MHz")
        elif rbw >= 1e3:
            self.rbw_display.setText(f"{rbw/1e3:.2f} kHz")
        else:
            self.rbw_display.setText(f"{rbw:.2f} Hz")
        
        # dt = step_size / Fs
        if not np.isfinite(self.overlap_percent) or self.overlap_percent >= 100.0:
            step_size = 1
        else:
            step_size = int(self.window_size * (1.0 - self.overlap_percent / 100.0))
            step_size = max(1, step_size)
        
        if self.fs == 0:
            self.dt_display.setText("inf")
        else:
            dt = step_size / self.fs
            if dt < 1e-3:
                self.dt_display.setText(f"{dt*1e6:.2f} µs")
            elif dt < 1:
                self.dt_display.setText(f"{dt*1e3:.2f} ms")
            else:
                self.dt_display.setText(f"{dt:.6f} s")

    # ------------------------------------------------------------------
    # Parameter slots (Main tab)
    # ------------------------------------------------------------------

    def on_fft_combo_changed(self):
        old_fft = self.fft_size
        self.fft_size = int(self.fft_combo.currentText())
        if self.window_size == old_fft or self.window_size > self.fft_size:
            self.window_size = self.fft_size
            self.window_size_edit.setText(str(self.window_size))
        self.on_edit_finished()

    def on_window_size_edited(self):
        try:
            val = int(self.window_size_edit.text())
            if val > self.fft_size:
                val = self.fft_size
            elif val < 1:
                val = 1
            self.window_size = val
            self.window_size_edit.setText(str(self.window_size))
            self.on_edit_finished()
        except ValueError:
            self.window_size_edit.setText(str(self.window_size))
            self.update_derived_values()

    def on_window_type_changed(self):
        self.window_type = self.window_type_combo.currentText()
        self.on_edit_finished()
        
    def on_overlap_edited(self):
        def _fmt_overlap(v: float) -> str:
            if v >= 100.0:
                return "MAX"
            return f"{v:.2f}" if v > 99.9 else f"{v:.1f}"

        text = self.overlap_edit.text().strip()
        if text.upper() == "MAX":
            self.overlap_percent = 100.0
            self.overlap_edit.setText("MAX")
            self.on_edit_finished()
            return

        try:
            clean = text[:-1].strip() if text.endswith("%") else text
            val = float(clean)
            if not np.isfinite(val):
                raise ValueError("Non-finite overlap")
            if val >= 100.0:
                self.overlap_percent = 100.0
                self.overlap_edit.setText("MAX")
            else:
                self.overlap_percent = float(np.clip(val, 0.0, 99.99))
                self.overlap_edit.setText(_fmt_overlap(self.overlap_percent))
            self.on_edit_finished()
        except ValueError:
            self.overlap_edit.setText(_fmt_overlap(self.overlap_percent))
            self.update_derived_values()

    def on_edit_finished(self):
        try:
            new_fs = FocusLineEdit._parse_hz(self.fs_edit.text().replace(",", ""))
            if not np.isfinite(new_fs) or new_fs <= 0.0:
                self.fs_edit.blockSignals(True)
                self.fs_edit.setText(self._fmt_num(self.fs))
                self.fs_edit.blockSignals(False)
                return

            new_fc = FocusLineEdit._parse_hz(self.fc_edit.text().replace(",", ""))
            if not np.isfinite(new_fc):
                self.fc_edit.blockSignals(True)
                self.fc_edit.setText(self._fmt_num(self.fc))
                self.fc_edit.blockSignals(False)
                return

            old_fs, old_fc = self.fs, self.fc
            self.fs = new_fs
            self.fc = new_fc
            self.fs_edit.blockSignals(True)
            self.fs_edit.setText(self._fmt_num(self.fs))
            self.fs_edit.blockSignals(False)
            self.fc_edit.blockSignals(True)
            self.fc_edit.setText(self._fmt_num(self.fc))
            self.fc_edit.blockSignals(False)

            # Keep Tab 2 Freq Min / Freq Max synchronized when Fs or Fc changes in Main tab
            if (new_fs != old_fs or new_fc != old_fc) and hasattr(self, 'freq_min_edit') and hasattr(self, 'freq_max_edit'):
                new_lo = new_fc - new_fs / 2.0
                if old_fs > 0:
                    old_lo = old_fc - old_fs / 2.0
                    rel_lo = float(np.clip((self.freq_min_edit.get_hz() - old_lo) / old_fs, 0.0, 1.0))
                    rel_hi = float(np.clip((self.freq_max_edit.get_hz() - old_lo) / old_fs, 0.0, 1.0))
                    if rel_hi <= rel_lo:
                        rel_lo, rel_hi = 0.0, 1.0
                    self.freq_min_edit.set_hz(new_lo + rel_lo * new_fs)
                    self.freq_max_edit.set_hz(new_lo + rel_hi * new_fs)
                else:
                    self.freq_min_edit.set_hz(new_lo)
                    self.freq_max_edit.set_hz(new_fc + new_fs / 2.0)
            if hasattr(self, 'norm_edit'):
                try:
                    new_norm = float(self.norm_edit.text())
                    if not np.isfinite(new_norm):
                        raise ValueError("Non-finite norm_db")
                    new_norm = float(np.clip(new_norm, -600.0, 600.0))
                    self.norm_db = new_norm
                    self.norm_edit.blockSignals(True)
                    self.norm_edit.setText(f"{self.norm_db:g}")
                    self.norm_edit.blockSignals(False)
                except ValueError:
                    self.norm_edit.blockSignals(True)
                    self.norm_edit.setText(f"{self.norm_db:g}")
                    self.norm_edit.blockSignals(False)
            
            self.update_derived_values()
            
            params = {
                'fs': self.fs,
                'fc': self.fc,
                'norm_db': self.norm_db,
                'fft_size': self.fft_size,
                'window_size': self.window_size,
                'window_type': self.window_type,
                'overlap_percent': self.overlap_percent
            }
            self.parametersChanged.emit(params)
        except ValueError:
            self.fs_edit.blockSignals(True)
            self.fs_edit.setText(self._fmt_num(self.fs))
            self.fs_edit.blockSignals(False)
            self.fc_edit.blockSignals(True)
            self.fc_edit.setText(self._fmt_num(self.fc))
            self.fc_edit.blockSignals(False)

    # ------------------------------------------------------------------
    # Multi-row slots (Multi-Row tab)
    # ------------------------------------------------------------------

    def on_multirow_edit_finished(self):
        """Collect multi-row parameters and emit multirowChanged."""
        def _parse_int_field(edit, min_val, fallback):
            try:
                raw = float(edit.text().strip())
                if not np.isfinite(raw):
                    raise ValueError("Non-finite value")
                val = max(min_val, int(raw))
                edit.setText(str(val))
                return val, True
            except (ValueError, OverflowError):
                edit.setText(str(fallback))
                return fallback, False

        prev_rows = getattr(self.parent_window, '_multirow_num_rows', 1) if self.parent_window else 1
        num_rows, ok_rows = _parse_int_field(self.num_rows_edit, 1, max(1, int(prev_rows)))
        if not ok_rows:
            return

        prev_start = getattr(self.parent_window, '_multirow_start_sample', 0) if self.parent_window else 0
        prev_spr   = getattr(self.parent_window, '_multirow_samples_per_row', 0) if self.parent_window else 0
        prev_per   = getattr(self.parent_window, '_multirow_period', 0) if self.parent_window else 0

        start_sample, _ = _parse_int_field(self.start_sample_edit, 0, max(0, int(prev_start)))
        spr, _          = _parse_int_field(self.samples_per_row_edit, 0, max(0, int(prev_spr)))
        period, _       = _parse_int_field(self.period_edit, 0, max(0, int(prev_per)))

        self.multirowChanged.emit({
            'num_rows':        num_rows,
            'start_sample':    start_sample,
            'samples_per_row': spr,
            'period':          period,
            'freq_min':        self.freq_min_edit.get_hz(),
            'freq_max':        self.freq_max_edit.get_hz(),
        })

    # ------------------------------------------------------------------
    # External update helpers
    # ------------------------------------------------------------------

    def update_params(self, fs=None, fc=None, norm_db=None):
        """Called by the main window when fs/fc are detected from filename or new file is loaded."""
        if fs is not None:
            self.fs = fs
            self.fs_edit.setText(self._fmt_num(fs))
        if fc is not None:
            self.fc = fc
            self.fc_edit.setText(self._fmt_num(fc))
        if norm_db is not None:
            try:
                nv = float(norm_db)
                if np.isfinite(nv):
                    self.norm_db = float(np.clip(nv, -600.0, 600.0))
            except (TypeError, ValueError):
                pass
            if hasattr(self, 'norm_edit'):
                self.norm_edit.setText(f"{self.norm_db:g}")
        if hasattr(self, 'freq_min_edit') and hasattr(self, 'freq_max_edit'):
            self.freq_min_edit.set_hz(self.fc - self.fs / 2.0)
            self.freq_max_edit.set_hz(self.fc + self.fs / 2.0)
        self.update_derived_values()

    def update_multirow_defaults(self, samples_per_row, period, start_sample=None):
        """Push auto-computed defaults into the multi-row tab inputs."""
        self.samples_per_row_edit.setText(str(samples_per_row))
        self.period_edit.setText(str(period))
        if start_sample is not None and hasattr(self, 'start_sample_edit'):
            self.start_sample_edit.setText(str(start_sample))

    def on_waterfall_toggled(self, checked):
        """Slot when the user toggles Waterfall Mode in the Spectrogram Settings tab."""
        if self.parent_window and hasattr(self.parent_window, 'spectrogram_view'):
            if self.parent_window.spectrogram_view.is_waterfall != checked:
                self.parent_window.spectrogram_view.set_waterfall_mode(checked)

    def update_waterfall_checkbox(self):
        """Sync checkbox state with active spectrogram view orientation."""
        if hasattr(self, 'waterfall_cb') and self.parent_window and hasattr(self.parent_window, 'spectrogram_view'):
            self.waterfall_cb.blockSignals(True)
            self.waterfall_cb.setChecked(self.parent_window.spectrogram_view.is_waterfall)
            self.waterfall_cb.blockSignals(False)

    # ------------------------------------------------------------------
    # Version checker
    # ------------------------------------------------------------------

    def on_version_checked(self, latest_version):
        if latest_version:
            self._latest_version = str(latest_version)
            self._render_update_banner(self._latest_version)
            self.update_lbl.setVisible(True)
