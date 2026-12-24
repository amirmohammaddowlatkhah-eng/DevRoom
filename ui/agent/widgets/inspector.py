"""Right-hand inspector: session overview and run activity timeline."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from agent_platform.application import EngineInfo
from agent_platform.domain import (
    Conversation,
    MessageRole,
    RunRecord,
    RunStatus,
)
from ui.agent.formatting import (
    clock_time,
    format_duration,
    friendly_datetime,
    friendly_time,
)
from ui.agent.theme import PALETTE
from ui.agent.widgets.common import ElidedLabel, StatusDot
from ui.common.icons import set_icon, set_label_icon

_RUN_PRESENTATION: dict[RunStatus, tuple[str, str]] = {
    RunStatus.RUNNING: ("Running", PALETTE.accent),
    RunStatus.SUCCEEDED: ("Completed", PALETTE.teal),
    RunStatus.CANCELLED: ("Stopped", PALETTE.amber),
    RunStatus.FAILED: ("Failed", PALETTE.red),
}


class ActivityCard(QFrame):
    """One run in the activity timeline."""

    def __init__(self, run: RunRecord, prompt_excerpt: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("activityCard")
        label, color = _RUN_PRESENTATION.get(run.status, ("Run", PALETTE.text_muted))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(11, 9, 11, 9)
        layout.setSpacing(4)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        top.addWidget(StatusDot(color, 8), 0, Qt.AlignmentFlag.AlignVCenter)
        title = QLabel(label)
        title.setObjectName("activityTitle")
        top.addWidget(title)
        top.addStretch(1)
        time_label = QLabel(friendly_time(run.started_at))
        time_label.setObjectName("activityMeta")
        top.addWidget(time_label)
        layout.addLayout(top)

        meta_text = f"{run.engine_name} · {format_duration(run.duration_ms)}"
        meta = QLabel(meta_text)
        meta.setObjectName("activityMeta")
        layout.addWidget(meta)

        if prompt_excerpt:
            prompt = QLabel(prompt_excerpt)
            prompt.setObjectName("activityBody")
            prompt.setWordWrap(True)
            layout.addWidget(prompt)

        if run.status is RunStatus.RUNNING:
            body = QLabel("Generating a response…")
            body.setObjectName("activityMeta")
            layout.addWidget(body)
        elif run.status is RunStatus.FAILED:
            error = QLabel(run.error or "The engine stopped with an unknown error.")
            error.setObjectName("activityError")
            error.setWordWrap(True)
            error.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(error)
        elif run.status is RunStatus.CANCELLED:
            body = QLabel("Stopped by you. Partial output, if any, was kept.")
            body.setObjectName("activityBody")
            body.setWordWrap(True)
            layout.addWidget(body)


def _make_scroll(content: QWidget) -> QScrollArea:
    scroll = QScrollArea()
    scroll.setObjectName("inspectorScroll")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
    scroll.viewport().setAutoFillBackground(False)
    scroll.viewport().setStyleSheet("background: transparent;")
    scroll.setWidget(content)
    return scroll


class InspectorPanel(QFrame):
    """Collapsible side panel with Session and Activity tabs."""

    close_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("agentInspector")
        self.setMinimumWidth(232)
        self.setMaximumWidth(380)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        self._engine_info: EngineInfo | None = None
        self._conversation: Conversation | None = None
        self._build_ui()

    # ── Construction ─────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Header
        header = QHBoxLayout()
        header.setContentsMargins(16, 12, 10, 6)
        header.setSpacing(6)
        title = QLabel("Inspector")
        title.setObjectName("inspectorTitle")
        header.addWidget(title)
        header.addStretch(1)
        self.close_button = QPushButton()
        self.close_button.setObjectName("iconButton")
        set_icon(self.close_button, "x", "muted", 16)
        self.close_button.setFixedSize(30, 30)
        self.close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_button.setToolTip("Hide inspector   ·   Ctrl+I")
        self.close_button.setAccessibleName("Hide inspector")
        self.close_button.clicked.connect(self.close_requested.emit)
        header.addWidget(self.close_button)
        layout.addLayout(header)

        # Tabs
        tabs = QHBoxLayout()
        tabs.setContentsMargins(10, 0, 10, 0)
        tabs.setSpacing(2)
        self.session_tab = QPushButton("Session")
        self.activity_tab = QPushButton("Activity")
        self._tab_buttons = (self.session_tab, self.activity_tab)
        for index, button in enumerate(self._tab_buttons):
            button.setObjectName("inspectorTab")
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, i=index: self.set_tab(i))
            tabs.addWidget(button)
        tabs.addStretch(1)
        self.session_tab.setChecked(True)
        layout.addLayout(tabs)

        # Pages
        self.stack = QStackedWidget()
        self.stack.setObjectName("inspectorStack")
        self.stack.setStyleSheet("QStackedWidget { background: transparent; border: none; }")
        layout.addWidget(self.stack, 1)

        self.stack.addWidget(_make_scroll(self._build_session_page()))
        self.stack.addWidget(_make_scroll(self._build_activity_page()))

    def _build_session_page(self) -> QWidget:
        content = QWidget()
        content.setObjectName("inspectorScrollContent")
        content.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        content.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(12, 10, 12, 14)
        layout.setSpacing(10)

        # Runtime card
        runtime_card = QFrame()
        runtime_card.setObjectName("inspectorCard")
        runtime_layout = QVBoxLayout(runtime_card)
        runtime_layout.setContentsMargins(12, 10, 12, 11)
        runtime_layout.setSpacing(5)

        eyebrow = QLabel("RUNTIME")
        eyebrow.setObjectName("cardEyebrow")
        runtime_layout.addWidget(eyebrow)

        runtime_row = QHBoxLayout()
        runtime_row.setContentsMargins(0, 0, 0, 0)
        runtime_row.setSpacing(6)
        self.runtime_name = QLabel("Foundation runtime")
        self.runtime_name.setObjectName("cardTitle")
        runtime_row.addWidget(self.runtime_name)
        runtime_row.addStretch(1)
        self.runtime_dot = StatusDot(PALETTE.amber, 7)
        runtime_row.addWidget(self.runtime_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.runtime_status = QLabel("Offline")
        self.runtime_status.setObjectName("statusTextIdle")
        runtime_row.addWidget(self.runtime_status)
        runtime_layout.addLayout(runtime_row)

        self.runtime_description = QLabel("Preview runtime. No language model is connected yet.")
        self.runtime_description.setObjectName("cardBody")
        self.runtime_description.setWordWrap(True)
        runtime_layout.addWidget(self.runtime_description)

        self.runtime_capabilities = QLabel("")
        self.runtime_capabilities.setObjectName("cardKey")
        self.runtime_capabilities.setWordWrap(True)
        self.runtime_capabilities.hide()
        runtime_layout.addWidget(self.runtime_capabilities)
        layout.addWidget(runtime_card)

        # Conversation card
        conv_card = QFrame()
        conv_card.setObjectName("inspectorCard")
        conv_layout = QVBoxLayout(conv_card)
        conv_layout.setContentsMargins(12, 10, 12, 11)
        conv_layout.setSpacing(7)

        conv_eyebrow = QLabel("CONVERSATION")
        conv_eyebrow.setObjectName("cardEyebrow")
        conv_layout.addWidget(conv_eyebrow)

        self.conv_title = ElidedLabel("New conversation")
        self.conv_title.setObjectName("cardTitle")
        conv_layout.addWidget(self.conv_title)

        grid = QGridLayout()
        grid.setContentsMargins(0, 2, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(1, 1)
        self._conv_values: dict[str, QLabel] = {}
        for row, (key, label) in enumerate(
            (
                ("messages", "Messages"),
                ("runs", "Runs"),
                ("created", "Created"),
                ("updated", "Updated"),
            )
        ):
            key_label = QLabel(label)
            key_label.setObjectName("cardKey")
            value_label = QLabel("—")
            value_label.setObjectName("cardValue")
            value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(key_label, row, 0)
            grid.addWidget(value_label, row, 1)
            self._conv_values[key] = value_label
        conv_layout.addLayout(grid)
        layout.addWidget(conv_card)

        # Workspace card
        workspace_card = QFrame()
        workspace_card.setObjectName("inspectorCard")
        workspace_layout = QVBoxLayout(workspace_card)
        workspace_layout.setContentsMargins(12, 10, 12, 11)
        workspace_layout.setSpacing(5)
        workspace_eyebrow = QLabel("WORKSPACE FOLDER")
        workspace_eyebrow.setObjectName("cardEyebrow")
        workspace_layout.addWidget(workspace_eyebrow)
        self.workspace_path = QLabel("No folder linked")
        self.workspace_path.setObjectName("cardPath")
        self.workspace_path.setWordWrap(True)
        self.workspace_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        workspace_layout.addWidget(self.workspace_path)
        self.workspace_hint = QLabel("Choose a folder from the sidebar to give this conversation a working directory.")
        self.workspace_hint.setObjectName("cardBody")
        self.workspace_hint.setWordWrap(True)
        workspace_layout.addWidget(self.workspace_hint)
        layout.addWidget(workspace_card)

        # Isolation note
        note = QFrame()
        note.setObjectName("isolationNote")
        note_layout = QHBoxLayout(note)
        note_layout.setContentsMargins(10, 8, 10, 9)
        note_layout.setSpacing(7)
        shield = QLabel()
        set_label_icon(shield, "shield", "muted", 14)
        shield.setFixedSize(15, 15)
        note_layout.addWidget(shield, 0, Qt.AlignmentFlag.AlignTop)
        note_text = QLabel(
            "Agent is its own workspace. IDE tabs, selections, and editor errors "
            "are never attached to these conversations."
        )
        note_text.setObjectName("isolationNoteText")
        note_text.setWordWrap(True)
        note_layout.addWidget(note_text, 1)
        layout.addWidget(note)

        layout.addStretch(1)
        return content

    def _build_activity_page(self) -> QWidget:
        content = QWidget()
        content.setObjectName("inspectorScrollContent")
        content.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        content.setStyleSheet("background: transparent;")
        self._activity_layout = QVBoxLayout(content)
        self._activity_layout.setContentsMargins(12, 10, 12, 14)
        self._activity_layout.setSpacing(8)
        self._activity_layout.addStretch(1)
        return content

    # ── Public API ───────────────────────────────────────────────────────
    def set_engine_info(self, info: EngineInfo) -> None:
        self._engine_info = info
        self.runtime_name.setText(info.display_name)
        self.runtime_description.setText(info.description)
        self.runtime_capabilities.setText(
            "Capabilities: " + " · ".join(info.capabilities) if info.capabilities else ""
        )
        self.runtime_capabilities.setVisible(bool(info.capabilities))
        if info.available:
            self.runtime_status.setText("Ready")
            self.runtime_status.setObjectName("statusTextOk")
            self.runtime_dot.set_color(PALETTE.green)
        else:
            self.runtime_status.setText("Offline")
            self.runtime_status.setObjectName("statusTextIdle")
            self.runtime_dot.set_color(PALETTE.amber)
        style = self.runtime_status.style()
        if style is not None:
            style.unpolish(self.runtime_status)
            style.polish(self.runtime_status)

    def set_conversation(self, conversation: Conversation | None) -> None:
        self._conversation = conversation
        if conversation is None:
            self.conv_title.set_full_text("No conversation")
            for value in self._conv_values.values():
                value.setText("—")
            self.workspace_path.setText("No folder linked")
            self.workspace_hint.setText("Create a task to get started.")
            self._rebuild_activity(None)
            return

        self.conv_title.set_full_text(conversation.title)
        self._conv_values["messages"].setText(str(len(conversation.messages)))
        self._conv_values["runs"].setText(str(len(conversation.runs)))
        self._conv_values["created"].setText(friendly_datetime(conversation.created_at))
        self._conv_values["updated"].setText(friendly_datetime(conversation.updated_at))
        if conversation.workspace_path:
            self.workspace_path.setText(conversation.workspace_path)
            self.workspace_path.setToolTip(conversation.workspace_path)
            self.workspace_hint.setText("This folder is linked to this conversation only.")
        else:
            self.workspace_path.setText("No folder linked")
            self.workspace_path.setToolTip("")
            self.workspace_hint.setText(
                "Choose a folder from the sidebar to give this conversation a working directory."
            )
        self._rebuild_activity(conversation)

    def set_tab(self, index: int) -> None:
        index = max(0, min(1, int(index)))
        self.stack.setCurrentIndex(index)
        for i, button in enumerate(self._tab_buttons):
            button.setChecked(i == index)

    def current_tab(self) -> int:
        return self.stack.currentIndex()

    # ── Activity list ────────────────────────────────────────────────────
    def _rebuild_activity(self, conversation: Conversation | None) -> None:
        while self._activity_layout.count():
            item = self._activity_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
            del item

        runs = list(reversed(conversation.runs)) if conversation is not None else []
        if not runs:
            self._activity_layout.addWidget(self._activity_empty_state())
            self._activity_layout.addStretch(1)
            return

        for run in runs:
            prompt_excerpt = ""
            user = conversation.message_by_id(run.user_message_id) if conversation else None
            if user is not None and user.role is MessageRole.USER:
                collapsed = " ".join(user.content.split())
                prompt_excerpt = (
                    collapsed if len(collapsed) <= 96 else collapsed[:95].rstrip() + "…"
                )
            self._activity_layout.addWidget(ActivityCard(run, prompt_excerpt))
        self._activity_layout.addStretch(1)

    @staticmethod
    def _activity_empty_state() -> QWidget:
        holder = QWidget()
        holder.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        holder.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(14, 26, 14, 12)
        layout.setSpacing(5)
        icon = QLabel()
        set_label_icon(icon, "clock", "muted", 24)
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(icon)
        title = QLabel("No activity yet")
        title.setObjectName("inspectorEmptyTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)
        body = QLabel("Runs will appear here as the agent works, with status, engine, and timing.")
        body.setObjectName("inspectorEmptyBody")
        body.setWordWrap(True)
        body.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(body)
        return holder
