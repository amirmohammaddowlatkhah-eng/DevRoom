"""Theme-aware styling helpers for the DevRoom Project Manager UI."""
from __future__ import annotations

from datetime import date

from PySide6.QtWidgets import QWidget

from core.project_management import Task, is_overdue, parse_due_date
from ui.theme_manager import active_theme

_DARK: dict[str, str] = {
    "window": "#181926",
    "panel": "#1e2030",
    "panel_alt": "#1b1e2e",
    "surface": "#24273a",
    "surface_hover": "#2b2f44",
    "border": "#363a4f",
    "border_strong": "#494d64",
    "text": "#cad3f5",
    "text_strong": "#eef1ff",
    "muted": "#8b93b0",
    "accent": "#8aadf4",
    "accent_soft": "#2a3556",
    "on_accent": "#11131f",
    "success": "#a6e3a1",
    "success_soft": "#22382b",
    "warn": "#eed49f",
    "warn_soft": "#3b3427",
    "danger": "#ed8796",
    "danger_soft": "#3d252d",
    "purple": "#c6a0f6",
    "purple_soft": "#33294a",
    "pink": "#f5bde6",
    "teal": "#8bd5ca",
    "teal_soft": "#1f3a3a",
    "scroll": "#363a4f",
}

_LIGHT: dict[str, str] = {
    "window": "#eff1f5",
    "panel": "#e6e9ef",
    "panel_alt": "#f5f6fa",
    "surface": "#ffffff",
    "surface_hover": "#f1f5ff",
    "border": "#ccd0da",
    "border_strong": "#acb0be",
    "text": "#4c4f69",
    "text_strong": "#1e293b",
    "muted": "#6c6f85",
    "accent": "#1e66f5",
    "accent_soft": "#dbe7ff",
    "on_accent": "#ffffff",
    "success": "#15803d",
    "success_soft": "#dcfce7",
    "warn": "#b45309",
    "warn_soft": "#fef3c7",
    "danger": "#dc2626",
    "danger_soft": "#fee2e2",
    "purple": "#7c3aed",
    "purple_soft": "#ede9fe",
    "pink": "#db2777",
    "teal": "#0f766e",
    "teal_soft": "#ccfbf1",
    "scroll": "#bcc0cc",
}

_STATUS_COLOR_KEYS: dict[str, str] = {
    "backlog": "muted",
    "todo": "accent",
    "in_progress": "warn",
    "review": "purple",
    "done": "success",
}

_PRIORITY_COLOR_KEYS: dict[str, str] = {
    "low": "muted",
    "medium": "accent",
    "high": "warn",
    "urgent": "danger",
}


def pm_colors() -> dict[str, str]:
    """Return the colour palette matching the active DevRoom theme."""
    return dict(_LIGHT if active_theme() == "light" else _DARK)


def status_color(status: str) -> str:
    palette = pm_colors()
    return palette.get(_STATUS_COLOR_KEYS.get(status, "muted"), palette["muted"])


def status_soft_color(status: str) -> str:
    palette = pm_colors()
    soft_keys = {
        "backlog": "surface",
        "todo": "accent_soft",
        "in_progress": "warn_soft",
        "review": "purple_soft",
        "done": "success_soft",
    }
    return palette.get(soft_keys.get(status, "surface"), palette["surface"])


def priority_color(priority: str) -> str:
    palette = pm_colors()
    return palette.get(_PRIORITY_COLOR_KEYS.get(priority, "muted"), palette["muted"])


def priority_soft_color(priority: str) -> str:
    palette = pm_colors()
    soft = {
        "low": "surface",
        "medium": "accent_soft",
        "high": "warn_soft",
        "urgent": "danger_soft",
    }
    return palette.get(soft.get(priority, "surface"), palette["surface"])


def due_text(task: Task, today: date | None = None) -> tuple[str, str]:
    """Return ``(label, colour_key)`` for a task's due date.

    ``colour_key`` is one of ``danger`` (overdue), ``warn`` (due soon),
    ``success`` (done), ``muted`` (normal / none).
    """
    due = parse_due_date(task.due_date)
    if due is None:
        return "", "muted"
    if task.status == "done":
        return due.strftime("%b %d"), "success"
    today = today or date.today()
    delta = (due - today).days
    if delta < 0:
        days = abs(delta)
        return (f"Overdue {days}d" if days > 1 else "Overdue"), "danger"
    if delta == 0:
        return "Due today", "warn"
    if delta == 1:
        return "Due tomorrow", "warn"
    if delta <= 7:
        return f"Due in {delta}d", "warn"
    return due.strftime("%b %d"), "muted"


def project_deadline_text(deadline: str, today: date | None = None) -> tuple[str, str]:
    due = parse_due_date(deadline)
    if due is None:
        return "", "muted"
    today = today or date.today()
    delta = (due - today).days
    if delta < 0:
        return f"Deadline passed ({due.strftime('%b %d')})", "danger"
    if delta == 0:
        return "Deadline: today", "warn"
    if delta <= 7:
        return f"Deadline in {delta}d ({due.strftime('%b %d')})", "warn"
    return f"Deadline: {due.strftime('%b %d, %Y')}", "muted"


