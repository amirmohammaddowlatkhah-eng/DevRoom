"""
DocumentAdapter bridging QPlainTextEdit (`EditorWidget`) and CRDT (`CrdtEngine`).
- Captures local edits and broadcasts `collab.doc_sync` over LAN
- Applies remote CRDT updates without triggering Echo Loops
- Preserves local cursor position and selection range safely
- Strictly skips binary files
"""
from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QTextCursor

from core.events import Event, get_bus
from team.collaboration.crdt_engine import CrdtEngine, compute_minimal_text_op, get_crdt_engine
from team.manager import TeamManager, get_team_manager
from team.permissions import Action
from team.presence.tracker import to_workspace_rel_path
from team.protocol import MessageType, create_message

_BINARY_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".bmp", ".webp",
    ".exe", ".dll", ".so", ".dylib", ".bin", ".gguf", ".zip",
    ".tar", ".gz", ".7z", ".rar", ".pdf", ".mp3", ".mp4", ".wav",
    ".pyc", ".pyo", ".pyd", ".db", ".sqlite", ".sqlite3",
}


def is_binary_file(file_path: str | Path) -> bool:
    return Path(file_path).suffix.lower() in _BINARY_EXTENSIONS


class DocumentAdapter(QObject):
    """Connects an EditorWidget instance to a shared CRDT document over LAN."""

    _remote_update_signal = Signal(dict)

    def __init__(
        self,
        editor,
        *,
        manager: Optional[TeamManager] = None,
        engine: Optional[CrdtEngine] = None,
    ) -> None:
        super().__init__(editor)
        self._editor = editor
        self._manager = manager or get_team_manager()
        self._engine = engine or get_crdt_engine()

        self._doc_id = to_workspace_rel_path(editor.file_path)
        self._is_binary = is_binary_file(editor.file_path)
        self._last_known_text: str = "" if self._is_binary else editor.toPlainText()
        self._applying_remote = False
        self._enabled = True

        self._doc = self._engine.get_or_create_doc(self._doc_id, initial_text=self._last_known_text)

        self._remote_update_signal.connect(
            self._on_apply_remote_main_thread,
        )
        self._editor.document().contentsChange.connect(self._on_local_contents_change)
        self._manager.add_message_listener(self._on_network_message)
        get_bus().subscribe("team.state_changed", self._on_team_state_changed)

    @property
    def doc_id(self) -> str:
        return self._doc_id

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)

    def _on_team_state_changed(self, _event: Event) -> None:
        if self._manager.state.is_active and self._manager.state.local_member_id:
            self._engine.set_replica_id(self._manager.state.local_member_id)
            self._doc.replica_id = self._manager.state.local_member_id

    def _on_local_contents_change(self, position: int, chars_removed: int, chars_added: int) -> None:
        if self._is_binary or not self._enabled or self._applying_remote:
            self._last_known_text = self._editor.toPlainText()
            return

        new_text = self._editor.toPlainText()
        old_text = self._last_known_text
        self._last_known_text = new_text

        if not self._manager.state.is_active:
            self._doc.reset_text(new_text)
            return

        if not self._manager.can_local(Action.EDIT_FILE):
            return

        replica_id = self._manager.state.local_member_id or "local"
        self._doc.replica_id = replica_id
        op_id = str(uuid.uuid4())

        safe_pos = max(0, min(int(position), len(old_text)))
        safe_rem = max(0, min(int(chars_removed), len(old_text) - safe_pos))
        safe_add = max(0, int(chars_added))
        inserted_slice = new_text[safe_pos : safe_pos + safe_add]

        expected_after = old_text[:safe_pos] + inserted_slice + old_text[safe_pos + safe_rem :]
        if expected_after == new_text and (safe_rem > 0 or safe_add > 0):
            payload = self._doc.apply_local_change(safe_pos, safe_rem, inserted_slice, op_id)
        else:
            op = compute_minimal_text_op(
                old_text,
                new_text,
                replica_id=replica_id,
                seq=self._doc._seq + 1,
                op_id=op_id,
            )
            if not op:
                return
            payload = self._doc.apply_local_change(op.pos, op.delete_len, op.insert_text, op.op_id)

        sess = self._manager.state.session
        env = create_message(
            MessageType.DOC_SYNC,
            replica_id,
            payload,
            session_id=sess.session_id if sess else "",
        )
        self._manager.send_message(env)

    def _on_network_message(self, env) -> None:
        if self._is_binary or not self._enabled:
            return
        if env.msg_type != MessageType.DOC_SYNC.value:
            return
        if env.sender_id == self._manager.state.local_member_id:
            return

        payload = env.payload or {}
        if str(payload.get("doc_id") or "") != self._doc_id:
            return

        applied, _ = self._doc.apply_remote_update(payload)
        if applied:
            self._remote_update_signal.emit(payload)

    def _on_apply_remote_main_thread(self, _payload: dict[str, Any]) -> None:
        if self._is_binary:
            return
        target_text = self._doc.get_text()
        current_text = self._editor.toPlainText()
        if target_text == current_text:
            self._last_known_text = target_text
            return

        cursor = self._editor.textCursor()
        old_pos = cursor.position()
        old_anchor = cursor.anchor()

        self._applying_remote = True
        try:
            doc_cursor = QTextCursor(self._editor.document())
            doc_cursor.beginEditBlock()
            doc_cursor.select(QTextCursor.SelectionType.Document)
            doc_cursor.insertText(target_text)
            doc_cursor.endEditBlock()

            max_idx = len(target_text)
            restored = self._editor.textCursor()
            restored.setPosition(min(old_anchor, max_idx))
            restored.setPosition(min(old_pos, max_idx), QTextCursor.MoveMode.KeepAnchor)
            self._editor.setTextCursor(restored)
            self._last_known_text = target_text
        finally:
            self._applying_remote = False
