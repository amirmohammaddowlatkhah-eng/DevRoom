"""Transcript message widgets: user bubbles and live assistant responses."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from agent_platform.domain import Message, MessageRole, MessageStatus, RunStatus
from ui.agent.formatting import clock_time
from ui.agent.theme import PALETTE, repolish
from ui.agent.widgets.common import AgentAvatar
from ui.agent.widgets.markdown_view import MarkdownContent


class TypingDots(QWidget):
    """Three softly pulsing dots shown before the first streamed token."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(46, 20)
        self._phase = 0
        self._timer = QTimer(self)
        self._timer.setInterval(280)
        self._timer.timeout.connect(self._advance)

    def _advance(self) -> None:
        self._phase = (self._phase + 1) % 3
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        base = QColor(PALETTE.accent)
        for index in range(3):
            color = QColor(base)
            distance = (index - self._phase) % 3
            color.setAlpha(255 if distance == 0 else 135 if distance == 1 else 70)
            painter.setBrush(color)
            painter.drawEllipse(QRectF(5 + index * 14, 6.5, 7, 7))
        painter.end()


def _status_to_tone(status: MessageStatus) -> tuple[str, str]:
    if status is MessageStatus.STREAMING:
        return "running", "Working"
    if status is MessageStatus.CANCELLED:
        return "cancelled", "Stopped"
    if status is MessageStatus.FAILED:
        return "failed", "Failed"
    return "succeeded", ""


class UserMessageView(QFrame):
    """Right-aligned user bubble."""

    def __init__(self, message: Message, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.message_id = message.id
        self.setObjectName("messageRow")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addStretch(1)

        bubble = QFrame()
        bubble.setObjectName("userBubble")
        bubble.setMaximumWidth(600)
        bubble_layout = QVBoxLayout(bubble)
        bubble_layout.setContentsMargins(14, 10, 14, 10)
        bubble_layout.setSpacing(0)

        self.text_label = QLabel(message.content)
        self.text_label.setObjectName("userText")
        self.text_label.setTextFormat(Qt.TextFormat.PlainText)
        self.text_label.setWordWrap(True)
        self.text_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.text_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        bubble_layout.addWidget(self.text_label)

        layout.addWidget(bubble, 0)
        self.setToolTip(clock_time(message.created_at))

    def set_message(self, message: Message) -> None:
        if message.content != self.text_label.text():
            self.text_label.setText(message.content)


class AssistantMessageView(QFrame):
    """Avatar + name/status + streamed markdown body."""

    def __init__(
        self,
        message: Message,
        *,
        engine_name: str = "Agent",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.message_id = message.id
        self._engine_name = engine_name or "Agent"
        self._rendered_content = ""
        self._status = message.status
        self.setObjectName("messageRow")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(11)

        self.avatar = AgentAvatar(28)
        layout.addWidget(self.avatar, 0, Qt.AlignmentFlag.AlignTop)

        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(5)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(7)

        self.name_label = QLabel("Agent")
        self.name_label.setObjectName("assistantName")
        self.name_label.setToolTip(f"Responding with {self._engine_name}")
        header.addWidget(self.name_label)

        self.badge = QLabel("")
        self.badge.setObjectName("runBadge")
        self.badge.setProperty("tone", "running")
        self.badge.hide()
        header.addWidget(self.badge)

        self.meta_label = QLabel(clock_time(message.created_at))
        self.meta_label.setObjectName("assistantMeta")
        header.addWidget(self.meta_label)
        header.addStretch(1)
        column.addLayout(header)

        self.typing_dots = TypingDots()
        self.typing_dots.hide()
        column.addWidget(self.typing_dots)

        self.markdown = MarkdownContent()
        column.addWidget(self.markdown)

        self.error_box = QFrame()
        self.error_box.setObjectName("errorBox")
        error_layout = QVBoxLayout(self.error_box)
        error_layout.setContentsMargins(11, 9, 11, 9)
        error_layout.setSpacing(0)
        self.error_label = QLabel("")
        self.error_label.setObjectName("errorText")
        self.error_label.setWordWrap(True)
        self.error_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        error_layout.addWidget(self.error_label)
        self.error_box.hide()
        column.addWidget(self.error_box)

        self.cancelled_box = QFrame()
        self.cancelled_box.setObjectName("cancelledBox")
        cancelled_layout = QVBoxLayout(self.cancelled_box)
        cancelled_layout.setContentsMargins(11, 9, 11, 9)
        cancelled_layout.setSpacing(0)
        cancelled_label = QLabel("Generation stopped before a response was produced.")
        cancelled_label.setObjectName("cancelledText")
        cancelled_label.setWordWrap(True)
        cancelled_layout.addWidget(cancelled_label)
        self.cancelled_box.hide()
        column.addWidget(self.cancelled_box)

        layout.addLayout(column, 1)
        self.set_message(message)

    # ── Updates ──────────────────────────────────────────────────────────
    def set_message(self, message: Message) -> None:
        self._engine_name = self._engine_name or "Agent"
        if message.content != self._rendered_content:
            self._rendered_content = message.content
            self.markdown.set_markdown(message.content)

        streaming = message.status is MessageStatus.STREAMING
        self.typing_dots.setVisible(streaming and not message.content.strip())
        self.markdown.setVisible(bool(message.content.strip()))

        failed = message.status is MessageStatus.FAILED
        self.error_box.setVisible(failed)
        if failed:
            self.error_label.setText(f"Run failed: {message.error or 'Unknown engine error'}")

        cancelled_without_text = (
            message.status is MessageStatus.CANCELLED and not message.content.strip()
        )
        self.cancelled_box.setVisible(cancelled_without_text)

        tone, text = _status_to_tone(message.status)
        if text:
            self.badge.setText(text)
            self.badge.setProperty("tone", tone)
            repolish(self.badge)
            self.badge.show()
        else:
            self.badge.hide()

        self._status = message.status
        self.updateGeometry()


def message_widget_key(message: Message) -> str:
    """Stable widget key for the transcript (assistant widgets update in place)."""
    if message.role is MessageRole.ASSISTANT:
        return message.id
    return message.id


def message_tone_for_run(status: RunStatus) -> str:
    """Map a run status to the shared badge tone vocabulary."""
    return {
        RunStatus.RUNNING: "running",
        RunStatus.SUCCEEDED: "succeeded",
        RunStatus.CANCELLED: "cancelled",
        RunStatus.FAILED: "failed",
    }.get(status, "succeeded")
