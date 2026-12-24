"""
Team Chat & File Transfer Sidebar for DevRoom Team.
Supports:
- General channel, custom channels, and private/direct chats
- Text & code messages, Reply/Quote, Mentions, Pinning, Search
- File attachments & transfer queue with Pause / Resume / Cancel, Save As Copy, Open in Editor,
  and Import to Workspace
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.events import Event, get_bus
from team.manager import TeamManager, get_team_manager
from team.messaging.service import ChatMessageItem, MessagingService, get_messaging_service
from team.permissions import Action
from team.transfer.engine import FileTransferEngine, TransferMode, get_transfer_engine
from ui.common.icons import set_combo_icon, set_icon, set_label_icon


class TeamChatSidebar(QWidget):
    """Collapsible/resizable LAN Team Chat & File Transfer panel."""

    open_file_requested = Signal(str)
    _refresh_signal = Signal()

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        manager: Optional[TeamManager] = None,
        messaging: Optional[MessagingService] = None,
        transfers: Optional[FileTransferEngine] = None,
    ) -> None:
        super().__init__(parent)
        self._manager = manager or get_team_manager()
        self._messaging = messaging or get_messaging_service()
        self._transfers = transfers or get_transfer_engine()

        self._reply_to_id: str = ""
        self._reply_preview: str = ""
        self._pending_attachment_path: str = ""

        self._build_ui()
        self._refresh_signal.connect(self._refresh_all, Qt.ConnectionType.QueuedConnection)

        for topic in (
            "team.state_changed",
            "team.member.joined",
            "team.member.left",
            "team.member.role_changed",
            "team.member.muted",
            "team.member.kicked",
            "team.member.banned",
            "team.chat.updated",
            "team.chat.received",
            "team.transfer.updated",
            "team.transfer.completed",
        ):
            get_bus().subscribe(topic, self._on_bus_event)

        self._refresh_all()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        top = QHBoxLayout()
        title_icon = QLabel()
        set_label_icon(title_icon, "message-circle", "accent", 17)
        top.addWidget(title_icon)
        title = QLabel("Team Chat & Files")
        title.setStyleSheet("font-weight: bold; font-size: 13px; color: #cad3f5;")
        top.addWidget(title)
        top.addStretch()

        add_ch_btn = QPushButton("Channel")
        set_icon(add_ch_btn, "plus", "success", 13)
        add_ch_btn.setToolTip("Create a new team channel")
        add_ch_btn.clicked.connect(self._on_create_channel)
        top.addWidget(add_ch_btn)
        layout.addLayout(top)

        ch_row = QHBoxLayout()
        self.thread_combo = QComboBox()
        self.thread_combo.currentIndexChanged.connect(lambda _i: self._refresh_messages())
        ch_row.addWidget(self.thread_combo, stretch=1)

        self.pinned_only_chk = QCheckBox("Pinned")
        set_icon(self.pinned_only_chk, "pin", "warn", 13)
        self.pinned_only_chk.stateChanged.connect(lambda _s: self._refresh_messages())
        ch_row.addWidget(self.pinned_only_chk)
        layout.addLayout(ch_row)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search messages…")
        search_action = QAction(self)
        set_icon(search_action, "search", "muted", 14)
        self.search_input.addAction(search_action, QLineEdit.ActionPosition.LeadingPosition)
        self.search_input.textChanged.connect(lambda _t: self._refresh_messages())
        layout.addWidget(self.search_input)

        self.messages_list = QListWidget()
        self.messages_list.setWordWrap(True)
        layout.addWidget(self.messages_list, stretch=1)

        msg_actions = QHBoxLayout()
        self.reply_btn = QPushButton("Reply")
        set_icon(self.reply_btn, "corner-down-left", None, 13)
        self.reply_btn.clicked.connect(self._on_reply_selected)
        msg_actions.addWidget(self.reply_btn)

        self.pin_btn = QPushButton("Pin")
        set_icon(self.pin_btn, "pin", "warn", 13)
        self.pin_btn.clicked.connect(self._on_pin_selected)
        msg_actions.addWidget(self.pin_btn)

        self.open_att_btn = QPushButton("Open")
        set_icon(self.open_att_btn, "folder-open", "accent", 13)
        self.open_att_btn.setToolTip("Open attached/received file in Editor")
        self.open_att_btn.clicked.connect(self._on_open_selected_file)
        msg_actions.addWidget(self.open_att_btn)

        self.save_copy_btn = QPushButton("Save Copy")
        set_icon(self.save_copy_btn, "save", None, 13)
        self.save_copy_btn.clicked.connect(self._on_save_copy_selected)
        msg_actions.addWidget(self.save_copy_btn)
        layout.addLayout(msg_actions)

        self.reply_bar = QFrame()
        self.reply_bar.setVisible(False)
        rb_layout = QHBoxLayout(self.reply_bar)
        rb_layout.setContentsMargins(6, 3, 6, 3)
        self.reply_lbl = QLabel("")
        self.reply_lbl.setStyleSheet("color: #f9e2af; font-size: 11px;")
        rb_layout.addWidget(self.reply_lbl, stretch=1)
        clear_rep_btn = QPushButton("")
        set_icon(clear_rep_btn, "x", None, 12)
        clear_rep_btn.setFixedWidth(24)
        clear_rep_btn.clicked.connect(self._clear_reply_and_attachment)
        rb_layout.addWidget(clear_rep_btn)
        layout.addWidget(self.reply_bar)

        self.msg_input = QPlainTextEdit()
        self.msg_input.setPlaceholderText("Message team (@name to mention, Ctrl+Enter to send)…")
        self.msg_input.setMaximumHeight(74)
        self.msg_input.installEventFilter(self)
        layout.addWidget(self.msg_input)

        send_row = QHBoxLayout()
        self.code_chk = QCheckBox("Code")
        send_row.addWidget(self.code_chk)

        self.attach_btn = QPushButton("File")
        set_icon(self.attach_btn, "file-plus", "accent", 13)
        self.attach_btn.clicked.connect(self._on_pick_attachment)
        send_row.addWidget(self.attach_btn)

        self.send_btn = QPushButton("Send")
        self.send_btn.setObjectName("primary")
        set_icon(self.send_btn, "send", "on-accent", 13)
        self.send_btn.clicked.connect(self._on_send_message)
        send_row.addWidget(self.send_btn, stretch=1)
        layout.addLayout(send_row)

        q_header = QHBoxLayout()
        transfers_icon = QLabel()
        set_label_icon(transfers_icon, "inbox", "teal", 14)
        q_header.addWidget(transfers_icon)
        q_header.addWidget(QLabel("Transfers:"))
        q_header.addStretch()
        self.pause_btn = QPushButton("")
        set_icon(self.pause_btn, "pause", "warn", 13)
        self.pause_btn.setToolTip("Pause / Resume selected transfer")
        self.pause_btn.clicked.connect(self._on_toggle_pause_transfer)
        q_header.addWidget(self.pause_btn)

        self.import_ws_btn = QPushButton("To Workspace")
        set_icon(self.import_ws_btn, "download", "accent", 13)
        self.import_ws_btn.setToolTip("Import completed copy into active Workspace")
        self.import_ws_btn.clicked.connect(self._on_import_to_workspace)
        q_header.addWidget(self.import_ws_btn)
        layout.addLayout(q_header)

        self.transfers_list = QListWidget()
        self.transfers_list.setMaximumHeight(95)
        layout.addWidget(self.transfers_list)

    def _on_bus_event(self, _event: Event) -> None:
        self._refresh_signal.emit()

    def _refresh_all(self) -> None:
        active = self._manager.state.is_active
        local_id = self._manager.state.local_member_id
        local_prof = self._manager.state.get_member(local_id) if local_id else None
        muted = bool(local_prof.muted) if local_prof is not None else False
        can_send = (
            active
            and not muted
            and self._manager.can_local(Action.SEND_CHAT)
        )
        self.send_btn.setEnabled(can_send)
        self.attach_btn.setEnabled(active and self._manager.can_local(Action.SEND_FILE))
        self.msg_input.setEnabled(can_send)
        if not active:
            self.msg_input.setPlaceholderText(
                "Message team (@name to mention, Ctrl+Enter to send)…"
            )
            self.send_btn.setToolTip("Team Chat is available only in an active team session.")
        elif muted:
            self.msg_input.setPlaceholderText("You are muted by the host.")
            self.send_btn.setToolTip("You are muted by the host. Ask the host to unmute you.")
        elif not self._manager.can_local(Action.SEND_CHAT):
            self.msg_input.setPlaceholderText("Your role does not allow sending chat messages.")
            self.send_btn.setToolTip("Your role does not allow sending chat messages.")
        else:
            self.msg_input.setPlaceholderText(
                "Message team (@name to mention, Ctrl+Enter to send)…"
            )
            self.send_btn.setToolTip("Send message")

        prev_data = self.thread_combo.currentData()
        self.thread_combo.blockSignals(True)
        self.thread_combo.clear()
        for ch in self._messaging.channels():
            self.thread_combo.addItem(f"# {ch}", ("channel", ch, ""))
            set_combo_icon(self.thread_combo, self.thread_combo.count() - 1, "hash", "accent", 14)
        local_id = self._manager.state.local_member_id
        for m in self._manager.state.members():
            if m.member_id != local_id:
                self.thread_combo.addItem(f"DM: {m.display_name}", ("dm", "general", m.member_id))
                set_combo_icon(self.thread_combo, self.thread_combo.count() - 1, "mail", "teal", 14)

        if prev_data:
            idx = self.thread_combo.findData(prev_data)
            if idx >= 0:
                self.thread_combo.setCurrentIndex(idx)
        self.thread_combo.blockSignals(False)

        self._refresh_messages()
        self._refresh_transfers()

    def _current_thread(self) -> tuple[str, str]:
        data = self.thread_combo.currentData()
        if isinstance(data, tuple) and len(data) == 3:
            kind, ch, mid = data
            return (ch, mid if kind == "dm" else "")
        return ("general", "")

    def _refresh_messages(self) -> None:
        ch, dm_id = self._current_thread()
        query = self.search_input.text().strip()
        items = (
            self._messaging.pinned_messages(ch, dm_id)
            if self.pinned_only_chk.isChecked()
            else (
                self._messaging.search_messages(query, ch, dm_id)
                if query
                else self._messaging.messages_for(ch, dm_id)
            )
        )
        self.messages_list.clear()
        for m in items:
            pin_prefix = "📌 " if m.pinned else ""
            quote = f"\n  ↳ Reply: {m.reply_preview}" if m.reply_preview else ""
            att = f"\n  📎 File: {m.attachment.get('filename')}" if isinstance(m.attachment, dict) else ""
            body = f"```python\n{m.content}\n```" if m.msg_type == "code" else m.content
            row = QListWidgetItem(f"{pin_prefix}[{m.sender_name}]: {body}{quote}{att}")
            row.setData(Qt.ItemDataRole.UserRole, m)
            if m.sender_color:
                row.setForeground(QColor(m.sender_color))
            self.messages_list.addItem(row)
        self.messages_list.scrollToBottom()

    def _refresh_transfers(self) -> None:
        self.transfers_list.clear()
        for job in self._transfers.jobs():
            err_txt = f" ({job.error})" if job.error else ""
            label = (
                f"[{job.direction[:3].upper()}/{job.mode.value}] {job.filename} — "
                f"{job.progress_percent}% ({job.status}){err_txt}"
            )
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, job.transfer_id)
            self.transfers_list.addItem(item)

    def _on_create_channel(self) -> None:
        name, ok = QInputDialog.getText(self, "New Channel", "Channel name (e.g. backend, ui):")
        if ok and name.strip():
            created = self._messaging.create_channel(name)
            self._refresh_all()
            idx = self.thread_combo.findData(("channel", created, ""))
            if idx >= 0:
                self.thread_combo.setCurrentIndex(idx)

    def _selected_message(self) -> Optional[ChatMessageItem]:
        item = self.messages_list.currentItem()
        if not item:
            return None
        data = item.data(Qt.ItemDataRole.UserRole)
        return data if isinstance(data, ChatMessageItem) else None

    def _on_reply_selected(self) -> None:
        m = self._selected_message()
        if not m:
            return
        self._reply_to_id = m.msg_id
        self._reply_preview = f"{m.sender_name}: {m.content[:60]}"
        self._update_reply_bar()

    def _on_pin_selected(self) -> None:
        m = self._selected_message()
        if not m:
            return
        ch, dm_id = self._current_thread()
        self._messaging.toggle_pin(m.msg_id, ch, dm_id)

    def _on_pick_attachment(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select File to Attach / Send", str(Path.home()))
        if not path:
            return
        self._pending_attachment_path = path
        self._update_reply_bar()

    def _update_reply_bar(self) -> None:
        parts: list[str] = []
        if self._reply_preview:
            parts.append(f"↩ {self._reply_preview}")
        if self._pending_attachment_path:
            parts.append(f"📎 {Path(self._pending_attachment_path).name}")
        if parts:
            self.reply_lbl.setText("  |  ".join(parts))
            self.reply_bar.setVisible(True)
        else:
            self.reply_bar.setVisible(False)

    def _clear_reply_and_attachment(self) -> None:
        self._reply_to_id = ""
        self._reply_preview = ""
        self._pending_attachment_path = ""
        self._update_reply_bar()

    def _on_send_message(self) -> None:
        local_id = self._manager.state.local_member_id
        local_prof = self._manager.state.get_member(local_id) if local_id else None
        if (
            not self._manager.state.is_active
            or (local_prof is not None and local_prof.muted)
            or not self._manager.can_local(Action.SEND_CHAT)
        ):
            self._refresh_all()
            return
        text = self.msg_input.toPlainText().strip()
        ch, dm_id = self._current_thread()
        att_meta = None

        if self._pending_attachment_path:
            p = Path(self._pending_attachment_path)
            if p.exists():
                job = self._transfers.enqueue_file(p, mode=TransferMode.COPY, target_member_id=dm_id)
                if job:
                    att_meta = {"transfer_id": job.transfer_id, "filename": job.filename}

        if not text and not att_meta:
            return

        self._messaging.send_chat(
            text or f"Shared file: {att_meta.get('filename', '')}",
            channel=ch,
            recipient_id=dm_id,
            msg_type="code" if self.code_chk.isChecked() else ("attachment" if att_meta else "text"),
            reply_to_id=self._reply_to_id,
            reply_preview=self._reply_preview,
            attachment=att_meta,
        )
        self.msg_input.clear()
        self.code_chk.setChecked(False)
        self._clear_reply_and_attachment()

    def _selected_transfer_id(self) -> str:
        item = self.transfers_list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""

    def _on_toggle_pause_transfer(self) -> None:
        tid = self._selected_transfer_id()
        if not tid:
            return
        job = self._transfers.get_job(tid)
        if not job:
            return
        if job.status == "paused":
            self._transfers.resume(tid)
        elif job.status == "transferring":
            self._transfers.pause(tid)

    def _on_open_selected_file(self) -> None:
        m = self._selected_message()
        if m and isinstance(m.attachment, dict):
            tid = str(m.attachment.get("transfer_id") or "")
            job = self._transfers.get_job(tid)
            if job and job.dest_path and Path(job.dest_path).exists():
                self.open_file_requested.emit(job.dest_path)
                return

        tid = self._selected_transfer_id()
        job = self._transfers.get_job(tid) if tid else None
        if job and job.dest_path and Path(job.dest_path).exists():
            self.open_file_requested.emit(job.dest_path)

    def _on_save_copy_selected(self) -> None:
        tid = self._selected_transfer_id()
        if not tid:
            m = self._selected_message()
            tid = str(m.attachment.get("transfer_id") or "") if (m and isinstance(m.attachment, dict)) else ""
        job = self._transfers.get_job(tid) if tid else None
        if not job or not job.dest_path or not Path(job.dest_path).exists():
            QMessageBox.information(self, "No File", "Select a completed incoming file transfer first.")
            return
        dst, _ = QFileDialog.getSaveFileName(self, "Save File Copy As", str(Path.home() / job.filename))
        if dst and self._transfers.save_copy_to(tid, dst):
            QMessageBox.information(self, "Saved", f"Saved independent copy to:\n{dst}")

    def _on_import_to_workspace(self) -> None:
        tid = self._selected_transfer_id()
        if not tid:
            return
        job = self._transfers.get_job(tid)
        if not job or job.status != "completed":
            QMessageBox.information(self, "Not Ready", "Select a completed file transfer first.")
            return
        imported = self._transfers.import_copy_into_workspace(tid, allow_overwrite=False)
        if imported is None:
            ans = QMessageBox.question(
                self,
                "File Exists in Workspace",
                f"'{job.filename}' already exists in Workspace. Overwrite it (backup will be saved)?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans == QMessageBox.StandardButton.Yes:
                imported = self._transfers.import_copy_into_workspace(tid, allow_overwrite=True)
        if imported:
            QMessageBox.information(self, "Imported", f"Added '{imported.name}' to Workspace.")
            self.open_file_requested.emit(str(imported))

    def eventFilter(self, obj, event) -> bool:
        if obj is self.msg_input and event.type() == event.Type.KeyPress:
            if (
                event.key() == Qt.Key.Key_Return
                and event.modifiers() & Qt.KeyboardModifier.ControlModifier
            ):
                self._on_send_message()
                return True
        return super().eventFilter(obj, event)
