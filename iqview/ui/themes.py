import os
from PyQt6.QtGui import QColor


def _asset_url(filename: str) -> str:
    """Return a QSS-safe forward-slash path to an asset inside iqview/resources/assets/."""
    path = os.path.normpath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "resources", "assets", filename)
    )
    return path.replace("\\", "/")

class Palette:
    def __init__(self, **kwargs):
        for k, v in kwargs.items():
            setattr(self, k, v)

DARK_PALETTE = Palette(
    bg_main="#121212",
    bg_sidebar="#1a1a1a",
    bg_widget="#252525",
    bg_input="#1a1a1a",
    bg_tab_inactive="#1a1a1a",
    text_main="#e0e0e0",
    text_dim="#9e9e9e",
    text_header="#ffffff",
    accent="#00aaff",
    accent_dim="#004488",
    border="#333333",
    border_light="#444444",
    plot_bg="#121212",
    plot_grid="#333333",
    marker_time="#00ff00",
    marker_freq="#ffaa00",
    marker_mag="#ffaa00"
)

LIGHT_PALETTE = Palette(
    bg_main="#f5f5f5",
    bg_sidebar="#ffffff",
    bg_widget="#e8e8e8",
    bg_input="#ffffff",
    bg_tab_inactive="#e0e0e0",
    text_main="#222222",
    text_dim="#555555",
    text_header="#000000",
    accent="#0077cc",
    accent_dim="#cceeff",
    border="#cccccc",
    border_light="#dddddd",
    plot_bg="#ffffff",
    plot_grid="#eeeeee",
    marker_time="#008800",
    marker_freq="#cc6600",
    marker_mag="#cc6600"
)

def get_palette(theme_name):
    return LIGHT_PALETTE if str(theme_name or "").strip().lower() == "light" else DARK_PALETTE

