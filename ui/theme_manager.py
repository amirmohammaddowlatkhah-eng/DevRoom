"""
Theme engine for DevRoom.

Provides ten hand-tuned dark and light themes (Catppuccin Dark/Light, Tokyo
Midnight, Nord, Dracula, Gruvbox, Synthwave, Solarized Light, GitHub Light and
Rosé Dawn) generated from a single comprehensive QSS template so every widget
is themed consistently.  Users can also override the accent colour, corner
radius, interface density and global UI font size from Settings → UI.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from string import Template
from typing import Any

from PySide6.QtWidgets import QApplication

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Theme:
    key: str
    name: str
    tagline: str
    mode: str  # "dark" | "light"
    bg: str
    base: str
    surface: str
    surface_hover: str
    border: str
    border_soft: str
    button: str
    button_hover: str
    text: str
    muted: str
    dim: str
    accent: str
    accent_hover: str
    on_accent: str
    success: str
    warn: str
    danger: str
    purple: str
    pink: str
    teal: str
    orange: str
    selection_bg: str
    selection_fg: str

    @property
    def is_light(self) -> bool:
        return self.mode == "light"


THEMES: dict[str, Theme] = {
    "dark": Theme(
        key="dark", name="Catppuccin Dark", tagline="Calm low-glare charcoal & periwinkle",
        mode="dark",
        bg="#181926", base="#1e2030", surface="#24273a", surface_hover="#2b2f44",
        border="#363a4f", border_soft="#2b2f44", button="#363a4f", button_hover="#494d64",
        text="#cad3f5", muted="#a5adcb", dim="#6e738d",
        accent="#8aadf4", accent_hover="#b7bdf8", on_accent="#181926",
        success="#a6e3a1", warn="#eed49f", danger="#ed8796", purple="#c6a0f6",
        pink="#f5bde6", teal="#8bd5ca", orange="#f5a97f",
        selection_bg="#363a4f", selection_fg="#f4dbd6",
    ),
    "light": Theme(
        key="light", name="Catppuccin Light", tagline="Soft latte daylight palette",
        mode="light",
        bg="#e6e9ef", base="#eff1f5", surface="#ffffff", surface_hover="#e6e9ef",
        border="#bcc0cc", border_soft="#ccd0da", button="#dce0e8", button_hover="#ccd0da",
        text="#4c4f69", muted="#6c6f85", dim="#8c8fa1",
        accent="#1e66f5", accent_hover="#1550c8", on_accent="#ffffff",
        success="#40a02b", warn="#df8e1d", danger="#d20f39", purple="#8839ef",
        pink="#ea76cb", teal="#179299", orange="#fe640b",
        selection_bg="#ccd0da", selection_fg="#4c4f69",
    ),
    "midnight": Theme(
        key="midnight", name="Tokyo Midnight", tagline="Deep navy neon night city",
        mode="dark",
        bg="#0f1320", base="#131722", surface="#1a1f2e", surface_hover="#232a3b",
        border="#2e364a", border_soft="#222a3a", button="#262e42", button_hover="#343d55",
        text="#c8d3f5", muted="#9aa5ce", dim="#636da6",
        accent="#7aa2f7", accent_hover="#9ab8ff", on_accent="#0f1320",
        success="#9ece6a", warn="#e0af68", danger="#f7768e", purple="#bb9af7",
        pink="#ff75a0", teal="#7dcfff", orange="#ff9e64",
        selection_bg="#2e3a59", selection_fg="#e6edff",
    ),
    "nord": Theme(
        key="nord", name="Nord", tagline="Arctic blue-grey minimalism",
        mode="dark",
        bg="#242933", base="#2e3440", surface="#3b4252", surface_hover="#434c5e",
        border="#4c566a", border_soft="#3b4252", button="#434c5e", button_hover="#4c566a",
        text="#eceff4", muted="#d8dee9", dim="#7b8aa3",
        accent="#88c0d0", accent_hover="#9ad4e0", on_accent="#1b222c",
        success="#a3be8c", warn="#ebcb8b", danger="#bf616a", purple="#b48ead",
        pink="#d590b8", teal="#8fbcbb", orange="#d08770",
        selection_bg="#434c5e", selection_fg="#eceff4",
    ),
    "dracula": Theme(
        key="dracula", name="Dracula", tagline="Vivid purple & cyan on velvet",
        mode="dark",
        bg="#191a21", base="#282a36", surface="#343746", surface_hover="#3e4154",
        border="#44475a", border_soft="#343746", button="#44475a", button_hover="#565a75",
        text="#f8f8f2", muted="#bdc0d0", dim="#7c819a",
        accent="#8be9fd", accent_hover="#a8f1ff", on_accent="#191a21",
        success="#50fa7b", warn="#f1fa8c", danger="#ff5555", purple="#bd93f9",
        pink="#ff79c6", teal="#66e0d0", orange="#ffb86c",
        selection_bg="#44475a", selection_fg="#ffffff",
    ),
    "gruvbox": Theme(
        key="gruvbox", name="Gruvbox", tagline="Warm retro amber on espresso",
        mode="dark",
        bg="#1d2021", base="#282828", surface="#32302f", surface_hover="#3c3836",
        border="#504945", border_soft="#3c3836", button="#504945", button_hover="#665c54",
        text="#ebdbb2", muted="#d5c4a1", dim="#928374",
        accent="#fabd2f", accent_hover="#ffd75f", on_accent="#1d2021",
        success="#b8bb26", warn="#fabd2f", danger="#fb4934", purple="#d3869b",
        pink="#e78a9d", teal="#8ec07c", orange="#fe8019",
        selection_bg="#504945", selection_fg="#fbf1c7",
    ),
    "synthwave": Theme(
        key="synthwave", name="Synthwave", tagline="Electric magenta & mint 80s",
        mode="dark",
        bg="#120b1f", base="#1a112b", surface="#241637", surface_hover="#2e1c46",
        border="#422a66", border_soft="#2e1c46", button="#3a2460", button_hover="#4d3180",
        text="#f2e9ff", muted="#c2aee0", dim="#7c6a9c",
        accent="#ff4fd8", accent_hover="#ff7ae3", on_accent="#120b1f",
        success="#4ef2c0", warn="#ffd866", danger="#ff5470", purple="#b388ff",
        pink="#ff7edb", teal="#4ef2c0", orange="#ff9e64",
        selection_bg="#4b2d80", selection_fg="#ffffff",
    ),
    "solarized": Theme(
        key="solarized", name="Solarized Light", tagline="Warm paper with balanced ink",
        mode="light",
        bg="#eee8d5", base="#fdf6e3", surface="#fffaf0", surface_hover="#eee8d5",
        border="#d3cbb7", border_soft="#e4ddca", button="#e6dfc8", button_hover="#d8d0b8",
        text="#586e75", muted="#657b83", dim="#93a1a1",
        accent="#268bd2", accent_hover="#1f6fa8", on_accent="#ffffff",
        success="#859900", warn="#b58900", danger="#dc322f", purple="#6c71c4",
        pink="#d33682", teal="#2aa198", orange="#cb4b16",
        selection_bg="#e4ddca", selection_fg="#073642",
    ),
    "github": Theme(
        key="github", name="GitHub Light", tagline="Crisp neutral developer paper",
        mode="light",
        bg="#f6f8fa", base="#ffffff", surface="#ffffff", surface_hover="#f3f4f6",
        border="#d0d7de", border_soft="#e5e7eb", button="#f3f4f6", button_hover="#e5e7eb",
        text="#1f2328", muted="#57606a", dim="#8c959f",
        accent="#0969da", accent_hover="#0550ae", on_accent="#ffffff",
        success="#1a7f37", warn="#9a6700", danger="#cf222e", purple="#8250df",
        pink="#bf3989", teal="#1b7c83", orange="#bc4c00",
        selection_bg="#dbeafe", selection_fg="#1f2328",
    ),
    "rose": Theme(
        key="rose", name="Rosé Dawn", tagline="Dusty rose & ink for gentle light",
        mode="light",
        bg="#faf4ed", base="#fffaf3", surface="#fffaf3", surface_hover="#f2e9e1",
        border="#dfdad9", border_soft="#e9e2dd", button="#f2e9e1", button_hover="#e6ddd8",
        text="#575279", muted="#797593", dim="#9893a5",
        accent="#907aa9", accent_hover="#7a6395", on_accent="#fffaf3",
        success="#3e8e7e", warn="#ea9d34", danger="#b4637a", purple="#907aa9",
        pink="#d7827e", teal="#56949f", orange="#ea9d34",
        selection_bg="#e9dfd6", selection_fg="#575279",
    ),
}

THEME_ORDER: tuple[str, ...] = (
    "dark", "light", "midnight", "nord", "dracula",
    "gruvbox", "synthwave", "solarized", "github", "rose",
)

# Accent overrides: name -> (dark-mode colour, light-mode colour)
ACCENT_CHOICES: tuple[tuple[str, str], ...] = (
    ("", "Theme default"),
    ("blue", "Electric Blue"),
    ("cyan", "Cyan"),
    ("purple", "Violet"),
    ("pink", "Hot Pink"),
    ("green", "Emerald"),
    ("teal", "Teal"),
    ("amber", "Amber"),
    ("red", "Crimson"),
)

ACCENT_COLORS: dict[str, dict[str, str]] = {
    "blue": {"dark": "#8aadf4", "light": "#3b82f6"},
    "cyan": {"dark": "#56d4dd", "light": "#0891b2"},
    "purple": {"dark": "#c6a0f6", "light": "#7c3aed"},
    "pink": {"dark": "#f5bde6", "light": "#db2777"},
    "green": {"dark": "#a6e3a1", "light": "#16a34a"},
    "teal": {"dark": "#5eead4", "light": "#0d9488"},
    "amber": {"dark": "#fbbf24", "light": "#d97706"},
    "red": {"dark": "#f87171", "light": "#dc2626"},
}

DENSITY_CHOICES: tuple[tuple[str, str], ...] = (
    ("comfortable", "Comfortable (default)"),
    ("compact", "Compact — more content on screen"),
    ("spacious", "Spacious — relaxed padding"),
)

DEFAULT_UI_FONT_SIZE = 13
MIN_UI_FONT_SIZE = 11
MAX_UI_FONT_SIZE = 18


# ── colour helpers ─────────────────────────────────────────────────────────
def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    value = (color or "").strip().lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    try:
        return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)
    except (ValueError, IndexError):
        return 0x80, 0x80, 0x80


def _rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, int(r))):02x}{max(0, min(255, int(g))):02x}{max(0, min(255, int(b))):02x}"


def _luminance(color: str) -> float:
    r, g, b = _hex_to_rgb(color)
    return (0.299 * r + 0.587 * g + 0.114 * b) / 255.0


def mix_hex(color_a: str, color_b: str, amount: float) -> str:
    """Blend ``color_a`` toward ``color_b`` by ``amount`` (0..1)."""
    t = max(0.0, min(1.0, float(amount)))
    ar, ag, ab = _hex_to_rgb(color_a)
    br, bg, bb = _hex_to_rgb(color_b)
    return _rgb_to_hex(
        ar + (br - ar) * t,
        ag + (bg - ag) * t,
        ab + (bb - ab) * t,
    )


def contrast_text(background: str, *, dark: str = "#11131f", light: str = "#ffffff") -> str:
    """Return a readable foreground colour for *background* (dark or light)."""
    return dark if _luminance(background) > 0.6 else light


def _accent_for(theme: Theme, accent: str = "") -> tuple[str, str, str]:
    """Return ``(accent, accent_hover, on_accent)`` for *theme* + override."""
    name = (accent or "").strip().lower()
    table = ACCENT_COLORS.get(name)
    if not table:
        return theme.accent, theme.accent_hover, theme.on_accent
    base = table["light" if theme.is_light else "dark"]
    hover = mix_hex(base, "#000000" if theme.is_light else "#ffffff", 0.16)
    on_accent = "#11131f" if _luminance(base) > 0.6 else "#ffffff"
    return base, hover, on_accent


def _look_colors(theme: Theme, accent: str = "") -> dict[str, str]:
    data = {field: getattr(theme, field) for field in theme.__dataclass_fields__}
    acc, acc_hover, on_acc = _accent_for(theme, accent)
    data["accent"] = acc
    data["accent_hover"] = acc_hover
    data["on_accent"] = on_acc
    data["line_highlight"] = mix_hex(theme.base, acc, 0.10)
    data["bookmark_bg"] = mix_hex(theme.base, acc, 0.18)
    data["scan_bg"] = mix_hex(theme.base, theme.success, 0.18)
    return data


# ── theme style template ───────────────────────────────────────────────────
_THEME_QSS_TEMPLATE = Template("""
/* ─── Global ─────────────────────────────────────────────── */
* {
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: ${ui_font_size}px;
}
QWidget {
    background-color: ${base};
    color: ${text};
}
QMainWindow, QDialog {
    background-color: ${bg};
}

