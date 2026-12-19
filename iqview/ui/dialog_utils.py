"""iqview/ui/dialog_utils.py

Shared compact sizing, anti-clipping, and resizable sub-pane utilities for all
IQView popup dialogs.
"""

from __future__ import annotations

from typing import Iterable, Optional, Sequence, Tuple

from PyQt6.QtCore import QEvent, QObject, QRect, QSize, Qt
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QWidget,
)

from .themes import get_compact_dialog_stylesheet


_COMPACT_SENTINEL = "/* iqview-compact-dialog */"


class _SelectableMessageBoxFilter(QObject):
    """Application-wide event filter making every QMessageBox message selectable/copyable."""

    _SELECTABLE_FLAGS = (
        Qt.TextInteractionFlag.TextSelectableByMouse
        | Qt.TextInteractionFlag.TextSelectableByKeyboard
    )

    def eventFilter(self, obj, event):
        if isinstance(obj, QMessageBox) and event.type() in (
            QEvent.Type.Show,
            QEvent.Type.Polish,
        ):
            obj.setTextInteractionFlags(obj.textInteractionFlags() | self._SELECTABLE_FLAGS)
            for lbl in obj.findChildren(QLabel):
                if lbl.objectName() != "qt_msgboxex_icon_label":
                    lbl.setTextInteractionFlags(
                        lbl.textInteractionFlags() | self._SELECTABLE_FLAGS
                    )
        return False


def install_selectable_message_boxes(app: Optional[QApplication] = None) -> None:
    """Install the idempotent filter enabling text selection & copy on all QMessageBox popups."""
    target = app or QApplication.instance()
    if target is None:
        return
    if getattr(target, "_iqview_selectable_msgbox_filter", None) is not None:
        return
    flt = _SelectableMessageBoxFilter(target)
    target.installEventFilter(flt)
    target._iqview_selectable_msgbox_filter = flt


def apply_compact_dialog_density(dialog: QDialog) -> None:
    """
    Append compact tool-window density CSS (font-size 11px, tight padding) to
    *dialog* once, without disturbing its theme colors.
    """
    existing = dialog.styleSheet() or ""
    if _COMPACT_SENTINEL not in existing:
        dialog.setStyleSheet(existing + "\n" + get_compact_dialog_stylesheet())


def enable_resizable_dialog(
    dialog: QDialog,
    *,
    allow_minimize: bool = False,
    allow_maximize: bool = True,
) -> None:
    """
    Configure standard window flags and a bottom-right size grip so popup
    dialogs can be resized and maximized cleanly on all platforms.
    """
    flags = (
        Qt.WindowType.Dialog
        | Qt.WindowType.CustomizeWindowHint
        | Qt.WindowType.WindowTitleHint
        | Qt.WindowType.WindowSystemMenuHint
        | Qt.WindowType.WindowCloseButtonHint
    )
    if allow_maximize:
        flags |= Qt.WindowType.WindowMaximizeButtonHint
    if allow_minimize:
        flags |= Qt.WindowType.WindowMinimizeButtonHint
    dialog.setWindowFlags(flags)
    dialog.setSizeGripEnabled(True)


def configure_splitter(
    splitter: QSplitter,
    sizes: Optional[Sequence[int]] = None,
    *,
    stretch_factors: Optional[Sequence[int]] = None,
    handle_width: int = 6,
    collapsible: bool = False,
) -> QSplitter:
    """
    Apply consistent ergonomics to a ``QSplitter`` so every sub-window inside
    a popup has a grabbable divider and cannot accidentally collapse to 0 px.
    """
    splitter.setChildrenCollapsible(collapsible)
    splitter.setHandleWidth(handle_width)
    splitter.setOpaqueResize(True)

    if stretch_factors:
        for idx, factor in enumerate(stretch_factors):
            if idx < splitter.count():
                splitter.setStretchFactor(idx, int(factor))

    if sizes:
        splitter.setSizes([int(s) for s in sizes])

    return splitter


def ensure_button_fits(
    btn: QPushButton,
    *,
    alt_texts: Iterable[str] = (),
    extra_horizontal_px: int = 16,
    extra_vertical_px: int = 6,
) -> None:
    """
    Guarantee a text ``QPushButton`` never clips its label (or alternate state
    labels such as ``'✓ Copied'`` / ``'★ Favorited'``), while staying compact.

    Skips pure icon/color-swatch buttons (empty text or ``is_reset`` property).
    """
    if btn.property("is_reset"):
        return
    if type(btn).__name__ == "ColorButton":
        return

    texts = [t for t in [btn.text(), *alt_texts] if t]
    if not texts:
        return

    btn.ensurePolished()
    fm = btn.fontMetrics()

    def _display_text(raw: str) -> str:
        return raw.replace("&&", "\x00").replace("&", "").replace("\x00", "&")

    max_text_w = max(fm.horizontalAdvance(_display_text(t)) for t in texts)
    icon_w = (btn.iconSize().width() + 4) if not btn.icon().isNull() else 0
    needed_w = max_text_w + icon_w + extra_horizontal_px
    needed_h = max(22, fm.height() + extra_vertical_px)

    if btn.maximumWidth() < needed_w:
        btn.setMaximumWidth(16777215)
    if btn.maximumHeight() < needed_h:
        btn.setMaximumHeight(16777215)

    btn.setMinimumWidth(max(btn.minimumWidth(), needed_w))
    btn.setMinimumHeight(max(btn.minimumHeight(), needed_h))

    sp = btn.sizePolicy()
    if sp.horizontalPolicy() in (
        QSizePolicy.Policy.Ignored,
        QSizePolicy.Policy.Maximum,
    ):
        btn.setSizePolicy(QSizePolicy.Policy.Minimum, sp.verticalPolicy())


