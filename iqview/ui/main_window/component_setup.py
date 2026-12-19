import os
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QProgressBar,
                               QLabel, QTabBar, QTabWidget)
from PyQt6.QtCore import Qt, QTimer, QPoint
from PyQt6.QtGui import QAction, QKeySequence, QPainter, QPixmap
from ..marker_panel import MarkerPanel
from ..spectrogram_view import SpectrogramView
from ..side_panel import SidePanel
from ..widgets import TopBarSplitter


class DetachableTabBar(QTabBar):
    """
    A QTabBar subclass that supports:
      - Reordering tabs by dragging left/right (the Spectrogram tab is pinned at index 0)
      - Tearing a tab off by dragging it vertically, showing a ghost preview, then
        calling undock_tab() on the parent SpectrogramWindow on release.
    """

    # Vertical pixel threshold before switching to "undock" mode
    UNDOCK_Y_THRESHOLD = 28

    def __init__(self, parent=None):
        super().__init__(parent)
        self._drag_start_pos = None
        self._drag_tab_index = -1
        self._ghost_label = None
        self._is_dragging_out = False

        # Allow horizontal tab reordering
        self.setMovable(True)

        # Enforce the Spectrogram tab stays pinned after any reorder
        self.tabMoved.connect(self._on_tab_moved)

        # Ensure ghost preview never leaks across Alt+Tab / app deactivation
        import weakref
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None:
            bar_ref = weakref.ref(self)
            def _on_state(state, _ref=bar_ref):
                bar = _ref()
                if bar is not None and state != Qt.ApplicationState.ApplicationActive and bar._is_dragging_out:
                    bar._reset_drag_state()
            def _cleanup(_obj=None, _a=app, _fn=_on_state):
                try:
                    _a.applicationStateChanged.disconnect(_fn)
                except (TypeError, RuntimeError):
                    pass
            app.applicationStateChanged.connect(_on_state)
            self.destroyed.connect(_cleanup)

    # ------------------------------------------------------------------ #
    #  Mouse event overrides                                               #
    # ------------------------------------------------------------------ #

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self.tabAt(event.pos())
            self._drag_tab_index = idx
            self._drag_start_pos = event.pos()
            self._is_dragging_out = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if not (event.buttons() & Qt.MouseButton.LeftButton):
            if self._is_dragging_out:
                self._reset_drag_state()
            super().mouseMoveEvent(event)
            return

        # Block the Spectrogram tab (index 0) from being dragged at all
        if self._drag_tab_index == 0:
            event.accept()
            return

        if self._drag_start_pos is None or self._drag_tab_index < 0:
            super().mouseMoveEvent(event)
            return

        delta = event.pos() - self._drag_start_pos

        # Vertical drag exceeds threshold → switch to undock ghost mode
        if not self._is_dragging_out and abs(delta.y()) > self.UNDOCK_Y_THRESHOLD:
            self._is_dragging_out = True
            self._show_ghost(event.pos())

        if self._is_dragging_out:
            # Keep ghost following the cursor
            if self._ghost_label:
                global_pos = self.mapToGlobal(event.pos())
                self._ghost_label.move(
                    global_pos.x() - self._ghost_label.width() // 2,
                    global_pos.y() - 20,
                )
            event.accept()
            return

        # Otherwise: normal left/right tab reordering handled by Qt
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return

        if self._is_dragging_out and self._drag_tab_index > 0:
            self._hide_ghost()
            # Let QTabBar finalize its internal press/reorder state before undocking removes the tab
            super().mouseReleaseEvent(event)
            tab_idx = self._drag_tab_index
            self._reset_drag_state()

            if tab_idx > 0:
                global_pos = self.mapToGlobal(event.pos())

                # The parent chain: DetachableTabBar → QTabWidget → central_widget → SpectrogramWindow
                # self.window() is the reliable shortcut to the top-level QMainWindow.
                main_window = self.window()
                if hasattr(main_window, 'undock_tab'):
                    # Find which screen the cursor is on — handles multi-monitor
                    # setups where secondary screens may have negative coordinates
                    # (screen to the left of primary) or large positive coordinates
                    # (screen to the right).  max(0, ...) would be wrong for both cases.
                    from PyQt6.QtGui import QGuiApplication
                    screen = QGuiApplication.screenAt(global_pos) or QGuiApplication.primaryScreen()
                    win_w, win_h = 1200, 800
                    x = global_pos.x() - win_w // 2           # centre under cursor
                    y = global_pos.y() - 30                   # just below release point
                    if screen is not None:
                        sg = screen.geometry()
                        # Clamp so the window doesn't overshoot any edge of this screen
                        x = max(sg.left(), min(x, sg.right()  - win_w))
                        y = max(sg.top(),  min(y, sg.bottom() - win_h))

                    main_window.undock_tab(tab_idx, initial_pos=QPoint(x, y))

            event.accept()
            return

        self._reset_drag_state()
        super().mouseReleaseEvent(event)

    # ------------------------------------------------------------------ #
    #  Ghost preview helpers                                               #
    # ------------------------------------------------------------------ #

    def _show_ghost(self, local_pos):
        """Render a semi-transparent thumbnail of the tab content and float it."""
        tab_widget = self.parent()
        if not tab_widget:
            return

        widget = tab_widget.widget(self._drag_tab_index)
        if widget:
            original = widget.grab()
            thumbnail = original.scaled(
                min(original.width(), 360),
                min(original.height(), 225),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        else:
            thumbnail = QPixmap(360, 225)
            thumbnail.fill(Qt.GlobalColor.darkGray)

        # Add a thin border to make the ghost look like a floating window
        bordered = QPixmap(thumbnail.width() + 4, thumbnail.height() + 4)
        bordered.fill(Qt.GlobalColor.transparent)
        border_painter = QPainter(bordered)
        border_painter.setPen(Qt.GlobalColor.darkGray)
        border_painter.drawRect(0, 0, bordered.width() - 1, bordered.height() - 1)
        border_painter.drawPixmap(2, 2, thumbnail)
        border_painter.end()

        # Apply semi-transparency
        ghost_pixmap = QPixmap(bordered.size())
        ghost_pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(ghost_pixmap)
        painter.setOpacity(0.72)
        painter.drawPixmap(0, 0, bordered)
        painter.end()

        self._ghost_label = QLabel()
        self._ghost_label.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self._ghost_label.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._ghost_label.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._ghost_label.setPixmap(ghost_pixmap)
        self._ghost_label.resize(ghost_pixmap.size())

        global_pos = self.mapToGlobal(local_pos)
        self._ghost_label.move(
            global_pos.x() - ghost_pixmap.width() // 2,
            global_pos.y() - 20,
        )
        self._ghost_label.show()
        self.setCursor(Qt.CursorShape.DragMoveCursor)

    def _hide_ghost(self):
        if self._ghost_label:
            self._ghost_label.hide()
            self._ghost_label.deleteLater()
            self._ghost_label = None
        self.unsetCursor()

    def _reset_drag_state(self):
        self._drag_start_pos = None
        self._drag_tab_index = -1
        self._is_dragging_out = False
        self._hide_ghost()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self._is_dragging_out:
            self._reset_drag_state()
            event.accept()
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event):
        if self._is_dragging_out:
            self._reset_drag_state()
        super().focusOutEvent(event)

    def hideEvent(self, event):
        if self._is_dragging_out:
            self._reset_drag_state()
        super().hideEvent(event)

    # ------------------------------------------------------------------ #
    #  Spectrogram tab pinning                                             #
    # ------------------------------------------------------------------ #

    def _on_tab_moved(self, from_idx, to_idx):
        """Keep _drag_tab_index in sync during horizontal reorder and pin Spectrogram at 0."""
        if self._drag_tab_index >= 0:
            if self._drag_tab_index == from_idx:
                self._drag_tab_index = to_idx
            elif from_idx < self._drag_tab_index <= to_idx:
                self._drag_tab_index -= 1
            elif to_idx <= self._drag_tab_index < from_idx:
                self._drag_tab_index += 1
        if to_idx == 0 or from_idx == 0:
            QTimer.singleShot(0, self._enforce_spectrogram_at_zero)

    def _enforce_spectrogram_at_zero(self):
        """Find spec_tab_page and move it back to index 0 if displaced."""
        tab_widget = self.parent()
        if not tab_widget:
            return
        main_window = self.window()
        spec_page = getattr(main_window, 'spec_tab_page', None)
        if spec_page is None:
            return
        for i in range(tab_widget.count()):
            if tab_widget.widget(i) is spec_page:
                if i != 0:
                    self.moveTab(i, 0)
                break