/* ─── Menu bar ───────────────────────────────────────────── */
QMenuBar {
    background-color: ${bg};
    color: ${text};
    border-bottom: 1px solid ${border_soft};
    padding: 2px;
}
QMenuBar::item {
    padding: 6px 12px;
    background: transparent;
    border-radius: ${r_sm}px;
}
QMenuBar::item:selected {
    background-color: ${button};
}
QMenu {
    background-color: ${base};
    color: ${text};
    border: 1px solid ${border};
    border-radius: ${r_lg}px;
    padding: 4px;
}
QMenu::item {
    padding: 6px 24px 6px 12px;
    border-radius: ${r_sm}px;
}
QMenu::item:selected {
    background-color: ${button};
}
QMenu::separator {
    height: 1px;
    background: ${border_soft};
    margin: 4px 8px;
}

/* ─── Toolbar ────────────────────────────────────────────── */
QToolBar {
    background-color: ${bg};
    border: none;
    border-bottom: 1px solid ${border_soft};
    spacing: 6px;
    padding: 5px 8px;
}
QToolButton {
    background-color: ${surface};
    border: 1px solid ${border};
    border-radius: ${r}px;
    padding: 5px 11px;
    color: ${text};
}
QToolButton:hover {
    background-color: ${button};
    border-color: ${accent};
}
QToolButton:pressed, QToolButton:checked {
    background-color: ${button_hover};
}

