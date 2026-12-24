"""
Eye-comfort modern theme manager for DevRoom.
Uses Catppuccin Macchiato / One Dark inspired low-glare tones for long coding sessions.
"""
from __future__ import annotations

import logging
from PySide6.QtWidgets import QApplication

logger = logging.getLogger(__name__)


DARK_QSS = """
/* ─── Global ─────────────────────────────────────────────── */
* {
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 13px;
}
QWidget {
    background-color: #1e2030;
    color: #cad3f5;
}
QMainWindow, QDialog {
    background-color: #181926;
}

/* ─── Menu bar ───────────────────────────────────────────── */
QMenuBar {
    background-color: #181926;
    color: #cad3f5;
    border-bottom: 1px solid #2b2f44;
    padding: 2px;
}
QMenuBar::item {
    padding: 6px 12px;
    background: transparent;
    border-radius: 5px;
}
QMenuBar::item:selected {
    background-color: #363a4f;
}
QMenu {
    background-color: #1e2030;
    border: 1px solid #363a4f;
    border-radius: 8px;
    padding: 4px;
}
QMenu::item {
    padding: 6px 24px 6px 12px;
    border-radius: 5px;
}
QMenu::item:selected {
    background-color: #363a4f;
}

/* ─── Toolbar ────────────────────────────────────────────── */
QToolBar {
    background-color: #181926;
    border: none;
    border-bottom: 1px solid #2b2f44;
    spacing: 6px;
    padding: 5px 8px;
}
QToolButton {
    background-color: #24273a;
    border: 1px solid #363a4f;
    border-radius: 6px;
    padding: 5px 11px;
    color: #cad3f5;
}
QToolButton:hover {
    background-color: #363a4f;
    border-color: #8aadf4;
}
QToolButton:pressed, QToolButton:checked {
    background-color: #494d64;
}

/* ─── Splitters ──────────────────────────────────────────── */
QSplitter::handle {
    background-color: #2b2f44;
}
QSplitter::handle:hover {
    background-color: #8aadf4;
}
QSplitter::handle:horizontal {
    width: 2px;
}
QSplitter::handle:vertical {
    height: 2px;
}

/* ─── Tabs ───────────────────────────────────────────────── */
QTabWidget::pane {
    border: none;
    background-color: #1e2030;
}
/* No native base line: it is drawn with the OS palette (light grey) and shows
   up as a thin white seam between the toolbar and the tab strip. */
QTabBar {
    background: transparent;
    border: none;
    qproperty-drawBase: false;
}
QToolButton#tabCloseButton {
    background: transparent;
    border: none;
    border-radius: 4px;
    padding: 0px;
    margin: 0px;
}
QToolButton#tabCloseButton:hover {
    background-color: #363a4f;
}
QTabBar::tab {
    background-color: #181926;
    color: #a5adcb;
    padding: 8px 16px;
    border: none;
    border-top-left-radius: 7px;
    border-top-right-radius: 7px;
    margin-right: 2px;
}
QTabBar::tab:selected {
    background-color: #1e2030;
    color: #cad3f5;
    font-weight: 600;
    border-bottom: 2px solid #8aadf4;
}
QTabBar::tab:hover:!selected {
    background-color: #24273a;
}

/* ─── Editor ─────────────────────────────────────────────── */
QPlainTextEdit, QTextEdit {
    background-color: #1e2030;
    color: #cad3f5;
    border: none;
    selection-background-color: #363a4f;
    selection-color: #f4dbd6;
}

/* ─── Tree / List ────────────────────────────────────────── */
QTreeView, QTreeWidget, QListView, QListWidget {
    background-color: #181926;
    color: #cad3f5;
    border: none;
    outline: none;
    alternate-background-color: #1e2030;
}
QTreeView::item, QTreeWidget::item, QListView::item, QListWidget::item {
    padding: 5px;
    border-radius: 5px;
}
QTreeView::item:selected, QTreeWidget::item:selected,
QListView::item:selected, QListWidget::item:selected {
    background-color: #363a4f;
    color: #f4dbd6;
}
QTreeView::item:hover, QTreeWidget::item:hover,
QListView::item:hover, QListWidget::item:hover {
    background-color: #24273a;
}
QHeaderView::section {
    background-color: #181926;
    color: #a5adcb;
    padding: 6px;
    border: none;
    border-bottom: 1px solid #2b2f44;
}

/* ─── Buttons ────────────────────────────────────────────── */
QPushButton {
    background-color: #363a4f;
    color: #cad3f5;
    border: none;
    border-radius: 6px;
    padding: 6px 12px;
    font-weight: 500;
}
QPushButton:hover {
    background-color: #494d64;
}
QPushButton:pressed {
    background-color: #24273a;
}
QPushButton:disabled {
    background-color: #24273a;
    color: #6e738d;
}
QPushButton#primary {
    background-color: #8aadf4;
    color: #181926;
    font-weight: bold;
}
QPushButton#primary:hover {
    background-color: #b7bdf8;
}
QPushButton#danger {
    background-color: #ed8796;
    color: #181926;
    font-weight: bold;
}

/* ─── Line/Text inputs ───────────────────────────────────── */
QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QComboBox {
    background-color: #24273a;
    color: #cad3f5;
    border: 1px solid #363a4f;
    border-radius: 6px;
    padding: 6px 10px;
    selection-background-color: #8aadf4;
    selection-color: #181926;
}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus,
QSpinBox:focus, QComboBox:focus {
    border: 1px solid #8aadf4;
}
QComboBox::drop-down {
    border: none;
    width: 24px;
}
QComboBox QAbstractItemView {
    background-color: #1e2030;
    border: 1px solid #363a4f;
    selection-background-color: #363a4f;
    outline: none;
}

/* ─── Scrollbars ─────────────────────────────────────────── */
QScrollBar:vertical {
    background: transparent;
    width: 9px;
    margin: 0;
}
QScrollBar::handle:vertical {
    background: #363a4f;
    border-radius: 4px;
    min-height: 24px;
}
QScrollBar::handle:vertical:hover {
    background: #5b6078;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
}
QScrollBar:horizontal {
    background: transparent;
    height: 9px;
    margin: 0;
}
QScrollBar::handle:horizontal {
    background: #363a4f;
    border-radius: 4px;
    min-width: 24px;
}
QScrollBar::handle:horizontal:hover {
    background: #5b6078;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0;
}

/* ─── Status bar ─────────────────────────────────────────── */
QStatusBar {
    background-color: #181926;
    color: #a5adcb;
    border-top: 1px solid #2b2f44;
}
QStatusBar::item {
    border: none;
}
QPushButton#statusPmButton {
    background-color: transparent;
    border: none;
    border-radius: 5px;
    padding: 2px 6px;
    color: #a5adcb;
    font-weight: 600;
}
QPushButton#statusPmButton:hover {
    background-color: #24273a;
    color: #8aadf4;
}

/* ─── Tooltips ───────────────────────────────────────────── */
QToolTip {
    background-color: #24273a;
    color: #cad3f5;
    border: 1px solid #494d64;
    border-radius: 6px;
    padding: 5px 8px;
}

/* ─── Message boxes ──────────────────────────────────────── */
QMessageBox {
    background-color: #1e2030;
}
QMessageBox QLabel {
    color: #cad3f5;
}

/* ─── Touch mode badge ───────────────────────────────────── */
QLabel#touchBadge {
    background-color: #2a3147;
    color: #8aadf4;
    border: 1px solid #3e4f7a;
    border-radius: 9px;
    padding: 2px 10px;
    font-weight: 700;
    font-size: 11px;
}
"""


