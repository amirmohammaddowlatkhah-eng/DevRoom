"""Chat transcript canvas, welcome state, and starter suggestions."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from agent_platform.application import EngineInfo
from agent_platform.domain import Conversation, Message, MessageRole
from ui.agent.theme import PALETTE
from ui.agent.widgets.common import AgentAvatar
from ui.agent.widgets.message_view import AssistantMessageView, UserMessageView
from ui.common.icons import set_label_icon

_STARTERS: tuple[tuple[str, str, str, str], ...] = (
    (
        "workflow",
        "Plan a feature",
        "Break a goal into clear, ordered steps",
        "Help me plan a new feature. Ask for any context you need, then propose a step-by-step implementation plan with risks and verification points.",
    ),
    (
        "layers",
        "Explain a codebase",
        "Map architecture, data flow, and key modules",
        "I want a guided tour of a codebase. Tell me which folder or files to share, then explain the architecture and how the pieces fit together.",
    ),
    (
        "code",
        "Draft an implementation",
        "Turn a specification into clean code",
        "Help me implement a feature from a specification. Start by clarifying requirements and constraints, then draft clean, production-ready code.",
    ),
    (
        "shield",
        "Review & harden",
        "Find bugs, edge cases, and design smells",
        "Review my work like a senior engineer. Look for bugs, edge cases, security issues, and maintainability problems, and suggest concrete fixes.",
    ),
)


class SuggestionCard(QPushButton):
    """Clickable starter prompt card used on the welcome screen."""

    def __init__(
        self,
        icon_name: str,
        title: str,
        description: str,
        prompt: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.prompt = prompt
        self.setObjectName("suggestionCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumHeight(76)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(title)
        self.setToolTip(prompt)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(13, 11, 13, 11)
        layout.setSpacing(11)

        icon_label = QLabel()
        icon_label.setObjectName("suggestionIcon")
        icon_label.setFixedSize(34, 34)
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        set_label_icon(icon_label, icon_name, "accent", 17)
        icon_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(icon_label, 0, Qt.AlignmentFlag.AlignVCenter)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)
        title_label = QLabel(title)
        title_label.setObjectName("suggestionTitle")
        title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        text_col.addWidget(title_label)
        desc_label = QLabel(description)
        desc_label.setObjectName("suggestionDesc")
        desc_label.setWordWrap(True)
        desc_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        text_col.addWidget(desc_label)
        layout.addLayout(text_col, 1)


class EmptyState(QWidget):
    """Welcome screen shown while a conversation has no messages."""

    prompt_selected = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("emptyState")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setStyleSheet("background: transparent;")
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 16, 24, 16)
        outer.setSpacing(0)
        outer.addStretch(2)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addStretch(1)

        column = QWidget()
        column.setObjectName("emptyColumn")
        column.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        column.setStyleSheet("background: transparent;")
        column.setMaximumWidth(720)
        column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        col = QVBoxLayout(column)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)

        avatar = AgentAvatar(60)
        col.addWidget(avatar, 0, Qt.AlignmentFlag.AlignHCenter)
        col.addSpacing(14)

        eyebrow = QLabel("AGENT WORKSPACE")
        eyebrow.setObjectName("emptyEyebrow")
        eyebrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
        col.addWidget(eyebrow)
        col.addSpacing(7)

        title = QLabel("What should we work on?")
        title.setObjectName("emptyTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        col.addWidget(title)
        col.addSpacing(8)

        subtitle = QLabel(
            "A focused space for tasks, tools, and long-running work — "
            "completely separate from your IDE session."
        )
        subtitle.setObjectName("emptySubtitle")
        subtitle.setWordWrap(True)
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle.setMaximumWidth(540)
        col.addWidget(subtitle, 0, Qt.AlignmentFlag.AlignHCenter)
        col.addSpacing(22)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(11)
        grid.setVerticalSpacing(11)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self.cards: list[SuggestionCard] = []
        for index, (icon_name, card_title, description, prompt) in enumerate(_STARTERS):
            card = SuggestionCard(icon_name, card_title, description, prompt)
            card.clicked.connect(lambda _checked=False, p=prompt: self.prompt_selected.emit(p))
            grid.addWidget(card, index // 2, index % 2)
            self.cards.append(card)
        col.addLayout(grid)
        col.addSpacing(16)

        footnote_row = QHBoxLayout()
        footnote_row.setContentsMargins(0, 0, 0, 0)
        footnote_row.setSpacing(6)
        footnote_row.addStretch(1)
        shield = QLabel()
        set_label_icon(shield, "shield", "muted", 13)
        shield.setFixedSize(14, 14)
        footnote_row.addWidget(shield)
        footnote = QLabel("Isolated from IDE tabs, selections, and editor context")
        footnote.setObjectName("emptyFootnote")
        footnote_row.addWidget(footnote)
        footnote_row.addStretch(1)
        col.addLayout(footnote_row)

        row.addWidget(column, 12)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(3)


class ChatView(QWidget):
    """Scrollable transcript with an empty state and incremental message updates."""

    prompt_selected = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("chatCanvas")
        self._widgets: dict[str, UserMessageView | AssistantMessageView] = {}
        self._message_order: list[str] = []
        self._build_ui()

    # ── Construction ─────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.empty_state = EmptyState()
        self.empty_state.prompt_selected.connect(self.prompt_selected.emit)
        layout.addWidget(self.empty_state, 1)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("chatScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.scroll.viewport().setAutoFillBackground(False)
        self.scroll.viewport().setStyleSheet("background: transparent;")
        self.scroll.hide()

        self._content = QWidget()
        self._content.setObjectName("chatContent")
        self._content.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._content.setStyleSheet("background: transparent;")
        root = QHBoxLayout(self._content)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addStretch(1)

        self._column = QWidget()
        self._column.setObjectName("chatColumn")
        self._column.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._column.setStyleSheet("background: transparent;")
        self._column.setMaximumWidth(860)
        self._column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self._messages_layout = QVBoxLayout(self._column)
        self._messages_layout.setContentsMargins(26, 26, 26, 26)
        self._messages_layout.setSpacing(22)
        root.addWidget(self._column, 40)
        root.addStretch(1)
        self.scroll.setWidget(self._content)

        layout.addWidget(self.scroll, 1)

    # ── Public API ───────────────────────────────────────────────────────
    def set_conversation(
        self,
        conversation: Conversation | None,
        engine_info: EngineInfo,
        *,
        force_scroll: bool = True,
        default_engine_name: str = "Agent",
    ) -> None:
        self._clear()
        visible = [m for m in (conversation.messages if conversation else []) if m.role is not MessageRole.SYSTEM]
        if not visible:
            self.empty_state.show()
            self.scroll.hide()
            return

        self.empty_state.hide()
        self.scroll.show()

        run_engine_names = {run.assistant_message_id: run.engine_name for run in (conversation.runs if conversation else [])}
        for message in visible:
            if message.role is MessageRole.USER:
                widget: UserMessageView | AssistantMessageView = UserMessageView(message)
            else:
                engine_name = run_engine_names.get(message.id) or engine_info.display_name or default_engine_name
                widget = AssistantMessageView(message, engine_name=engine_name)
            self._messages_layout.addWidget(widget)
            self._widgets[message.id] = widget
            self._message_order.append(message.id)

        if force_scroll:
            self.scroll_to_bottom()

    def update_message(self, message: Message, *, follow: bool = False) -> None:
        widget = self._widgets.get(message.id)
        if widget is None:
            return
        scrollbar = self.scroll.verticalScrollBar()
        near_bottom = scrollbar.value() >= scrollbar.maximum() - 90
        widget.set_message(message)
        self._content.adjustSize()
        if follow or near_bottom:
            self.scroll_to_bottom()

    def scroll_to_bottom(self) -> None:
        QTimer.singleShot(0, self._scroll_to_bottom_now)

    def message_count(self) -> int:
        return len(self._widgets)

    def message_widget(self, message_id: str) -> UserMessageView | AssistantMessageView | None:
        return self._widgets.get(message_id)

    # ── Helpers ──────────────────────────────────────────────────────────
    def _scroll_to_bottom_now(self) -> None:
        try:
            self._messages_layout.activate()
            self._content.adjustSize()
            scrollbar = self.scroll.verticalScrollBar()
            scrollbar.setValue(scrollbar.maximum())
        except RuntimeError:  # widget was deleted before the queued timer fired
            pass

    def _clear(self) -> None:
        while self._messages_layout.count():
            item = self._messages_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
            del item
        self._widgets = {}
        self._message_order = []