/* ─── Splitters ──────────────────────────────────────────── */
QSplitter::handle {
    background-color: ${border_soft};
}
QSplitter::handle:hover {
    background-color: ${accent};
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
    background-color: ${base};
}
QTabBar {
    background: transparent;
    border: none;
    qproperty-drawBase: false;
}
QToolButton#tabCloseButton {
    background: transparent;
    border: none;
    border-radius: ${r_sm}px;
    padding: 0px;
    margin: 0px;
}
QToolButton#tabCloseButton:hover {
    background-color: ${button};
}
QTabBar::tab {
    background-color: ${bg};
    color: ${muted};
    padding: 8px 16px;
    border: none;
    border-top-left-radius: ${r_lg}px;
    border-top-right-radius: ${r_lg}px;
    margin-right: 2px;
}
QTabBar::tab:selected {
    background-color: ${base};
    color: ${text};
    font-weight: 600;
    border-bottom: 2px solid ${accent};
}
QTabBar::tab:hover:!selected {
    background-color: ${surface};
}

/* ─── Editor ─────────────────────────────────────────────── */
QPlainTextEdit, QTextEdit {
    background-color: ${base};
    color: ${text};
    border: none;
    selection-background-color: ${selection_bg};
    selection-color: ${selection_fg};
}

/* ─── Tree / List ────────────────────────────────────────── */
QTreeView, QTreeWidget, QListView, QListWidget {
    background-color: ${bg};
    color: ${text};
    border: none;
    outline: none;
    alternate-background-color: ${base};
}
QTreeView::item, QTreeWidget::item, QListView::item, QListWidget::item {
    padding: 5px;
    border-radius: ${r_sm}px;
}
QTreeView::item:selected, QTreeWidget::item:selected,
QListView::item:selected, QListWidget::item:selected {
    background-color: ${selection_bg};
    color: ${selection_fg};
}
QTreeView::item:hover, QTreeWidget::item:hover,
QListView::item:hover, QListWidget::item:hover {
    background-color: ${surface};
}
QHeaderView::section {
    background-color: ${bg};
    color: ${muted};
    padding: 6px;
    border: none;
    border-bottom: 1px solid ${border_soft};
}