def get_main_stylesheet(theme_name):
    p = get_palette(theme_name)
    is_light = (str(theme_name or "").strip().lower() == "light")
    chevron_down = _asset_url("chevron_down_light.svg" if is_light else "chevron_down_dark.svg")
    chevron_up = _asset_url("chevron_up_light.svg" if is_light else "chevron_up_dark.svg")
    checkmark = _asset_url("checkmark_white.svg")
    radio_dot = _asset_url("radio_dot_white.svg")
    return f"""
        QMainWindow, QWidget#central, QDialog {{ 
            background-color: {p.bg_main}; 
            color: {p.text_main}; 
            font-family: 'Inter', 'Segoe UI', system-ui, -apple-system, sans-serif; 
            font-size: 11px;
        }}
        QToolTip {{ 
            background-color: {p.bg_widget}; 
            color: {p.text_main}; 
            border: 1px solid {p.accent}; 
            padding: 3px 5px;
            border-radius: 4px;
            font-size: 11px;
        }}
        
        QMenuBar {{
            background-color: {p.bg_sidebar};
            color: {p.text_main};
            border-bottom: 1px solid {p.border};
            font-size: 11px;
        }}
        QMenuBar::item {{
            background-color: transparent;
            color: {p.text_main};
            padding: 3px 7px;
        }}
        QMenuBar::item:selected {{
            background-color: {p.bg_widget};
            color: {p.accent};
        }}
        QMenu {{
            background-color: {p.bg_widget};
            color: {p.text_main};
            border: 1px solid {p.border};
            font-size: 11px;
        }}
        QMenu::item {{
            background-color: transparent;
            color: {p.text_main};
            padding: 3px 16px 3px 16px;
        }}
        QMenu::item:selected {{
            background-color: {p.accent_dim};
            color: {p.accent};
        }}
        QMenu::separator {{
            height: 1px;
            background: {p.border};
            margin: 3px 0px;
        }}
        QLabel {{ color: {p.text_dim}; font-size: 11px; }}
        QPushButton {{ 
            background-color: {p.bg_widget}; 
            color: {p.text_main}; 
            border: 1px solid {p.border}; 
            border-radius: 4px; padding: 3px 8px; font-size: 11px; 
        }}
        QPushButton:hover {{ background-color: {p.border_light}; }}
        QPushButton:checked {{ 
            background-color: {p.accent_dim}; 
            border-color: {p.accent}; 
            color: {p.accent}; 
        }}
        QPushButton[is_reset="true"] {{
            padding: 2px;
            font-size: 12px;
        }}
        QLineEdit {{ 
            background-color: {p.bg_input}; 
            color: {p.text_main}; 
            border: 1px solid {p.border}; 
            border-radius: 4px; padding: 2px 6px; font-size: 11px; 
        }}
        QSpinBox, QDoubleSpinBox {{ 
            background-color: {p.bg_input}; 
            color: {p.text_main}; 
            border: 1px solid {p.border}; 
            border-radius: 4px; padding: 2px 20px 2px 6px; font-size: 11px; 
        }}
        QSpinBox::up-button, QDoubleSpinBox::up-button {{
            subcontrol-origin: border;
            subcontrol-position: top right;
            width: 18px;
            border-left: 1px solid {p.border};
            border-bottom: 1px solid {p.border};
            border-top-right-radius: 3px;
            background-color: {p.bg_widget};
        }}
        QSpinBox::down-button, QDoubleSpinBox::down-button {{
            subcontrol-origin: border;
            subcontrol-position: bottom right;
            width: 18px;
            border-left: 1px solid {p.border};
            border-bottom-right-radius: 3px;
            background-color: {p.bg_widget};
        }}
        QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
        QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
            background-color: {p.accent_dim};
        }}
        QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
            image: url("{chevron_up}");
            width: 9px;
            height: 9px;
        }}
        QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
            image: url("{chevron_down}");
            width: 9px;
            height: 9px;
        }}
        QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{ border-color: {p.accent}; }}
        QLineEdit[readOnly="true"] {{ color: {p.text_dim}; background-color: {p.bg_widget}; }}

        QPlainTextEdit, QTextEdit, QTextBrowser {{
            background-color: {p.bg_input};
            color: {p.text_main};
            border: 1px solid {p.border};
            border-radius: 4px;
            font-size: 11px;
        }}
        QPlainTextEdit:focus, QTextEdit:focus {{ border-color: {p.accent}; }}

        QScrollArea {{
            background-color: transparent;
            border: none;
        }}
        QScrollArea > QWidget#qt_scrollarea_viewport {{
            background-color: transparent;
        }}
        QScrollArea > QWidget#qt_scrollarea_viewport > QWidget {{
            background-color: transparent;
        }}
        
        QComboBox {{ 
            background-color: {p.bg_input}; 
            color: {p.text_main}; 
            border: 1px solid {p.border}; 
            border-radius: 4px; padding: 2px 22px 2px 6px; font-size: 11px; 
        }}
        QComboBox:hover {{ border-color: {p.border_light}; }}
        QComboBox:focus {{ border-color: {p.accent}; }}
        QComboBox:editable {{ padding: 0px 22px 0px 0px; }}
        QComboBox:editable QLineEdit {{ border: none; background: transparent; padding: 2px 4px 2px 6px; }}
        QComboBox::drop-down {{
            subcontrol-origin: padding;
            subcontrol-position: top right;
            width: 20px;
            border: none;
        }}
        QComboBox::down-arrow {{
            image: url("{chevron_down}");
            width: 11px;
            height: 11px;
        }}
        
        /* Force the popup dropdown list to be fully opaque and hide background */
        QComboBox QAbstractItemView, QComboBox QListView, QComboBox QAbstractItemView::viewport {{ 
            background-color: {p.bg_input}; 
            qproperty-autoFillBackground: true;
            color: {p.text_main}; 
            selection-background-color: {p.accent_dim}; 
            selection-color: {p.accent};
            border: 1px solid {p.border};
            outline: none;
            font-size: 11px;
        }}
        QComboBox::item {{
            background-color: {p.bg_input};
            color: {p.text_main};
        }}
        
        QTabWidget::pane {{ border: 1px solid {p.border}; top: -1px; background-color: {p.bg_main}; }}
        QTabBar::tab {{ 
            background-color: {p.bg_tab_inactive}; color: {p.text_dim}; padding: 5px 14px; 
            border: 1px solid {p.border}; border-bottom: none; border-top-left-radius: 4px; border-top-right-radius: 4px;
            margin-right: 2px; font-size: 11px; font-weight: bold;
        }}
        QTabBar::tab:hover {{ background-color: {p.bg_widget}; color: {p.text_main}; }}
        QTabBar::tab:selected {{ 
            background-color: {p.bg_main}; color: {p.accent}; 
            border-bottom: 2px solid {p.accent}; 
        }}

        QCheckBox {{ 
            color: {p.text_main};
            spacing: 6px;
            font-size: 11px;
        }}
        QCheckBox::indicator {{
            width: 14px;
            height: 14px;
            background-color: {p.bg_input};
            border: 1px solid {p.border};
            border-radius: 3px;
        }}
        QCheckBox::indicator:checked {{
            background-color: {p.accent};
            border-color: {p.accent};
            image: url("{checkmark}");
        }}
        QCheckBox::indicator:hover {{
            border-color: {p.accent};
        }}

        QRadioButton {{
            color: {p.text_main};
            spacing: 6px;
            font-size: 11px;
        }}
        QRadioButton::indicator {{
            width: 14px;
            height: 14px;
            background-color: {p.bg_input};
            border: 1px solid {'#b0b0b0' if is_light else '#555555'};
            border-radius: 7px;
        }}
        QRadioButton::indicator:hover {{
            border-color: {p.accent};
        }}
        QRadioButton::indicator:checked {{
            background-color: {p.accent};
            border-color: {p.accent};
            image: url("{radio_dot}");
        }}

        QListWidget, QTableWidget {{
            background-color: {p.bg_input};
            border: 1px solid {p.border};
            color: {p.text_main};
            gridline-color: {p.border};
            border-radius: 4px;
            font-size: 11px;
        }}
        QListWidget::item, QTableWidget::item {{ 
            padding: 2px 6px; 
            color: {p.text_main};
        }}
        QListWidget::item:selected, QTableWidget::item:selected {{ 
            background-color: {p.accent_dim}; 
            color: {p.accent}; 
        }}
        
        QHeaderView::section {{
            background-color: {p.bg_widget};
            color: {p.text_main};
            padding: 3px 6px;
            border: 1px solid {p.border};
            font-weight: bold;
            font-size: 11px;
        }}
        QTableCornerButton::section {{
            background-color: {p.bg_widget};
            border: 1px solid {p.border};
        }}

        QGroupBox {{
            border: 1px solid {p.border};
            border-radius: 4px;
            margin-top: 10px;
            padding-top: 8px;
            color: {p.text_header};
            font-weight: bold;
            font-size: 11px;
        }}
        QGroupBox::title {{
            subcontrol-origin: margin;
            subcontrol-position: top left;
            left: 8px;
            padding: 0 4px;
            color: {p.text_header};
        }}

        {get_splitter_stylesheet(p)}
        {get_scrollbar_stylesheet(p)}
    """

