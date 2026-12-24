"""Scrollable, grouped conversation list with row actions."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QSize, Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from agent_platform.domain import ConversationSummary
from ui.agent.formatting import friendly_time
from ui.agent.theme import repolish
from ui.agent.widgets.common import ElidedLabel
from ui.common.icons import set_icon


class ConversationRow(QFrame):
    """A single conversation entry: title, preview, time, and actions menu."""

    selected = Signal(str)
    rename_requested = Signal(str)
    delete_requested = Signal(str)
    pin_requested = Signal(str)

    def __init__(
        self,
        summary: ConversationSummary,
        *,
        is_selected: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._summary = summary
        self._selected = is_selected
        self.setObjectName("conversationRow")
        self.setProperty("selected", "true" if is_selected else "false")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMinimumHeight(58)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._build_ui(summary)
        self._sync_selection_style()

    # ── UI ───────────────────────────────────────────────────────────────
    def _build_ui(self, summary: ConversationSummary) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(11, 7, 5, 7)
        layout.setSpacing(4)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(5)

        self.title_label = ElidedLabel(summary.title)
        self.title_label.setObjectName("rowTitle")
        self.title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        top_row.addWidget(self.title_label, 1)

        self.running_dot = QLabel("●")
        self.running_dot.setObjectName("rowRunningDot")
        self.running_dot.setToolTip("Agent is working on this conversation")
        self.running_dot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.running_dot.setVisible(summary.is_running)
        top_row.addWidget(self.running_dot, 0, Qt.AlignmentFlag.AlignVCenter)

        self.time_label = QLabel(friendly_time(summary.updated_at))
        self.time_label.setObjectName("rowTime")
        self.time_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        top_row.addWidget(self.time_label, 0, Qt.AlignmentFlag.AlignVCenter)
        text_col.addLayout(top_row)

        bottom_row = QHBoxLayout()
        bottom_row.setContentsMargins(0, 0, 0, 0)
        bottom_row.setSpacing(2)

        self.preview_label = ElidedLabel(summary.preview)
        self.preview_label.setObjectName("rowPreview")
        self.preview_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        bottom_row.addWidget(self.preview_label, 1)

        self.more_button = QPushButton()
        self.more_button.setObjectName("rowAction")
        set_icon(self.more_button, "more", "muted", 15)
        self.more_button.setFixedSize(24, 24)
        self.more_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more_button.setToolTip("Conversation actions")
        self.more_button.setAccessibleName(f"Actions for {summary.title}")
        self.more_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.more_button.clicked.connect(self._show_menu_from_button)
        bottom_row.addWidget(self.more_button, 0, Qt.AlignmentFlag.AlignVCenter)

        text_col.addLayout(bottom_row)
        layout.addLayout(text_col, 1)

        self.setToolTip(f"{summary.title}\n{summary.preview}")

    # ── State ────────────────────────────────────────────────────────────
    @property
    def conversation_id(self) -> str:
        return self._summary.id

    @property
    def summary(self) -> ConversationSummary:
        return self._summary

    def set_selected(self, selected: bool) -> None:
        if self._selected == selected:
            return
        self._selected = selected
        self.setProperty("selected", "true" if selected else "false")
        self._sync_selection_style()

    def _sync_selection_style(self) -> None:
        repolish(self)
        for label in (self.title_label, self.preview_label, self.time_label):
            repolish(label)

    # ── Actions ──────────────────────────────────────────────────────────
    def _build_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.setObjectName("agentMenu")
        menu.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        rename_action = QAction("Rename", menu)
        set_icon(rename_action, "edit", None, 15)
        rename_action.triggered.connect(lambda: self.rename_requested.emit(self._summary.id))
        menu.addAction(rename_action)

        pin_label = "Unpin conversation" if self._summary.pinned else "Pin to top"
        pin_action = QAction(pin_label, menu)
        set_icon(pin_action, "pin", "warn", 15)
        pin_action.triggered.connect(lambda: self.pin_requested.emit(self._summary.id))
        menu.addAction(pin_action)

        menu.addSeparator()

        delete_action = QAction("Delete", menu)
        set_icon(delete_action, "trash", "danger", 15)
        delete_action.triggered.connect(lambda: self.delete_requested.emit(self._summary.id))
        menu.addAction(delete_action)
        return menu

    def _show_menu_from_button(self) -> None:
        menu = self._build_menu()
        pos = self.more_button.mapToGlobal(QPoint(0, self.more_button.height() + 2))
        menu.exec(pos)
        menu.deleteLater()

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        menu = self._build_menu()
        menu.exec(event.globalPos())
        menu.deleteLater()
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.selected.emit(self._summary.id)
        super().mouseReleaseEvent(event)


class ConversationList(QScrollArea):
    """Groups conversations into Pinned and Recent sections, with search."""

    conversation_selected = Signal(str)
    rename_requested = Signal(str)
    delete_requested = Signal(str)
    pin_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("conversationScroll")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.viewport().setAutoFillBackground(False)
        self.viewport().setStyleSheet("background: transparent;")

        self._summaries: list[ConversationSummary] = []
        self._selected_id: str | None = None
        self._filter = ""
        self._visible_order: list[str] = []
        self._rows: dict[str, ConversationRow] = {}

    # ── Public API ───────────────────────────────────────────────────────
    def set_conversations(
        self,
        summaries: list[ConversationSummary],
        selected_id: str | None,
    ) -> None:
        self._summaries = list(summaries)
        self._selected_id = selected_id
        self._rebuild()

    def set_selected(self, conversation_id: str | None) -> None:
        if self._selected_id == conversation_id:
            return
        self._selected_id = conversation_id
        for row_id, row in self._rows.items():
            row.set_selected(row_id == conversation_id)

    def set_filter(self, text: str) -> None:
        cleaned = (text or "").strip().lower()
        if cleaned == self._filter:
            return
        self._filter = cleaned
        self._rebuild()

    def visible_ids(self) -> list[str]:
        return list(self._visible_order)

    # ── Rendering ────────────────────────────────────────────────────────
    def _filtered(self) -> list[ConversationSummary]:
        if not self._filter:
            return list(self._summaries)
        needle = self._filter
        return [
            summary
            for summary in self._summaries
            if needle in summary.title.lower()
            or needle in summary.preview.lower()
            or needle in summary.workspace_path.lower()
        ]

    def _rebuild(self) -> None:
        scroll_value = self.verticalScrollBar().value()
        old = self.takeWidget()
        if old is not None:
            old.deleteLater()

        content = QWidget()
        content.setObjectName("conversationListContent")
        content.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        content.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 4, 10)
        layout.setSpacing(3)

        self._rows = {}
        self._visible_order = []
        visible = self._filtered()

        if not self._summaries:
            self._add_empty(layout, "No conversations yet", "Create a task and it will appear here.")
        elif not visible:
            self._add_empty(layout, "No matches", "Try a different title or keyword.")
        else:
            pinned = [s for s in visible if s.pinned]
            recent = [s for s in visible if not s.pinned]
            if pinned:
                self._add_section(layout, "Pinned")
                for summary in pinned:
                    self._add_row(layout, summary)
            if recent:
                self._add_section(layout, "Recent")
                for summary in recent:
                    self._add_row(layout, summary)

        layout.addStretch(1)
        self.setWidget(content)
        self.verticalScrollBar().setValue(scroll_value)

    def _add_section(self, layout: QVBoxLayout, title: str) -> None:
        holder = QWidget()
        holder.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        holder.setStyleSheet("background: transparent;")
        holder_layout = QHBoxLayout(holder)
        holder_layout.setContentsMargins(8, 8, 4, 3)
        holder_layout.setSpacing(0)
        label = QLabel(title.upper())
        label.setObjectName("sidebarSectionLabel")
        holder_layout.addWidget(label)
        layout.addWidget(holder)

    def _add_row(self, layout: QVBoxLayout, summary: ConversationSummary) -> None:
        row = ConversationRow(summary, is_selected=summary.id == self._selected_id)
        row.selected.connect(self._on_row_selected)
        row.rename_requested.connect(self.rename_requested.emit)
        row.delete_requested.connect(self.delete_requested.emit)
        row.pin_requested.connect(self.pin_requested.emit)
        layout.addWidget(row)
        self._rows[summary.id] = row
        self._visible_order.append(summary.id)

    def _add_empty(self, layout: QVBoxLayout, title: str, body: str) -> None:
        holder = QWidget()
        holder.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        holder.setStyleSheet("background: transparent;")
        holder_layout = QVBoxLayout(holder)
        holder_layout.setContentsMargins(16, 26, 16, 12)
        holder_layout.setSpacing(5)
        title_label = QLabel(title)
        title_label.setObjectName("listEmptyTitle")
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body_label = QLabel(body)
        body_label.setObjectName("listEmptyBody")
        body_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body_label.setWordWrap(True)
        holder_layout.addWidget(title_label)
        holder_layout.addWidget(body_label)
        layout.addWidget(holder)

    # ── Events ───────────────────────────────────────────────────────────
    def _on_row_selected(self, conversation_id: str) -> None:
        self.set_selected(conversation_id)
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self.conversation_selected.emit(conversation_id)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up) and self._visible_order:
            try:
                index = self._visible_order.index(self._selected_id or "")
            except ValueError:
                index = -1
            delta = 1 if event.key() == Qt.Key.Key_Down else -1
            if index == -1:
                next_index = 0 if delta > 0 else len(self._visible_order) - 1
            else:
                next_index = max(0, min(len(self._visible_order) - 1, index + delta))
            next_id = self._visible_order[next_index]
            if next_id != self._selected_id:
                self._on_row_selected(next_id)
            event.accept()
            return
        super().keyPressEvent(event)
