"""Far-left workspace rail that switches between IDE and Agent.

This rail belongs to the application shell, not to the IDE. It knows nothing
about editors, files, or agent internals - only about :class:`AppSection`.
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ui.common.icons import ICONS_DIR, set_icon
from ui.shell.section import AppSection
from ui.theme_manager import icon_palette

_RAIL_QSS = """
QFrame#sectionRail {
    background-color: #0d0f18;
    border: none;
    border-right: 1px solid #222840;
}
QLabel#railCaption {
    color: #5d6789;
    font-size: 9px;
    font-weight: 700;
    letter-spacing: 1px;
    background: transparent;
}
QFrame#railSeparator {
    background-color: #222840;
    border: none;
    min-height: 1px;
    max-height: 1px;
}
QToolButton#railButton {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 13px;
    color: #7c87ab;
    font-size: 10px;
    font-weight: 600;
    padding: 5px 2px 4px 2px;
}
QToolButton#railButton:hover {
    background-color: #171b2c;
    color: #c8d3f5;
}
QToolButton#railButton:checked {
    background-color: #1c2440;
    border: 1px solid #33416b;
    color: #eef3ff;
}
QToolButton#railButton:focus {
    border: 1px solid #4d639e;
}
QToolTip {
    background-color: #1b2034;
    color: #dbe4ff;
    border: 1px solid #3a4569;
    padding: 5px 8px;
}
"""


class BrandMark(QWidget):
    """Painted DevRoom monogram: a gradient tile with a code glyph."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(40, 40)
        self.setToolTip("DevRoom")
        self.setAccessibleName("DevRoom")

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt naming
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        logo_path = ICONS_DIR / "logo.svg"
        try:
            renderer = QSvgRenderer(str(logo_path))
            renderer.render(painter, QRectF(2, 2, 36, 36))
        except Exception:  # noqa: BLE001
            pass
        painter.end()


class _SectionButton(QToolButton):
    """Icon + label rail button with a painted active indicator."""

    def __init__(self, section: AppSection, tooltip: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._section = section
        self.setObjectName("railButton")
        self.setCheckable(True)
        self.setAutoExclusive(False)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.setIconSize(QSize(22, 22))
        self.setText(section.display_name)
        self.setToolTip(tooltip)
        self.setAccessibleName(f"{section.display_name} workspace")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(54, 58)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._apply_icon()

    def _apply_icon(self) -> None:
        color = None if self.isChecked() else "muted"
        icon_name = "code" if self._section is AppSection.IDE else "sparkles"
        set_icon(self, icon_name, color, 22, 1.8)

    def set_active(self, active: bool) -> None:
        self.setChecked(active)
        self._apply_icon()

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if self.isChecked():
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(icon_palette().get("accent", "#8ab4f8")))
            painter.drawRoundedRect(QRectF(0.0, 16.0, 3.0, 26.0), 1.5, 1.5)
            painter.end()


class SectionRail(QFrame):
    """Slim vertical switcher between the IDE and Agent workspaces."""

    section_changed = Signal(object)  # AppSection

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("sectionRail")
        self.setFixedWidth(68)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.setStyleSheet(_RAIL_QSS)

        self._buttons: dict[AppSection, _SectionButton] = {}
        self._active = AppSection.IDE
        self._build_ui()

    # ── construction ─────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 16, 6, 14)
        layout.setSpacing(10)

        brand = BrandMark()
        layout.addWidget(brand, 0, Qt.AlignmentFlag.AlignHCenter)

        separator = QFrame()
        separator.setObjectName("railSeparator")
        layout.addWidget(separator)
        layout.addSpacing(2)

        caption = QLabel("ROOMS")
        caption.setObjectName("railCaption")
        caption.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(caption)

        self.ide_button = _SectionButton(AppSection.IDE, "IDE workspace   ·   Ctrl+1")
        self.agent_button = _SectionButton(AppSection.AGENT, "Agent workspace   ·   Ctrl+2")
        for section, button in ((AppSection.IDE, self.ide_button), (AppSection.AGENT, self.agent_button)):
            self._buttons[section] = button
            button.clicked.connect(lambda _checked=False, s=section: self._on_button_clicked(s))
            layout.addWidget(button, 0, Qt.AlignmentFlag.AlignHCenter)

        layout.addStretch(1)

        hint = QLabel("LOCAL")
        hint.setObjectName("railCaption")
        hint.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        hint.setToolTip("DevRoom runs locally on this machine")
        layout.addWidget(hint)

        self.set_active(AppSection.IDE)

    # ── public API ───────────────────────────────────────────────────────
    @property
    def active_section(self) -> AppSection:
        return self._active

    def set_active(self, section: AppSection) -> None:
        """Reflect the active workspace without emitting ``section_changed``."""
        self._active = section
        for item, button in self._buttons.items():
            button.set_active(item is section)

    def button_for(self, section: AppSection) -> QToolButton:
        return self._buttons[section]

    # ── events ───────────────────────────────────────────────────────────
    def _on_button_clicked(self, section: AppSection) -> None:
        # QToolButton toggles itself before emitting ``clicked``; re-latch the
        # rail so the active section can never be toggled off by a second click.
        changed = section is not self._active
        self.set_active(section)
        if changed:
            self.section_changed.emit(section)
