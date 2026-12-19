from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6 import QtWidgets, QtCore, QtGui
import numpy as np
import pyqtgraph as pg
from .themes import get_palette


def _format_overlay_bits_for_clipboard(bits_val) -> str:
    """Format overlay metadata['bits'] cleanly without NumPy '...' truncation."""
    if isinstance(bits_val, str):
        return bits_val
    if isinstance(bits_val, np.ndarray):
        flat = bits_val.ravel()
        if flat.dtype.kind in ("U", "S", "O"):
            return "".join(str(x) for x in flat)
        return "".join("1" if x else "0" for x in flat)
    if isinstance(bits_val, (list, tuple)):
        return "".join(
            ("1" if x else "0") if isinstance(x, (bool, int, np.bool_, np.integer)) else str(x)
            for x in bits_val
        )
    if isinstance(bits_val, (bytes, bytearray)):
        return "".join(f"{b:08b}" for b in bits_val)
    return str(bits_val)


class DoubleClickButton(QtWidgets.QPushButton):
    doubleClicked = pyqtSignal()
    
    def mouseDoubleClickEvent(self, a0: QtGui.QMouseEvent) -> None:
        self.doubleClicked.emit()
        super().mouseDoubleClickEvent(a0)


class TopBarSplitterHandle(QtWidgets.QSplitterHandle):
    """Theme-aware vertical splitter handle between the top bar (MarkerPanel) and main view."""

    def __init__(self, orientation: Qt.Orientation, parent: QtWidgets.QSplitter):
        super().__init__(orientation, parent)
        self._hovered = False
        self._pressed = False
        self.setMouseTracking(True)
        self.setToolTip("Drag to extend top bar (Double-click to reset height)")

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self._pressed:
            self._pressed = False
            self.update()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            sp = self.splitter()
            if isinstance(sp, TopBarSplitter):
                sp.reset_to_default_height()
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def paintEvent(self, event):
        sp = self.splitter()
        theme = "Light"
        if isinstance(sp, TopBarSplitter) and sp.parent_window is not None:
            sm = getattr(sp.parent_window, "settings_mgr", None)
            if sm is not None:
                theme = str(sm.get("ui/theme", "Light"))
        p = get_palette(theme)

        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        rect = self.rect()
        w, h = rect.width(), rect.height()

        active = self._hovered or self._pressed

        # Blend top portion seamlessly with MarkerPanel background
        painter.fillRect(0, 0, w, max(0, h - 2), QtGui.QColor(p.bg_widget))

        if active:
            tint = QtGui.QColor(p.accent)
            tint.setAlpha(35 if not self._pressed else 60)
            painter.fillRect(0, 0, w, h, tint)

        # Bottom 2px divider line
        line_color = QtGui.QColor(p.accent if active else p.bg_main)
        painter.fillRect(0, max(0, h - 2), w, min(2, h), line_color)

        # Centered subtle pill grip indicator
        pill_w = min(40, max(16, w // 12))
        pill_h = 3
        pill_x = (w - pill_w) / 2.0
        pill_y = max(0.5, (h - 2 - pill_h) / 2.0)
        grip_color = QtGui.QColor(p.accent if active else p.text_dim)
        if not active:
            grip_color.setAlpha(110)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(grip_color)
        painter.drawRoundedRect(QtCore.QRectF(pill_x, pill_y, pill_w, pill_h), 1.5, 1.5)
        painter.end()


class TopBarSplitter(QtWidgets.QSplitter):
    """Vertical QSplitter separating MarkerPanel (top) and main spectrogram canvas (bottom)."""

    def __init__(self, parent_window=None, default_top_height: int = 140, parent=None):
        super().__init__(Qt.Orientation.Vertical, parent)
        self.setObjectName("spec_v_splitter")
        self.parent_window = parent_window
        self.default_top_height = int(default_top_height)
        self.setChildrenCollapsible(False)
        self.setOpaqueResize(True)
        self.setHandleWidth(7)

    def createHandle(self) -> QtWidgets.QSplitterHandle:
        return TopBarSplitterHandle(self.orientation(), self)

    def reset_to_default_height(self) -> None:
        if self.count() < 2:
            return
        total = sum(self.sizes())
        top_h = self.default_top_height
        bot_h = max(140, total - top_h)
        self.setSizes([top_h, bot_h])

    def refresh_theme(self) -> None:
        self.update()
        for i in range(self.count()):
            h = self.handle(i)
            if h is not None:
                h.update()


class FormattedLineEdit(QtWidgets.QLineEdit):
    """
    A QLineEdit that displays 3-digit grouped numbers (e.g. 1 000 000)
    but allows editing and copying the raw number.
    """
    def __init__(self, *args, max_chars=22, **kwargs):
        self._max_chars = max_chars
        super().__init__(*args, **kwargs)
        self._raw_text = super().text()
        self.editingFinished.connect(self._handle_editing_finished)
        self.setCursor(Qt.CursorShape.IBeamCursor)
        if self._raw_text:
            super().setText(self._format_text(self._raw_text))

    def setText(self, text):
        self._raw_text = str(text)
        if not self.hasFocus():
            super().setText(self._format_text(self._raw_text))
        else:
            super().setText(self._raw_text)

    def clear(self):
        self._raw_text = ""
        super().clear()

    def text(self):
        # Return raw text. If focused, strip spaces from current display.
        if self.hasFocus():
            return super().text().replace(" ", "")
        return self._raw_text

    def _format_text(self, text):
        if not text: return ""
        if 'e' in text.lower():
            return text
        try:
            MAX_CHARS = getattr(self, "_max_chars", 22)
            
            # Preserve sign
            is_negative = text.startswith('-')
            abs_text = text.lstrip('-')
            
            if '.' in abs_text:
                parts = abs_text.split('.')
                # Format integer part with spaces
                int_part = "{:,}".format(int(parts[0])).replace(",", " ")
                
                # Start with sign + "int_part."
                result = ("-" if is_negative else "") + f"{int_part}."
                if len(result) >= MAX_CHARS:
                    return result.rstrip('.') 
                
                # Format fractional part with spaces every 3 digits
                frac_part = parts[1]
                for i in range(0, len(frac_part), 3):
                    chunk = frac_part[i:i+3]
                    potential_addition = (" " if i > 0 else "") + chunk
                    if len(result) + len(potential_addition) <= MAX_CHARS:
                        result += potential_addition
                    else:
                        for digit in potential_addition:
                            if len(result) + 1 <= MAX_CHARS:
                                result += digit
                            else:
                                break
                        break
                
                return result.rstrip()
            else:
                # Format integer with spaces
                int_part = "{:,}".format(int(abs_text)).replace(",", " ")
                return ("-" if is_negative else "") + int_part
        except (ValueError, TypeError):
            return text

    def _handle_editing_finished(self):
        # Update raw text when user finishes typing
        self._raw_text = super().text().replace(" ", "")
        if not self.hasFocus():
            super().setText(self._format_text(self._raw_text))

    def focusInEvent(self, event):
        super().setText(self._raw_text)
        super().focusInEvent(event)
        QtCore.QTimer.singleShot(0, self.selectAll)

    def focusOutEvent(self, event):
        # Re-format on focus loss
        self._raw_text = super().text().replace(" ", "")
        super().setText(self._format_text(self._raw_text))
        super().focusOutEvent(event)

def key_event_to_name(event) -> str:
    """Convert a QKeyEvent into a normalized keybind string (e.g. 'Ctrl', 'Space', 'T', 'F1', 'Ctrl+Z', 'Ctrl+Shift+Z', 'Ctrl+Space')."""
    key = event.key()
    if key in (QtCore.Qt.Key.Key_Control,):
        return "Ctrl"
    if key in (QtCore.Qt.Key.Key_Shift,):
        return "Shift"
    if key in (QtCore.Qt.Key.Key_Alt,):
        return "Alt"

    mod = event.modifiers()
    parts = []
    if mod & QtCore.Qt.KeyboardModifier.ControlModifier:
        parts.append("Ctrl")
    if mod & QtCore.Qt.KeyboardModifier.AltModifier:
        parts.append("Alt")
    if mod & QtCore.Qt.KeyboardModifier.ShiftModifier:
        parts.append("Shift")

    if key in (QtCore.Qt.Key.Key_Space,):
        parts.append("Space")
        return "+".join(parts)

    name = QtGui.QKeySequence(key).toString()
    if name == "Control":
        name = "Ctrl"
    if name:
        parts.append(name)
    return "+".join(parts) if parts else ""


def format_tooltip_with_keybind(base_text: str, key_str: str, is_hold: bool = False) -> str:
    """Format a button tooltip with its keybind in brackets at the end, e.g. 'Reset Zoom (Home) [R]' or 'Zoom Mode [Hold Ctrl]'."""
    key_clean = str(key_str or "").strip()
    if not key_clean:
        return base_text
    suffix = f"[Hold {key_clean}]" if is_hold else f"[{key_clean}]"
    return f"{base_text} {suffix}"


_MODE_SVG_PATHS = {
    "vertical_markers": (
        '<rect x="6.5" y="3.5" width="11" height="17" fill="{acc_v}" fill-opacity="0.18"/>'
        '<path d="M6.5 3.5v17M17.5 3.5v17" stroke="{acc_v}" stroke-width="1.9" stroke-linecap="round"/>'
        '<circle cx="6.5" cy="12" r="2.2" fill="{fg}" stroke="{acc_v}" stroke-width="1.3"/>'
        '<circle cx="17.5" cy="12" r="2.2" fill="{fg}" stroke="{acc_v}" stroke-width="1.3"/>'
    ),
    "horizontal_markers": (
        '<rect x="3.5" y="6.5" width="17" height="11" fill="{acc_h}" fill-opacity="0.18"/>'
        '<path d="M3.5 6.5h17M3.5 17.5h17" stroke="{acc_h}" stroke-width="1.9" stroke-linecap="round"/>'
        '<circle cx="12" cy="6.5" r="2.2" fill="{fg}" stroke="{acc_h}" stroke-width="1.3"/>'
        '<circle cx="12" cy="17.5" r="2.2" fill="{fg}" stroke="{acc_h}" stroke-width="1.3"/>'
    ),
    "endless_vertical_markers": (
        '<path d="M5 3.5v17M11 3.5v17M17 3.5v8.5" stroke="{acc_v}" stroke-width="1.8" stroke-linecap="round"/>'
        '<path d="M17 14v6M14 17h6" stroke="{fg}" stroke-width="2.0" stroke-linecap="round"/>'
    ),
    "endless_horizontal_markers": (
        '<path d="M3.5 5h17M3.5 11h17M3.5 17h8.5" stroke="{acc_h}" stroke-width="1.8" stroke-linecap="round"/>'
        '<path d="M17 14v6M14 17h6" stroke="{fg}" stroke-width="2.0" stroke-linecap="round"/>'
    ),
    "zoom_mode": (
        '<circle cx="10.5" cy="10.5" r="6.5" fill="none" stroke="{fg}" stroke-width="1.9"/>'
        '<path d="M15.4 15.4L20.5 20.5" stroke="{fg}" stroke-width="2.3" stroke-linecap="round"/>'
        '<path d="M10.5 7.7v5.6M7.7 10.5h5.6" stroke="{acc}" stroke-width="1.8" stroke-linecap="round"/>'
    ),
    "reset_zoom": (
        '<path d="M12 3.6L3.2 10.8a.8.8 0 0 0 .5 1.4H5.8V19a1.2 1.2 0 0 0 1.2 1.2h3.2v-4.8h3.6v4.8'
        'H17a1.2 1.2 0 0 0 1.2-1.2v-6.8h2.1a.8.8 0 0 0 .5-1.4L12 3.6Z" fill="{fg}"/>'
    ),
    "free_move_mode": (
        '<path d="M12 3.5v17M3.5 12h17" stroke="{fg}" stroke-width="1.8" stroke-linecap="round"/>'
        '<path d="M9.2 6.3L12 3.5l2.8 2.8M9.2 17.7L12 20.5l2.8-2.8'
        'M6.3 9.2L3.5 12l2.8 2.8M17.7 9.2L20.5 12l-2.8 2.8" '
        'fill="none" stroke="{fg}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>'
    ),
    "bpf_selection_mode": (
        '<path d="M3 18.5h18" stroke="{fg}" stroke-width="1.4" stroke-opacity="0.45" stroke-linecap="round"/>'
        '<path d="M4.5 18.5L7.8 7.5h8.4l3.3 11Z" fill="{acc}" fill-opacity="0.22"/>'
        '<path d="M3.5 18.5h1.5L7.8 7.5h8.4L19 18.5h1.5" '
        'fill="none" stroke="{acc}" stroke-width="2.0" stroke-linecap="round" stroke-linejoin="round"/>'
    ),
    "region_statistics": (
        '<path d="M4 19.5h16" stroke="{fg}" stroke-width="1.6" stroke-linecap="round"/>'
        '<rect x="5.2" y="12" width="3.4" height="7.5" rx="0.8" fill="{fg}"/>'
        '<rect x="10.3" y="5.5" width="3.4" height="14" rx="0.8" fill="{acc}"/>'
        '<rect x="15.4" y="9" width="3.4" height="10.5" rx="0.8" fill="{fg}"/>'
    ),
    "overlays": (
        '<rect x="4" y="4" width="10.5" height="10.5" rx="2" fill="none" stroke="{fg}" stroke-width="1.8"/>'
        '<rect x="9.5" y="9.5" width="10.5" height="10.5" rx="2" fill="{acc}" fill-opacity="0.28" stroke="{acc}" stroke-width="1.8"/>'
    ),
    "plugins": (
        '<path d="M9.5 4.2a2.1 2.1 0 1 1 4.2 0V6h2.8a1.5 1.5 0 0 1 1.5 1.5v2.8h1.5'
        'a2.1 2.1 0 1 1 0 4.2H18v3a1.5 1.5 0 0 1-1.5 1.5h-3v-1.6a2 2 0 1 0-4 0V19'
        'H6.5A1.5 1.5 0 0 1 5 17.5v-3.2h1.6a2 2 0 1 0 0-4H5V7.5A1.5 1.5 0 0 1 6.5 6h3V4.2Z" fill="{fg}"/>'
    ),
}


def get_theme_icon(name: str, theme: str = "Light", size: int = 52) -> QtGui.QIcon:
    """Render a theme-aware SVG mode icon (falling back to PNG assets if needed)."""
    body = _MODE_SVG_PATHS.get(name)
    if body:
        if theme == "Light":
            colors = dict(fg="#222222", acc="#0077cc", acc_v="#008800", acc_h="#cc6600")
        else:
            colors = dict(fg="#e0e0e0", acc="#00aaff", acc_v="#00e676", acc_h="#ffaa00")
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
            f'viewBox="0 0 24 24">{body.format(**colors)}</svg>'
        ).encode("utf-8")
        pixmap = QtGui.QPixmap()
        if pixmap.loadFromData(svg, "SVG"):
            return QtGui.QIcon(pixmap)

    import os
    suffix = "_dark" if theme == "Dark" else ""
    icon_name = f"{name}{suffix}"
    try:
        from importlib.resources import files
        icon_resource = files("iqview.resources.assets").joinpath(f"{icon_name}.png")
        with icon_resource.open("rb") as f:
            pixmap = QtGui.QPixmap()
            pixmap.loadFromData(f.read())
            return QtGui.QIcon(pixmap)
    except Exception:
        base_path = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        local_path = os.path.join(base_path, "iqview", "resources", "assets", f"{icon_name}.png")
        if not os.path.exists(local_path) and suffix:
            local_path = os.path.join(base_path, "iqview", "resources", "assets", f"{name}.png")
        return QtGui.QIcon(local_path)


class KeyBindEdit(QtWidgets.QLineEdit):
    """
    A QLineEdit that captures a single key press (including standalone modifiers) 
    and sets its text to that key's name.
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setPlaceholderText("Click and press a key...")
        self.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.key_name = ""

    def keyPressEvent(self, event):
        key = event.key()
        if key == QtCore.Qt.Key.Key_Escape:
            self.clear()
            self.key_name = ""
            self.clearFocus()
            event.accept()
            return

        name = key_event_to_name(event)
        if name:
            self.setText(name)
            self.key_name = name
            self.clearFocus()
            event.accept()
        else:
            super().keyPressEvent(event)

class CustomViewBox(pg.ViewBox):
    def __init__(self, ui_controller, *args, **kwds):
        super().__init__(*args, **kwds)
        self.ui_controller = ui_controller
        self.zoom_rect = None
        self._overlay_preview = None
        self._overlay_drag_start = None
        self._active_drag_mode = None
        self.setMenuEnabled(False) # Disable default pg menu
        self.setAcceptHoverEvents(True)
        self.refresh_theme()

    def refresh_theme(self):
        s = getattr(self.ui_controller, 'settings_mgr', None) or (getattr(self.ui_controller, 'parent_window', None) and getattr(self.ui_controller.parent_window, 'settings_mgr', None))
        theme = str(s.get("ui/theme", "Dark")).lower() if s else "dark"
        if hasattr(self, 'rbScaleBox') and self.rbScaleBox is not None:
            if theme == "light":
                self.rbScaleBox.setPen(pg.mkPen((0, 0, 0, 255), width=1.5))
                self.rbScaleBox.setBrush(pg.mkBrush((0, 0, 0, 60)))
            else:
                self.rbScaleBox.setPen(pg.mkPen((255, 255, 255, 255), width=1.5))
                self.rbScaleBox.setBrush(pg.mkBrush((255, 255, 255, 100)))

    def updateScaleBox(self, p1, p2):
        self.refresh_theme()
        super().updateScaleBox(p1, p2)

    def hoverEvent(self, ev):
        if ev.isExit():
            self.unsetCursor()
            return

        scene_pos = ev.scenePos()
        mode = getattr(self.ui_controller, 'interaction_mode', None)

        # Only show special cursors in interactive marker modes
        if mode not in ['TIME', 'FREQ', 'MAG', 'Y', 'FILTER', 'STATS',
                        'TIME_ENDLESS', 'FREQ_ENDLESS', 'MAG_ENDLESS']:
            self.unsetCursor()
            return

        HIT = 20  # pixel threshold — matches drag code

        # --- Helpers ---
        def dist_to_vertical(val):
            """Pixel distance from scene_pos to a vertical InfiniteLine at x=val."""
            p = self.mapViewToScene(pg.Point(val, 0))
            return abs(scene_pos.x() - p.x())

        def dist_to_horizontal(val):
            """Pixel distance from scene_pos to a horizontal InfiniteLine at y=val."""
            p = self.mapViewToScene(pg.Point(0, val))
            return abs(scene_pos.y() - p.y())

        def dist_to_line(val, is_vertical):
            return dist_to_vertical(val) if is_vertical else dist_to_horizontal(val)

        mp = getattr(self.ui_controller, 'marker_panel', None)
        def _checked(btn_name):
            btn = getattr(mp, btn_name, None) if mp else None
            return btn.isChecked() if btn else False

        lock_m1    = _checked('btn_lock_m1')
        lock_m2    = _checked('btn_lock_m2')
        lock_delta  = _checked('btn_lock_delta')
        lock_center = _checked('btn_lock_center')
        pair_locked = lock_delta or lock_center

        found_near = False

        # ── 1. FILTER mode: BPF bounds (vertical in Freq Domain & Waterfall, horizontal in Standard Spec) ──
        if not found_near and mode == 'FILTER':
            is_spec = getattr(self.ui_controller, 'is_spectrogram', False)
            is_wf = bool(
                is_spec
                and hasattr(self.ui_controller, 'spectrogram_view')
                and getattr(self.ui_controller.spectrogram_view, 'is_waterfall', False)
            )
            filter_is_vert = (not is_spec) or is_wf
            filter_bounds = getattr(self.ui_controller, 'filter_bounds', [])
            sorted_fb = sorted(filter_bounds)
            for i, b_val in enumerate(sorted_fb):
                if dist_to_line(b_val, filter_is_vert) < HIT:
                    individually_locked = (i == 0 and lock_m1) or (i == 1 and lock_m2)
                    if not individually_locked or pair_locked:
                        self.setCursor(
                            Qt.CursorShape.SizeHorCursor if filter_is_vert else Qt.CursorShape.SizeVerCursor
                        )
                        found_near = True
                        break

        # ── 2. Regular markers ───────────────────────────────────────────────
        if not found_near and mode in ['TIME', 'FREQ', 'MAG', 'Y',
                                       'TIME_ENDLESS', 'FREQ_ENDLESS', 'MAG_ENDLESS']:
            # Collect active markers for this mode
            if mode in ['TIME', 'TIME_ENDLESS']:
                if 'ENDLESS' in mode:
                    active_markers = list(getattr(self.ui_controller, 'markers_time_endless', []))
                else:
                    active_markers = list(getattr(self.ui_controller, 'markers_time', []))
            elif mode in ['FREQ', 'FREQ_ENDLESS']:
                if 'ENDLESS' in mode:
                    active_markers = list(getattr(self.ui_controller, 'markers_freq_endless', []))
                else:
                    active_markers = list(getattr(self.ui_controller, 'markers_freq', []))
            else:  # MAG / Y / MAG_ENDLESS
                y_label = getattr(self.ui_controller, 'y_label_text', '')
                if 'ENDLESS' in mode:
                    active_markers = list(getattr(self.ui_controller, 'markers_y_endless_dict', {}).get(y_label, []))
                else:
                    active_markers = list(getattr(self.ui_controller, 'markers_y_dict', {}).get(y_label, []))

            # Sorted by value to map m1 (lower) / m2 (higher) to lock buttons
            sorted_m = sorted(active_markers, key=lambda m: m.value()) if len(active_markers) == 2 else active_markers

            for m in active_markers:
                angle = getattr(m, 'angle', 90)
                is_vert = (angle == 90)
                if dist_to_line(m.value(), is_vert) < HIT:
                    # Skip if this individual marker is locked without a pair-lock
                    if len(active_markers) == 2:
                        idx = sorted_m.index(m) if m in sorted_m else -1
                        individually_locked = (idx == 0 and lock_m1) or (idx == 1 and lock_m2)
                        if individually_locked and not pair_locked:
                            continue
                    self.setCursor(Qt.CursorShape.SizeHorCursor if is_vert else Qt.CursorShape.SizeVerCursor)
                    found_near = True
                    break

        # ── 3. Shadow markers / grid lines ──────────────────────────────────
        # Shadow markers work in all lock states (lock_delta shifts the whole grid;
        # lock_center adjusts the spread — both are handled in update_drag).
        if not found_near and mode in ['TIME', 'FREQ', 'MAG', 'Y']:
            if mode == 'TIME':
                grid_lines = getattr(self.ui_controller, 'grid_lines_time', [])
            elif mode == 'FREQ':
                grid_lines = getattr(self.ui_controller, 'grid_lines_freq', [])
            else:  # MAG / Y
                grid_lines = getattr(self.ui_controller, 'grid_lines_mag', [])

            for gl in grid_lines:
                angle = getattr(gl, 'angle', 90)
                is_vert = (angle == 90)
                if dist_to_line(gl.value(), is_vert) < HIT:
                    self.setCursor(Qt.CursorShape.SizeHorCursor if is_vert else Qt.CursorShape.SizeVerCursor)
                    found_near = True
                    break

        # ── 4. STATS mode: region bounds and draggable region body ──────────
        if not found_near and mode == 'STATS':
            if hasattr(self.ui_controller, '_hit_test_stats'):
                hit_kind, _ = self.ui_controller._hit_test_stats(scene_pos, source_vb=self)
                if hit_kind == "bound":
                    self.setCursor(Qt.CursorShape.SizeHorCursor)
                    found_near = True
                elif hit_kind == "region":
                    self.setCursor(Qt.CursorShape.SizeAllCursor)
                    found_near = True
            else:
                stats_bounds = getattr(self.ui_controller, 'stats_bounds', [])
                stats_region = getattr(self.ui_controller, 'stats_region', None)
                stats_line   = getattr(self.ui_controller, 'stats_line', None)

                if stats_region and stats_region.isVisible():
                    for b_val in stats_bounds:
                        if dist_to_vertical(b_val) < HIT:
                            self.setCursor(Qt.CursorShape.SizeHorCursor)
                            found_near = True
                            break

                if not found_near and stats_line and stats_line.isVisible():
                    if dist_to_vertical(stats_line.value()) < HIT:
                        self.setCursor(Qt.CursorShape.SizeHorCursor)
                        found_near = True

        # ── Fallback: crosshair ───────────────────────────────────────────────
        if not found_near:
            self.setCursor(Qt.CursorShape.CrossCursor)

    def mouseDragEvent(self, ev, axis=None):
        if not hasattr(ev, 'isStart'):
            super().mouseDragEvent(ev, axis=axis)
            return
            
        if ev.button() == Qt.MouseButton.LeftButton:
            s = getattr(self.ui_controller, 'settings_mgr', None)
            if s is None:
                pw = getattr(self.ui_controller, 'parent_window', None)
                s = getattr(pw, 'settings_mgr', None) if pw is not None else None
            zoom_key = s.get('keybinds/zoom_mode', 'Ctrl') if s is not None else 'Ctrl'
            is_zoom_mod = (zoom_key in ("Ctrl", "Control") and bool(ev.modifiers() & Qt.KeyboardModifier.ControlModifier))
            
            if ev.isStart():
                if self.ui_controller.interaction_mode == 'ZOOM' or is_zoom_mod:
                    self._active_drag_mode = 'ZOOM'
                elif self.ui_controller.interaction_mode == 'MOVE':
                    self._active_drag_mode = 'MOVE'
                elif self.ui_controller.interaction_mode == 'OVERLAY':
                    self._active_drag_mode = 'OVERLAY'
                else:
                    self._active_drag_mode = self.ui_controller.interaction_mode

            drag_mode = getattr(self, '_active_drag_mode', None) or self.ui_controller.interaction_mode
            if ev.isFinish():
                self._active_drag_mode = None

            if drag_mode == 'ZOOM':
                # --- Rubberband Zoom Logic ---
                if ev.isStart():
                    if self.zoom_rect: self.removeItem(self.zoom_rect)
                    # We'll use a QGraphicsPathItem for the dynamic 1D/2D visual
                    self.zoom_rect = QtWidgets.QGraphicsPathItem()
                    self.addItem(self.zoom_rect)
                    
                    start_v = self.mapSceneToView(ev.buttonDownScenePos())
                    xr, yr = self.viewRange()
                    if xr is not None and yr is not None:
                        x_min, x_max = min(xr), max(xr)
                        y_min, y_max = min(yr), max(yr)
                        self.zoom_start_v = pg.QtCore.QPointF(
                            max(x_min, min(x_max, start_v.x())),
                            max(y_min, min(y_max, start_v.y()))
                        )
                    else:
                        self.zoom_start_v = start_v
                        
                    self.zoom_type = 'BOTH'
                
                elif ev.isFinish():
                    if self.zoom_rect:
                        rect = self.zoom_rect.path().boundingRect()
                        self.removeItem(self.zoom_rect)
                        self.zoom_rect = None
                        self.ui_controller.handle_zoom_rectangle(rect, self.zoom_type, source_vb=self)
                else:
                    if self.zoom_rect:
                        curr_v = self.mapSceneToView(ev.scenePos())
                        
                        xr, yr = self.viewRange()
                        if xr is None or yr is None:
                            ev.accept()
                            return
                        x_min, x_max = min(xr), max(xr)
                        y_min, y_max = min(yr), max(yr)
                        curr_v = pg.QtCore.QPointF(
                            max(x_min, min(x_max, curr_v.x())),
                            max(y_min, min(y_max, curr_v.y()))
                        )
                            
                        p1, p2 = self.zoom_start_v, curr_v
                        
                        # Detect Zoom Type (guard against zero axis span)
                        dx, dy = abs(p2.x() - p1.x()), abs(p2.y() - p1.y())
                        x_span = abs(xr[1] - xr[0])
                        y_span = abs(yr[1] - yr[0])
                        ndx = (dx / x_span) if x_span > 1e-18 else 0.0
                        ndy = (dy / y_span) if y_span > 1e-18 else 0.0
                        
                        path = pg.QtGui.QPainterPath()
                        theme = str(s.get("ui/theme", "Dark") if s is not None else "Dark").lower()
                        default_box_color = "#000000" if theme == "light" else "#ffffff"
                        box_color = (s.get(f"ui/{theme}/zoom_box_color", default_box_color) if s is not None else None) or default_box_color
                        box_style_name = (s.get(f"ui/{theme}/zoom_box_style", "DashLine") if s is not None else None) or "DashLine"
                        
                        style_map = {
                            "SolidLine": Qt.PenStyle.SolidLine,
                            "DashLine": Qt.PenStyle.DashLine,
                            "DotLine": Qt.PenStyle.DotLine,
                            "DashDotLine": Qt.PenStyle.DashDotLine
                        }
                        box_style = style_map.get(str(box_style_name), Qt.PenStyle.DashLine)

                        pen = pg.mkPen(box_color, width=2) # Standard for 1D zoom
                        if ndx < 0.15 * ndy:
                            self.zoom_type = 'Y_ONLY'
                            # Vertical line with horizontal ticks
                            y_min, y_max = min(p1.y(), p2.y()), max(p1.y(), p2.y())
                            tick = (xr[1] - xr[0]) * 0.02
                            path.moveTo(p1.x(), y_min)
                            path.lineTo(p1.x(), y_max)
                            path.moveTo(p1.x() - tick, y_min)
                            path.lineTo(p1.x() + tick, y_min)
                            path.moveTo(p1.x() - tick, y_max)
                            path.lineTo(p1.x() + tick, y_max)
                        elif ndy < 0.15 * ndx:
                            self.zoom_type = 'X_ONLY'
                            # Horizontal line with vertical ticks
                            x_min, x_max = min(p1.x(), p2.x()), max(p1.x(), p2.x())
                            tick = (yr[1] - yr[0]) * 0.02
                            path.moveTo(x_min, p1.y())
                            path.lineTo(x_max, p1.y())
                            path.moveTo(x_min, p1.y() - tick)
                            path.lineTo(x_min, p1.y() + tick)
                            path.moveTo(x_max, p1.y() - tick)
                            path.lineTo(x_max, p1.y() + tick)
                        else:
                            self.zoom_type = 'BOTH'
                            pen = pg.mkPen(box_color, width=2, style=box_style)
                            # Convert hex to RGBA for brush
                            c = QtGui.QColor(box_color)
                            c.setAlpha(40)
                            self.zoom_rect.setBrush(QtGui.QBrush(c))
                            path.addRect(pg.QtCore.QRectF(p1, p2))
                        
                        self.zoom_rect.setPath(path)
                        self.zoom_rect.setPen(pen)
                ev.accept()
            elif drag_mode == 'MOVE':
                if ev.isStart():
                    self.ui_controller.handle_move_drag(ev.buttonDownScenePos(), is_start=True, source_vb=self)
                elif ev.isFinish():
                    self.ui_controller.handle_move_drag(ev.scenePos(), is_finish=True, source_vb=self)
                else:
                    self.ui_controller.handle_move_drag(ev.scenePos(), source_vb=self)
                ev.accept()
            elif drag_mode == 'OVERLAY':
                # Rubber-band drag to place an overlay
                if ev.isStart():
                    self._overlay_drag_start = self.mapSceneToView(ev.buttonDownScenePos())
                    self._overlay_preview = pg.QtWidgets.QGraphicsPathItem()
                    if s is not None:
                        bc = s.get(
                            f"ui/{str(s.get('ui/theme', 'Dark')).lower()}/time_marker_color",
                            '#008800')
                    else:
                        bc = '#008800'
                    self._overlay_preview.setPen(pg.mkPen(bc, width=2, style=Qt.PenStyle.DashLine))
                    c = QtGui.QColor(bc); c.setAlpha(30)
                    self._overlay_preview.setBrush(QtGui.QBrush(c))
                    self.addItem(self._overlay_preview)
                elif ev.isFinish():
                    if self._overlay_preview:
                        self.removeItem(self._overlay_preview)
                        self._overlay_preview = None
                    if hasattr(self, '_overlay_drag_start') and self._overlay_drag_start is not None:
                        end = self.mapSceneToView(ev.scenePos())
                        self.ui_controller.place_overlay_by_drag(
                            self._overlay_drag_start, end)
                        self._overlay_drag_start = None
                else:
                    if self._overlay_preview and hasattr(self, '_overlay_drag_start'):
                        curr = self.mapSceneToView(ev.scenePos())
                        p1, p2 = self._overlay_drag_start, curr
                        
                        shape_val = 'RECT'
                        if hasattr(self.ui_controller, 'marker_panel') and hasattr(self.ui_controller.marker_panel, 'cb_overlay_shape'):
                            os_obj = self.ui_controller.marker_panel.cb_overlay_shape.currentData()
                            if os_obj:
                                shape_val = os_obj.value

                        t0, f0 = p1.x(), p1.y()
                        t1, f1 = p2.x(), p2.y()
                        waterfall = getattr(
                            getattr(self.ui_controller, 'spectrogram_view', None),
                            'is_waterfall', False)
                        
                        path = pg.QtGui.QPainterPath()
                        if shape_val == 'RECT':
                            path.addRect(pg.QtCore.QRectF(p1, p2))
                        elif shape_val == 'X_REGION':
                            # X_REGION = time band
                            # Standard: drag left-right (x carries time) → vertical stripe
                            # Waterfall: drag up-down  (y carries time) → horizontal stripe
                            xr_v = self.viewRange()[0]
                            yr_v = self.viewRange()[1]
                            if waterfall:
                                # Drag span is in y; fill full x
                                y_lo, y_hi = min(f0, f1), max(f0, f1)
                                path.addRect(pg.QtCore.QRectF(
                                    pg.QtCore.QPointF(xr_v[0], y_lo),
                                    pg.QtCore.QPointF(xr_v[1], y_hi)))
                            else:
                                # Drag span is in x; fill full y
                                yr_v = self.viewRange()[1]
                                path.addRect(pg.QtCore.QRectF(
                                    pg.QtCore.QPointF(t0, yr_v[0]),
                                    pg.QtCore.QPointF(t1, yr_v[1])))
                        elif shape_val == 'Y_REGION':
                            # Y_REGION = freq band
                            # Standard: drag up-down (y carries freq) → horizontal stripe
                            # Waterfall: drag left-right (x carries freq) → vertical stripe
                            xr_v = self.viewRange()[0]
                            yr_v = self.viewRange()[1]
                            if waterfall:
                                # Drag span is in x; fill full y
                                x_lo, x_hi = min(t0, t1), max(t0, t1)
                                path.addRect(pg.QtCore.QRectF(
                                    pg.QtCore.QPointF(x_lo, yr_v[0]),
                                    pg.QtCore.QPointF(x_hi, yr_v[1])))
                            else:
                                # Drag span is in y; fill full x
                                path.addRect(pg.QtCore.QRectF(
                                    pg.QtCore.QPointF(xr_v[0], f0),
                                    pg.QtCore.QPointF(xr_v[1], f1)))
                        elif shape_val == 'LINE':
                            # LINE = time line: vertical (at x=p1.x()) in standard,
                            # horizontal (at y=p1.y()) in waterfall
                            xr_v = self.viewRange()[0]
                            yr_v = self.viewRange()[1]
                            if waterfall:
                                path.moveTo(xr_v[0], f0)
                                path.lineTo(xr_v[1], f0)
                            else:
                                path.moveTo(t0, yr_v[0])
                                path.lineTo(t0, yr_v[1])
                        elif shape_val == 'HLINE':
                            # HLINE = freq line: horizontal (at y=p1.y()) in standard,
                            # vertical (at x=p1.x()) in waterfall
                            xr_v = self.viewRange()[0]
                            yr_v = self.viewRange()[1]
                            if waterfall:
                                path.moveTo(t0, yr_v[0])
                                path.lineTo(t0, yr_v[1])
                            else:
                                path.moveTo(xr_v[0], f0)
                                path.lineTo(xr_v[1], f0)
                            
                        self._overlay_preview.setPath(path)
                ev.accept()
            else:
                # --- Marker Logic ---
                if drag_mode in ['TIME', 'FREQ', 'MAG', 'Y', 'FILTER', 'TIME_ENDLESS', 'FREQ_ENDLESS', 'MAG_ENDLESS', 'STATS']:
                    if ev.isStart():
                        self.ui_controller.place_marker(ev.buttonDownScenePos(), drag_mode=True, source_vb=self)
                    elif ev.isFinish():
                        self.ui_controller.active_drag_marker = None
                        self.ui_controller.active_drag_grid_info = None
                        if getattr(self.ui_controller, 'active_drag_filter_bound_idx', -1) != -1:
                            self.ui_controller.on_filter_region_finished()
                            self.ui_controller.active_drag_filter_bound_idx = -1
                        if getattr(self.ui_controller, 'active_drag_stats_bound_idx', -1) != -1:
                            self.ui_controller.active_drag_stats_bound_idx = -1
                        if getattr(self.ui_controller, '_active_drag_stats_region', None) is not None:
                            self.ui_controller._active_drag_stats_region = None
                        if hasattr(self.ui_controller, 'update_marker_info'):
                            self.ui_controller.update_marker_info()
                    else:
                        self.ui_controller.update_drag(ev.scenePos(), source_vb=self)
                ev.accept()
        else:
            is_multirow = (
                hasattr(self.ui_controller, 'spectrogram_stack')
                and self.ui_controller.spectrogram_stack.currentIndex() == 1
            )
            if ev.button() == Qt.MouseButton.MiddleButton and is_multirow and axis is None:
                if ev.isStart():
                    if hasattr(self.ui_controller, 'push_multirow_zoom_state'):
                        self.ui_controller.push_multirow_zoom_state()
                    self.ui_controller.handle_move_drag(ev.buttonDownScenePos(), is_start=True, source_vb=self)
                elif ev.isFinish():
                    self.ui_controller.handle_move_drag(ev.scenePos(), is_finish=True, source_vb=self)
                else:
                    self.ui_controller.handle_move_drag(ev.scenePos(), source_vb=self)
                ev.accept()
                return

            if ev.button() in (Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton):
                if ev.isStart():
                    if is_multirow:
                        if hasattr(self.ui_controller, 'push_multirow_zoom_state'):
                            self.ui_controller.push_multirow_zoom_state()
                        self.ui_controller._multirow_right_dragging = True
                    elif hasattr(self.ui_controller, 'push_zoom_state'):
                        self.ui_controller.push_zoom_state(self.viewRect())
                    elif hasattr(self.ui_controller, 'zoom_history'):
                        self.ui_controller.zoom_history.append(self.viewRect())

            super().mouseDragEvent(ev, axis=axis)

            if ev.button() == Qt.MouseButton.RightButton and ev.isFinish() and is_multirow:
                self.ui_controller._multirow_right_dragging = False
                if hasattr(self.ui_controller, '_schedule_multirow_rerender'):
                    self.ui_controller._schedule_multirow_rerender()

    def mouseClickEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            mode = self.ui_controller.interaction_mode
            is_spec = getattr(self.ui_controller, 'is_spectrogram', False)

            if is_spec and hasattr(self.ui_controller, 'find_overlays_at_view_pos') and hasattr(self.ui_controller, 'select_overlay'):
                try:
                    pos = self.mapSceneToView(ev.scenePos())
                    hit_overlays = self.ui_controller.find_overlays_at_view_pos(pos, view_box=self)
                    endless_items = (
                        set(getattr(self.ui_controller, 'markers_time_endless', []))
                        | set(getattr(self.ui_controller, 'markers_freq_endless', []))
                    )
                    endless_ids = {
                        oid for oid, gfx in getattr(self.ui_controller, '_overlay_items', {}).items()
                        if gfx in endless_items
                    }
                    hit_overlays = [
                        o for o in hit_overlays
                        if o.id not in endless_ids or mode == 'OVERLAY'
                    ]
                except Exception:
                    hit_overlays = []

                if hit_overlays:
                    is_double = getattr(ev, 'double', lambda: False)()
                    if is_double and hasattr(self.ui_controller, 'inspect_overlay'):
                        self.ui_controller.select_overlay(hit_overlays[0].id, scroll_to_row=True)
                        self.ui_controller.inspect_overlay(hit_overlays[0])
                        ev.accept()
                        return
                    if mode == 'OVERLAY':
                        self.ui_controller.select_overlay(hit_overlays[0].id, scroll_to_row=True)
                        ev.accept()
                        return
                elif mode == 'OVERLAY' and getattr(self.ui_controller, 'selected_overlay_id', None) is not None:
                    self.ui_controller.select_overlay(None, scroll_to_row=False)

            if mode in ['TIME', 'FREQ', 'MAG', 'Y', 'FILTER', 'TIME_ENDLESS', 'FREQ_ENDLESS', 'MAG_ENDLESS', 'STATS']:
                self.ui_controller.place_marker(ev.scenePos(), drag_mode=False, source_vb=self)
            elif mode == 'OVERLAY':
                # Single click → place a default overlay shape at this position
                pos = self.mapSceneToView(ev.scenePos())
                self.ui_controller.place_overlay_by_click(pos)
            ev.accept()
        elif ev.button() == Qt.MouseButton.RightButton:
            self.raise_custom_menu(ev)
            ev.accept()
        else:
            super().mouseClickEvent(ev)

    def raise_custom_menu(self, ev):
        parent_w = self.ui_controller if isinstance(self.ui_controller, QtWidgets.QWidget) else None
        menu = QtWidgets.QMenu(parent_w)
        is_spec = getattr(self.ui_controller, 'is_spectrogram', False)

        # ── Overlay-specific context actions when right-clicking an overlay ──
        if is_spec and hasattr(self.ui_controller, 'find_overlays_at_view_pos'):
            try:
                view_pos = self.mapSceneToView(ev.scenePos())
                hit_overlays = self.ui_controller.find_overlays_at_view_pos(view_pos, view_box=self)
            except Exception:
                hit_overlays = []

            if hit_overlays:
                top_ov = hit_overlays[0]
                tag_preview = f" '{top_ov.display_str}'" if top_ov.display_str else f" ({top_ov.shape.value})"
                tag_menu = tag_preview.replace("&", "&&")

                inspect_act = menu.addAction(f"Inspect Overlay{tag_menu} && Metadata…")
                inspect_act.triggered.connect(
                    lambda _c=False, o=top_ov: self.ui_controller.inspect_overlay(o)
                )

                from iqview.utils.orbit_bridge import overlay_has_bits
                if overlay_has_bits(top_ov) and hasattr(self.ui_controller, 'open_overlay_in_orbit'):
                    orbit_act = menu.addAction(f"Open in OrBit{tag_menu}")
                    orbit_act.triggered.connect(
                        lambda _c=False, o=top_ov: self.ui_controller.open_overlay_in_orbit(o)
                    )

                if top_ov.duration > 0 and hasattr(self.ui_controller, 'analyze_overlay_in_tab'):
                    an_menu = menu.addMenu(f"Analyze Overlay{tag_menu} in…")
                    for lbl, mode_k in [
                        ("Time Domain (DDC Baseband)", "time"),
                        ("Frequency Domain (DDC Baseband)", "freq"),
                        ("Eye Diagram", "eye"),
                        ("Scatter Plot / Constellation", "constellation"),
                    ]:
                        act_an = an_menu.addAction(lbl)
                        act_an.triggered.connect(
                            lambda _c=False, o=top_ov, m=mode_k: self.ui_controller.analyze_overlay_in_tab(o, m)
                        )

                if top_ov.hover_str or top_ov.metadata:
                    copy_act = menu.addAction("Copy Overlay Text / Bits")
                    def _copy_ov_text(_c=False, o=top_ov):
                        import json
                        cb = QtWidgets.QApplication.clipboard()
                        if cb is None:
                            return
                        meta = o.metadata if isinstance(o.metadata, dict) else {}
                        if "bits" in meta and meta["bits"] is not None:
                            cb.setText(_format_overlay_bits_for_clipboard(meta["bits"]))
                        elif o.hover_str:
                            cb.setText(o.hover_str)
                        else:
                            cb.setText(json.dumps(meta, indent=2, default=str))
                    copy_act.triggered.connect(_copy_ov_text)

                if hasattr(self.ui_controller, 'marker_panel') and hasattr(self.ui_controller.marker_panel, '_on_overlay_edit'):
                    edit_act = menu.addAction("Edit Overlay Style / Geometry…")
                    edit_act.triggered.connect(
                        lambda _c=False, oid=top_ov.id: self.ui_controller.marker_panel._on_overlay_edit(oid)
                    )

                del_act = menu.addAction("Delete Overlay")
                del_act.triggered.connect(
                    lambda _c=False, oid=top_ov.id: self.ui_controller.remove_overlay(oid, _record_undo=True)
                )

                if len(hit_overlays) > 1:
                    other_menu = menu.addMenu(f"Other Overlapping Overlays ({len(hit_overlays) - 1})…")
                    for ov_other in hit_overlays[1:]:
                        other_lbl = ov_other.display_str or f"{ov_other.shape.value} ({ov_other.t_start:.4f}s)"
                        act_o = other_menu.addAction(f"Inspect {other_lbl}")
                        act_o.triggered.connect(
                            lambda _c=False, o=ov_other: self.ui_controller.inspect_overlay(o)
                        )

                menu.addSeparator()
        
        view_all_act = menu.addAction("View All")
        view_all_act.triggered.connect(self.ui_controller.reset_zoom)
        
        is_freq_popup = (
            getattr(self.ui_controller, 'primary_mode', None) == 'FREQ'
            or type(self.ui_controller).__name__ == 'FrequencyDomainView'
            or getattr(self.ui_controller, '_active_primary_mode', None) == 'FREQ'
        )
        if is_spec:
            uz_time = menu.addAction("Unzoom Time")
            uz_freq = menu.addAction("Unzoom Freq")
            is_wf = bool(
                hasattr(self.ui_controller, 'spectrogram_view')
                and getattr(self.ui_controller.spectrogram_view, 'is_waterfall', False)
            )
            if is_wf:
                # In Waterfall mode, Y = Time and X = Freq
                uz_time.triggered.connect(self.ui_controller.reset_zoom_y)
                uz_freq.triggered.connect(self.ui_controller.reset_zoom_x)
            else:
                uz_time.triggered.connect(self.ui_controller.reset_zoom_x)
                uz_freq.triggered.connect(self.ui_controller.reset_zoom_y)
        elif is_freq_popup:
            uz_x = menu.addAction("Unzoom Freq")
            uz_y = menu.addAction("Unzoom Magnitude")
            uz_x.triggered.connect(self.ui_controller.reset_zoom_x)
            uz_y.triggered.connect(self.ui_controller.reset_zoom_y)
        else:
            uz_x = menu.addAction("Unzoom Time")
            uz_y = menu.addAction("Unzoom Amplitude")
            uz_x.triggered.connect(self.ui_controller.reset_zoom_x)
            uz_y.triggered.connect(self.ui_controller.reset_zoom_y)
        
        clear_markers_act = menu.addAction("Clear All Markers")
        clear_markers_act.triggered.connect(self.ui_controller.clear_all_markers)
        
        menu.addSeparator()
        
        if is_spec:
            td_popup_act = menu.addAction("Time Domain Popup")
            td_popup_act.triggered.connect(self.ui_controller.open_time_domain_tab)
            
            fd_popup_act = menu.addAction("Frequency Domain Popup")
            fd_popup_act.triggered.connect(self.ui_controller.open_frequency_domain_tab)

            ed_popup_act = menu.addAction("Eye Diagram Popup")
            ed_popup_act.triggered.connect(self.ui_controller.open_eye_diagram_tab)

            cd_popup_act = menu.addAction("Scatter Plot Popup")
            cd_popup_act.triggered.connect(self.ui_controller.open_constellation_tab)

        # Add Dock Back if detached
        # To avoid circular imports, check if the window class name is DetachedViewWindow
        if self.ui_controller.window().__class__.__name__ == "DetachedViewWindow":
            menu.addSeparator()
            dock_act = menu.addAction("Dock back")
            dock_act.triggered.connect(self.ui_controller.window().dock_back)

        fit_act = menu.addAction("Fit to Screen")
        # Handle 'Y' mode for TimeDomainView or 'FREQ' for Spectrogram/Frequency Popup
        if is_spec:
            is_freq = (getattr(self.ui_controller, 'interaction_mode', 'TIME') in ['FREQ', 'FREQ_ENDLESS', 'MAG', 'Y'])
            active_markers = getattr(self.ui_controller, 'markers_freq_endless', []) if getattr(self.ui_controller, 'interaction_mode', '') == 'FREQ_ENDLESS' else \
                             getattr(self.ui_controller, 'markers_freq', []) if is_freq else \
                             getattr(self.ui_controller, 'markers_time_endless', []) if getattr(self.ui_controller, 'interaction_mode', '') == 'TIME_ENDLESS' else \
                             getattr(self.ui_controller, 'markers_time', [])
        else:
            # Popup View (Time or Frequency)
            mode = getattr(self.ui_controller, 'interaction_mode', 'FREQ' if is_freq_popup else 'TIME')
            if mode in ['ZOOM', 'MOVE', 'STATS']:
                mp = getattr(self.ui_controller, 'marker_panel', None)
                mode = getattr(mp, 'last_marker_mode', 'FREQ' if is_freq_popup else 'TIME') if mp else ('FREQ' if is_freq_popup else 'TIME')
            if mode in ['MAG', 'Y', 'MAG_ENDLESS']:
                y_label = getattr(self.ui_controller, 'y_label_text', '')
                if 'ENDLESS' in mode:
                    active_markers = getattr(self.ui_controller, 'markers_y_endless_dict', {}).get(y_label, [])
                else:
                    active_markers = getattr(self.ui_controller, 'markers_y_dict', {}).get(y_label, [])
            elif mode == 'FILTER':
                active_markers = getattr(self.ui_controller, 'filter_bounds', [])
            elif mode in ['FREQ', 'FREQ_ENDLESS'] or is_freq_popup:
                active_markers = getattr(self.ui_controller, 'markers_freq_endless', []) if 'ENDLESS' in mode else \
                                 getattr(self.ui_controller, 'markers_freq', [])
            else:
                active_markers = getattr(self.ui_controller, 'markers_time_endless', []) if 'ENDLESS' in mode else \
                                 getattr(self.ui_controller, 'markers_time', [])
                
        fit_act.setEnabled(len(active_markers) >= 2)
        fit_act.triggered.connect(self.ui_controller.fit_to_markers)
        
        if is_spec:
            menu.addSeparator()
            # Time Grid Submenu
            grid_time_menu = menu.addMenu("Time Grid")
            markers_time = getattr(self.ui_controller, 'markers_time', [])
            grid_time_menu.setEnabled(len(markers_time) == 2)
            
            grid_time_enable_act = grid_time_menu.addAction("Enabled")
            grid_time_enable_act.setCheckable(True)
            grid_time_enable_act.setChecked(getattr(self.ui_controller, 'grid_time_enabled', False))
            grid_time_enable_act.triggered.connect(lambda checked: self.ui_controller.toggle_grid('TIME', checked))
            
            grid_time_track_act = grid_time_menu.addAction("Tracking")
            grid_time_track_act.setCheckable(True)
            grid_time_track_act.setChecked(self.ui_controller.grid_time_tracking)
            grid_time_track_act.triggered.connect(lambda checked: self.ui_controller.toggle_tracking('TIME', checked))
            
            # Freq Grid Submenu
            grid_freq_menu = menu.addMenu("Frequency Grid")
            grid_freq_menu.setEnabled(len(self.ui_controller.markers_freq) == 2)
            
            grid_freq_enable_act = grid_freq_menu.addAction("Enabled")
            grid_freq_enable_act.setCheckable(True)
            grid_freq_enable_act.setChecked(self.ui_controller.grid_freq_enabled)
            grid_freq_enable_act.triggered.connect(lambda checked: self.ui_controller.toggle_grid('FREQ', checked))
            
            grid_freq_track_act = grid_freq_menu.addAction("Tracking")
            grid_freq_track_act.setCheckable(True)
            grid_freq_track_act.setChecked(self.ui_controller.grid_freq_tracking)
            grid_freq_track_act.triggered.connect(lambda checked: self.ui_controller.toggle_tracking('FREQ', checked))
        else:
            menu.addSeparator()
            
            # Main Axis Grid Submenu (Time or Frequency) — determined by controller type, not transient mode
            main_axis_name = "Frequency" if is_freq_popup else "Time"
            grid_main_menu = menu.addMenu(f"{main_axis_name} Grid")
            main_markers = getattr(self.ui_controller, 'markers_freq', []) if is_freq_popup else \
                           getattr(self.ui_controller, 'markers_time', [])
            grid_main_menu.setEnabled(len(main_markers) == 2)
            
            grid_main_enable_act = grid_main_menu.addAction("Enabled")
            grid_main_enable_act.setCheckable(True)
            main_grid_enabled = getattr(self.ui_controller, 'grid_freq_enabled', False) if is_freq_popup else \
                                getattr(self.ui_controller, 'grid_time_enabled', False)
            grid_main_enable_act.setChecked(main_grid_enabled)
            grid_main_enable_act.triggered.connect(lambda checked: self.ui_controller.toggle_grid('FREQ' if is_freq_popup else 'TIME', checked))
            
            grid_main_track_act = grid_main_menu.addAction("Tracking")
            grid_main_track_act.setCheckable(True)
            main_grid_tracking = getattr(self.ui_controller, 'grid_freq_tracking', False) if is_freq_popup else \
                                 getattr(self.ui_controller, 'grid_time_tracking', False)
            grid_main_track_act.setChecked(main_grid_tracking)
            grid_main_track_act.triggered.connect(lambda checked: self.ui_controller.toggle_tracking('FREQ' if is_freq_popup else 'TIME', checked))
            
            # Magnitude/Y Grid Submenu
            grid_mag_menu = menu.addMenu("Magnitude Grid")
            markers_y_dict = getattr(self.ui_controller, 'markers_y_dict', {})
            y_label = getattr(self.ui_controller, 'y_label_text', '')
            active_y_markers = markers_y_dict.get(y_label, [])
            grid_mag_menu.setEnabled(len(active_y_markers) == 2)
            
            grid_mag_enable_act = grid_mag_menu.addAction("Enabled")
            grid_mag_enable_act.setCheckable(True)
            grid_mag_enable_act.setChecked(getattr(self.ui_controller, 'grid_mag_enabled', False))
            grid_mag_enable_act.triggered.connect(lambda checked: self.ui_controller.toggle_grid('MAG', checked))
            
            grid_mag_track_act = grid_mag_menu.addAction("Tracking")
            grid_mag_track_act.setCheckable(True)
            grid_mag_track_act.setChecked(getattr(self.ui_controller, 'grid_mag_tracking', False))
            grid_mag_track_act.triggered.connect(lambda checked: self.ui_controller.toggle_tracking('MAG', checked))
        
        menu.addSeparator()
        
        export_act = menu.addAction("Export...")
        def open_export():
            try:
                import weakref
                from .export_dialog import ExportDialog
                parent_w = self.ui_controller if isinstance(self.ui_controller, QtWidgets.QWidget) else None
                dlg = ExportDialog(self.ui_controller, parent=parent_w)
                self.export_dialog = dlg
                dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
                vb_ref = weakref.ref(self)
                def _clear_export(_o=None, _ref=vb_ref):
                    vb = _ref()
                    if vb is not None:
                        vb.export_dialog = None
                dlg.destroyed.connect(_clear_export)
                dlg.show()
            except Exception as e:
                from PyQt6.QtWidgets import QMessageBox
                QMessageBox.warning(self.ui_controller, "Export Unavailable", 
                                  f"The custom Export Dialog could not be loaded.\n\nError: {str(e)}")
        export_act.triggered.connect(open_export)
        
        menu.exec(ev.screenPos().toPoint())


def _max_downsample_axis(arr: np.ndarray, factor: int, axis: int, has_nans: bool) -> np.ndarray:
    """Peak-preserving (max-hold) block downsampling along a single array axis."""
    if factor <= 1:
        return arr
    n_pts = int(arr.shape[axis] // factor)
    if n_pts <= 0:
        return arr
    sl = [slice(None)] * arr.ndim
    sl[axis] = slice(0, n_pts * factor)
    trimmed = arr[tuple(sl)]
    shape = list(trimmed.shape)
    shape[axis] = n_pts
    shape.insert(axis + 1, factor)
    reshaped = trimmed.reshape(tuple(shape))
    if has_nans:
        return np.nanmax(reshaped, axis=axis + 1)
    return reshaped.max(axis=axis + 1)


class PeakImageItem(pg.ImageItem):
    """pg.ImageItem subclass using peak-preserving (max-hold) auto-downsampling.

    pyqtgraph's default ``autoDownsample=True`` averages adjacent pixels in dB
    space, which washes narrowband tones and short RF pulses into the noise
    floor when zoomed out. Max-hold downsampling preserves peak signal energy
    across zoomed-out spectrogram overviews without altering the underlying
    ``self.image`` array.
    """

    def render(self):
        if self.image is None or self.image.size == 0 or not self.autoDownsample:
            super().render()
            return

        xds, yds = self._computeDownsampleFactors()
        if xds is None:
            return
        if xds <= 1 and yds <= 1:
            super().render()
            return

        orig_image = self.image
        orig_nans = self._imageHasNans
        if orig_nans is None:
            has_nans = bool(orig_image.dtype.kind == 'f' and np.isnan(orig_image.min()))
        else:
            has_nans = bool(orig_nans)

        axes = (1, 0) if self.axisOrder == 'row-major' else (0, 1)
        ds = _max_downsample_axis(orig_image, int(xds), axes[0], has_nans)
        ds = _max_downsample_axis(ds, int(yds), axes[1], has_nans)
        if ds.size == 0:
            return

        self.image = ds
        self.autoDownsample = False
        self._imageHasNans = has_nans
        try:
            super().render()
        finally:
            self.image = orig_image
            self.autoDownsample = True
            self._imageHasNans = orig_nans
            self._lastDownsample = (xds, yds)


_MONOCHROME_SVG_PATHS = {
    "gear": (
        '<path d="M6.81 3.04L6.92 1.18L9.08 1.18L9.19 3.04A5.1 5.1 0 0 1 10.66 3.65'
        'L12.06 2.42L13.58 3.94L12.35 5.34A5.1 5.1 0 0 1 12.96 6.81'
        'L14.82 6.92L14.82 9.08L12.96 9.19A5.1 5.1 0 0 1 12.35 10.66'
        'L13.58 12.06L12.06 13.58L10.66 12.35A5.1 5.1 0 0 1 9.19 12.96'
        'L9.08 14.82L6.92 14.82L6.81 12.96A5.1 5.1 0 0 1 5.34 12.35'
        'L3.94 13.58L2.42 12.06L3.65 10.66A5.1 5.1 0 0 1 3.04 9.19'
        'L1.18 9.08L1.18 6.92L3.04 6.81A5.1 5.1 0 0 1 3.65 5.34'
        'L2.42 3.94L3.94 2.42L5.34 3.65A5.1 5.1 0 0 1 6.81 3.04Z'
        'M8 5.4A2.6 2.6 0 1 0 8 10.6A2.6 2.6 0 1 0 8 5.4Z" '
        'fill="{c}" fill-rule="evenodd"/>'
    ),
    "logs": (
        '<rect x="2.5" y="2" width="11" height="12" rx="1.5" fill="none" stroke="{c}" stroke-width="1.4"/>'
        '<path d="M5 5.5h6M5 8h6M5 10.5h4" stroke="{c}" stroke-width="1.3" stroke-linecap="round"/>'
    ),
    "eye": (
        '<path d="M1.5 8s2.5-4.2 6.5-4.2S14.5 8 14.5 8s-2.5 4.2-6.5 4.2S1.5 8 1.5 8z" '
        'fill="none" stroke="{c}" stroke-width="1.4"/>'
        '<circle cx="8" cy="8" r="2" fill="{c}"/>'
    ),
    "eye_off": (
        '<path d="M2 2l12 12" stroke="{c}" stroke-width="1.5" stroke-linecap="round"/>'
        '<path d="M5.2 4.3A7 7 0 0 1 8 3.8c4 0 6.5 4.2 6.5 4.2a11 11 0 0 1-2.2 2.7'
        'M10.8 11.7A7 7 0 0 1 8 12.2c-4 0-6.5-4.2-6.5-4.2a11 11 0 0 1 2.2-2.7" '
        'fill="none" stroke="{c}" stroke-width="1.4" stroke-linecap="round"/>'
    ),
    "trash": (
        '<path d="M2.5 4.5h11M6 4.5V3h4v1.5M4.5 4.5l.6 8.5h5.8l.6-8.5" '
        'fill="none" stroke="{c}" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>'
    ),
    "swap": (
        '<path d="M3 5.5h10M10.5 3L13 5.5L10.5 8M13 10.5H3M5.5 8L3 10.5L5.5 13" '
        'fill="none" stroke="{c}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>'
    ),
    "reset": (
        '<path d="M4.45 5.05A4.9 4.9 0 1 1 3.96 10.65" fill="none" stroke="{c}" '
        'stroke-width="1.65" stroke-linecap="round"/>'
        '<path d="M3.1 6.3L6.8 5.4L3.6 2.6Z" fill="{c}" stroke="{c}" '
        'stroke-width="0.4" stroke-linejoin="round"/>'
    ),
    "star": (
        '<path d="M8.0 1.9L9.62 6.08L14.09 6.32L10.62 9.15L11.76 13.48'
        'L8.0 11.05L4.24 13.48L5.38 9.15L1.91 6.32L6.38 6.08Z" '
        'fill="{c}" stroke="{c}" stroke-width="0.6" stroke-linejoin="round"/>'
    ),
    "star_outline": (
        '<path d="M8.0 1.9L9.62 6.08L14.09 6.32L10.62 9.15L11.76 13.48'
        'L8.0 11.05L4.24 13.48L5.38 9.15L1.91 6.32L6.38 6.08Z" '
        'fill="none" stroke="{c}" stroke-width="1.35" stroke-linejoin="round"/>'
    ),
    "lock": (
        '<path d="M4.6 6.8h6.8a1.4 1.4 0 0 1 1.4 1.4v4.6a1.4 1.4 0 0 1-1.4 1.4H4.6'
        'a1.4 1.4 0 0 1-1.4-1.4V8.2a1.4 1.4 0 0 1 1.4-1.4Z'
        'M8 9.2a1.25 1.25 0 1 0 0 2.5a1.25 1.25 0 1 0 0-2.5Z" '
        'fill="{c}" fill-rule="evenodd"/>'
        '<path d="M5.3 7V5a2.7 2.7 0 0 1 5.4 0v2" '
        'fill="none" stroke="{c}" stroke-width="1.6" stroke-linecap="round"/>'
    ),
    "unlock": (
        '<path d="M4.6 6.8h6.8a1.4 1.4 0 0 1 1.4 1.4v4.6a1.4 1.4 0 0 1-1.4 1.4H4.6'
        'a1.4 1.4 0 0 1-1.4-1.4V8.2a1.4 1.4 0 0 1 1.4-1.4Z'
        'M8 9.2a1.25 1.25 0 1 0 0 2.5a1.25 1.25 0 1 0 0-2.5Z" '
        'fill="{c}" fill-rule="evenodd"/>'
        '<path d="M5.3 7V4.8a2.7 2.7 0 0 1 5.1-1.1" '
        'fill="none" stroke="{c}" stroke-width="1.6" stroke-linecap="round"/>'
    ),
    "edit": (
        '<path d="M11.5 2.0l2.5 2.5-1.3 1.3-2.5-2.5L11.5 2.0z'
        'M9.4 4.1l2.5 2.5-6.4 6.4-3.1.6.6-3.1 6.4-6.4z" fill="{c}"/>'
    ),
    "docs": (
        '<circle cx="8" cy="8" r="6" fill="none" stroke="{c}" stroke-width="1.4"/>'
        '<path d="M8 7.3v3.5" stroke="{c}" stroke-width="1.6" stroke-linecap="round"/>'
        '<circle cx="8" cy="4.9" r="0.9" fill="{c}"/>'
    ),
    "play": (
        '<path d="M4.6 3.1L12.6 8L4.6 12.9Z" '
        'fill="{c}" stroke="{c}" stroke-width="1.2" stroke-linejoin="round"/>'
    ),
    "inspect": (
        '<path d="M3 2.5h6.5a1 1 0 0 1 1 1v2.2M3 2.5a1 1 0 0 0-1 1v9a1 1 0 0 0 1 1h4.2" '
        'fill="none" stroke="{c}" stroke-width="1.35" stroke-linecap="round"/>'
        '<path d="M4.5 5.5h3.5M4.5 8h2.2" stroke="{c}" stroke-width="1.25" stroke-linecap="round"/>'
        '<circle cx="10.6" cy="10.4" r="2.7" fill="none" stroke="{c}" stroke-width="1.35"/>'
        '<path d="M12.6 12.4L14.2 14.0" stroke="{c}" stroke-width="1.6" stroke-linecap="round"/>'
    ),
    "check": (
        '<path d="M3.0 8.4L6.4 11.8L13.0 4.6" '
        'fill="none" stroke="{c}" stroke-width="2.0" stroke-linecap="round" stroke-linejoin="round"/>'
    ),
    "dock_back": (
        '<path d="M6.2 3.2L3.0 6.2L6.2 9.2" '
        'fill="none" stroke="{c}" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"/>'
        '<path d="M3.4 6.2H9.6A3.2 3.2 0 0 1 9.6 12.6H6.2" '
        'fill="none" stroke="{c}" stroke-width="1.65" stroke-linecap="round"/>'
    ),
    "add_overlay": (
        '<path d="M2.2 4.0a1.6 1.6 0 0 1 1.6-1.6h7.4a1.6 1.6 0 0 1 1.6 1.6v3.1" '
        'fill="none" stroke="{c}" stroke-width="1.45" stroke-linecap="round"/>'
        '<path d="M2.2 4.0v6.8a1.6 1.6 0 0 0 1.6 1.6h3.4" '
        'fill="none" stroke="{c}" stroke-width="1.45" stroke-linecap="round"/>'
        '<path d="M11.4 8.4v5.4M8.7 11.1h5.4" '
        'stroke="{c}" stroke-width="1.75" stroke-linecap="round"/>'
    ),
    "clear_all": (
        '<path d="M13.2 2.2L8.3 7.1" stroke="{c}" stroke-width="1.65" stroke-linecap="round"/>'
        '<path d="M6.5 5.6L10.4 9.5L6.8 13.8L2.2 11.2Z" '
        'fill="{c}" fill-opacity="0.18" stroke="{c}" stroke-width="1.35" stroke-linejoin="round"/>'
        '<path d="M5.1 10.6L3.8 12.1M7.0 11.8L5.8 13.2" '
        'stroke="{c}" stroke-width="1.3" stroke-linecap="round"/>'
    ),
    "plugin_studio": (
        '<path d="M5.6 2.5a1.5 1.5 0 0 1 3 0h2.9a1 1 0 0 1 1 1v2.9a1.5 1.5 0 0 1 0 3v2.9'
        'a1 1 0 0 1-1 1H3.5a1 1 0 0 1-1-1V9.4a1.5 1.5 0 0 0 0-3V3.5a1 1 0 0 1 1-1h2.1z" '
        'fill="{c}" fill-opacity="0.12" stroke="{c}" stroke-width="1.35" stroke-linejoin="round"/>'
    ),
    "load_plugin": (
        '<path d="M8.0 10.2V2.4M5.2 5.2L8.0 2.4l2.8 2.8" '
        'fill="none" stroke="{c}" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round"/>'
        '<path d="M2.4 9.6v2.6a1.4 1.4 0 0 0 1.4 1.4h8.4a1.4 1.4 0 0 0 1.4-1.4V9.6" '
        'fill="none" stroke="{c}" stroke-width="1.45" stroke-linecap="round" stroke-linejoin="round"/>'
    ),
}


def make_monochrome_svg_icon(name: str, color: str, size: int = 14) -> QtGui.QIcon:
    """Render a crisp, theme-colored monochrome SVG vector icon as a QIcon."""
    body = _MONOCHROME_SVG_PATHS.get(name)
    if not body:
        return QtGui.QIcon()
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
        f'viewBox="0 0 16 16">{body.format(c=color)}</svg>'
    ).encode("utf-8")
    pm = QtGui.QPixmap()
    if pm.loadFromData(svg, "SVG"):
        return QtGui.QIcon(pm)
    return QtGui.QIcon()


def make_orbit_svg_icon(theme: str = "Dark", size: int = 14) -> QtGui.QIcon:
    """Render a simplified 16x16 vector icon of the OrBit app logo as a QIcon."""
    if theme == "Light":
        pillar, ring, rear, sat = "#1d4ed8", "#0284c7", "#0284c7", "#0ea5e9"
    else:
        pillar, ring, rear, sat = "#0284c7", "#38bdf8", "#0284c7", "#00f2fe"
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 16 16">'
        f'<g transform="translate(8,8) rotate(-26)">'
        f'<path d="M-6.2 0A6.2 2.4 0 0 1 6.2 0" fill="none" stroke="{rear}" '
        f'stroke-width="1.1" stroke-opacity="0.55" stroke-linecap="round"/></g>'
        f'<rect x="6.5" y="2.0" width="3.0" height="12.0" rx="1.5" fill="{pillar}"/>'
        f'<g transform="translate(8,8) rotate(-26)">'
        f'<path d="M6.2 0A6.2 2.4 0 0 1 -6.2 0" fill="none" stroke="{ring}" '
        f'stroke-width="1.45" stroke-linecap="round"/></g>'
        f'<circle cx="4.0" cy="9.8" r="1.5" fill="{sat}"/>'
        f'</svg>'
    ).encode("utf-8")
    pm = QtGui.QPixmap()
    if pm.loadFromData(svg, "SVG"):
        return QtGui.QIcon(pm)
    return QtGui.QIcon()