def repolish(widget: QWidget) -> None:
    """Re-apply the stylesheet after changing a dynamic Qt property."""
    try:
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)
        widget.update()
    except Exception:  # noqa: BLE001
        pass


def build_pm_qss() -> str:
    """Build the Project Manager stylesheet for the active theme."""
    c = pm_colors()
    return f"""
QDialog#pmWindow {{
    background-color: {c['window']};
}}
QWidget#pmRoot {{
    background-color: {c['window']};
}}
QFrame#pmSidebar {{
    background-color: {c['panel']};
    border-right: 1px solid {c['border']};
}}
QLabel#pmTitle {{
    color: {c['text_strong']};
    font-size: 21px;
    font-weight: 700;
    background: transparent;
}}
QLabel#pmProjectTitle {{
    color: {c['text_strong']};
    font-size: 18px;
    font-weight: 700;
    background: transparent;
}}
QLabel#pmSectionTitle {{
    color: {c['text_strong']};
    font-size: 13px;
    font-weight: 700;
    background: transparent;
}}
QLabel#pmSubtitle {{
    color: {c['muted']};
    font-size: 12px;
    background: transparent;
}}
QLabel#pmMuted {{
    color: {c['muted']};
    background: transparent;
}}
QLabel#pmBody {{
    color: {c['text']};
    background: transparent;
}}
QLabel#pmCardTitle {{
    color: {c['text_strong']};
    font-size: 13px;
    font-weight: 600;
    background: transparent;
}}
QLabel#pmCardMeta {{
    color: {c['muted']};
    font-size: 11px;
    background: transparent;
}}
QLabel#pmColumnTitle {{
    color: {c['text_strong']};
    font-size: 13px;
    font-weight: 700;
    background: transparent;
}}
QLabel#pmCountBadge {{
    color: {c['muted']};
    background-color: {c['surface']};
    border: 1px solid {c['border']};
    border-radius: 9px;
    padding: 1px 8px;
    font-size: 11px;
    font-weight: 600;
}}
QFrame#pmProjectHeader {{
    background-color: {c['panel']};
    border: 1px solid {c['border']};
    border-radius: 10px;
}}
QFrame#pmToolbarCard {{
    background-color: {c['panel']};
    border: 1px solid {c['border']};
    border-radius: 10px;
}}
QFrame#pmColumn {{
    background-color: {c['panel_alt']};
    border: 1px solid {c['border']};
    border-radius: 11px;
}}
QFrame#pmColumn[dropActive="true"] {{
    border: 1px solid {c['accent']};
    background-color: {c['panel']};
}}
QFrame#pmCard {{
    background-color: {c['surface']};
    border: 1px solid {c['border']};
    border-radius: 9px;
}}
QFrame#pmCard:hover {{
    border: 1px solid {c['accent']};
    background-color: {c['surface_hover']};
}}
QFrame#pmCard[dragging="true"] {{
    border: 1px dashed {c['accent']};
    background-color: {c['surface_hover']};
}}
QFrame#pmDropIndicator {{
    background-color: {c['accent']};
    border: none;
    border-radius: 2px;
}}
QFrame#pmDivider {{
    background-color: {c['border']};
    border: none;
    max-height: 1px;
    min-height: 1px;
}}
QFrame#pmTile {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 9px;
}}
QFrame#pmTile:hover {{
    background-color: {c['surface']};
    border: 1px solid {c['border']};
}}
QFrame#pmTile[active="true"] {{
    background-color: {c['accent_soft']};
    border: 1px solid {c['accent']};
}}
QPushButton {{
    background-color: {c['surface']};
    color: {c['text']};
    border: 1px solid {c['border']};
    border-radius: 7px;
    padding: 6px 12px;
    font-weight: 500;
}}
QPushButton:hover {{
    background-color: {c['surface_hover']};
    border-color: {c['accent']};
}}
QPushButton:pressed {{
    background-color: {c['panel']};
}}
QPushButton:disabled {{
    color: {c['muted']};
    background-color: {c['panel']};
}}
QPushButton#pmPrimary {{
    background-color: {c['accent']};
    color: {c['on_accent']};
    border: 1px solid {c['accent']};
    font-weight: 700;
}}
QPushButton#pmPrimary:hover {{
    background-color: {c['text_strong']};
    border-color: {c['text_strong']};
    color: {c['window']};
}}
QPushButton#pmDanger {{
    background-color: transparent;
    color: {c['danger']};
    border: 1px solid {c['border']};
}}
QPushButton#pmDanger:hover {{
    background-color: {c['danger_soft']};
    border-color: {c['danger']};
}}
QPushButton#pmGhost {{
    background-color: transparent;
    color: {c['text']};
    border: 1px solid transparent;
}}
QPushButton#pmGhost:hover {{
    background-color: {c['surface']};
    border-color: {c['border']};
}}
QPushButton#pmIconButton {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 4px;
    min-width: 26px;
    min-height: 26px;
}}
QPushButton#pmIconButton:hover {{
    background-color: {c['surface_hover']};
    border-color: {c['border']};
}}
QPushButton#pmAddTask {{
    background-color: transparent;
    color: {c['muted']};
    border: 1px dashed {c['border']};
    border-radius: 8px;
    padding: 7px;
    text-align: center;
}}
QPushButton#pmAddTask:hover {{
    color: {c['accent']};
    border-color: {c['accent']};
    background-color: {c['surface']};
}}
QPushButton#pmSegment {{
    background-color: transparent;
    color: {c['muted']};
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 4px 12px;
}}
QPushButton#pmSegment:hover {{
    color: {c['text']};
    background-color: {c['surface']};
}}
QPushButton#pmSegment:checked {{
    background-color: {c['accent_soft']};
    color: {c['accent']};
    border: 1px solid {c['accent']};
    font-weight: 700;
}}
QFrame#pmSegmentBar {{
    background-color: {c['surface']};
    border: 1px solid {c['border']};
    border-radius: 8px;
}}
QLineEdit, QComboBox, QDateEdit, QSpinBox {{
    background-color: {c['surface']};
    color: {c['text']};
    border: 1px solid {c['border']};
    border-radius: 7px;
    padding: 5px 9px;
    selection-background-color: {c['accent']};
    selection-color: {c['on_accent']};
}}
QLineEdit:focus, QComboBox:focus, QDateEdit:focus {{
    border: 1px solid {c['accent']};
}}
QComboBox::drop-down, QDateEdit::drop-down {{
    border: none;
    width: 22px;
}}
QComboBox QAbstractItemView {{
    background-color: {c['surface']};
    color: {c['text']};
    border: 1px solid {c['border']};
    selection-background-color: {c['accent_soft']};
    selection-color: {c['text_strong']};
    outline: none;
}}
QCheckBox {{
    color: {c['text']};
    background: transparent;
    spacing: 7px;
}}
QProgressBar#pmProgress {{
    background-color: {c['surface']};
    border: 1px solid {c['border']};
    border-radius: 5px;
    height: 9px;
    max-height: 9px;
    text-align: center;
}}
QProgressBar#pmProgress::chunk {{
    background-color: {c['accent']};
    border-radius: 4px;
}}
QTableWidget#pmTable {{
    background-color: {c['panel']};
    alternate-background-color: {c['panel_alt']};
    color: {c['text']};
    border: 1px solid {c['border']};
    border-radius: 10px;
    gridline-color: {c['border']};
    outline: none;
}}
QTableWidget#pmTable::item {{
    padding: 6px 8px;
    border: none;
}}
QTableWidget#pmTable::item:selected {{
    background-color: {c['accent_soft']};
    color: {c['text_strong']};
}}
QHeaderView::section {{
    background-color: {c['surface']};
    color: {c['muted']};
    padding: 8px 8px;
    border: none;
    border-bottom: 1px solid {c['border']};
    font-weight: 700;
}}
QScrollArea {{
    background: transparent;
    border: none;
}}
QScrollArea > QWidget > QWidget {{
    background: transparent;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
    margin: 2px;
}}
QScrollBar::handle:horizontal {{
    background: {c['scroll']};
    border-radius: 4px;
    min-width: 32px;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {c['scroll']};
    border-radius: 4px;
    min-height: 32px;
}}
QScrollBar::add-line, QScrollBar::sub-line {{
    width: 0px;
    height: 0px;
}}
QMenu {{
    background-color: {c['surface']};
    color: {c['text']};
    border: 1px solid {c['border']};
    border-radius: 8px;
    padding: 4px;
}}
QMenu::item {{
    padding: 6px 22px 6px 10px;
    border-radius: 5px;
}}
QMenu::item:selected {{
    background-color: {c['accent_soft']};
    color: {c['text_strong']};
}}
QMenu::separator {{
    height: 1px;
    background: {c['border']};
    margin: 4px 6px;
}}
QToolTip {{
    background-color: {c['surface']};
    color: {c['text']};
    border: 1px solid {c['border_strong']};
    padding: 5px 8px;
}}
QLabel#pmTag {{
    background-color: {c['surface']};
    color: {c['muted']};
    border: 1px solid {c['border']};
    border-radius: 7px;
    padding: 1px 6px;
    font-size: 10px;
}}
QLabel#pmEmptyTitle {{
    color: {c['text_strong']};
    font-size: 18px;
    font-weight: 700;
    background: transparent;
}}
"""


__all__ = [
    "build_pm_qss",
    "due_text",
    "pm_colors",
    "priority_color",
    "priority_soft_color",
    "project_deadline_text",
    "repolish",
    "status_color",
    "status_soft_color",
]