# ======================================================================= #


class UIComponentsMixin:
    def setup_ui(self):
        # The main stylesheet is now handled by apply_current_theme in SpectrogramWindow

        self.central_widget = QWidget()
        self.central_widget.setObjectName("central")
        self.setCentralWidget(self.central_widget)

        # --- Menu Bar ---
        self._build_menu_bar()

        # --- Root Layout (Vertical) ---
        self.root_layout = QVBoxLayout(self.central_widget)
        self.root_layout.setContentsMargins(0, 0, 0, 0)
        self.root_layout.setSpacing(0)

        # 1. Global Progress Bar
        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedHeight(2)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setStyleSheet(
            "QProgressBar { background-color: transparent; border: none; } "
            "QProgressBar::chunk { background-color: #00aaff; }"
        )
        self.root_layout.addWidget(self.progress_bar)

        # 2. Main Tab Widget — backed by a DetachableTabBar
        self.tabs = QTabWidget()
        detachable_bar = DetachableTabBar(self.tabs)
        self.tabs.setTabBar(detachable_bar)
        self.tabs.setTabsClosable(False)
        # NOTE: setMovable is controlled inside DetachableTabBar (it sets self.setMovable(True))
        self.root_layout.addWidget(self.tabs)

        # Install event filter for middle/right click on the tab bar
        self.tabs.tabBar().installEventFilter(self)

        # --- Spectrogram Tab Content (Specialized Layout) ---
        from PyQt6.QtWidgets import QSplitter
        from ..dialog_utils import configure_splitter

        self.spec_tab_page = QWidget()
        self.spec_h_layout = QHBoxLayout(self.spec_tab_page)
        self.spec_h_layout.setContentsMargins(0, 0, 0, 0)
        self.spec_h_layout.setSpacing(0)

        self.spec_h_splitter = QSplitter(Qt.Orientation.Horizontal, self.spec_tab_page)

        # Sidebar (Left — resizable)
        self.sidebar = SidePanel(self.rate, self.fc, self.fft_size,
                                 window_type=self.window_type,
                                 overlap_percent=self.overlap_percent,
                                 window_size=getattr(self, 'window_size', self.fft_size),
                                 parent_window=self,
                                 norm_db=getattr(self, 'norm_db', 0.0))
        self.sidebar.parametersChanged.connect(self.on_parameters_changed)
        self.sidebar.multirowChanged.connect(self.on_multirow_changed)
        self.spec_h_splitter.addWidget(self.sidebar)

        # Right Side Container (Resizable MarkerPanel + SpectrogramView via vertical QSplitter)
        self.spec_v_container = QWidget()
        self.spec_v_layout = QVBoxLayout(self.spec_v_container)
        self.spec_v_layout.setContentsMargins(0, 0, 0, 0)
        self.spec_v_layout.setSpacing(0)
        self.spec_h_splitter.addWidget(self.spec_v_container)
        configure_splitter(self.spec_h_splitter, sizes=[215, 1080], stretch_factors=[0, 1])
        self.spec_h_layout.addWidget(self.spec_h_splitter)

        self.spec_v_splitter = TopBarSplitter(
            parent_window=self,
            default_top_height=MarkerPanel.DEFAULT_HEIGHT,
            parent=self.spec_v_container,
        )
        self.spec_v_layout.addWidget(self.spec_v_splitter)

        self.marker_panel = MarkerPanel(self)
        self.marker_panel.interactionModeChanged.connect(self.set_interaction_mode)
        self.marker_panel.resetZoomRequested.connect(self.reset_zoom)
        self.marker_panel.markerClearRequested.connect(self.handle_marker_clear)
        self.marker_panel.clearOverlaysRequested.connect(
            lambda: self.clear_overlays(_record_undo=True)
        )
        if hasattr(self, '_loaded_plugins') and hasattr(self.marker_panel, 'update_plugins_list'):
            self.marker_panel.update_plugins_list(self._loaded_plugins)
        self.spec_v_splitter.addWidget(self.marker_panel)

        # Standard spectrogram view
        self.spectrogram_view = SpectrogramView(self)
        self.spectrogram_view.setMinimumHeight(140)
        if hasattr(self, 'sidebar') and hasattr(self.sidebar, 'update_waterfall_checkbox'):
            self.sidebar.update_waterfall_checkbox()

        # Multi-row view
        from ..multi_row_view import MultiRowSpectrogramView
        from PyQt6.QtWidgets import QStackedWidget
        self.multi_row_view = MultiRowSpectrogramView(self)

        # Stack replacing glw_plot inside spectrogram_view layout (col 1) so glw_hist (histogram / colorbar) stays on the right (col 2)
        self.spectrogram_stack = QStackedWidget()
        self.spectrogram_stack.addWidget(self.spectrogram_view.glw_plot)  # index 0
        self.spectrogram_stack.addWidget(self.multi_row_view)              # index 1
        self.spectrogram_stack.currentChanged.connect(self._on_spectrogram_stack_changed)
        self.spectrogram_view.layout.addWidget(self.spectrogram_stack, 0, 1)

        self.spec_v_splitter.addWidget(self.spectrogram_view)
        self.spec_v_splitter.setStretchFactor(0, 0)
        self.spec_v_splitter.setStretchFactor(1, 1)
        self.spec_v_splitter.setSizes([MarkerPanel.DEFAULT_HEIGHT, 10000])
        self.spec_v_splitter.splitterMoved.connect(self._on_top_bar_splitter_moved)

        # Add to tabs
        self.tabs.addTab(self.spec_tab_page, "Spectrogram")
        if hasattr(self, '_release_all_tab_modifier_modes'):
            self.tabs.currentChanged.connect(lambda _idx: self._release_all_tab_modifier_modes())

        # Hide close button on the first tab
        from PyQt6.QtWidgets import QTabBar
        self.tabs.tabBar().setTabButton(0, QTabBar.ButtonPosition.RightSide, None)

        self.set_interaction_mode('TIME')
        self._startup_mode_timer = QTimer(self)
        self._startup_mode_timer.setSingleShot(True)
        def _sync_startup_mode():
            if getattr(self, 'interaction_mode', 'TIME') == 'TIME':
                self.set_interaction_mode('TIME')
        self._startup_mode_timer.timeout.connect(_sync_startup_mode)
        self._startup_mode_timer.start(250)

    def _on_spectrogram_stack_changed(self, index):
        """Hide 1-Row scrollbars in Multi-Row mode and restore them when returning to 1-Row."""
        if not hasattr(self, 'spectrogram_view') or self.spectrogram_view is None:
            return
        if index == 1:
            self.spectrogram_view.x_scroll.hide()
            self.spectrogram_view.y_scroll.hide()
        else:
            self.spectrogram_view.update_scrollbars()

    def _on_top_bar_splitter_moved(self, pos, index):
        """Refresh waterfall viewport resolution when vertical height changes."""
        if hasattr(self, 'spectrogram_stack') and self.spectrogram_stack.currentIndex() == 1:
            return
        if hasattr(self, 'spectrogram_view') and self.spectrogram_view.is_waterfall:
            if hasattr(self, 'on_viewport_changed'):
                self.on_viewport_changed()

    def _build_menu_bar(self):
        """Create the File menu with Open File and Open Recent."""
        mb = self.menuBar()
        file_menu = mb.addMenu("&File")

        open_action = QAction("&Open File...", self)
        open_action.setShortcut(QKeySequence("Ctrl+O"))
        open_action.setStatusTip("Open an IQ binary file")
        open_action.triggered.connect(self.open_file_dialog)
        file_menu.addAction(open_action)

        file_menu.addSeparator()

        self.recent_menu = file_menu.addMenu("Open &Recent")
        self._rebuild_recent_menu()

        # --- Overlays Section ---
        file_menu.addSeparator()
        overlays_menu = file_menu.addMenu("&Overlays")
        
        import_action = QAction("&Import Overlays...", self)
        import_action.setStatusTip("Import overlays from a JSON file and add them to the current view")
        import_action.triggered.connect(self.import_overlays)
        overlays_menu.addAction(import_action)

        export_action = QAction("&Export Overlays...", self)
        export_action.setStatusTip("Export all currently placed overlays to a JSON file")
        export_action.triggered.connect(self.export_overlays)
        overlays_menu.addAction(export_action)

        overlays_menu.addSeparator()
        promote_action = QAction("&Promote Plugin Overlays to User Overlays", self)
        promote_action.setStatusTip("Convert all plugin-generated overlays into user overlays")
        promote_action.triggered.connect(self.promote_plugin_overlays)
        overlays_menu.addAction(promote_action)

        # --- Plugins Menu ---
        self._plugins_menu = mb.addMenu("&Plugins")
        # Initial population is handled by PluginManagerMixin._rebuild_plugins_menu()
        if hasattr(self, '_rebuild_plugins_menu'):
            self._rebuild_plugins_menu()

        # --- Help / Logs Menu ---
        help_menu = mb.addMenu("&Help")
        logs_action = QAction("Application &Logs...", self)
        logs_kb = self.settings_mgr.get("keybinds/open_logs", "L") if hasattr(self, 'settings_mgr') and self.settings_mgr else "L"
        logs_action.setStatusTip(f"Open the application log viewer [{logs_kb}]")
        logs_action.triggered.connect(self.open_log_viewer)
        help_menu.addAction(logs_action)

    def _rebuild_recent_menu(self):
        """Populate the Open Recent sub-menu from settings."""
        for old_act in list(self.recent_menu.actions()):
            old_act.deleteLater()
        self.recent_menu.clear()
        recent = self._get_recent_files()
        if not recent:
            placeholder = QAction("(no recent files)", self.recent_menu)
            placeholder.setEnabled(False)
            self.recent_menu.addAction(placeholder)
            return
        for item in recent:
            path = item[0]
            t_str = item[1]
            fs = item[2] if len(item) > 2 else None
            fc = item[3] if len(item) > 3 else None
            
            action = QAction((os.path.basename(path) or path).replace("&", "&&"), self.recent_menu)
            
            tooltip_parts = []
            if t_str: tooltip_parts.append(t_str)
            if fs is not None: tooltip_parts.append(f"fs={fs:g}" if isinstance(fs, float) and fs.is_integer() else f"fs={fs}")
            if fc is not None: tooltip_parts.append(f"fc={fc:g}" if isinstance(fc, float) and fc.is_integer() else f"fc={fc}")
            
            if tooltip_parts:
                action.setToolTip(f"{path} ({', '.join(tooltip_parts)})")
            else:
                action.setToolTip(path)
                
            action.triggered.connect(lambda checked, p=path, t=t_str, r=fs, c=fc: self.load_new_file(p, type_str=t, fs=r, fc=c))
            self.recent_menu.addAction(action)
        self.recent_menu.addSeparator()
        clear_action = QAction("Clear Recent", self.recent_menu)
        clear_action.triggered.connect(self._clear_recent_files)
        self.recent_menu.addAction(clear_action)

    def _normalize_recent_path(self, path):
        if not path or not isinstance(path, str):
            return ""
        return os.path.normpath(os.path.abspath(path))

    def _get_recent_files(self):
        import json
        raw = self.settings_mgr.get("ui/recent_files", "")
        if not raw:
            return []

        # New JSON format: safely preserves paths containing ';;', '|', or spaces
        if isinstance(raw, str) and raw.lstrip().startswith("["):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    items = []
                    for entry in parsed:
                        if not isinstance(entry, (list, tuple)) or not entry:
                            continue
                        raw_path = entry[0]
                        if not isinstance(raw_path, str) or not raw_path:
                            continue
                        abs_path = self._normalize_recent_path(raw_path)
                        t_str = str(entry[1]) if len(entry) > 1 and entry[1] not in (None, "") else None
                        try:
                            fs = float(entry[2]) if len(entry) > 2 and entry[2] not in (None, "") else None
                        except (TypeError, ValueError):
                            fs = None
                        try:
                            fc = float(entry[3]) if len(entry) > 3 and entry[3] not in (None, "") else None
                        except (TypeError, ValueError):
                            fc = None
                        items.append((abs_path, t_str, fs, fc))
                    return items
            except (ValueError, TypeError):
                pass

        # Backward-compatible fallback for legacy ';;' / '|' serialized strings
        items = []
        for p in str(raw).split(";;"):
            if not p:
                continue
            parts = p.split("|")
            path = parts[0]
            if not path or not path.strip():
                continue
            abs_path = self._normalize_recent_path(path)
            t_str = parts[1] if len(parts) > 1 and parts[1] else None
            try:
                fs = float(parts[2]) if len(parts) > 2 and parts[2] else None
            except ValueError:
                fs = None
            try:
                fc = float(parts[3]) if len(parts) > 3 and parts[3] else None
            except ValueError:
                fc = None
            items.append((abs_path, t_str, fs, fc))
        return items

    def _serialize_recent_items(self, items):
        import json
        records = []
        seen = set()
        for item in items:
            if not item or not item[0]:
                continue
            path = self._normalize_recent_path(item[0])
            norm_key = os.path.normcase(path)
            if norm_key in seen:
                continue
            seen.add(norm_key)

            t_str = item[1] if len(item) > 1 and item[1] else None
            fs = float(item[2]) if len(item) > 2 and item[2] is not None else None
            fc = float(item[3]) if len(item) > 3 and item[3] is not None else None
            records.append([path, t_str, fs, fc])
            if len(records) >= 10:
                break
        return json.dumps(records, ensure_ascii=False)

    def _add_recent_file(self, path, type_str=None, fs=None, fc=None):
        if not path or not isinstance(path, str):
            return
        abs_path = self._normalize_recent_path(path)
        norm_key = os.path.normcase(abs_path)
        recent = [item for item in self._get_recent_files() if os.path.normcase(item[0]) != norm_key]
        recent.insert(0, (abs_path, type_str, fs, fc))
        self.settings_mgr.set("ui/recent_files", self._serialize_recent_items(recent))
        self._rebuild_recent_menu()

    def _remove_recent_file(self, path):
        if not path or not isinstance(path, str):
            return
        abs_path = self._normalize_recent_path(path)
        norm_key = os.path.normcase(abs_path)
        recent = [item for item in self._get_recent_files() if os.path.normcase(item[0]) != norm_key]
        self.settings_mgr.set("ui/recent_files", self._serialize_recent_items(recent))
        self._rebuild_recent_menu()

    def _clear_recent_files(self):
        self.settings_mgr.set("ui/recent_files", "")
        self._rebuild_recent_menu()

    def close_tab(self, index):
        if index > 0:  # Don't close Spectrogram
            widget = self.tabs.widget(index)
            self.tabs.removeTab(index)
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
            self.update_tab_names()

    def update_tab_names(self):
        """Update tab names dynamically: 'Time Domain', 'Freq Domain', 'Eye Diagram', 'Scatter Plot', or custom overlay tab names."""
        from ..time_domain.view import TimeDomainView
        from ..frequency_domain.view import FrequencyDomainView
        from ..eye_diagram_dialog import EyeDiagramView
        from ..constellation_dialog import ConstellationView
        from ..plugin_plot_view import PluginPlotView

        td_indices = []
        fd_indices = []
        ed_indices = []
        cd_indices = []
        pp_indices = []
        custom_groups = {}

        for i in range(1, self.tabs.count()):
            widget = self.tabs.widget(i)
            custom_title = getattr(widget, '_custom_tab_title', None)
            if custom_title:
                custom_groups.setdefault(custom_title, []).append(i)
            elif isinstance(widget, TimeDomainView):
                td_indices.append(i)
            elif isinstance(widget, FrequencyDomainView):
                fd_indices.append(i)
            elif isinstance(widget, EyeDiagramView):
                ed_indices.append(i)
            elif isinstance(widget, ConstellationView):
                cd_indices.append(i)
            elif isinstance(widget, PluginPlotView):
                pp_indices.append(i)

        # Update custom-named tabs (e.g. '<Overlay Name> - Time Domain')
        for title, indices in custom_groups.items():
            if len(indices) == 1:
                self.tabs.setTabText(indices[0], title)
            else:
                for k, idx in enumerate(indices):
                    self.tabs.setTabText(idx, f"{title} ({k+1})")

        # Update Time Domain tabs
        if len(td_indices) == 1:
            self.tabs.setTabText(td_indices[0], "Time Domain")
        elif len(td_indices) > 1:
            for i, idx in enumerate(td_indices):
                self.tabs.setTabText(idx, f"Time Domain ({i+1})")

        # Update Freq Domain tabs
        if len(fd_indices) == 1:
            self.tabs.setTabText(fd_indices[0], "Freq Domain")
        elif len(fd_indices) > 1:
            for i, idx in enumerate(fd_indices):
                self.tabs.setTabText(idx, f"Freq Domain ({i+1})")

        # Update Eye Diagram tabs
        if len(ed_indices) == 1:
            self.tabs.setTabText(ed_indices[0], "Eye Diagram")
        elif len(ed_indices) > 1:
            for i, idx in enumerate(ed_indices):
                self.tabs.setTabText(idx, f"Eye Diagram ({i+1})")

        # Update Scatter Plot tabs
        if len(cd_indices) == 1:
            self.tabs.setTabText(cd_indices[0], "Scatter Plot")
        elif len(cd_indices) > 1:
            for i, idx in enumerate(cd_indices):
                self.tabs.setTabText(idx, f"Scatter Plot ({i+1})")

        # Update Plugin Plot tabs without custom title
        if len(pp_indices) == 1:
            self.tabs.setTabText(pp_indices[0], "Plugin Plot")
        elif len(pp_indices) > 1:
            for i, idx in enumerate(pp_indices):
                self.tabs.setTabText(idx, f"Plugin Plot ({i+1})")
