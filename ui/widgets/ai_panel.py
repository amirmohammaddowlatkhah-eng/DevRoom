"""
Modern AI Assistant Panel for DevRoom.
Features:
- Messenger-style chat bubbles (User on right, AI on left)
- Dedicated styled Code Cards with 'Copy' and 'Create File' buttons (no raw ```python)
- Multi-file manual attachment picker
- Persistent conversation switcher & history
- Editor/Chat mode and Auto/Manual tools selectors
- Early-stop / token-limit detection with one-click '▶ Continue' bar
"""
from __future__ import annotations

import json
import logging
import re
import threading
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from agent.loop import AgentLoop, TRUNCATION_MARKER
from app.config import get_config
from app.constants import AIEditorMode, ToolMode, USER_DATA_ROOT
from core.file_ops import create_file
from core.workspace import get_workspace
from memory.json_store import get_json_store
from ui.common.icons import (
    set_combo_icon,
    set_icon,
    set_label_icon,
)

logger = logging.getLogger(__name__)

_CODE_FENCE_RE = re.compile(r"```([a-zA-Z0-9_+-]*)\n(.*?)```", re.DOTALL)

_LANG_EXT_MAP = {
    "python": ".py",
    "py": ".py",
    "javascript": ".js",
    "js": ".js",
    "typescript": ".ts",
    "ts": ".ts",
    "html": ".html",
    "css": ".css",
    "json": ".json",
    "bash": ".sh",
    "sh": ".sh",
    "sql": ".sql",
    "markdown": ".md",
    "md": ".md",
}


class _AgentWorker(QThread):
    """Runs AgentLoop in a background thread with thread-safe tool confirmations."""

    status_updated = Signal(str)
    response_ready = Signal(str)
    failed = Signal(str)
    confirm_requested = Signal(str, str)
    cmd_status_changed = Signal(bool, str)

    def __init__(self, client, user_message: str, history: list[dict], parent=None) -> None:
        super().__init__(parent)
        self._client = client
        self._user_message = user_message
        self._history = list(history)
        self._cancelled = False

        self._confirm_event = threading.Event()
        self._confirm_result = False

    def cancel(self) -> None:
        self._cancelled = True
        self._confirm_result = False
        self._confirm_event.set()

    def provide_confirmation(self, allowed: bool) -> None:
        self._confirm_result = allowed
        self._confirm_event.set()

    def _confirm_callback(self, tool_name: str, args: dict) -> bool:
        if self._cancelled:
            return False
        self._confirm_event.clear()
        self.confirm_requested.emit(tool_name, json.dumps(args, indent=2, ensure_ascii=False))
        self._confirm_event.wait()
        return self._confirm_result

    def run(self) -> None:
        try:
            loop = AgentLoop(
                client=self._client,
                on_status=self.status_updated.emit,
                is_cancelled=lambda: self._cancelled,
                on_cmd_status=self.cmd_status_changed.emit,
            )
            reply = loop.run(self._user_message, history=self._history)
            self.response_ready.emit(reply)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Agent execution failed")
            self.failed.emit(str(exc))