LIGHT_QSS = """
QWidget { background-color: #eff1f5; color: #4c4f69; font-family: "Segoe UI"; font-size: 13px; }
QMainWindow, QDialog { background-color: #e6e9ef; }
QMenuBar { background-color: #e6e9ef; border-bottom: 1px solid #ccd0da; }
QMenuBar::item:selected { background-color: #dce0e8; }
QToolButton:hover { background-color: #dce0e8; }
QTabWidget::pane { border: none; background-color: #eff1f5; }
QTabBar { background: transparent; border: none; qproperty-drawBase: false; }
QTabBar::tab { background-color: #dce0e8; padding: 8px 14px; border: none; border-top-left-radius: 7px; border-top-right-radius: 7px; margin-right: 2px; }
QTabBar::tab:selected { background-color: #eff1f5; border-bottom: 2px solid #1e66f5; }
QToolButton#tabCloseButton { background: transparent; border: none; border-radius: 4px; padding: 0px; margin: 0px; }
QToolButton#tabCloseButton:hover { background-color: #ccd0da; }
QPushButton { background-color: #1e66f5; color: #ffffff; border-radius: 6px; padding: 6px 12px; }
QLineEdit, QTextEdit, QPlainTextEdit, QComboBox { background-color: #ffffff; border: 1px solid #ccd0da; border-radius: 6px; padding: 6px; }
QTreeView, QTreeWidget, QListView, QListWidget { background-color: #e6e9ef; border: none; }
QLabel#touchBadge { background-color: #dbe7ff; color: #1e66f5; border: 1px solid #b7cdfb; border-radius: 9px; padding: 2px 10px; font-weight: 700; font-size: 11px; }
QPushButton#statusPmButton { background-color: transparent; border: none; border-radius: 5px; padding: 2px 6px; color: #4c4f69; font-weight: 600; }
QPushButton#statusPmButton:hover { background-color: #dce0e8; color: #1e66f5; }
"""