/* ─── Buttons ────────────────────────────────────────────── */
QPushButton {
    background-color: ${button};
    color: ${text};
    border: 1px solid transparent;
    border-radius: ${r}px;
    padding: 6px 12px;
    font-weight: 500;
}
QPushButton:hover {
    background-color: ${button_hover};
    border-color: ${accent};
}
QPushButton:pressed {
    background-color: ${surface};
}
QPushButton:disabled {
    background-color: ${surface};
    color: ${dim};
}
QPushButton#primary {
    background-color: ${accent};
    color: ${on_accent};
    border: none;
    font-weight: bold;
}
QPushButton#primary:hover {
    background-color: ${accent_hover};
}
QPushButton#danger {
    background-color: ${danger};
    color: ${on_accent};
    border: none;
    font-weight: bold;
}

/* Theme gallery cards */
QPushButton#themeCard {
    text-align: left;
    padding: 8px 10px;
    background-color: ${surface};
    color: ${text};
    border: 1px solid ${border};
    border-radius: ${r_lg}px;
    font-weight: 500;
}
QPushButton#themeCard:hover {
    border-color: ${accent};
    background-color: ${surface_hover};
}
QPushButton#themeCard:checked {
    border: 2px solid ${accent};
    background-color: ${surface_hover};
}

