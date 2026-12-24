"""Top bar of the Agent workspace: conversation identity and session actions."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QSize, Qt, Signal
from PySide6.QtGui import QAction, QKeyEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from agent_platform.application import EngineInfo
from ui.agent.theme import PALETTE, repolish
from ui.agent.widgets.common import ElidedLabel
from ui.common.icons import set_icon


class _TitleEdit(QLineEdit):
    """Inline title editor that turns Escape into an explicit cancel."""

    cancel_requested = Signal()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.cancel_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class HeaderBar(QFrame):
    """Displays the active conversation, live status, and inspector/menu actions."""

    rename_requested = Signal()
    rename_committed = Signal(str)
    rename_cancelled = Signal()
    pin_requested = Signal()
    delete_requested = Signal()
    toggle_inspector_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("agentHeader")
        self._title = ""
        self._subtitle = ""
        self._pinned = False
        self._renaming = False
        self._inspector_visible = True
        self._build_ui()

    # ── Construction ─────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(22, 12, 14, 12)
        layout.setSpacing(8)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)

        self.title_label = ElidedLabel("New conversation")
        self.title_label.setObjectName("headerTitle")
        text_col.addWidget(self.title_label)

        self.title_edit = _TitleEdit()
        self.title_edit.setObjectName("headerTitleEdit")
        self.title_edit.setMaxLength(80)
        self.title_edit.setAccessibleName("Conversation title")
        self.title_edit.hide()
        self.title_edit.returnPressed.connect(self._commit_rename)
        self.title_edit.editingFinished.connect(self._on_editing_finished)
        self.title_edit.cancel_requested.connect(self._cancel_rename)
        text_col.addWidget(self.title_edit)

        self.subtitle_label = ElidedLabel("Local conversation")
        self.subtitle_label.setObjectName("headerSubtitle")
        text_col.addWidget(self.subtitle_label)

        layout.addLayout(text_col, 1)
        layout.addSpacing(8)

        self.runtime_pill = QLabel()
        self.runtime_pill.setObjectName("runtimePill")
        self.runtime_pill.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.runtime_pill, 0, Qt.AlignmentFlag.AlignVCenter)

        self.inspector_button = QPushButton()
        self.inspector_button.setObjectName("iconButton")
        set_icon(self.inspector_button, "panel-right", "muted", 18)
        self.inspector_button.setFixedSize(34, 34)
        self.inspector_button.setCheckable(True)
        self.inspector_button.setChecked(True)
        self.inspector_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.inspector_button.setToolTip("Toggle inspector   ·   Ctrl+I")
        self.inspector_button.setAccessibleName("Toggle inspector")
        self.inspector_button.setProperty("active", "true")
        self.inspector_button.clicked.connect(self.toggle_inspector_requested.emit)
        layout.addWidget(self.inspector_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self.menu_button = QPushButton()
        self.menu_button.setObjectName("iconButton")
        set_icon(self.menu_button, "more", "muted", 18)
        self.menu_button.setFixedSize(34, 34)
        self.menu_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.menu_button.setToolTip("Conversation actions")
        self.menu_button.setAccessibleName("Conversation actions")
        self.menu_button.clicked.connect(self._show_menu)
        layout.addWidget(self.menu_button, 0, Qt.AlignmentFlag.AlignVCenter)

    # ── Public API ───────────────────────────────────────────────────────
    def set_conversation(self, title: str, subtitle: str, *, pinned: bool) -> None:
        self._title = title
        self._subtitle = subtitle
        self._pinned = bool(pinned)
        self.title_label.set_full_text(title)
        self.subtitle_label.set_full_text(subtitle)
        if self._renaming:
            self.cancel_rename()

    def set_engine_info(self, info: EngineInfo) -> None:
        dot = PALETTE.green if info.available else PALETTE.amber
        self.runtime_pill.setText(
            f'<span style="color:{dot};">●</span>&nbsp; {info.display_name}'
        )
        self.runtime_pill.setToolTip(info.description)

    def set_inspector_visible(self, visible: bool) -> None:
        self._inspector_visible = bool(visible)
        self.inspector_button.blockSignals(True)
        self.inspector_button.setChecked(self._inspector_visible)
        self.inspector_button.blockSignals(False)
        self.inspector_button.setProperty("active", "true" if self._inspector_visible else "false")
        repolish(self.inspector_button)

    @property
    def is_renaming(self) -> bool:
        return self._renaming

    def begin_rename(self) -> None:
        if self._renaming:
            return
        self._renaming = True
        self.title_label.hide()
        self.title_edit.setText(self._title)
        self.title_edit.show()
        self.title_edit.setFocus(Qt.FocusReason.OtherFocusReason)
        self.title_edit.selectAll()

    def cancel_rename(self) -> None:
        if not self._renaming:
            return
        self._renaming = False
        self.title_edit.hide()
        self.title_label.show()

    # ── Inline rename ────────────────────────────────────────────────────
    def _on_editing_finished(self) -> None:
        if self._renaming:
            self._commit_rename()

    def _commit_rename(self) -> None:
        if not self._renaming:
            return
        value = " ".join(self.title_edit.text().split())
        new_title = value or self._title
        self._renaming = False
        self.title_edit.hide()
        self.title_label.show()
        self.rename_committed.emit(new_title)

    def _cancel_rename(self) -> None:
        if not self._renaming:
            return
        self._renaming = False
        self.title_edit.hide()
        self.title_label.show()
        self.rename_cancelled.emit()

    # ── Overflow menu ────────────────────────────────────────────────────
    def _build_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.setObjectName("agentMenu")
        menu.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        rename_action = QAction("Rename", menu)
        set_icon(rename_action, "edit", None, 15)
        rename_action.triggered.connect(self.rename_requested.emit)
        menu.addAction(rename_action)

        pin_label = "Unpin conversation" if self._pinned else "Pin to top"
        pin_action = QAction(pin_label, menu)
        set_icon(pin_action, "pin", "warn", 15)
        pin_action.triggered.connect(self.pin_requested.emit)
        menu.addAction(pin_action)

        menu.addSeparator()

        delete_action = QAction("Delete conversation", menu)
        set_icon(delete_action, "trash", "danger", 15)
        delete_action.triggered.connect(self.delete_requested.emit)
        menu.addAction(delete_action)
        return menu

    def _show_menu(self) -> None:
        menu = self._build_menu()
        pos = self.menu_button.mapToGlobal(QPoint(-150 + self.menu_button.width(), self.menu_button.height() + 4))
        menu.exec(pos)
        menu.deleteLater()
