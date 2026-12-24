"""Left navigation sidebar for the Agent workspace."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QAction, QColor, QPalette
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from agent_platform.application import EngineInfo
from agent_platform.domain import ConversationSummary
from ui.agent.theme import PALETTE
from ui.agent.widgets.common import ElidedLabel, StatusDot
from ui.agent.widgets.conversation_list import ConversationList
from ui.common.icons import set_icon, set_label_icon


class AgentSidebar(QFrame):
    """Conversation navigation, search, workspace picker, and runtime status."""

    new_task_requested = Signal()
    conversation_selected = Signal(str)
    rename_requested = Signal(str)
    delete_requested = Signal(str)
    pin_requested = Signal(str)
    workspace_change_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("agentSidebar")
        self.setMinimumWidth(228)
        self.setMaximumWidth(360)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        self._workspace_path = ""
        self._build_ui()

    # ── Construction ─────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 16, 12, 12)
        layout.setSpacing(10)

        # Brand block
        title_row = QHBoxLayout()
        title_row.setContentsMargins(2, 0, 2, 0)
        title_row.setSpacing(8)
        title = QLabel("Agent")
        title.setObjectName("sidebarTitle")
        title_row.addWidget(title)
        title_row.addStretch(1)
        badge = QLabel("WORKSPACE")
        badge.setObjectName("betaBadge")
        badge.setToolTip("A standalone workspace, separate from the IDE")
        title_row.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(title_row)

        subtitle = QLabel("Independent tasks, conversations & runs")
        subtitle.setObjectName("sidebarSubtitle")
        layout.addWidget(subtitle)

        layout.addSpacing(4)

        # Primary action
        self.new_task_button = QPushButton("  New task")
        self.new_task_button.setObjectName("newTaskButton")
        set_icon(self.new_task_button, "plus", "on-accent", 16, 2.2)
        self.new_task_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_task_button.setMinimumHeight(38)
        self.new_task_button.setToolTip("Start a new task   ·   Ctrl+N")
        self.new_task_button.setAccessibleName("New task")
        self.new_task_button.clicked.connect(self.new_task_requested.emit)
        layout.addWidget(self.new_task_button)

        # Search
        self.search_input = QLineEdit()
        self.search_input.setObjectName("agentSearch")
        self.search_input.setPlaceholderText("Search conversations")
        self.search_input.setClearButtonEnabled(True)
        search_action = QAction(self)
        set_icon(search_action, "search", "muted", 15)
        self.search_input.addAction(search_action, QLineEdit.ActionPosition.LeadingPosition)
        self.search_input.setAccessibleName("Search conversations")
        palette = self.search_input.palette()
        palette.setColor(QPalette.ColorRole.PlaceholderText, QColor("#667194"))
        self.search_input.setPalette(palette)
        self.search_input.textChanged.connect(self._on_search_changed)
        layout.addWidget(self.search_input)

        layout.addSpacing(2)

        # List header
        list_header = QHBoxLayout()
        list_header.setContentsMargins(4, 2, 4, 0)
        list_header.setSpacing(6)
        list_title = QLabel("CONVERSATIONS")
        list_title.setObjectName("sidebarSectionLabel")
        list_header.addWidget(list_title)
        list_header.addStretch(1)
        self.count_label = QLabel("0")
        self.count_label.setObjectName("sidebarCount")
        list_header.addWidget(self.count_label)
        layout.addLayout(list_header)

        self.conversation_list = ConversationList()
        self.conversation_list.conversation_selected.connect(self.conversation_selected.emit)
        self.conversation_list.rename_requested.connect(self.rename_requested.emit)
        self.conversation_list.delete_requested.connect(self.delete_requested.emit)
        self.conversation_list.pin_requested.connect(self.pin_requested.emit)
        layout.addWidget(self.conversation_list, 1)

        # Workspace card
        workspace_card = QFrame()
        workspace_card.setObjectName("workspaceCard")
        card_layout = QVBoxLayout(workspace_card)
        card_layout.setContentsMargins(11, 9, 9, 9)
        card_layout.setSpacing(3)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(5)
        folder_icon = QLabel()
        set_label_icon(folder_icon, "folder", "accent", 13)
        folder_icon.setFixedSize(14, 14)
        top_row.addWidget(folder_icon)
        eyebrow = QLabel("WORKSPACE FOLDER")
        eyebrow.setObjectName("workspaceEyebrow")
        top_row.addWidget(eyebrow)
        top_row.addStretch(1)
        self.workspace_button = QPushButton("Choose")
        self.workspace_button.setObjectName("linkButton")
        self.workspace_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.workspace_button.setToolTip("Link a folder to this conversation")
        self.workspace_button.clicked.connect(self.workspace_change_requested.emit)
        top_row.addWidget(self.workspace_button)
        card_layout.addLayout(top_row)

        self.workspace_name = ElidedLabel("No folder linked")
        self.workspace_name.setObjectName("workspaceName")
        card_layout.addWidget(self.workspace_name)

        self.workspace_path = ElidedLabel("Choose a folder for this conversation")
        self.workspace_path.setObjectName("workspacePath")
        card_layout.addWidget(self.workspace_path)

        layout.addWidget(workspace_card)

        # Runtime footer
        runtime_row = QHBoxLayout()
        runtime_row.setContentsMargins(4, 0, 2, 0)
        runtime_row.setSpacing(5)
        self.runtime_dot = StatusDot(PALETTE.amber, 8)
        runtime_row.addWidget(self.runtime_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.runtime_label = QLabel("Foundation runtime · Offline")
        self.runtime_label.setObjectName("runtimeText")
        runtime_row.addWidget(self.runtime_label, 1)
        layout.addLayout(runtime_row)

    # ── Public API ───────────────────────────────────────────────────────
    def set_conversations(
        self,
        summaries: list[ConversationSummary],
        selected_id: str | None,
    ) -> None:
        self.count_label.setText(str(len(summaries)))
        self.conversation_list.set_conversations(summaries, selected_id)

    def set_workspace(self, workspace_path: str) -> None:
        self._workspace_path = (workspace_path or "").strip()
        if self._workspace_path:
            path = Path(self._workspace_path)
            self.workspace_name.set_full_text(path.name or self._workspace_path)
            self.workspace_path.set_full_text(self._workspace_path)
            self.workspace_name.setToolTip(self._workspace_path)
            self.workspace_path.setToolTip(self._workspace_path)
            self.workspace_button.setText("Change")
            self.workspace_button.setToolTip("Change the folder linked to this conversation")
        else:
            self.workspace_name.set_full_text("No folder linked")
            self.workspace_path.set_full_text("Choose a folder for this conversation")
            self.workspace_name.setToolTip("")
            self.workspace_path.setToolTip("")
            self.workspace_button.setText("Choose")
            self.workspace_button.setToolTip("Link a folder to this conversation")

    def set_engine_info(self, info: EngineInfo) -> None:
        state = "Ready" if info.available else "Offline"
        self.runtime_label.setText(f"{info.display_name} · {state}")
        self.runtime_label.setToolTip(info.description)
        self.runtime_dot.set_color(PALETTE.green if info.available else PALETTE.amber)

    def focus_search(self) -> None:
        self.search_input.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search_input.selectAll()

    # ── Events ───────────────────────────────────────────────────────────
    def _on_search_changed(self, text: str) -> None:
        self.conversation_list.set_filter(text)