# Appended after the active theme stylesheet when Touch Mode is enabled.
# Only metrics / hit-target sizes live here so both themes keep their colours.
TOUCH_QSS = """
/* ─── Touch mode: large, finger-friendly hit targets ─────── */
QMenuBar {
    padding: 4px 6px;
}
QMenuBar::item {
    padding: 11px 16px;
    font-size: 15px;
    border-radius: 8px;
}
QMenu {
    padding: 6px;
}
QMenu::item {
    padding: 11px 30px 11px 16px;
    font-size: 15px;
    border-radius: 7px;
}
QToolBar {
    spacing: 8px;
    padding: 7px 10px;
}
QToolBar QToolButton {
    padding: 6px 10px;
    min-width: 68px;
    min-height: 56px;
    font-size: 12px;
    border-radius: 10px;
}
QToolButton {
    padding: 9px 14px;
    border-radius: 9px;
    font-size: 15px;
}
QPushButton {
    padding: 11px 18px;
    border-radius: 9px;
    font-size: 15px;
}
QTabBar::tab {
    padding: 12px 22px;
    margin-right: 4px;
    font-size: 15px;
    border-top-left-radius: 10px;
    border-top-right-radius: 10px;
}
QToolButton#tabCloseButton {
    min-width: 28px;
    min-height: 28px;
    padding: 0px;
    border-radius: 7px;
}
QTreeView, QTreeWidget, QListView, QListWidget {
    font-size: 15px;
}
QTreeView::item, QTreeWidget::item, QListView::item, QListWidget::item {
    padding: 9px 6px;
    border-radius: 7px;
}
QHeaderView::section {
    padding: 11px 10px;
    font-size: 14px;
}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    padding: 10px 12px;
    min-height: 24px;
    border-radius: 9px;
    font-size: 15px;
}
QComboBox::drop-down {
    width: 36px;
}
QComboBox QAbstractItemView {
    font-size: 15px;
}
QComboBox QAbstractItemView::item {
    padding: 10px 8px;
    min-height: 28px;
}
QCheckBox, QRadioButton {
    spacing: 12px;
    padding: 9px 4px;
    font-size: 15px;
}
QScrollBar:vertical {
    width: 18px;
}
QScrollBar::handle:vertical {
    border-radius: 8px;
    min-height: 40px;
}
QScrollBar:horizontal {
    height: 18px;
}
QScrollBar::handle:horizontal {
    border-radius: 8px;
    min-width: 40px;
}
QSplitter::handle:horizontal {
    width: 8px;
}
QSplitter::handle:vertical {
    height: 8px;
}
QStatusBar {
    font-size: 14px;
    padding: 4px 6px;
}
QStatusBar QLabel {
    font-size: 14px;
    padding: 3px 4px;
}
QLabel {
    font-size: 14px;
}
QLabel#touchBadge {
    padding: 4px 12px;
    border-radius: 10px;
    font-size: 13px;
}
QToolTip {
    font-size: 14px;
    padding: 8px 10px;
}
QMessageBox QLabel {
    font-size: 15px;
}
"""