/* ─── Line/Text inputs ───────────────────────────────────── */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background-color: ${surface};
    color: ${text};
    border: 1px solid ${border};
    border-radius: ${r}px;
    padding: 6px 10px;
    selection-background-color: ${accent};
    selection-color: ${on_accent};
}
QLineEdit:focus,
QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {
    border: 1px solid ${accent};
}
QComboBox::drop-down {
    border: none;
    width: 24px;
}
QComboBox QAbstractItemView {
    background-color: ${base};
    color: ${text};
    border: 1px solid ${border};
    selection-background-color: ${button};
    selection-color: ${text};
    outline: none;
}

/* ─── Checkboxes / radios ────────────────────────────────── */
QCheckBox, QRadioButton {
    spacing: 8px;
    background: transparent;
}
QCheckBox::indicator, QRadioButton::indicator {
    width: 16px;
    height: 16px;
}

/* ─── Scrollbars ─────────────────────────────────────────── */
QScrollBar:vertical {
    background: transparent;
    width: 9px;
    margin: 0;
}
QScrollBar::handle:vertical {
    background: ${button};
    border-radius: ${r_sm}px;
    min-height: 24px;
}
QScrollBar::handle:vertical:hover {
    background: ${button_hover};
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
    background: ${button};
    border-radius: ${r_sm}px;
    min-width: 24px;
}
QScrollBar::handle:horizontal:hover {
    background: ${button_hover};
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0;
}

/* ─── Status bar ─────────────────────────────────────────── */
QStatusBar {
    background-color: ${bg};
    color: ${muted};
    border-top: 1px solid ${border_soft};
}
QStatusBar::item {
    border: none;
}
QPushButton#statusPmButton {
    background-color: transparent;
    border: none;
    border-radius: ${r_sm}px;
    padding: 2px 6px;
    color: ${muted};
    font-weight: 600;
}
QPushButton#statusPmButton:hover {
    background-color: ${surface};
    color: ${accent};
}