class CodeBlockCard(QFrame):
    """Styled code container with header, Copy button, and Create File button."""

    file_created = Signal(str)

    def __init__(self, language: str, code: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._lang = (language or "python").strip().lower()
        self._code = code.strip("\r\n")
        self._build_ui()

    def _build_ui(self) -> None:
        self.setStyleSheet(
            "CodeBlockCard {"
            "  background-color: #11111b;"
            "  border: 1px solid #45475a;"
            "  border-radius: 8px;"
            "}"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QFrame()
        header.setStyleSheet(
            "background-color: #181825;"
            "border-top-left-radius: 8px;"
            "border-top-right-radius: 8px;"
            "border-bottom: 1px solid #313244;"
        )
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(10, 5, 8, 5)
        h_layout.setSpacing(6)

        lang_lbl = QLabel(self._lang.upper() if self._lang else "CODE")
        lang_lbl.setStyleSheet(
            "color: #89b4fa; font-weight: bold; font-size: 11px; background: transparent;"
        )
        h_layout.addWidget(lang_lbl)
        h_layout.addStretch()

        self.copy_btn = QPushButton("Copy")
        self.copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_icon(self.copy_btn, "copy", None, 13)
        self.copy_btn.setStyleSheet(
            "QPushButton { background-color: #313244; color: #cdd6f4; font-size: 11px; "
            "padding: 4px 8px; border-radius: 4px; }"
            "QPushButton:hover { background-color: #45475a; }"
        )
        self.copy_btn.clicked.connect(self._on_copy)
        h_layout.addWidget(self.copy_btn)

        self.create_btn = QPushButton("Create File")
        self.create_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_icon(self.create_btn, "file-plus", "on-accent", 13)
        self.create_btn.setStyleSheet(
            "QPushButton { background-color: #a6e3a1; color: #11111b; font-weight: bold; "
            "font-size: 11px; padding: 4px 8px; border-radius: 4px; }"
            "QPushButton:hover { background-color: #94e2d5; }"
        )
        self.create_btn.clicked.connect(self._on_create_file)
        h_layout.addWidget(self.create_btn)

        layout.addWidget(header)

        code_view = QPlainTextEdit()
        code_view.setReadOnly(True)
        code_view.setPlainText(self._code)
        code_view.setFont(QFont("Cascadia Code", 10))
        code_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        code_view.setStyleSheet(
            "QPlainTextEdit { background-color: #11111b; color: #cdd6f4; border: none; "
            "border-bottom-left-radius: 8px; border-bottom-right-radius: 8px; padding: 8px; }"
        )
        line_count = max(2, min(22, len(self._code.splitlines()) + 1))
        line_h = code_view.fontMetrics().height()
        code_view.setFixedHeight(line_count * line_h + 18)
        layout.addWidget(code_view)

    def _on_copy(self) -> None:
        cb = QApplication.clipboard()
        if cb:
            cb.setText(self._code)
        self.copy_btn.setText("Copied")
        QTimer.singleShot(1500, lambda: self.copy_btn.setText("Copy"))

    def _on_create_file(self) -> None:
        ws = get_workspace()
        base_dir = ws.root if (ws.is_open and ws.root) else USER_DATA_ROOT
        default_ext = _LANG_EXT_MAP.get(self._lang, ".py")
        default_name = f"generated_script{default_ext}"

        name, ok = QInputDialog.getText(
            self,
            "Create File in Workspace",
            f"File name (in {base_dir}):",
            text=default_name,
        )
        if not ok or not name.strip():
            return

        target = Path(base_dir) / name.strip()
        try:
            overwrite = False
            if target.exists():
                ans = QMessageBox.question(
                    self,
                    "File Exists",
                    f"'{target.name}' already exists. Overwrite it?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if ans != QMessageBox.StandardButton.Yes:
                    return
                overwrite = True

            create_file(target, self._code + "\n", overwrite=overwrite)
            self.file_created.emit(str(target))
            self.create_btn.setText("Created")
            QTimer.singleShot(1800, lambda: self.create_btn.setText("Create File"))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Create File Failed", str(exc))


class ChatBubbleWidget(QWidget):
    """Messenger-style bubble supporting mixed prose and CodeBlockCards."""

    open_created_file = Signal(str)

    def __init__(
        self,
        role: str,
        text: str,
        attachments: Optional[list[str]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._role = role
        self._text = text
        self._attachments = attachments or []
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QHBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)

        is_user = self._role == "user"
        is_system = self._role == "system"

        if is_user:
            outer.addStretch(1)

        bubble = QFrame()
        bubble.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        if is_user:
            bubble.setStyleSheet(
                "QFrame#bubble { background-color: #2b3a55; border: 1px solid #45608a; "
                "border-radius: 12px; border-bottom-right-radius: 2px; }"
            )
        elif is_system:
            bubble.setStyleSheet(
                "QFrame#bubble { background-color: #3b2630; border: 1px solid #f38ba8; "
                "border-radius: 10px; }"
            )
        else:
            bubble.setStyleSheet(
                "QFrame#bubble { background-color: #242436; border: 1px solid #313244; "
                "border-radius: 12px; border-bottom-left-radius: 2px; }"
            )
        bubble.setObjectName("bubble")

        b_layout = QVBoxLayout(bubble)
        b_layout.setContentsMargins(12, 8, 12, 10)
        b_layout.setSpacing(6)

        sender_name = "You" if is_user else ("System" if is_system else "DevRoom AI")
        sender_lbl = QLabel(sender_name)
        sender_lbl.setStyleSheet(
            f"font-size: 11px; font-weight: bold; background: transparent; "
            f"color: {'#89b4fa' if is_user else ('#f38ba8' if is_system else '#a6e3a1')};"
        )
        b_layout.addWidget(sender_lbl)

        if self._attachments:
            att_names = ", ".join(Path(p).name for p in self._attachments)
            att_lbl = QLabel(att_names)
            att_lbl.setWordWrap(True)
            att_lbl.setStyleSheet(
                "font-size: 11px; color: #f9e2af; background-color: #1e1e2e; "
                "padding: 4px 8px; border-radius: 4px;"
            )
            b_layout.addWidget(att_lbl)

        self._render_segments(b_layout, self._text)

        outer.addWidget(bubble, stretch=9)
        if not is_user:
            outer.addStretch(1)

    def _render_segments(self, layout: QVBoxLayout, text: str) -> None:
        pos = 0
        for match in _CODE_FENCE_RE.finditer(text):
            before = text[pos:match.start()].strip()
            if before:
                layout.addWidget(self._make_prose_label(before))

            lang = match.group(1) or "python"
            code = match.group(2)
            card = CodeBlockCard(lang, code)
            card.file_created.connect(self.open_created_file.emit)
            layout.addWidget(card)
            pos = match.end()

        tail = text[pos:].strip()
        if tail:
            layout.addWidget(self._make_prose_label(tail))

    def _make_prose_label(self, content: str) -> QLabel:
        lbl = QLabel(content)
        lbl.setWordWrap(True)
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lbl.setStyleSheet("background: transparent; color: #cdd6f4; font-size: 13px; line-height: 1.4;")
        return lbl


class AIPanel(QWidget):
    """Modern fused AI assistant panel with bubbles, code cards, attachments, history, and Continue."""

    file_open_requested = Signal(str)
    ai_share_toggled = Signal(bool)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._config = get_config()
        self._store = get_json_store()
        self._client = None
        self._worker: Optional[_AgentWorker] = None
        self._model_active = False
        self._model_name = ""
        self._messages: list[dict] = []
        self._attached_files: list[str] = []
        self._conv_id: str = self._store.create_conversation("New Chat")
        self._build_ui()
        self._reload_history_combo()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        header = QHBoxLayout()
        title_icon = QLabel()
        set_label_icon(title_icon, "sparkles", "accent", 18)
        header.addWidget(title_icon)
        title = QLabel("DevRoom AI")
        title.setStyleSheet("font-weight: bold; font-size: 14px; color: #cdd6f4;")
        header.addWidget(title)
        header.addStretch()

        self.model_label = QLabel("No model")
        self.model_label.setStyleSheet(
            "background-color: #181825; border: 1px solid #313244; "
            "border-radius: 10px; padding: 2px 8px; color: #a6adc8; font-size: 11px;"
        )
        header.addWidget(self.model_label)

        self.share_btn = QPushButton("Share AI")
        self.share_btn.setCheckable(True)
        set_icon(self.share_btn, "broadcast", "teal", 13)
        self.share_btn.setToolTip(
            "Share the model running on this PC with all members of your team session "
            "(off by default)."
        )
        self.share_btn.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        self.share_btn.setVisible(False)
        self.share_btn.toggled.connect(self._on_share_toggled)
        header.addWidget(self.share_btn)
        layout.addLayout(header)

        hist_row = QHBoxLayout()
        self.history_combo = QComboBox()
        self.history_combo.setToolTip("Switch saved conversation")
        self.history_combo.currentIndexChanged.connect(self._on_history_selected)
        hist_row.addWidget(self.history_combo, stretch=1)

        new_chat_btn = QPushButton("New")
        new_chat_btn.setToolTip("Start a new conversation")
        set_icon(new_chat_btn, "plus", None, 14)
        new_chat_btn.clicked.connect(self._on_new_chat)
        hist_row.addWidget(new_chat_btn)

        del_chat_btn = QPushButton("")
        del_chat_btn.setToolTip("Delete current conversation")
        set_icon(del_chat_btn, "trash", "danger", 14)
        del_chat_btn.setFixedWidth(32)
        del_chat_btn.clicked.connect(self._on_delete_chat)
        hist_row.addWidget(del_chat_btn)
        layout.addLayout(hist_row)

        mode_row = QHBoxLayout()
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Chat Mode", AIEditorMode.CHAT.value)
        self.mode_combo.addItem("Editor Mode", AIEditorMode.EDITOR.value)
        set_combo_icon(self.mode_combo, 0, "message-circle", "accent", 14)
        set_combo_icon(self.mode_combo, 1, "code", "teal", 14)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        mode_row.addWidget(self.mode_combo, stretch=1)

        self.tools_combo = QComboBox()
        self.tools_combo.addItem("Tools: Auto", ToolMode.AUTO.value)
        self.tools_combo.addItem("Tools: Manual", ToolMode.MANUAL.value)
        set_combo_icon(self.tools_combo, 0, "magic-wand", "purple", 14)
        set_combo_icon(self.tools_combo, 1, "hand", "warn", 14)
        self.tools_combo.currentIndexChanged.connect(self._on_tools_mode_changed)
        mode_row.addWidget(self.tools_combo, stretch=1)
        layout.addLayout(mode_row)

        ctx_row = QHBoxLayout()
        ctx_row.setSpacing(6)
        ctx_icon = QLabel()
        set_label_icon(ctx_icon, "file", "accent", 14)
        ctx_row.addWidget(ctx_icon)
        self.context_label = QLabel("No active file context")
        self.context_label.setWordWrap(True)
        self.context_label.setStyleSheet(
            "background-color: #181825; border: 1px solid #313244; "
            "border-radius: 6px; padding: 5px 8px; color: #a6adc8; font-size: 11px;"
        )
        ctx_row.addWidget(self.context_label, stretch=1)
        layout.addLayout(ctx_row)

        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setStyleSheet("background-color: #181825; border-radius: 8px;")

        self.chat_container = QWidget()
        self.chat_container.setStyleSheet("background-color: #181825;")
        self.chat_layout = QVBoxLayout(self.chat_container)
        self.chat_layout.setContentsMargins(6, 8, 6, 8)
        self.chat_layout.setSpacing(6)
        self.chat_layout.addStretch(1)

        self.scroll_area.setWidget(self.chat_container)
        layout.addWidget(self.scroll_area, stretch=1)

        self.cmd_status_bar = QFrame()
        cmd_layout = QHBoxLayout(self.cmd_status_bar)
        cmd_layout.setContentsMargins(8, 4, 8, 4)
        cmd_layout.setSpacing(6)
        self.cmd_status_icon = QLabel()
        cmd_layout.addWidget(self.cmd_status_icon)
        self.cmd_status_label = QLabel("CMD tool: not in use")
        cmd_layout.addWidget(self.cmd_status_label, stretch=1)
        self._apply_cmd_status_style(False)
        layout.addWidget(self.cmd_status_bar)

        self.status_label = QLabel("")
        self.status_label.setStyleSheet("color: #89b4fa; font-size: 11px;")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        # Continue bar (shown when model stops before finishing due to output/step limit)
        self.continue_bar = QFrame()
        self.continue_bar.setStyleSheet(
            "QFrame { background-color: #2a273f; border: 1px solid #f9e2af; border-radius: 6px; }"
        )
        cont_layout = QHBoxLayout(self.continue_bar)
        cont_layout.setContentsMargins(8, 5, 8, 5)
        cont_layout.setSpacing(8)

        self.continue_icon = QLabel()
        set_label_icon(self.continue_icon, "alert-triangle", "warn", 14)
        cont_layout.addWidget(self.continue_icon)
        self.continue_label = QLabel("Model stopped early before finishing.")
        self.continue_label.setStyleSheet(
            "color: #f9e2af; font-size: 11px; background: transparent; border: none;"
        )
        cont_layout.addWidget(self.continue_label, stretch=1)

        self.continue_btn = QPushButton("Continue")
        self.continue_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_icon(self.continue_btn, "play", "#181926", 13)
        self.continue_btn.setStyleSheet(
            "QPushButton { background-color: #f9e2af; color: #181926; font-weight: bold; "
            "font-size: 11px; padding: 4px 10px; border-radius: 5px; }"
            "QPushButton:hover { background-color: #fab387; }"
        )
        self.continue_btn.clicked.connect(self._on_continue)
        cont_layout.addWidget(self.continue_btn)

        self.continue_bar.hide()
        layout.addWidget(self.continue_bar)

        self.attach_bar = QFrame()
        self.attach_bar.setVisible(False)
        self.attach_bar.setStyleSheet(
            "background-color: #181825; border: 1px solid #45475a; border-radius: 6px;"
        )
        self.attach_layout = QHBoxLayout(self.attach_bar)
        self.attach_layout.setContentsMargins(6, 4, 6, 4)
        self.attach_layout.setSpacing(6)
        layout.addWidget(self.attach_bar)

        self.input_box = QPlainTextEdit()
        self.input_box.setPlaceholderText("Ask DevRoom AI… (Ctrl+Enter to send)")
        self.input_box.setMaximumHeight(90)
        self.input_box.installEventFilter(self)
        layout.addWidget(self.input_box)

        btn_row = QHBoxLayout()

        self.attach_btn = QPushButton("Add Files")
        self.attach_btn.setToolTip("Attach files manually to include in your prompt")
        set_icon(self.attach_btn, "file-plus", None, 14)
        self.attach_btn.clicked.connect(self._on_attach_files)
        btn_row.addWidget(self.attach_btn)

        self.send_btn = QPushButton("Send")
        self.send_btn.setObjectName("primary")
        set_icon(self.send_btn, "send", "on-accent", 14)
        self.send_btn.clicked.connect(self._on_send)
        btn_row.addWidget(self.send_btn, stretch=1)

        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setObjectName("danger")
        set_icon(self.stop_btn, "stop", "on-accent", 14)
        self.stop_btn.clicked.connect(self._on_stop)
        self.stop_btn.setEnabled(False)
        btn_row.addWidget(self.stop_btn)
        layout.addLayout(btn_row)

        self._update_context_display()
        self._apply_initial_modes()

    def _apply_initial_modes(self) -> None:
        mode = self._config.get("ai_editor_mode", AIEditorMode.CHAT.value)
        idx = self.mode_combo.findData(mode)
        if idx >= 0:
            self.mode_combo.setCurrentIndex(idx)

        tool_mode = self._config.get("tool_mode", ToolMode.AUTO.value)
        idx = self.tools_combo.findData(tool_mode)
        if idx >= 0:
            self.tools_combo.setCurrentIndex(idx)

    # ── Conversation History ─────────────────────────────────────────────
    def _reload_history_combo(self) -> None:
        self.history_combo.blockSignals(True)
        self.history_combo.clear()
        conv_ids = self._store.list_conversations()
        if self._conv_id not in conv_ids:
            conv_ids.append(self._conv_id)

        for cid in reversed(conv_ids):
            data = self._store.load_conversation(cid) or {}
            title = data.get("title") or cid[:8]
            self.history_combo.addItem(title, cid)
            set_combo_icon(self.history_combo, self.history_combo.count() - 1, "message", None, 14)

        idx = self.history_combo.findData(self._conv_id)
        if idx >= 0:
            self.history_combo.setCurrentIndex(idx)
        self.history_combo.blockSignals(False)

    def _on_history_selected(self, index: int) -> None:
        cid = self.history_combo.itemData(index)
        if not cid or cid == self._conv_id:
            return
        data = self._store.load_conversation(cid)
        if not data:
            return
        self._conv_id = cid
        self._messages = list(data.get("messages", []))
        self.continue_bar.hide()
        self._on_cmd_status(False, "")
        self._clear_bubbles()
        for m in self._messages:
            self._add_bubble(m.get("role", "assistant"), m.get("content", ""))

    def _on_new_chat(self) -> None:
        self._messages.clear()
        self._attached_files.clear()
        self._refresh_attach_bar()
        self._clear_bubbles()
        self.continue_bar.hide()
        self.status_label.setText("")
        self._on_cmd_status(False, "")
        self._conv_id = self._store.create_conversation("New Chat")
        self._reload_history_combo()

    def _on_delete_chat(self) -> None:
        self._store.delete_conversation(self._conv_id)
        self._on_new_chat()

    def _persist_conversation(self) -> None:
        try:
            title = self._messages[0]["content"][:36] if self._messages else "New Chat"
            self._store.save_conversation(
                self._conv_id,
                {"id": self._conv_id, "title": title, "messages": self._messages},
            )
            self._reload_history_combo()
        except Exception:  # noqa: BLE001
            logger.debug("Could not persist conversation", exc_info=True)

    # ── File Attachments ─────────────────────────────────────────────────
    def _on_attach_files(self) -> None:
        ws = get_workspace()
        start_dir = str(ws.root) if (ws.is_open and ws.root) else str(Path.home())
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Select Files to Attach",
            start_dir,
            "All Files (*);;Python Files (*.py *.pyw)",
        )
        if not paths:
            return
        for p in paths:
            if p not in self._attached_files:
                self._attached_files.append(p)
        self._refresh_attach_bar()

    def _remove_attachment(self, path: str) -> None:
        if path in self._attached_files:
            self._attached_files.remove(path)
            self._refresh_attach_bar()

    def _refresh_attach_bar(self) -> None:
        while self.attach_layout.count():
            item = self.attach_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if not self._attached_files:
            self.attach_bar.setVisible(False)
            return

        self.attach_bar.setVisible(True)
        for path in self._attached_files:
            chip = QPushButton(Path(path).name)
            set_icon(chip, "x", "warn", 12)
            chip.setStyleSheet(
                "QPushButton { background-color: #313244; color: #f9e2af; font-size: 11px; "
                "padding: 2px 6px; border-radius: 4px; }"
                "QPushButton:hover { background-color: #f38ba8; color: #11111b; }"
            )
            chip.clicked.connect(lambda _chk=False, p=path: self._remove_attachment(p))
            self.attach_layout.addWidget(chip)
        self.attach_layout.addStretch()

    def _build_attached_context(self) -> str:
        if not self._attached_files:
            return ""
        chunks: list[str] = ["\n\n--- Manually Attached Files ---"]
        for p_str in self._attached_files:
            p = Path(p_str)
            try:
                content = p.read_text(encoding="utf-8", errors="replace")[:15_000]
                chunks.append(f"\nFile: {p}\n```python\n{content}\n```")
            except Exception as exc:  # noqa: BLE001
                chunks.append(f"\nFile: {p} [Could not read: {exc}]")
        return "\n".join(chunks)

    # ── Context & Model State ────────────────────────────────────────────
    def update_context(self, info: dict) -> None:
        self._context_info = info
        self._update_context_display()

    def _update_context_display(self) -> None:
        info = getattr(self, "_context_info", {})
        parts: list[str] = []
        active = info.get("active_file")
        if active:
            parts.append(Path(active).name)
        n_tabs = info.get("open_tabs", 0)
        if n_tabs:
            parts.append(f"{n_tabs} tab(s)")
        sel = info.get("selection_lines")
        if sel:
            parts.append(f"sel: {sel}L")
        errs = info.get("recent_errors")
        if errs:
            parts.append(f"{errs} error(s)")
        text = " · ".join(parts) if parts else "No active file context"
        self.context_label.setText(text)

    def set_model_active(self, active: bool, name: str) -> None:
        self._model_active = active
        self._model_name = name
        self.model_label.setText(f"● {name}" if active else "No model")
        self.model_label.setStyleSheet(
            "background-color: #181825; border: 1px solid #313244; border-radius: 10px; "
            f"padding: 2px 8px; font-size: 11px; color: {'#a6e3a1' if active else '#a6adc8'};"
        )
        self.send_btn.setEnabled(active)
        if not active:
            self._client = None

    def set_client(self, client) -> None:
        self._client = client

    # ── host-shared AI controls ──────────────────────────────────────────
    def _on_share_toggled(self, checked: bool) -> None:
        self.share_btn.setText("Sharing AI" if checked else "Share AI")
        self.ai_share_toggled.emit(bool(checked))

    def set_host_share_available(self, available: bool, enabled: bool = False) -> None:
        """Show the host-only 'Share AI' toggle with the current state."""
        self.share_btn.blockSignals(True)
        self.share_btn.setChecked(bool(enabled))
        self.share_btn.setText("Sharing AI" if enabled else "Share AI")
        self.share_btn.blockSignals(False)
        self.share_btn.setVisible(bool(available))

    def set_share_state(self, enabled: bool) -> None:
        self.share_btn.blockSignals(True)
        self.share_btn.setChecked(bool(enabled))
        self.share_btn.setText("Sharing AI" if enabled else "Share AI")
        self.share_btn.blockSignals(False)

    def set_model_source_text(self, text: str, *, active: bool, using_host: bool = False) -> None:
        """Update the model badge (e.g. '● Llama (host-shared)')."""
        self._model_active = bool(active)
        if active:
            self._model_name = text
        self.model_label.setText(f"● {text}" if active else "No model")
        color = "#89b4fa" if using_host and active else ("#a6e3a1" if active else "#a6adc8")
        self.model_label.setStyleSheet(
            "background-color: #181825; border: 1px solid #313244; border-radius: 10px; "
            f"padding: 2px 8px; font-size: 11px; color: {color};"
        )
        self.send_btn.setEnabled(bool(active and self._client))
        if not active:
            self._client = None

    def set_client_enabled(self, enabled: bool) -> None:
        self.send_btn.setEnabled(bool(enabled and self._model_active and self._client is not None))

    def _on_mode_changed(self) -> None:
        self._config.set("ai_editor_mode", self.mode_combo.currentData())

    def _on_tools_mode_changed(self) -> None:
        self._config.set("tool_mode", self.tools_combo.currentData())

    # ── Bubble Rendering ─────────────────────────────────────────────────
    def _clear_bubbles(self) -> None:
        while self.chat_layout.count() > 1:
            item = self.chat_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def _add_bubble(
        self,
        role: str,
        text: str,
        attachments: Optional[list[str]] = None,
    ) -> None:
        bubble = ChatBubbleWidget(role, text, attachments=attachments)
        bubble.open_created_file.connect(self.file_open_requested.emit)
        self.chat_layout.insertWidget(self.chat_layout.count() - 1, bubble)
        QTimer.singleShot(30, self._scroll_to_bottom)

    def _scroll_to_bottom(self) -> None:
        sb = self.scroll_area.verticalScrollBar()
        if sb:
            sb.setValue(sb.maximum())

    # ── Send / Continue / Stop ───────────────────────────────────────────
    def _on_continue(self) -> None:
        if not self._model_active or not self._client:
            return
        self.continue_bar.hide()
        self.input_box.setPlainText(
            "Continue from the exact point where you stopped. Do not repeat earlier parts."
        )
        self._on_send()

    def _on_send(self) -> None:
        text = self.input_box.toPlainText().strip()
        if not text:
            return
        if not self._model_active or not self._client:
            QMessageBox.information(
                self, "No model",
                "Please load a model first from AI → Settings → Models.",
            )
            return

        self.continue_bar.hide()
        attached_snapshot = list(self._attached_files)
        extra_files_prompt = self._build_attached_context()

        self.input_box.clear()
        self._attached_files.clear()
        self._refresh_attach_bar()

        self._add_bubble("user", text, attachments=attached_snapshot)
        full_prompt = text + extra_files_prompt
        self._messages.append({"role": "user", "content": full_prompt})
        self._persist_conversation()

        self.send_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.status_label.setText("Thinking...")
        self._on_cmd_status(False, "")

        self._worker = _AgentWorker(self._client, full_prompt, self._messages[:-1], parent=self)
        self._worker.status_updated.connect(self.status_label.setText)
        self._worker.cmd_status_changed.connect(self._on_cmd_status)
        self._worker.response_ready.connect(self._on_response_ready)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _apply_cmd_status_style(self, active: bool) -> None:
        if active:
            self.cmd_status_bar.setStyleSheet(
                "QFrame { background-color: #2a3a1f; border: 1px solid #a6e3a1; "
                "border-radius: 6px; }"
            )
            self.cmd_status_label.setStyleSheet(
                "color: #a6e3a1; font-size: 11px; font-weight: bold; "
                "background: transparent; border: none;"
            )
            set_label_icon(self.cmd_status_icon, "terminal", "success", 14)
        else:
            self.cmd_status_bar.setStyleSheet(
                "QFrame { background-color: #181825; border: 1px solid #313244; "
                "border-radius: 6px; }"
            )
            self.cmd_status_label.setStyleSheet(
                "color: #a6adc8; font-size: 11px; background: transparent; border: none;"
            )
            set_label_icon(self.cmd_status_icon, "terminal", "muted", 14)

    def _on_cmd_status(self, active: bool, command: str) -> None:
        """Live indicator in the right-side AI panel: is the CMD tool in use right now?"""
        self._apply_cmd_status_style(active)
        if active:
            cmd = " ".join((command or "").split())
            if len(cmd) > 90:
                cmd = cmd[:89] + "…"
            self.cmd_status_label.setText(f"CMD tool: IN USE  ▸  {cmd}")
        else:
            self.cmd_status_label.setText("CMD tool: not in use")

    def _on_stop(self) -> None:
        if self._worker and self._worker.isRunning():
            self.status_label.setText("Stopping...")
            self._worker.cancel()

    def _on_response_ready(self, reply: str) -> None:
        truncated = TRUNCATION_MARKER in reply
        clean_reply = reply.replace(TRUNCATION_MARKER, "").strip()

        self._add_bubble("assistant", clean_reply or "(continued)")
        self._messages.append({"role": "assistant", "content": clean_reply})
        self._persist_conversation()
        self.status_label.setText("")
        self._on_cmd_status(False, "")
        self._restore_buttons()

        if truncated:
            self.continue_label.setText("Output limit reached mid-way.")
            self.continue_bar.show()
        else:
            self.continue_bar.hide()

    def _on_failed(self, err: str) -> None:
        self._add_bubble("system", f"Error: {err}")
        self.status_label.setText("")
        self._on_cmd_status(False, "")
        self._restore_buttons()

    def _restore_buttons(self) -> None:
        self.send_btn.setEnabled(self._model_active)
        self.stop_btn.setEnabled(False)

    def eventFilter(self, obj, event) -> bool:
        if obj is self.input_box and event.type() == event.Type.KeyPress:
            if (
                event.key() == Qt.Key.Key_Return
                and event.modifiers() & Qt.KeyboardModifier.ControlModifier
            ):
                self._on_send()
                return True
        return super().eventFilter(obj, event)