_ACTIVE_THEME = "dark"
_ACTIVE_TOUCH = False

_ICON_PALETTES: dict[str, dict[str, str]] = {
    "dark": {
        "primary": "#cad3f5",
        "accent": "#8aadf4",
        "muted": "#8b93b0",
        "success": "#a6e3a1",
        "warn": "#eed49f",
        "danger": "#ed8796",
        "on-accent": "#11131f",
        "purple": "#c6a0f6",
        "pink": "#f5bde6",
        "teal": "#8bd5ca",
    },
    "light": {
        "primary": "#334155",
        "accent": "#1e66f5",
        "muted": "#64748b",
        "success": "#15803d",
        "warn": "#b45309",
        "danger": "#dc2626",
        "on-accent": "#ffffff",
        "purple": "#7c3aed",
        "pink": "#db2777",
        "teal": "#0f766e",
    },
}


def normalize_theme(theme: str) -> str:
    theme = (theme or "dark").strip().lower()
    return "light" if theme == "light" else "dark"


def active_theme() -> str:
    return _ACTIVE_THEME


def active_touch_mode() -> bool:
    """Return True when the large, touch-friendly UI + keyboard mode is on."""
    return _ACTIVE_TOUCH


def icon_palette(theme: str | None = None) -> dict[str, str]:
    """Return the icon colour palette for the active (or given) theme."""
    key = normalize_theme(theme) if theme else _ACTIVE_THEME
    return dict(_ICON_PALETTES.get(key, _ICON_PALETTES["dark"]))


def apply_theme(
    app: QApplication,
    theme: str = "dark",
    touch: bool | None = None,
) -> None:
    """Apply a theme to the entire application (and recolour all SVG icons).

    ``touch`` switches the touch-mode layout on/off; ``None`` keeps the
    current touch-mode state, so theme switches preserve it.
    """
    global _ACTIVE_THEME, _ACTIVE_TOUCH
    theme = normalize_theme(theme)
    _ACTIVE_THEME = theme
    if touch is not None:
        _ACTIVE_TOUCH = bool(touch)
    qss = LIGHT_QSS if theme == "light" else DARK_QSS
    if _ACTIVE_TOUCH:
        qss += TOUCH_QSS
    try:
        app.setStyleSheet(qss)
        logger.info("Applied theme: %s (touch=%s)", theme, _ACTIVE_TOUCH)
    except Exception:  # noqa: BLE001
        logger.exception("Failed to apply theme")
    try:
        from ui.common.icons import refresh_themed_icons

        refresh_themed_icons()
    except Exception:  # noqa: BLE001
        logger.exception("Failed to refresh themed icons")


def set_touch_mode(app: QApplication | None, enabled: bool) -> None:
    """Turn Touch Mode on/off at runtime and refresh the whole UI."""
    if app is None:
        return
    apply_theme(app, _ACTIVE_THEME, touch=bool(enabled))