def ensure_all_buttons_fit(root: QWidget) -> None:
    """Walk *root* and ensure every text ``QPushButton`` and ``QComboBox`` fits cleanly."""
    for btn in root.findChildren(QPushButton):
        ensure_button_fits(btn)

    for cb in root.findChildren(QComboBox):
        cb.ensurePolished()
        if cb.sizeAdjustPolicy() != QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon:
            cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        fm = cb.fontMetrics()
        min_h = max(22, fm.height() + 6)
        if cb.maximumHeight() < min_h:
            cb.setMaximumHeight(16777215)
        cb.setMinimumHeight(max(cb.minimumHeight(), min_h))


def _available_screen_rect(widget: QWidget) -> QRect:
    screen = None
    if not widget.isVisible() and widget.parentWidget() is not None:
        screen = widget.parentWidget().screen()
    if screen is None:
        screen = widget.screen()
    if screen is None and widget.parentWidget() is not None:
        screen = widget.parentWidget().screen()
    if screen is None:
        screen = QApplication.primaryScreen()
    if screen is not None:
        return screen.availableGeometry()
    return QRect(0, 0, 1440, 900)


def _activate_widget_layout(widget: QWidget) -> None:
    """Safely activate *widget*'s Qt layout even if a subclass shadows ``.layout``."""
    lay = QWidget.layout(widget)
    if lay is not None:
        lay.activate()


def _measure_container_hint(dialog: QDialog) -> Tuple[QSize, QSize]:
    """
    Compute ``(sizeHint, minimumSizeHint)`` of *dialog* across every page of
    any child ``QTabWidget`` or ``QStackedWidget`` without adding bloated
    padding, ensuring zero clipping when switching tabs.
    """
    _activate_widget_layout(dialog)

    hint = dialog.sizeHint()
    min_hint = dialog.minimumSizeHint()

    max_w = hint.width()
    max_h = hint.height()
    min_w = min_hint.width()
    min_h = min_hint.height()

    for tab_w in dialog.findChildren(QTabWidget):
        tab_bar_w = tab_w.tabBar().sizeHint().width() + 20
        tab_bar_h = tab_w.tabBar().sizeHint().height() + 8
        min_w = max(min_w, tab_bar_w + 16)
        for i in range(tab_w.count()):
            page = tab_w.widget(i)
            if page is None:
                continue
            _activate_widget_layout(page)
            pm = page.minimumSizeHint()
            min_w = max(min_w, pm.width() + 20)
            min_h = max(min_h, pm.height() + tab_bar_h + 20)

    for stack_w in dialog.findChildren(QStackedWidget):
        for i in range(stack_w.count()):
            page = stack_w.widget(i)
            if page is None:
                continue
            _activate_widget_layout(page)
            pm = page.minimumSizeHint()
            min_w = max(min_w, pm.width() + 20)
            min_h = max(min_h, pm.height() + 20)

    return QSize(max_w, max_h), QSize(min_w, min_h)


def auto_fit_dialog(
    dialog: QDialog,
    *,
    preferred_size: Optional[Tuple[int, int]] = None,
    min_size: Optional[Tuple[int, int]] = None,
    compact: bool = True,
    max_screen_ratio: float = 0.90,
    min_screen_ratio: float = 0.84,
) -> QSize:
    """
    Apply compact dialog density, measure true button/layout minimums so
    nothing clips, and size *dialog* snugly to *preferred_size* (grown only if
    the layout's true minimum requires more room) clamped to screen bounds.
    """
    if compact:
        apply_compact_dialog_density(dialog)

    # Polish BEFORE measuring buttons so fontMetrics reflects the compact font
    dialog.ensurePolished()
    ensure_all_buttons_fit(dialog)

    hint, min_hint = _measure_container_hint(dialog)
    avail = _available_screen_rect(dialog)
    cap_w = max(420, int(avail.width() * max_screen_ratio))
    cap_h = max(300, int(avail.height() * max_screen_ratio))
    min_cap_w = max(360, int(avail.width() * min_screen_ratio))
    min_cap_h = max(260, int(avail.height() * min_screen_ratio))

    req_min_w = max(min_hint.width(), min_size[0] if min_size else 0)
    req_min_h = max(min_hint.height(), min_size[1] if min_size else 0)
    final_min_w = min(req_min_w, min_cap_w)
    final_min_h = min(req_min_h, min_cap_h)

    if preferred_size is not None:
        target_w = min(max(preferred_size[0], final_min_w), cap_w)
        target_h = min(max(preferred_size[1], final_min_h), cap_h)
    else:
        target_w = min(max(hint.width() + 10, final_min_w), cap_w)
        target_h = min(max(hint.height() + 10, final_min_h), cap_h)

    dialog.setMinimumSize(final_min_w, final_min_h)
    dialog.resize(target_w, target_h)
    return QSize(target_w, target_h)
