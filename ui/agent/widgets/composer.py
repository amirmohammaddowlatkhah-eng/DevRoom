"""Message composer for the Agent workspace."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QPalette, QTextCursor
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from agent_platform.application import EngineInfo
from ui.agent.theme import PALETTE, repolish
from ui.common.icons import set_icon, set_label_icon

_MIN_INPUT_HEIGHT = 44
_MAX_INPUT_HEIGHT = 164
_PLACEHOLDER = "Describe a task, ask a question, or paste a problem…"


class Composer(QWidget):
    """Auto-growing input with send/stop states and keyboard-friendly controls."""

    send_requested = Signal(str)
    stop_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("composerArea")
        self._running = False
        self._stopping = False
        self._build_ui()

    # ── Construction ─────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(26, 8, 26, 10)
        outer.setSpacing(0)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addStretch(1)

        column = QWidget()
        column.setObjectName("composerColumn")
        column.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        column.setStyleSheet("background: transparent;")
        column.setMaximumWidth(860)
        column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        col = QVBoxLayout(column)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(7)

        self.card = QFrame()
        self.card.setObjectName("composerCard")
        self.card.setProperty("focused", "false")
        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(15, 12, 12, 10)
        card_layout.setSpacing(8)

        self.input = QPlainTextEdit()
        self.input.setObjectName("composerInput")
        self.input.setPlaceholderText(_PLACEHOLDER)
        self.input.setFrameShape(QFrame.Shape.NoFrame)
        self.input.setTabChangesFocus(False)
        self.input.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.input.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.input.setMinimumHeight(_MIN_INPUT_HEIGHT)
        self.input.setMaximumHeight(_MAX_INPUT_HEIGHT)
        self.input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.input.setAccessibleName("Message")
        self.input.setToolTip("Enter to send · Shift+Enter for a new line")
        palette = self.input.palette()
        palette.setColor(QPalette.ColorRole.PlaceholderText, QColor("#677295"))
        self.input.setPalette(palette)
        self.input.installEventFilter(self)
        self.input.textChanged.connect(self._on_text_changed)
        self.input.document().documentLayout().documentSizeChanged.connect(self._adjust_height)
        card_layout.addWidget(self.input)

        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(8)

        chip = QFrame()
        chip.setObjectName("isolationChip")
        chip.setToolTip(
            "This conversation has its own folder and history. IDE files, tabs, "
            "and selections are never attached automatically."
        )
        chip_layout = QHBoxLayout(chip)
        chip_layout.setContentsMargins(7, 3, 9, 3)
        chip_layout.setSpacing(5)
        shield = QLabel()
        set_label_icon(shield, "shield", "muted", 12)
        shield.setFixedSize(13, 13)
        chip_layout.addWidget(shield)
        chip_text = QLabel("Isolated context")
        chip_text.setObjectName("composerChipText")
        chip_layout.addWidget(chip_text)
        controls.addWidget(chip, 0, Qt.AlignmentFlag.AlignVCenter)
        controls.addStretch(1)

        self.stop_button = QPushButton("  Stop")
        self.stop_button.setObjectName("stopButton")
        set_icon(self.stop_button, "stop", "danger", 12)
        self.stop_button.setFixedHeight(36)
        self.stop_button.setMinimumWidth(86)
        self.stop_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_button.setToolTip("Stop the current run")
        self.stop_button.setAccessibleName("Stop run")
        self.stop_button.clicked.connect(self._on_stop_clicked)
        self.stop_button.hide()
        controls.addWidget(self.stop_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self.send_button = QPushButton()
        self.send_button.setObjectName("sendButton")
        set_icon(self.send_button, "arrow-up", "on-accent", 18, 2.2)
        self.send_button.setFixedSize(36, 36)
        self.send_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_button.setToolTip("Send message   ·   Enter")
        self.send_button.setAccessibleName("Send message")
        self.send_button.setEnabled(False)
        self.send_button.clicked.connect(self._submit)
        controls.addWidget(self.send_button, 0, Qt.AlignmentFlag.AlignVCenter)

        card_layout.addLayout(controls)
        col.addWidget(self.card)

        hint_row = QHBoxLayout()
        hint_row.setContentsMargins(4, 0, 4, 0)
        hint_row.setSpacing(8)
        self.shortcut_hint = QLabel("Enter to send  ·  Shift+Enter for a new line")
        self.shortcut_hint.setObjectName("composerHint")
        hint_row.addWidget(self.shortcut_hint)
        hint_row.addStretch(1)
        self.runtime_hint = QLabel("Foundation preview · replies are stored locally")
        self.runtime_hint.setObjectName("composerHint")
        self.runtime_hint.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        hint_row.addWidget(self.runtime_hint)
        col.addLayout(hint_row)

        row.addWidget(column, 40)
        row.addStretch(1)
        outer.addLayout(row)
        self._adjust_height()

    # ── Public API ───────────────────────────────────────────────────────
    def text(self) -> str:
        return self.input.toPlainText()

    def set_text(self, text: str) -> None:
        self.input.setPlainText(text or "")
        cursor = self.input.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.input.setTextCursor(cursor)
        self._adjust_height()

    def clear_input(self) -> None:
        self.input.clear()
        self._adjust_height()

    def focus_input(self) -> None:
        if not self._running:
            self.input.setFocus(Qt.FocusReason.OtherFocusReason)

    def set_engine_info(self, info: EngineInfo) -> None:
        if info.available:
            self.runtime_hint.setText(f"Connected to {info.display_name}")
        else:
            self.runtime_hint.setText(f"{info.display_name} · replies are stored locally")
        self.runtime_hint.setToolTip(info.description)

    def set_running(self, running: bool, *, stopping: bool = False) -> None:
        self._running = bool(running)
        self._stopping = bool(stopping) and self._running
        self.input.setReadOnly(self._running)
        self.input.setPlaceholderText(
            "Agent is working…  Press Stop to cancel." if self._running else _PLACEHOLDER
        )
        self.send_button.setVisible(not self._running)
        self.stop_button.setVisible(self._running)
        self.stop_button.setEnabled(self._running and not self._stopping)
        self.stop_button.setText("  Stopping…" if self._stopping else "  Stop")
        if not self._running:
            self._stopping = False
        self._refresh_send_enabled()

    @property
    def is_running(self) -> bool:
        return self._running

    # ── Input handling ───────────────────────────────────────────────────
    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if watched is self.input:
            if event.type() == QEvent.Type.KeyPress:
                key_event: QKeyEvent = event
                if key_event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    if key_event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                        return False
                    self._submit()
                    return True
                if key_event.key() == Qt.Key.Key_Tab and not self._running:
                    self.input.insertPlainText("    ")
                    return True
            elif event.type() == QEvent.Type.FocusIn:
                self._set_focused(True)
            elif event.type() == QEvent.Type.FocusOut:
                self._set_focused(False)
        return super().eventFilter(watched, event)

    def _set_focused(self, focused: bool) -> None:
        self.card.setProperty("focused", "true" if focused else "false")
        repolish(self.card)

    def _on_text_changed(self) -> None:
        self._adjust_height()
        self._refresh_send_enabled()

    def _refresh_send_enabled(self) -> None:
        has_text = bool(self.input.toPlainText().strip())
        self.send_button.setEnabled(has_text and not self._running)

    def _adjust_height(self, *_args) -> None:
        document = self.input.document()
        document.setTextWidth(max(60, self.input.viewport().width()))
        content_height = int(document.size().height()) + 6
        target = max(_MIN_INPUT_HEIGHT, min(_MAX_INPUT_HEIGHT, content_height))
        if self.input.height() != target:
            self.input.setFixedHeight(target)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._adjust_height()

    # ── Actions ──────────────────────────────────────────────────────────
    def _submit(self) -> None:
        if self._running:
            return
        text = self.input.toPlainText().strip()
        if not text:
            return
        self.send_requested.emit(text)

    def _on_stop_clicked(self) -> None:
        if not self._running or self._stopping:
            return
        self._stopping = True
        self.stop_button.setEnabled(False)
        self.stop_button.setText("  Stopping…")
        self.stop_requested.emit()