def get_splitter_stylesheet(p):
    return f"""
        QSplitter::handle {{
            background-color: {p.border};
            border-radius: 2px;
        }}
        QSplitter::handle:horizontal {{
            width: 5px;
            margin: 2px 1px;
        }}
        QSplitter::handle:vertical {{
            height: 5px;
            margin: 1px 2px;
        }}
        QSplitter::handle:hover {{
            background-color: {p.accent};
        }}
        QSplitter::handle:pressed {{
            background-color: {p.accent};
        }}
    """

def get_compact_dialog_stylesheet():
    """Compact tool-window typography and padding scoped strictly to QDialog popups."""
    return """
        /* iqview-compact-dialog */
        QDialog {
            font-size: 11px;
        }
        QDialog QLabel, QDialog QCheckBox, QDialog QRadioButton {
            font-size: 11px;
        }
        QDialog QPushButton {
            font-size: 11px;
            padding: 3px 8px;
        }
        QDialog QLineEdit {
            font-size: 11px;
            padding: 2px 6px;
        }
        QDialog QSpinBox, QDialog QDoubleSpinBox {
            font-size: 11px;
            padding: 2px 20px 2px 6px;
        }
        QDialog QComboBox {
            font-size: 11px;
            padding: 2px 22px 2px 6px;
        }
        QDialog QPlainTextEdit, QDialog QTextEdit, QDialog QTextBrowser {
            font-size: 11px;
        }
        QDialog QTabBar::tab {
            font-size: 11px;
            padding: 5px 12px;
        }
        QDialog QGroupBox {
            font-size: 11px;
            margin-top: 10px;
            padding-top: 8px;
        }
        QDialog QListWidget::item, QDialog QTableWidget::item {
            font-size: 11px;
            padding: 2px 6px;
        }
        QDialog QHeaderView::section {
            font-size: 11px;
            padding: 3px 6px;
        }
    """

def get_scrollbar_stylesheet(p):
    return f"""
        QScrollBar:horizontal {{
            background: {p.bg_main};
            height: 10px;
            margin: 0px;
            border: none;
        }}
        QScrollBar::handle:horizontal {{
            background: {p.border_light};
            min-width: 40px;
            border-radius: 5px;
            margin: 2px;
        }}
        QScrollBar::handle:horizontal:hover {{
            background: {p.accent};
        }}
        
        QScrollBar:vertical {{
            background: {p.bg_main};
            width: 10px;
            margin: 0px;
            border: none;
        }}
        QScrollBar::handle:vertical {{
            background: {p.border_light};
            min-height: 40px;
            border-radius: 5px;
            margin: 2px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: {p.accent};
        }}
        
        QScrollBar::add-line, QScrollBar::sub-line {{
            width: 0px; height: 0px;
        }}
        QScrollBar::add-page, QScrollBar::sub-page {{
            background: none;
        }}
    """
