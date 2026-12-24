"""
Central facade coordinating DevRoom Team (Host/Client lifecycle, discovery,
authentication, permissions, and storage) while keeping local offline IDE features intact.
"""
from __future__ import annotations

import logging
import socket
import uuid
from typing import Callable, Optional

from core.events import get_bus
from team.authentication import AuthManager, InviteTicket
from team.client import TeamClientLink
from team.discovery import (
    DiscoveredHost,
    LanDiscoveryBeacon,
    LanDiscoveryScanner,
    NetworkAdapterInfo,
    list_local_adapters,
)
from team.host import TeamHostServer
from team.permissions import Action, PermissionPolicy, Role
from team.protocol import MessageEnvelope, MessageType, create_message
from team.session import (
    SessionInfo,
    TeamConnectionMode,
    TeamMemberProfile,
    TeamSessionState,
)
from team.storage.db import TeamStorage

logger = logging.getLogger(__name__)


class TeamManager:
    """High-level coordinator for DevRoom Team LAN collaboration."""

    def __init__(self, storage: Optional[TeamStorage] = None) -> None:
        self.storage = storage or TeamStorage()
        self.state = TeamSessionState()
        self.permissions = PermissionPolicy()
        self._auth: Optional[AuthManager] = None
        self._host_server: Optional[TeamHostServer] = None
        self._beacon: Optional[LanDiscoveryBeacon] = None
        self._client_link: Optional[TeamClientLink] = None
        self._message_listeners: list[Callable[[MessageEnvelope], None]] = []

    def add_message_listener(self, fn: Callable[[MessageEnvelope], None]) -> None:
        if fn not in self._message_listeners:
            self._message_listeners.append(fn)

    def remove_message_listener(self, fn: Callable[[MessageEnvelope], None]) -> None:
        if fn in self._message_listeners:
            self._message_listeners.remove(fn)

    def _emit_message(self, env: MessageEnvelope) -> None:
        for fn in list(self._message_listeners):
            try:
                fn(env)
            except Exception:  # noqa: BLE001
                logger.exception("Team message listener failed")

        get_bus().publish(
            f"team.{env.msg_type}",
            {"envelope": env.to_dict()},
            source="team.manager",
        )

    def _emit_state_changed(self, mode: TeamConnectionMode, detail: str = "") -> None:
        get_bus().publish(
            "team.state_changed",
            {"mode": mode.value, "detail": detail},
            source="team.manager",
        )

    # ── Network inspection & LAN discovery ───────────────────────────────
    def get_network_adapters(self) -> list[NetworkAdapterInfo]:
        return list_local_adapters()

    def discover_lan_hosts(self, timeout_sec: float = 1.5) -> list[DiscoveredHost]:
        return LanDiscoveryScanner().scan(timeout_sec=timeout_sec)

    # ── Host lifecycle ───────────────────────────────────────────────────
    def start_hosting(
        self,
        *,
        session_name: str,
        display_name: str,
        bind_ip: str = "0.0.0.0",
        port: int = 45821,
        password: str = "",
        member_color: str = "",
        enable_beacon: bool = True,
        require_approval: bool = False,
    ) -> SessionInfo:
        self.shutdown_session()

        session_id = str(uuid.uuid4())
        host_id = f"member-{uuid.uuid4().hex[:8]}"

        self._auth = AuthManager(session_password=password)
        self.permissions = PermissionPolicy()
        self.permissions.set_member_role(host_id, Role.OWNER)
        token = self._auth.issue_token(host_id)

        host_profile = TeamMemberProfile(
            member_id=host_id,
            display_name=display_name.strip() or socket.gethostname(),
            role=Role.OWNER,
            color=member_color.strip(),
            online=True,
        )
        session = SessionInfo(
            session_id=session_id,
            session_name=session_name.strip() or "DevRoom LAN Session",
            host_id=host_id,
            bind_ip=bind_ip.strip() or "0.0.0.0",
            port=int(port),
            requires_password=bool(password),
        )

        self.state.start(
            mode=TeamConnectionMode.HOSTING,
            session=session,
            local_member=host_profile,
            token=token,
        )

        self._host_server = TeamHostServer(
            session=session,
            host_member=host_profile,
            state=self.state,
            auth=self._auth,
            permissions=self.permissions,
            storage=self.storage,
            on_message=self._emit_message,
            on_roster_changed=lambda: self._emit_state_changed(
                TeamConnectionMode.HOSTING, "Roster updated"
            ),
            require_approval=require_approval,
            on_lobby_changed=self._on_lobby_changed,
        )
        actual_port = self._host_server.start()
        session.port = actual_port

        self.storage.save_session(
            session.session_id,
            session.session_name,
            host_id,
            metadata={"bind_ip": session.bind_ip, "port": actual_port},
        )
        self.storage.upsert_member(
            host_id,
            host_profile.display_name,
            role=Role.OWNER,
            color=host_profile.color,
        )
        self.storage.add_audit_log(
            host_id,
            "session.hosted",
            detail=f"Hosted '{session.session_name}' on {session.bind_ip}:{actual_port}",
            session_id=session.session_id,
        )

        if enable_beacon:
            advertise_ip = (
                bind_ip
                if bind_ip not in ("0.0.0.0", "")
                else next((a.ip for a in list_local_adapters() if not a.is_loopback), "127.0.0.1")
            )
            self._beacon = LanDiscoveryBeacon(
                get_announcement=lambda: {
                    "session_id": session.session_id,
                    "session_name": session.session_name,
                    "host_name": host_profile.display_name,
                    "ip": advertise_ip,
                    "port": actual_port,
                    "requires_password": session.requires_password,
                    "member_count": len(self.state.members()),
                }
            )
            self._beacon.start()

        self._emit_state_changed(
            TeamConnectionMode.HOSTING,
            f"Hosting on {session.bind_ip}:{actual_port}",
        )
        return session

    def create_invitation(self, ttl_seconds: int = 3600, max_uses: int = 0) -> Optional[InviteTicket]:
        if not self._auth or self.state.mode != TeamConnectionMode.HOSTING:
            return None
        ticket = self._auth.create_invite(ttl_seconds=ttl_seconds, max_uses=max_uses)
        if self.state.session:
            self.storage.add_audit_log(
                self.state.local_member_id,
                "invite.created",
                detail=f"Invite {ticket.code} created (ttl={ttl_seconds}s)",
                session_id=self.state.session.session_id,
            )
        return ticket

    # ── Lobby (waiting room) ─────────────────────────────────────────────
    def _on_lobby_changed(self) -> None:
        get_bus().publish(
            "team.lobby.updated",
            {"requests": self.lobby_requests()},
            source="team.manager",
        )

    @property
    def require_approval(self) -> bool:
        if self.state.mode != TeamConnectionMode.HOSTING or not self._host_server:
            return False
        return bool(self._host_server.require_approval)

    def lobby_requests(self) -> list[dict]:
        if self.state.mode != TeamConnectionMode.HOSTING or not self._host_server:
            return []
        return self._host_server.pending_requests()

    def set_require_approval(self, enabled: bool) -> bool:
        if self.state.mode != TeamConnectionMode.HOSTING or not self._host_server:
            return False
        if not self.can_local(Action.MANAGE_SETTINGS):
            return False
        self._host_server.set_require_approval(bool(enabled))
        if self.state.session:
            self.storage.add_audit_log(
                self.state.local_member_id,
                "lobby.policy_changed",
                detail=f"Require host approval: {'on' if enabled else 'off'}",
                session_id=self.state.session.session_id,
            )
        self._emit_state_changed(TeamConnectionMode.HOSTING, "Waiting room policy updated")
        return True

    def approve_join_request(self, request_id: str, role: Role | str = Role.DEVELOPER) -> bool:
        if self.state.mode != TeamConnectionMode.HOSTING or not self._host_server:
            return False
        if not self.can_local(Action.MANAGE_MEMBERS):
            return False
        ok = self._host_server.approve_pending(request_id, role)
        if ok:
            self._emit_state_changed(TeamConnectionMode.HOSTING, "Join request approved")
        return ok

    def deny_join_request(self, request_id: str, reason: str = "") -> bool:
        if self.state.mode != TeamConnectionMode.HOSTING or not self._host_server:
            return False
        if not self.can_local(Action.MANAGE_MEMBERS):
            return False
        return self._host_server.deny_pending(
            request_id, reason or "Host declined the join request."
        )

    # ── Live member moderation (host side) ──────────────────────────────
    def _can_manage_member(self, member_id: str) -> tuple[bool, str]:
        if self.state.mode != TeamConnectionMode.HOSTING or not self._host_server:
            return False, "Member management is only available while hosting."
        if not self.can_local(Action.MANAGE_MEMBERS):
            return False, "Your role does not allow managing members."
        if member_id == self.state.local_member_id:
            return False, "You cannot manage your own host membership."
        target = self.state.get_member(member_id)
        if target is not None and target.role == Role.OWNER:
            return False, "The host cannot be managed."
        return True, ""

    def set_member_role(self, member_id: str, role: Role | str) -> tuple[bool, str]:
        allowed, error = self._can_manage_member(member_id)
        if not allowed:
            return False, error
        return self._host_server.set_member_role(member_id, role)

    def set_member_muted(
        self, member_id: str, muted: bool, reason: str = ""
    ) -> tuple[bool, str]:
        allowed, error = self._can_manage_member(member_id)
        if not allowed:
            return False, error
        return self._host_server.set_member_muted(member_id, muted, reason)

    def set_member_watch(
        self, member_id: str, allowed: bool, reason: str = ""
    ) -> tuple[bool, str]:
        allowed_ok, error = self._can_manage_member(member_id)
        if not allowed_ok:
            return False, error
        return self._host_server.set_member_watch(member_id, allowed, reason)

    def kick_member(
        self, member_id: str, reason: str = "", *, ban: bool = False
    ) -> tuple[bool, str]:
        allowed, error = self._can_manage_member(member_id)
        if not allowed:
            return False, error
        return self._host_server.kick_member(member_id, reason, ban=ban)

    # ── Client lifecycle ─────────────────────────────────────────────────
    def join_session(
        self,
        *,
        host_ip: str,
        port: int,
        display_name: str,
        password: str = "",
        invite_code: str = "",
        member_color: str = "",
        auto_reconnect: bool = True,
        approval_timeout_sec: float = 120.0,
        on_approval_pending: Optional[Callable[[str], None]] = None,
    ) -> SessionInfo:
        self.shutdown_session()

        member_id = f"member-{uuid.uuid4().hex[:8]}"
        self._client_link = TeamClientLink(
            state=self.state,
            on_message=self._emit_message,
            on_state_changed=self._emit_state_changed,
            on_approval_pending=on_approval_pending,
        )
        session = self._client_link.connect(
            host_ip=host_ip,
            port=port,
            member_id=member_id,
            display_name=display_name,
            color=member_color,
            password=password,
            invite_code=invite_code,
            auto_reconnect=auto_reconnect,
            approval_timeout_sec=approval_timeout_sec,
        )
        self.storage.save_session(
            session.session_id,
            session.session_name,
            session.host_id,
            metadata={"host_ip": host_ip, "port": port},
        )
        return session

    def send_message(self, env: MessageEnvelope) -> bool:
        """Send an envelope either as Host broadcast or Client uplink."""
        mode = self.state.mode
        if mode == TeamConnectionMode.HOSTING and self._host_server:
            env.session_id = self.state.session.session_id if self.state.session else env.session_id
            self._host_server.broadcast(env)
            self._emit_message(env)
            return True
        if mode == TeamConnectionMode.CLIENT and self._client_link:
            return self._client_link.send(env)
        return False

    def set_local_color(self, color: str) -> None:
        mid = self.state.local_member_id
        prof = self.state.get_member(mid)
        if not prof:
            return
        updated = TeamMemberProfile.from_dict({**prof.to_dict(), "color": color})
        self.state.upsert_member(updated)
        self.storage.upsert_member(mid, prof.display_name, role=prof.role, color=color)
        notice = create_message(
            MessageType.MEMBER_COLOR_CHANGED,
            mid,
            {"member_id": mid, "color": color},
        )
        self.send_message(notice)

    def can_local(self, action: Action) -> bool:
        if not self.state.is_active:
            return True  # Local single-user IDE has full local control
        if self.state.mode == TeamConnectionMode.HOSTING:
            return self.permissions.can(self.state.local_member_id, action)
        prof = self.state.get_member(self.state.local_member_id)
        if not prof:
            return False
        temp = PermissionPolicy()
        temp.set_member_role(prof.member_id, prof.role)
        return temp.can(prof.member_id, action)

    def shutdown_session(self) -> None:
        if self._beacon:
            self._beacon.stop()
            self._beacon = None
        if self._host_server:
            self._host_server.stop()
            self._host_server = None
        if self._client_link:
            self._client_link.disconnect(notify_server=True)
            self._client_link = None
        if self.state.session:
            self.storage.close_session(self.state.session.session_id)
        self._auth = None
        self.state.reset()
        self._emit_state_changed(TeamConnectionMode.OFFLINE, "Session ended.")


_team_manager: Optional[TeamManager] = None


def get_team_manager() -> TeamManager:
    global _team_manager
    if _team_manager is None:
        _team_manager = TeamManager()
    return _team_manager
