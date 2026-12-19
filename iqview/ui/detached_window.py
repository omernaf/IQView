from PyQt6.QtWidgets import QMainWindow, QWidget, QVBoxLayout, QToolBar
from PyQt6.QtCore import Qt, QEvent, QTimer, QSize
from PyQt6.QtGui import QAction
from iqview.ui.themes import get_main_stylesheet, get_palette
from iqview.ui.widgets import make_monochrome_svg_icon

class DetachedViewWindow(QMainWindow):
    """
    A standalone window that hosts a TimeDomainView or FrequencyDomainView.
    Includes a toolbar with a "Dock Back" button to return the view to the
    main window's tab bar.
    """
    def __init__(self, view, parent_window, initial_pos=None):
        # We set parent_window to None to make it a top-level window
        super().__init__(None)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._closing = False
        self.view = view
        self.parent_window = parent_window

        # Match the stylesheet targeting QWidget#central (remember original name for dock-back)
        self._orig_object_name = self.view.objectName()
        self.view.setObjectName("central")

        # Set central widget directly
        self.setCentralWidget(view)

        # Add the Dock Back toolbar
        self._setup_toolbar()

        # Apply current theme (toolbar included)
        self.refresh_theme()

        # Initial title from view
        self.update_title()

        self.resize(1020, 680)

        # Position BEFORE show() so the window appears exactly at the
        # drag-release point without any post-show jump.
        if initial_pos is not None:
            self.move(initial_pos)

        # Show child view and activate its layout BEFORE mapping the window so
        # detaching an inactive tab never flashes a blank window for 100 ms.
        if self.view:
            self.view.show()
            if self.view.layout():
                self.view.layout().activate()

        # Visibility and layout kick
        self.show()

        # Schedule a next-tick geometry sync once the window is mapped.
        QTimer.singleShot(0, self._force_refresh)

    def _setup_toolbar(self):
        """Add a slim toolbar with a Dock Back button at the top of the window."""
        self._toolbar = QToolBar("Detached Window Controls", self)
        self._toolbar.setObjectName("detached_toolbar")
        self._toolbar.setMovable(False)
        self._toolbar.setFloatable(False)
        self._toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._toolbar.setIconSize(QSize(14, 14))

        # Dock Back action
        self._dock_action = QAction("Dock Back", self)
        self._dock_action.setToolTip("Return this view to the main window's tab bar")
        self._dock_action.triggered.connect(self.dock_back)
        self._toolbar.addAction(self._dock_action)

        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, self._toolbar)

    def _force_refresh(self):
        """Force the view to re-layout and re-paint."""
        if getattr(self, '_closing', False) or self.view is None or not self.isVisible():
            return
        try:
            if self.view.parent() is not self:
                return
            if self.view.layout():
                self.view.layout().activate()
            self.view.update()
            self.view.show()
            self.view.raise_()
            self.refresh_theme()
        except RuntimeError:
            pass

    def refresh_theme(self):
        """Apply the global application theme to this window."""
        theme = "Light"
        if self.parent_window and hasattr(self.parent_window, 'settings_mgr'):
            theme = self.parent_window.settings_mgr.get("ui/theme", "Light")

        # Apply base stylesheet
        self.setStyleSheet(get_main_stylesheet(theme) + self._toolbar_stylesheet(theme))
        if hasattr(self, '_dock_action'):
            p = get_palette(theme)
            self._dock_action.setIcon(make_monochrome_svg_icon("dock_back", p.text_main, 14))

        # Also ensure the view refreshes its theme
        if hasattr(self.view, 'refresh_theme'):
            self.view.refresh_theme()

    def _toolbar_stylesheet(self, theme):
        """Return extra CSS for the Dock Back toolbar so it looks polished."""
        p = get_palette(theme)
        return f"""
            QToolBar#detached_toolbar {{
                background-color: {p.bg_sidebar};
                border-bottom: 1px solid {p.border};
                padding: 2px 4px;
                spacing: 4px;
            }}
            QToolBar#detached_toolbar QToolButton {{
                background-color: {p.bg_widget};
                color: {p.text_main};
                border: 1px solid {p.border};
                border-radius: 4px;
                padding: 2px 10px;
                font-size: 11px;
                font-weight: bold;
            }}
            QToolBar#detached_toolbar QToolButton:hover {{
                background-color: {p.accent_dim};
                border-color: {p.accent};
                color: {p.text_header};
            }}
            QToolBar#detached_toolbar QToolButton:pressed {{
                background-color: {p.accent};
                color: #ffffff;
            }}
        """

    def update_title(self):
        # We can dynamically determine a good title based on the view type or custom overlay title
        from .time_domain.view import TimeDomainView
        from .frequency_domain.view import FrequencyDomainView
        from .eye_diagram_dialog import EyeDiagramView
        from .constellation_dialog import ConstellationView

        custom_title = getattr(self.view, '_custom_tab_title', None)
        if custom_title:
            base = custom_title
        elif isinstance(self.view, TimeDomainView):
            base = "Time Domain"
        elif isinstance(self.view, FrequencyDomainView):
            base = "Freq Domain"
        elif isinstance(self.view, EyeDiagramView):
            base = "Eye Diagram"
        elif isinstance(self.view, ConstellationView):
            base = "Scatter Plot"
        else:
            base = "Detached View"

        self.setWindowTitle(f"IQView - {base}")

    def closeEvent(self, event):
        self._closing = True
        # The user wants "close completely" when the detached window is closed.
        if hasattr(self.parent_window, 'close_detached_view'):
            self.parent_window.close_detached_view(self)

        view = self.view
        self.view = None
        if view is not None:
            try:
                if view.parent() is self:
                    # Explicitly close pyqtgraph GraphicsView/ViewBox children so
                    # pg.ViewBox.AllViews releases references immediately.
                    import pyqtgraph as pg
                    for gv in view.findChildren(pg.GraphicsView):
                        try:
                            gv.close()
                        except Exception:
                            pass
                    view.close()
                    view.deleteLater()
            except RuntimeError:
                pass

        self.deleteLater()
        event.accept()

    def dock_back(self):
        """Request the main window to dock this view back."""
        if hasattr(self.parent_window, 'dock_view'):
            self.parent_window.dock_view(self.view)

    def changeEvent(self, event):
        from PyQt6.QtCore import QEvent
        if event.type() == QEvent.Type.WindowDeactivate:
            if self.view and hasattr(self.view, 'release_held_modifier_modes'):
                self.view.release_held_modifier_modes()
        super().changeEvent(event)

    def keyPressEvent(self, event):
        if not getattr(event, '_from_subview', False) and self.view and hasattr(self.view, 'keyPressEvent'):
            event._from_subview = True
            self.view.keyPressEvent(event)
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if not getattr(event, '_from_subview', False) and self.view and hasattr(self.view, 'keyReleaseEvent'):
            event._from_subview = True
            self.view.keyReleaseEvent(event)
            return
        super().keyReleaseEvent(event)