/* ─── Tooltips ───────────────────────────────────────────── */
QToolTip {
    background-color: ${surface};
    color: ${text};
    border: 1px solid ${border};
    border-radius: ${r}px;
    padding: 5px 8px;
}

/* ─── Message boxes ──────────────────────────────────────── */
QMessageBox {
    background-color: ${base};
}
QMessageBox QLabel {
    color: ${text};
}

/* ─── Touch mode badge ───────────────────────────────────── */
QLabel#touchBadge {
    background-color: ${surface};
    color: ${accent};
    border: 1px solid ${accent};
    border-radius: ${r_lg}px;
    padding: 2px 10px;
    font-weight: 700;
    font-size: 11px;
}

/* ─── Section / note labels (settings & panels) ─────────── */
QLabel#sectionLabel {
    color: ${accent};
    font-weight: 700;
    font-size: 12px;
    padding-top: 4px;
    background: transparent;
}
QLabel#noteLabel {
    color: ${muted};
    font-size: 11px;
    background: transparent;
}

/* ─── Sliders ────────────────────────────────────────────── */
QSlider::groove:horizontal {
    height: 4px;
    background: ${button};
    border-radius: 2px;
}
QSlider::sub-page:horizontal {
    background: ${accent};
    border-radius: 2px;
}
QSlider::handle:horizontal {
    width: 12px;
    height: 12px;
    margin: -6px 0;
    background: ${accent};
    border: 2px solid ${base};
    border-radius: 8px;
}
QSlider::handle:horizontal:hover {
    background: ${accent_hover};
}
""")


# Appended after the active theme stylesheet when Touch Mode is enabled.
# Only metrics / hit-target sizes live here so every theme keeps its colours.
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
QCheckBox::indicator, QRadioButton::indicator {
    width: 22px;
    height: 22px;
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

_DENSITY_QSS: dict[str, str] = {
    "comfortable": "",
    "compact": """
