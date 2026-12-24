"""
Team Members Sidebar Panel for DevRoom Team.
Thread-safe: marshals EventBus notifications from network threads onto the Qt main thread.
Supports live activity badges (● editing / ○ opened), personal color picker, Follow Member,
a Waiting Room shortcut, and host-only live member management (role, mute, kick, ban).
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QColorDialog,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.events import Event, get_bus
from team.manager import TeamManager, get_team_manager
from team.permissions import Action, Role
from team.presence.follow import get_follow_controller
from team.session import TeamConnectionMode
from ui.common.icons import set_combo_icon, set_icon, set_label_icon
from ui.team.lobby_panel import LobbyDialog

_ROLE_COMBO_ITEMS: tuple[tuple[Role, str, str], ...] = (
    (Role.OWNER, "Owner", "crown"),
    (Role.ADMIN, "Admin", "shield"),
    (Role.DEVELOPER, "Developer", "code"),
    (Role.REVIEWER, "Reviewer", "eye"),
    (Role.VIEWER, "Viewer", "user"),
)


class TeamMembersPanel(QWidget):
    """Dockable/integrated sidebar showing connected LAN team members, color, and Follow."""

    host_join_requested = Signal()
    _bus_refresh_signal = Signal()

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        manager: Optional[TeamManager] = None,
    ) -> None:
        super().__init__(parent)
        self._manager = manager or get_team_manager()
        self._follow = get_follow_controller()
        self._updating_controls = False
        self._build_ui()

        self._bus_refresh_signal.connect(self.refresh, Qt.ConnectionType.QueuedConnection)
        get_bus().subscribe("team.state_changed", self._on_team_event)
        get_bus().subscribe("team.lobby.updated", self._on_team_event)
        get_bus().subscribe("team.member.joined", self._on_team_event)
        get_bus().subscribe("team.member.left", self._on_team_event)
        get_bus().subscribe("team.member.color_changed", self._on_team_event)
        get_bus().subscribe("team.member.role_changed", self._on_team_event)
        get_bus().subscribe("team.member.muted", self._on_team_event)
        get_bus().subscribe("team.member.watch_changed", self._on_team_event)
        get_bus().subscribe("team.member.kicked", self._on_team_event)
        get_bus().subscribe("team.member.banned", self._on_team_event)
        get_bus().subscribe("team.presence.updated", self._on_team_event)
        get_bus().subscribe("team.follow.changed", self._on_team_event)
        self.refresh()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        header = QHBoxLayout()
        title_icon = QLabel()
        set_label_icon(title_icon, "users", "teal", 17)
        header.addWidget(title_icon)
        title = QLabel("Team Members")
        title.setStyleSheet("font-weight: bold; font-size: 13px; color: #cad3f5;")
        header.addWidget(title)
        header.addStretch()

        self.lobby_btn = QPushButton("Lobby")
        set_icon(self.lobby_btn, "user-clock", "warn", 13)
        self.lobby_btn.setToolTip(
            "Open the Waiting Room to approve or deny pending join requests"
        )
        self.lobby_btn.clicked.connect(self._on_open_lobby)
        self.lobby_btn.hide()
        header.addWidget(self.lobby_btn)

        self.manage_btn = QPushButton("Host / Join")
        set_icon(self.manage_btn, "server", "accent", 13)
        self.manage_btn.clicked.connect(self.host_join_requested.emit)
        header.addWidget(self.manage_btn)
        layout.addLayout(header)

        self.session_banner = QFrame()
        self.session_banner.setStyleSheet(
            "QFrame { background-color: #181926; border: 1px solid #363a4f; border-radius: 6px; }"
        )
        sb_layout = QVBoxLayout(self.session_banner)
        sb_layout.setContentsMargins(8, 6, 8, 6)
        self.session_label = QLabel("Offline — Not connected to a LAN team")
        self.session_label.setWordWrap(True)
        self.session_label.setStyleSheet("color: #a5adcb; font-size: 11px; border: none;")
        sb_layout.addWidget(self.session_label)
        layout.addWidget(self.session_banner)

        self.members_list = QListWidget()
        self.members_list.itemSelectionChanged.connect(self._on_selection_changed)
        layout.addWidget(self.members_list, stretch=1)

        # Host-only live moderation bar for the selected member
        self.manage_bar = QFrame()
        self.manage_bar.setObjectName("memberManageBar")
        self.manage_bar.setStyleSheet(
            "QFrame#memberManageBar { background-color: #181926; "
            "border: 1px solid #363a4f; border-radius: 6px; }"
        )
        mb_layout = QHBoxLayout(self.manage_bar)
        mb_layout.setContentsMargins(6, 5, 6, 5)
        mb_layout.setSpacing(4)

        manage_icon = QLabel()
        set_label_icon(manage_icon, "user-cog", "accent", 15)
        mb_layout.addWidget(manage_icon)

        self.role_combo = QComboBox()
        self.role_combo.setToolTip("Selected member's role (changes apply live)")
        for idx, (_role, label, icon_name) in enumerate(_ROLE_COMBO_ITEMS):
            self.role_combo.addItem(label, _role.value)
            set_combo_icon(self.role_combo, idx, icon_name, "accent", 13)
        self.role_combo.currentIndexChanged.connect(self._on_role_changed)
        mb_layout.addWidget(self.role_combo, stretch=1)

        self.mute_btn = QPushButton("")
        self.mute_btn.setFixedSize(28, 28)
        set_icon(self.mute_btn, "mic-off", "warn", 14)
        self.mute_btn.setToolTip("Mute selected member (blocks chat)")
        self.mute_btn.clicked.connect(self._on_toggle_mute)
        mb_layout.addWidget(self.mute_btn)

        self.watch_btn = QPushButton("")
        self.watch_btn.setFixedSize(28, 28)
        set_icon(self.watch_btn, "eye", "success", 14)
        self.watch_btn.setToolTip("Allow / block selected member from watching shared screens")
        self.watch_btn.clicked.connect(self._on_toggle_watch)
        mb_layout.addWidget(self.watch_btn)

        self.kick_btn = QPushButton("")
        self.kick_btn.setFixedSize(28, 28)
        self.kick_btn.setObjectName("danger")
        set_icon(self.kick_btn, "user-x", "on-accent", 14)
        self.kick_btn.setToolTip("Kick selected member from the session")
        self.kick_btn.clicked.connect(self._on_kick)
        mb_layout.addWidget(self.kick_btn)

        self.ban_btn = QPushButton("")
        self.ban_btn.setFixedSize(28, 28)
        self.ban_btn.setObjectName("danger")
        set_icon(self.ban_btn, "ban", "on-accent", 14)
        self.ban_btn.setToolTip("Kick and block selected member from rejoining")
        self.ban_btn.clicked.connect(self._on_ban)
        mb_layout.addWidget(self.ban_btn)

        self.manage_bar.hide()
        layout.addWidget(self.manage_bar)

        footer = QHBoxLayout()
        self.color_btn = QPushButton("Color")
        set_icon(self.color_btn, "palette", "pink", 13)
        self.color_btn.clicked.connect(self._on_change_my_color)
        footer.addWidget(self.color_btn)

        self.follow_btn = QPushButton("Follow")
        set_icon(self.follow_btn, "eye", "accent", 13)
        self.follow_btn.setToolTip("Follow selected member's active file and cursor")
        self.follow_btn.clicked.connect(self._on_toggle_follow)
        footer.addWidget(self.follow_btn)

        self.leave_btn = QPushButton("Leave")
        self.leave_btn.setObjectName("danger")
        set_icon(self.leave_btn, "log-out", "on-accent", 13)
        self.leave_btn.clicked.connect(self._on_leave)
        footer.addWidget(self.leave_btn)
        layout.addLayout(footer)

    def _on_team_event(self, _event: Event) -> None:
        self._bus_refresh_signal.emit()

    def _selected_member_id(self) -> str:
        item = self.members_list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""

    def refresh(self) -> None:
        mode = self._manager.state.mode
        sess = self._manager.state.session
        active = self._manager.state.is_active
        hosting = active and mode == TeamConnectionMode.HOSTING

        self.color_btn.setEnabled(active)
        self.leave_btn.setEnabled(active)
        self.manage_bar.setVisible(hosting)
        self.lobby_btn.setVisible(hosting)
        pending_count = len(self._manager.lobby_requests()) if hosting else 0
        self.lobby_btn.setText(f"Lobby ({pending_count})" if pending_count else "Lobby")
        self.lobby_btn.setObjectName("primary" if pending_count else "")
        try:
            self.lobby_btn.style().unpolish(self.lobby_btn)
            self.lobby_btn.style().polish(self.lobby_btn)
        except Exception:  # noqa: BLE001
            pass

        prev_selected_id = self._selected_member_id()
        self.members_list.clear()

        if not active or not sess:
            self.session_label.setText("Offline — Click 'Host / Join' to start a LAN session.")
            self.follow_btn.setEnabled(False)
            self.follow_btn.setText("Follow")
            set_icon(self.follow_btn, "eye", "accent", 13)
            self._update_management_controls()
            return

        role_tag = "Hosting" if mode == TeamConnectionMode.HOSTING else "Connected"
        banner = f"{role_tag}: {sess.session_name}\nEndpoint: {sess.bind_ip}:{sess.port}"
        if hosting:
            banner += (
                f"\nWaiting Room: {pending_count} pending"
                if pending_count
                else "\nWaiting Room: open"
            )
        self.session_label.setText(banner)

        local_id = self._manager.state.local_member_id
        followed_id = self._follow.followed_member_id
        restore_row = -1

        for idx, m in enumerate(self._manager.state.members()):
            you = " (You)" if m.member_id == local_id else ""
            following_tag = " [FOLLOWING]" if m.member_id == followed_id else ""
            dot = "●" if m.activity_status == "editing" else "○"
            file_hint = f" — {m.current_file}" if m.current_file else ""
            muted_tag = " · Muted" if m.muted else ""
            watch_tag = " · Watch blocked" if not m.watch_allowed else ""
            text = (
                f"{dot} {m.display_name}{you}{following_tag} "
                f"[{m.role.value}]{muted_tag}{watch_tag}{file_hint}"
            )
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, m.member_id)
            if m.color:
                item.setForeground(QColor(m.color))
            self.members_list.addItem(item)
            if m.member_id == prev_selected_id:
                restore_row = idx

        if restore_row >= 0:
            self.members_list.setCurrentRow(restore_row)
        self._update_follow_button()
        self._update_management_controls()

    def _on_selection_changed(self) -> None:
        self._update_follow_button()
        self._update_management_controls()

    def _update_management_controls(self) -> None:
        state = self._manager.state
        hosting = state.is_active and state.mode == TeamConnectionMode.HOSTING
        if not hosting:
            self.manage_bar.setVisible(False)
            return
        self.manage_bar.setVisible(True)

        local_id = state.local_member_id
        mid = self._selected_member_id()
        target = state.get_member(mid) if mid else None
        can_manage = self._manager.can_local(Action.MANAGE_MEMBERS)
        valid_target = bool(
            can_manage
            and target is not None
            and mid != local_id
            and target.role != Role.OWNER
        )

        self._updating_controls = True
        try:
            self.role_combo.setEnabled(valid_target)
            if target is not None:
                idx = self.role_combo.findData(target.role.value)
                if idx >= 0:
                    self.role_combo.setCurrentIndex(idx)
            self.role_combo.setToolTip(
                f"Role for {target.display_name} (applies live)"
                if valid_target and target is not None
                else "Select another connected member to change their role"
            )

            self.mute_btn.setEnabled(valid_target)
            self.watch_btn.setEnabled(valid_target)
            self.kick_btn.setEnabled(valid_target)
            self.ban_btn.setEnabled(valid_target)

            watch_allowed = bool(target.watch_allowed) if target is not None else True
            if valid_target and not watch_allowed:
                set_icon(self.watch_btn, "eye-off", "warn", 14)
                self.watch_btn.setToolTip(
                    f"Allow {target.display_name} to watch shared screens and cameras"
                )
            else:
                set_icon(self.watch_btn, "eye", "success", 14)
                self.watch_btn.setToolTip(
                    f"Block {target.display_name} from watching shared screens and cameras"
                    if valid_target and target is not None
                    else "Block selected member from watching shared screens"
                )

            muted = bool(target.muted) if target is not None else False
            if valid_target and muted:
                set_icon(self.mute_btn, "mic", "success", 14)
                self.mute_btn.setToolTip(
                    f"Unmute {target.display_name} (allow chat again)"
                )
            else:
                set_icon(self.mute_btn, "mic-off", "warn", 14)
                self.mute_btn.setToolTip(
                    f"Mute {target.display_name} (blocks chat)"
                    if valid_target and target is not None
                    else "Mute selected member (blocks chat)"
                )
            if valid_target and target is not None:
                self.kick_btn.setToolTip(f"Kick {target.display_name} from the session")
                self.ban_btn.setToolTip(
                    f"Kick and block {target.display_name} from rejoining"
                )
            else:
                self.kick_btn.setToolTip("Kick selected member from the session")
                self.ban_btn.setToolTip("Kick and block selected member from rejoining")
        finally:
            self._updating_controls = False

    def _on_role_changed(self, _index: int) -> None:
        if self._updating_controls:
            return
        mid = self._selected_member_id()
        if not mid:
            return
        raw_role = str(self.role_combo.currentData() or Role.DEVELOPER.value)
        try:
            role = Role(raw_role)
        except ValueError:
            role = Role.DEVELOPER
        ok, reason = self._manager.set_member_role(mid, role)
        if not ok:
            QMessageBox.warning(self, "Role Change Failed", reason or "Could not change role.")
        self.refresh()

    def _on_toggle_mute(self) -> None:
        mid = self._selected_member_id()
        target = self._manager.state.get_member(mid) if mid else None
        if target is None:
            return
        new_muted = not target.muted
        ok, reason = self._manager.set_member_muted(
            mid,
            new_muted,
            reason="Muted by host." if new_muted else "Unmuted by host.",
        )
        if not ok:
            QMessageBox.warning(self, "Mute Failed", reason or "Could not update mute state.")
        self.refresh()

    def _on_toggle_watch(self) -> None:
        mid = self._selected_member_id()
        target = self._manager.state.get_member(mid) if mid else None
        if target is None:
            return
        new_allowed = not bool(target.watch_allowed)
        ok, reason = self._manager.set_member_watch(
            mid,
            new_allowed,
            reason="Watch access enabled by host." if new_allowed else "Watch access blocked by host.",
        )
        if not ok:
            QMessageBox.warning(
                self, "Watch Permission Failed", reason or "Could not update watch permission."
            )
        self.refresh()

    def _on_kick(self) -> None:
        mid = self._selected_member_id()
        target = self._manager.state.get_member(mid) if mid else None
        if target is None:
            return
        answer = QMessageBox.question(
            self,
            "Kick Member",
            f"Remove {target.display_name} from the session?\n"
            "They will be disconnected and may request to join again.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        ok, reason = self._manager.kick_member(mid, "Removed by host.", ban=False)
        if not ok:
            QMessageBox.warning(self, "Kick Failed", reason or "Could not remove member.")
        self.refresh()

    def _on_ban(self) -> None:
        mid = self._selected_member_id()
        target = self._manager.state.get_member(mid) if mid else None
        if target is None:
            return
        answer = QMessageBox.question(
            self,
            "Ban Member",
            f"Remove and block {target.display_name} from rejoining this session?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        ok, reason = self._manager.kick_member(mid, "Blocked by host.", ban=True)
        if not ok:
            QMessageBox.warning(self, "Ban Failed", reason or "Could not block member.")
        self.refresh()

    def _on_open_lobby(self) -> None:
        if self._manager.state.mode != TeamConnectionMode.HOSTING:
            return
        dlg = LobbyDialog(self, manager=self._manager)
        dlg.exec()
        self.refresh()

    def _update_follow_button(self) -> None:
        if self._follow.is_following:
            self.follow_btn.setEnabled(True)
            self.follow_btn.setText("Unfollow")
            set_icon(self.follow_btn, "eye-off", "warn", 13)
            return

        item = self.members_list.currentItem()
        mid = str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""
        local_id = self._manager.state.local_member_id
        self.follow_btn.setText("Follow")
        set_icon(self.follow_btn, "eye", "accent", 13)
        self.follow_btn.setEnabled(bool(mid and mid != local_id))

    def _on_toggle_follow(self) -> None:
        if self._follow.is_following:
            self._follow.unfollow()
            self.refresh()
            return

        item = self.members_list.currentItem()
        if not item:
            return
        mid = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if mid:
            self._follow.follow(mid)
            self.refresh()

    def _on_change_my_color(self) -> None:
        if not self._manager.state.is_active:
            return
        chosen = QColorDialog.getColor(QColor("#8aadf4"), self, "Choose Your Personal Color")
        if chosen.isValid():
            self._manager.set_local_color(chosen.name())
            self.refresh()

    def _on_leave(self) -> None:
        self._follow.unfollow()
        self._manager.shutdown_session()
        self.refresh()