/* ─── Compact density ────────────────────────────────────── */
QToolBar { spacing: 4px; padding: 3px 6px; }
QToolButton { padding: 3px 8px; border-radius: 5px; }
QPushButton { padding: 4px 9px; border-radius: 5px; }
QPushButton#themeCard { padding: 5px 8px; }
QMenuBar::item { padding: 4px 9px; }
QMenu::item { padding: 4px 18px 4px 10px; }
QTabBar::tab { padding: 5px 12px; }
QTreeView::item, QTreeWidget::item, QListView::item, QListWidget::item { padding: 3px; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox { padding: 4px 8px; }
QHeaderView::section { padding: 4px; }
""",
    "spacious": """
/* ─── Spacious density ───────────────────────────────────── */
QToolBar { spacing: 8px; padding: 7px 10px; }
QToolButton { padding: 8px 14px; }
QPushButton { padding: 9px 16px; }
QPushButton#themeCard { padding: 11px 12px; }
QMenuBar::item { padding: 8px 14px; }
QMenu::item { padding: 8px 28px 8px 14px; }
QTabBar::tab { padding: 10px 20px; }
QTreeView::item, QTreeWidget::item, QListView::item, QListWidget::item { padding: 7px; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox { padding: 8px 12px; }
QHeaderView::section { padding: 8px; }
""",
}


# ── active state ───────────────────────────────────────────────────────────
_ACTIVE_THEME = "dark"           # resolved theme key
_ACTIVE_THEME_CHOICE = "dark"    # raw selection (may be "auto")
_ACTIVE_TOUCH = False
_ACTIVE_ACCENT = ""
_ACTIVE_DENSITY = "comfortable"
_ACTIVE_RADIUS = 6
_ACTIVE_UI_FONT_SIZE = DEFAULT_UI_FONT_SIZE


def _system_prefers_light() -> bool:
    """Best-effort OS dark/light detection used by the Auto theme."""
    try:
        app = QApplication.instance()
        if app is not None:
            from PySide6.QtCore import Qt

            scheme = app.styleHints().colorScheme()
            if scheme == Qt.ColorScheme.Light:
                return True
            if scheme == Qt.ColorScheme.Dark:
                return False
    except Exception:  # noqa: BLE001
        pass
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            ) as key:
                value, _kind = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return bool(value)
        except Exception:  # noqa: BLE001
            pass
    return False


def normalize_theme(theme: str) -> str:
    """Return a concrete theme key for *theme* (resolving ``auto``)."""
    raw = (theme or "dark").strip().lower()
    if raw == "auto":
        return "light" if _system_prefers_light() else "dark"
    return raw if raw in THEMES else "dark"


def get_theme(theme: str | None = None) -> Theme:
    """Return the :class:`Theme` for *theme* (active theme when ``None``)."""
    if theme is None:
        return THEMES.get(_ACTIVE_THEME, THEMES["dark"])
    return THEMES[normalize_theme(theme)]


def active_theme() -> str:
    """Return the resolved key of the active theme."""
    return _ACTIVE_THEME


def active_theme_choice() -> str:
    """Return the user's raw theme selection (may be ``auto``)."""
    return _ACTIVE_THEME_CHOICE


def active_touch_mode() -> bool:
    """Return True when the large, touch-friendly UI + keyboard mode is on."""
    return _ACTIVE_TOUCH


def is_light_theme(theme: str | None = None) -> bool:
    """True when the given (or active) theme uses a light palette."""
    if theme is None:
        return get_theme().is_light
    return get_theme(theme).is_light


def active_look() -> dict[str, Any]:
    """Return the active appearance options (for previews / restoring)."""
    return {
        "theme": _ACTIVE_THEME_CHOICE,
        "touch": _ACTIVE_TOUCH,
        "accent": _ACTIVE_ACCENT,
        "density": _ACTIVE_DENSITY,
        "radius": _ACTIVE_RADIUS,
        "ui_font_size": _ACTIVE_UI_FONT_SIZE,
    }


def active_colors(theme: str | None = None, accent: str | None = None) -> dict[str, str]:
    """Return the full effective colour palette (active theme when ``None``)."""
    if theme is None:
        th = get_theme()
        acc = _ACTIVE_ACCENT if accent is None else accent
    else:
        th = get_theme(theme)
        acc = accent or ""
    return _look_colors(th, acc)


def icon_palette(theme: str | None = None) -> dict[str, str]:
    """Return the icon colour palette for the active (or given) theme."""
    colors = active_colors(theme)
    return {
        "primary": colors["text"],
        "accent": colors["accent"],
        "muted": colors["muted"],
        "success": colors["success"],
        "warn": colors["warn"],
        "danger": colors["danger"],
        "on-accent": colors["on_accent"],
        "purple": colors["purple"],
        "pink": colors["pink"],
        "teal": colors["teal"],
    }


def build_stylesheet(
    theme: str = "dark",
    *,
    accent: str = "",
    density: str = "comfortable",
    radius: int = 6,
    ui_font_size: int = DEFAULT_UI_FONT_SIZE,
) -> str:
    """Generate the complete QSS for a theme + user overrides."""
    key = normalize_theme(theme)
    th = THEMES.get(key, THEMES["dark"])
    colors = _look_colors(th, accent)
    try:
        r = int(radius)
    except (TypeError, ValueError):
        r = 6
    r = max(0, min(16, r))
    try:
        font_size = int(ui_font_size)
    except (TypeError, ValueError):
        font_size = DEFAULT_UI_FONT_SIZE
    font_size = max(MIN_UI_FONT_SIZE, min(MAX_UI_FONT_SIZE, font_size))
    mapping = dict(colors)
    mapping.update({
        "r": r,
        "r_sm": max(0, r - 2),
        "r_lg": r + 3,
        "r_xl": r + 5,
        "ui_font_size": font_size,
    })
    qss = _THEME_QSS_TEMPLATE.substitute(mapping)
    density_key = density if density in _DENSITY_QSS else "comfortable"
    qss += _DENSITY_QSS[density_key]
    return qss


# Backwards-compatible module constants for the two original themes.
DARK_QSS = build_stylesheet("dark")
LIGHT_QSS = build_stylesheet("light")


def apply_theme(
    app: QApplication,
    theme: str = "dark",
    touch: bool | None = None,
    *,
    accent: str | None = None,
    density: str | None = None,
    radius: int | None = None,
    ui_font_size: int | None = None,
) -> None:
    """Apply a theme + look options to the entire application.

    ``touch=None`` (and any ``None`` style option) keeps the current value, so
    theme switches preserve Touch Mode and other appearance choices.
    """
    global _ACTIVE_THEME, _ACTIVE_THEME_CHOICE, _ACTIVE_TOUCH
    global _ACTIVE_ACCENT, _ACTIVE_DENSITY, _ACTIVE_RADIUS, _ACTIVE_UI_FONT_SIZE

    raw = (theme or "dark").strip().lower()
    if raw not in THEMES and raw != "auto":
        raw = "dark"
    resolved = normalize_theme(raw)
    _ACTIVE_THEME_CHOICE = raw
    _ACTIVE_THEME = resolved
    if touch is not None:
        _ACTIVE_TOUCH = bool(touch)
    if accent is not None:
        _ACTIVE_ACCENT = str(accent or "").strip().lower()
        if _ACTIVE_ACCENT not in ACCENT_COLORS:
            _ACTIVE_ACCENT = ""
    if density is not None:
        _ACTIVE_DENSITY = density if density in _DENSITY_QSS else "comfortable"
    if radius is not None:
        try:
            _ACTIVE_RADIUS = max(0, min(16, int(radius)))
        except (TypeError, ValueError):
            _ACTIVE_RADIUS = 6
    if ui_font_size is not None:
        try:
            _ACTIVE_UI_FONT_SIZE = max(
                MIN_UI_FONT_SIZE, min(MAX_UI_FONT_SIZE, int(ui_font_size))
            )
        except (TypeError, ValueError):
            _ACTIVE_UI_FONT_SIZE = DEFAULT_UI_FONT_SIZE

    qss = build_stylesheet(
        resolved,
        accent=_ACTIVE_ACCENT,
        density=_ACTIVE_DENSITY,
        radius=_ACTIVE_RADIUS,
        ui_font_size=_ACTIVE_UI_FONT_SIZE,
    )
    if _ACTIVE_TOUCH:
        qss += TOUCH_QSS
    try:
        if app is not None:
            app.setStyleSheet(qss)
        logger.info(
            "Applied theme: %s (choice=%s, accent=%s, density=%s, radius=%s, font=%s, touch=%s)",
            resolved, raw, _ACTIVE_ACCENT or "default", _ACTIVE_DENSITY,
            _ACTIVE_RADIUS, _ACTIVE_UI_FONT_SIZE, _ACTIVE_TOUCH,
        )
    except Exception:  # noqa: BLE001
        logger.exception("Failed to apply theme")
    try:
        from ui.common.icons import refresh_themed_icons

        refresh_themed_icons()
    except Exception:  # noqa: BLE001
        logger.exception("Failed to refresh themed icons")


def apply_look(app: QApplication, look: dict[str, Any]) -> None:
    """Apply a look dictionary as returned by :func:`active_look`."""
    apply_theme(
        app,
        look.get("theme", "dark"),
        touch=look.get("touch"),
        accent=look.get("accent", ""),
        density=look.get("density", "comfortable"),
        radius=look.get("radius", 6),
        ui_font_size=look.get("ui_font_size", DEFAULT_UI_FONT_SIZE),
    )


def set_touch_mode(app: QApplication | None, enabled: bool) -> None:
    """Turn Touch Mode on/off at runtime and refresh the whole UI."""
    if app is None:
        return
    apply_theme(app, _ACTIVE_THEME_CHOICE, touch=bool(enabled))
