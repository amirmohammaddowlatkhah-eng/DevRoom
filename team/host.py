"""
LAN Host TCP Server for DevRoom Team.
Uses newline-delimited JSON frames over TCP sockets so no external dependencies
are required and large payloads/heartbeats remain isolated per client thread.
"""
from __future__ import annotations

import logging
import socket
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Callable, Optional

from team.authentication import AuthManager
from team.permissions import Action, PermissionPolicy, Role
from team.protocol import (
    DEFAULT_MAX_PAYLOAD_BYTES,
    MAX_AUDIO_FRAME_B64,
    MAX_VIDEO_FRAME_B64,
    MessageEnvelope,
    MessageType,
    ProtocolError,
    create_message,
    parse_message,
)
from team.session import SessionInfo, TeamMemberProfile, TeamSessionState
from team.storage.db import TeamStorage

logger = logging.getLogger(__name__)

MessageCallback = Callable[[MessageEnvelope], None]

PENDING_JOIN_TTL_SEC = 120.0


@dataclass
class _PendingJoin:
    request_id: str
    conn: "_ClientConn"
    member_id: str
    display_name: str
    color: str
    addr: tuple[str, int]
    requested_at: float


class _ClientConn:
    def __init__(self, sock: socket.socket, addr: tuple[str, int]) -> None:
        self.sock = sock
        self.addr = addr
        self.member_id: str = ""
        self.pending_request_id: str = ""
        self.send_lock = threading.Lock()
        self.last_seen = time.time()

    def send_envelope(self, env: MessageEnvelope) -> bool:
        try:
            wire = (env.to_json() + "\n").encode("utf-8")
            with self.send_lock:
                self.sock.sendall(wire)
            return True
        except OSError:
            return False

    def close(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class TeamHostServer:
    """Threaded LAN Host server coordinating authentication, roster, and message routing."""

    def __init__(
        self,
        *,
        session: SessionInfo,
        host_member: TeamMemberProfile,
        state: TeamSessionState,
        auth: AuthManager,
        permissions: PermissionPolicy,
        storage: TeamStorage,
        on_message: Optional[MessageCallback] = None,
        on_roster_changed: Optional[Callable[[], None]] = None,
        require_approval: bool = False,
        on_lobby_changed: Optional[Callable[[], None]] = None,
    ) -> None:
        self._session = session
        self._host_member = host_member
        self._state = state
        self._auth = auth
        self._permissions = permissions
        self._storage = storage
        self._on_message = on_message or (lambda env: None)
        self._on_roster_changed = on_roster_changed or (lambda: None)
        self._on_lobby_changed = on_lobby_changed or (lambda: None)
        self._require_approval = bool(require_approval)

        self._server_sock: Optional[socket.socket] = None
        self._running = threading.Event()
        self._accept_thread: Optional[threading.Thread] = None
        self._clients_lock = threading.RLock()
        self._clients: dict[str, _ClientConn] = {}
        self._pending_lock = threading.RLock()
        self._pending: dict[str, _PendingJoin] = {}
        self._transfers_lock = threading.RLock()
        self._authorized_transfers: dict[str, str] = {}

    @property
    def require_approval(self) -> bool:
        return self._require_approval

    @property
    def is_running(self) -> bool:
        return self._running.is_set()

    @property
    def bound_port(self) -> int:
        if self._server_sock:
            try:
                return int(self._server_sock.getsockname()[1])
            except OSError:
                pass
        return self._session.port

    def start(self) -> int:
        if self._running.is_set():
            return self.bound_port

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self._session.bind_ip, self._session.port))
        sock.listen(32)
        sock.settimeout(0.5)

        self._server_sock = sock
        self._session.port = self.bound_port
        self._running.set()

        self._accept_thread = threading.Thread(
            target=self._accept_loop,
            name="DevRoom-Team-HostAccept",
            daemon=True,
        )
        self._accept_thread.start()
        logger.info(
            "TeamHostServer listening on %s:%s (session=%s)",
            self._session.bind_ip,
            self._session.port,
            self._session.session_id,
        )
        return self._session.port

    def stop(self) -> None:
        if not self._running.is_set():
            return
        self._running.clear()

        with self._pending_lock:
            pending_ids = list(self._pending.keys())
        for rid in pending_ids:
            self.deny_pending(rid, "Host ended the team session.")

        close_msg = create_message(
            MessageType.SESSION_CLOSED,
            self._host_member.member_id,
            {"reason": "Host closed the team session."},
            session_id=self._session.session_id,
        )
        self.broadcast(close_msg)

        with self._clients_lock:
            conns = list(self._clients.values())
            self._clients.clear()
        for c in conns:
            c.close()
        with self._transfers_lock:
            self._authorized_transfers.clear()

        if self._server_sock:
            try:
                self._server_sock.close()
            except OSError:
                pass
            self._server_sock = None

        if self._accept_thread:
            self._accept_thread.join(timeout=1.5)
            self._accept_thread = None

        logger.info("TeamHostServer stopped.")

    def broadcast(self, env: MessageEnvelope, *, exclude_member_id: str = "") -> None:
        with self._clients_lock:
            targets = [
                c for mid, c in self._clients.items()
                if mid and mid != exclude_member_id
            ]
        for conn in targets:
            conn.send_envelope(env)

    def send_to(self, member_id: str, env: MessageEnvelope) -> bool:
        with self._clients_lock:
            conn = self._clients.get(member_id)
        if not conn:
            return False
        return conn.send_envelope(env)

    def _accept_loop(self) -> None:
        assert self._server_sock is not None
        while self._running.is_set():
            try:
                client_sock, addr = self._server_sock.accept()
            except socket.timeout:
                self._sweep_expired_pending()
                continue
            except OSError:
                break

            client_sock.settimeout(1.0)
            try:
                # Real-time voice/video frames are tiny and latency-sensitive.
                client_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            conn = _ClientConn(client_sock, addr)
            t = threading.Thread(
                target=self._client_loop,
                args=(conn,),
                name=f"DevRoom-Team-Client-{addr[0]}:{addr[1]}",
                daemon=True,
            )
            t.start()

    def _client_loop(self, conn: _ClientConn) -> None:
        buf = bytearray()
        try:
            while self._running.is_set():
                try:
                    chunk = conn.sock.recv(65536)
                except socket.timeout:
                    continue
                except OSError:
                    break

                if not chunk:
                    break

                buf.extend(chunk)
                if len(buf) > DEFAULT_MAX_PAYLOAD_BYTES * 2:
                    logger.warning("Disconnecting %s due to oversized buffer", conn.addr)
                    break

                while b"\n" in buf:
                    raw_line, _, rest = buf.partition(b"\n")
                    buf = bytearray(rest)
                    if not raw_line.strip():
                        continue
                    if not self._handle_raw_line(conn, bytes(raw_line)):
                        return
        finally:
            self._handle_disconnect(conn)

    def _handle_raw_line(self, conn: _ClientConn, raw_line: bytes) -> bool:
        try:
            env = parse_message(raw_line)
        except ProtocolError as exc:
            err = create_message(
                MessageType.ERROR,
                self._host_member.member_id,
                {"error": str(exc)},
                session_id=self._session.session_id,
            )
            conn.send_envelope(err)
            return False

        conn.last_seen = time.time()

        if env.msg_type == MessageType.AUTH_REQUEST.value:
            if conn.member_id or conn.pending_request_id:
                return False
            return self._process_auth(conn, env)

        # All non-auth messages require an authenticated connection and valid token
        if not conn.member_id or env.sender_id != conn.member_id:
            return False
        if not self._auth.validate_token(conn.member_id, env.token):
            err = create_message(
                MessageType.ERROR,
                self._host_member.member_id,
                {"error": "Invalid or expired session token.", "code": "auth"},
                session_id=self._session.session_id,
            )
            conn.send_envelope(err)
            return False

        if env.msg_type == MessageType.HEARTBEAT.value:
            ack = create_message(
                MessageType.HEARTBEAT,
                self._host_member.member_id,
                {"server_time": time.time()},
                session_id=self._session.session_id,
            )
            conn.send_envelope(ack)
            return True

        if env.msg_type == MessageType.DISCONNECT.value:
            return False

        allowed, code, reason = self._authorize_message(conn, env)
        if not allowed:
            err = create_message(
                MessageType.ERROR,
                self._host_member.member_id,
                {
                    "error": reason,
                    "code": code,
                    "msg_type": env.msg_type,
                },
                session_id=self._session.session_id,
            )
            conn.send_envelope(err)
            self._audit(
                conn.member_id,
                "permission.denied",
                f"{env.msg_type} denied: {reason}",
            )
            return True

        # Dispatch to manager and relay to other authenticated peers
        try:
            self._on_message(env)
        except Exception:  # noqa: BLE001
            logger.exception("Host message handler error")

        self._relay(env, exclude_member_id=conn.member_id)
        return True

    def _relay(self, env: MessageEnvelope, *, exclude_member_id: str = "") -> None:
        """Relay an accepted message to peers, honoring per-member watch access.

        Audio is relayed to everyone (microphones are moderated separately via
        host mute); camera/screen video frames are only delivered to members
        whose host-controlled ``watch_allowed`` flag is enabled.
        """
        if env.msg_type != MessageType.VOICE_VIDEO.value:
            self.broadcast(env, exclude_member_id=exclude_member_id)
            return
        with self._clients_lock:
            targets = [
                (mid, c) for mid, c in self._clients.items()
                if mid and mid != exclude_member_id
            ]
        for mid, conn in targets:
            prof = self._state.get_member(mid)
            if prof is not None and not prof.watch_allowed:
                continue
            conn.send_envelope(env)

    def _audit(self, actor_id: str, event_type: str, detail: str = "") -> None:
        try:
            self._storage.add_audit_log(
                actor_id,
                event_type,
                detail=detail,
                session_id=self._session.session_id,
            )
        except Exception:  # noqa: BLE001
            logger.exception("Failed to write team audit log")

    def _authorize_message(self, conn: _ClientConn, env: MessageEnvelope) -> tuple[bool, str, str]:
        member_id = conn.member_id
        profile = self._state.get_member(member_id)
        if profile is None:
            return False, "not_member", "You are no longer a member of this session."

        mt = env.msg_type
        if mt == MessageType.CHAT_MESSAGE.value:
            if not self._permissions.can(member_id, Action.SEND_CHAT):
                return False, "permission_denied", "Your role does not allow sending chat messages."
            if profile.muted:
                return False, "muted", "You are muted by the host."
            return True, "", ""
        if mt == MessageType.SESSION_SHARE.value:
            if not self._permissions.can(member_id, Action.SEND_CHAT):
                return False, "permission_denied", "Your role does not allow sharing chats."
            if profile.muted:
                return False, "muted", "You are muted by the host."
            payload = env.payload if isinstance(env.payload, dict) else {}
            action = str(payload.get("action") or "share")
            if action not in ("share", "unshare"):
                return False, "protocol", "Unknown chat share action."
            return True, "", ""

        if mt == MessageType.DOC_SYNC.value:
            if not self._permissions.can(member_id, Action.EDIT_FILE):
                return False, "permission_denied", "Your role does not allow editing files."
            return True, "", ""

        if mt == MessageType.PRESENCE_UPDATE.value:
            if not self._permissions.can(member_id, Action.VIEW_FILE):
                return False, "permission_denied", "Your role does not allow sharing presence."
            return True, "", ""

        if mt in (
            MessageType.FILE_TRANSFER_META.value,
            MessageType.FILE_TRANSFER_CHUNK.value,
            MessageType.FILE_TRANSFER_COMPLETE.value,
        ):
            if not self._permissions.can(member_id, Action.SEND_FILE):
                return False, "permission_denied", "Your role does not allow sending files."
            payload = env.payload or {}
            tid = str(payload.get("transfer_id") or "")
            if mt == MessageType.FILE_TRANSFER_META.value:
                mode = str(payload.get("mode") or "copy")
                if mode == "workspace" and not self._permissions.can(
                    member_id, Action.MANAGE_WORKSPACE
                ):
                    return False, "permission_denied", "Your role does not allow workspace transfers."
                if tid:
                    with self._transfers_lock:
                        self._authorized_transfers[tid] = member_id
                return True, "", ""

            if not tid:
                return False, "transfer", "Missing transfer identifier."
            with self._transfers_lock:
                owner = self._authorized_transfers.get(tid)
            if owner != member_id:
                return False, "transfer", "Unknown or unauthorized file transfer."
            if mt == MessageType.FILE_TRANSFER_COMPLETE.value:
                with self._transfers_lock:
                    self._authorized_transfers.pop(tid, None)
            return True, "", ""

        if mt == MessageType.VOICE_ROOM.value:
            if not self._permissions.can(member_id, Action.JOIN_VOICE):
                return False, "permission_denied", "Your role does not allow joining voice rooms."
            payload = env.payload if isinstance(env.payload, dict) else {}
            action = str(payload.get("action") or "")
            if action not in ("join", "leave", "state", "sync"):
                return False, "media", "Unknown voice room action."
            if len(str(payload.get("room_id") or "")) > 64:
                return False, "media", "Voice room identifier is too long."
            return True, "", ""

        if mt in (MessageType.VOICE_AUDIO.value, MessageType.VOICE_VIDEO.value):
            if profile.muted:
                return False, "muted", "You are muted by the host."
            payload = env.payload if isinstance(env.payload, dict) else {}
            data_b64 = payload.get("data_b64")
            if mt == MessageType.VOICE_AUDIO.value:
                if not self._permissions.can(member_id, Action.SEND_VOICE):
                    return False, "permission_denied", "Your role does not allow sending voice."
                if not isinstance(data_b64, str) or not data_b64 or len(data_b64) > MAX_AUDIO_FRAME_B64:
                    return False, "media", "Malformed or oversized audio frame."
                return True, "", ""
            stream = str(payload.get("stream") or "")
            if stream == "screen":
                if not self._permissions.can(member_id, Action.SHARE_SCREEN):
                    return False, "permission_denied", "Your role does not allow screen sharing."
            elif stream == "camera":
                if not self._permissions.can(member_id, Action.SEND_VIDEO):
                    return False, "permission_denied", "Your role does not allow sharing camera video."
            else:
                return False, "media", "Unknown video stream type."
            if not isinstance(data_b64, str) or not data_b64 or len(data_b64) > MAX_VIDEO_FRAME_B64:
                return False, "media", "Malformed or oversized video frame."
            return True, "", ""

        if mt == MessageType.MEMBER_COLOR_CHANGED.value:
            # Clients may only change their own color; normalize payload to sender.
            payload = env.payload if isinstance(env.payload, dict) else {}
            payload = dict(payload)
            payload["member_id"] = member_id
            env.payload = payload
            return True, "", ""

        if mt in (
            MessageType.MEMBER_JOINED.value,
            MessageType.MEMBER_LEFT.value,
            MessageType.MEMBER_ROLE_CHANGED.value,
            MessageType.MEMBER_MUTED.value,
            MessageType.MEMBER_WATCH_CHANGED.value,
            MessageType.MEMBER_KICKED.value,
            MessageType.MEMBER_BANNED.value,
            MessageType.PROJECT_SHARE.value,
            MessageType.AI_SHARE.value,
            MessageType.AUTH_RESPONSE.value,
            MessageType.SESSION_CLOSED.value,
            MessageType.ERROR.value,
        ):
            return False, "host_only", "Only the host can perform member management actions."

        if mt == MessageType.PROJECT_REQUEST.value:
            return True, "", ""

        return True, "", ""

    def _process_auth(self, conn: _ClientConn, env: MessageEnvelope) -> bool:
        payload = env.payload
        member_id = env.sender_id
        display_name = str(payload.get("display_name") or member_id).strip()[:48]
        color = str(payload.get("color") or "").strip()[:16]
        password = str(payload.get("password") or "")
        invite_code = str(payload.get("invite_code") or "")

        if self._auth.is_banned(
            member_id=member_id,
            display_name=display_name,
            ip=conn.addr[0],
        ):
            resp = create_message(
                MessageType.AUTH_RESPONSE,
                self._host_member.member_id,
                {
                    "ok": False,
                    "pending": False,
                    "code": "banned",
                    "reason": "You have been blocked from this session.",
                },
                session_id=self._session.session_id,
            )
            conn.send_envelope(resp)
            self._audit(
                member_id,
                "auth.rejected",
                f"{display_name} from {conn.addr[0]}: blocked by host",
            )
            return False

        ok, reason = self._auth.authenticate_join(password=password, invite_code=invite_code)
        if not ok:
            resp = create_message(
                MessageType.AUTH_RESPONSE,
                self._host_member.member_id,
                {"ok": False, "pending": False, "reason": reason},
                session_id=self._session.session_id,
            )
            conn.send_envelope(resp)
            self._audit(
                member_id,
                "auth.rejected",
                f"{display_name} from {conn.addr[0]}: {reason}",
            )
            return False

        if self._require_approval:
            request_id = uuid.uuid4().hex[:12]
            pending = _PendingJoin(
                request_id=request_id,
                conn=conn,
                member_id=member_id,
                display_name=display_name,
                color=color,
                addr=conn.addr,
                requested_at=time.time(),
            )
            with self._pending_lock:
                self._pending[request_id] = pending
            conn.pending_request_id = request_id
            resp = create_message(
                MessageType.AUTH_RESPONSE,
                self._host_member.member_id,
                {
                    "ok": False,
                    "pending": True,
                    "request_id": request_id,
                    "reason": "Waiting for host approval.",
                },
                session_id=self._session.session_id,
            )
            conn.send_envelope(resp)
            self._audit(
                member_id,
                "lobby.waiting",
                f"{display_name} from {conn.addr[0]} is waiting for approval",
            )
            self._notify_lobby_changed()
            return True

        role = self._permissions.get_role(member_id) or Role.DEVELOPER
        self._grant_membership(
            conn,
            member_id=member_id,
            display_name=display_name,
            color=color,
            role=role,
            reason=reason,
        )
        self._audit(
            member_id,
            "member.joined",
            f"{display_name} ({role.value}) joined from {conn.addr[0]}",
        )
        return True

    def _grant_membership(
        self,
        conn: _ClientConn,
        *,
        member_id: str,
        display_name: str,
        color: str,
        role: Role,
        reason: str,
    ) -> TeamMemberProfile:
        token = self._auth.issue_token(member_id)
        self._permissions.set_member_role(member_id, role)
        profile = TeamMemberProfile(
            member_id=member_id,
            display_name=display_name,
            role=role,
            color=color,
            online=True,
        )
        self._state.upsert_member(profile)
        try:
            self._storage.upsert_member(member_id, display_name, role=role, color=color)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to persist team member")

        with self._clients_lock:
            old = self._clients.get(member_id)
            if old and old is not conn:
                old.member_id = ""
                old.close()
            conn.member_id = member_id
            conn.pending_request_id = ""
            self._clients[member_id] = conn

        resp = create_message(
            MessageType.AUTH_RESPONSE,
            self._host_member.member_id,
            {
                "ok": True,
                "pending": False,
                "reason": reason,
                "token": token,
                "session": {
                    "session_id": self._session.session_id,
                    "session_name": self._session.session_name,
                    "host_id": self._session.host_id,
                },
                "members": [m.to_dict() for m in self._state.members()],
            },
            session_id=self._session.session_id,
            token=token,
        )
        conn.send_envelope(resp)

        joined_notice = create_message(
            MessageType.MEMBER_JOINED,
            self._host_member.member_id,
            {"member": profile.to_dict()},
            session_id=self._session.session_id,
        )
        self.broadcast(joined_notice, exclude_member_id=member_id)
        self._on_roster_changed()
        return profile

    # ── Lobby (pending join approval) ──────────────────────────────────
    def _notify_lobby_changed(self) -> None:
        try:
            self._on_lobby_changed()
        except Exception:  # noqa: BLE001
            logger.exception("Lobby change callback failed")

    def pending_requests(self) -> list[dict]:
        with self._pending_lock:
            pending = list(self._pending.values())
        pending.sort(key=lambda item: item.requested_at)
        return [
            {
                "request_id": item.request_id,
                "member_id": item.member_id,
                "display_name": item.display_name,
                "color": item.color,
                "address": f"{item.addr[0]}:{item.addr[1]}",
                "ip": item.addr[0],
                "requested_at": item.requested_at,
            }
            for item in pending
        ]

    def set_require_approval(self, enabled: bool) -> None:
        new_value = bool(enabled)
        if new_value == self._require_approval:
            return
        self._require_approval = new_value
        if not new_value:
            with self._pending_lock:
                pending_ids = list(self._pending.keys())
            for request_id in pending_ids:
                self.approve_pending(request_id, Role.DEVELOPER)
        self._notify_lobby_changed()

    def approve_pending(self, request_id: str, role: Role | str = Role.DEVELOPER) -> bool:
        with self._pending_lock:
            pending = self._pending.pop(request_id, None)
        if pending is None:
            return False

        if not self._running.is_set():
            self._send_pending_denial(pending, "The host is no longer accepting members.")
            self._notify_lobby_changed()
            return False

        if self._auth.is_banned(
            member_id=pending.member_id,
            display_name=pending.display_name,
            ip=pending.addr[0],
        ):
            self._send_pending_denial(pending, "You have been blocked from this session.")
            self._audit(
                pending.member_id,
                "lobby.denied",
                f"{pending.display_name} from {pending.addr[0]} is blocked",
            )
            self._notify_lobby_changed()
            return False

        try:
            accepted_role = role if isinstance(role, Role) else Role(str(role).lower())
        except ValueError:
            accepted_role = Role.DEVELOPER
        if accepted_role == Role.OWNER:
            accepted_role = Role.DEVELOPER

        self._grant_membership(
            pending.conn,
            member_id=pending.member_id,
            display_name=pending.display_name,
            color=pending.color,
            role=accepted_role,
            reason="Approved by host.",
        )
        self._audit(
            self._host_member.member_id,
            "lobby.approved",
            f"{pending.display_name} approved as {accepted_role.value} by host",
        )
        self._audit(
            pending.member_id,
            "member.joined",
            f"{pending.display_name} ({accepted_role.value}) joined from {pending.addr[0]}",
        )
        self._notify_lobby_changed()
        return True

    def deny_pending(self, request_id: str, reason: str = "Host declined the join request.") -> bool:
        with self._pending_lock:
            pending = self._pending.pop(request_id, None)
        if pending is None:
            return False

        self._send_pending_denial(pending, reason)
        self._audit(
            self._host_member.member_id,
            "lobby.denied",
            f"{pending.display_name} from {pending.addr[0]}: {reason}",
        )
        self._notify_lobby_changed()
        return True

    def _send_pending_denial(self, pending: _PendingJoin, reason: str) -> None:
        resp = create_message(
            MessageType.AUTH_RESPONSE,
            self._host_member.member_id,
            {
                "ok": False,
                "pending": False,
                "request_id": pending.request_id,
                "code": "denied",
                "reason": reason,
            },
            session_id=self._session.session_id,
        )
        pending.conn.pending_request_id = ""
        pending.conn.send_envelope(resp)
        pending.conn.close()

    def _sweep_expired_pending(self) -> None:
        now = time.time()
        with self._pending_lock:
            expired = [
                item.request_id
                for item in self._pending.values()
                if now - item.requested_at >= PENDING_JOIN_TTL_SEC
            ]
        for request_id in expired:
            self.deny_pending(request_id, "Join request expired. Please try again.")

    def _deny_pending_for_banned(self) -> None:
        with self._pending_lock:
            pending_items = list(self._pending.values())
        for item in pending_items:
            if self._auth.is_banned(
                member_id=item.member_id,
                display_name=item.display_name,
                ip=item.addr[0],
            ):
                self.deny_pending(item.request_id, "You have been blocked from this session.")

    # ── Live member moderation ────────────────────────────────────────
    def set_member_role(self, member_id: str, role: Role | str) -> tuple[bool, str]:
        if not self._running.is_set():
            return False, "No active session."
        if member_id == self._host_member.member_id:
            return False, "The host's role cannot be changed."
        target = self._state.get_member(member_id)
        if target is None:
            return False, "Member is not connected."
        try:
            new_role = role if isinstance(role, Role) else Role(str(role).lower())
        except ValueError:
            return False, "Unknown role."
        if new_role == Role.OWNER:
            return False, "Ownership cannot be assigned this way."
        previous = target.role

        self._permissions.set_member_role(member_id, new_role)
        updated = TeamMemberProfile.from_dict({**target.to_dict(), "role": new_role.value})
        self._state.upsert_member(updated)
        try:
            self._storage.upsert_member(
                member_id,
                updated.display_name,
                role=new_role,
                color=updated.color,
            )
        except Exception:  # noqa: BLE001
            logger.exception("Failed to persist member role")

        env = create_message(
            MessageType.MEMBER_ROLE_CHANGED,
            self._host_member.member_id,
            {
                "member_id": member_id,
                "display_name": updated.display_name,
                "role": new_role.value,
                "previous_role": previous.value,
            },
            session_id=self._session.session_id,
        )
        self.broadcast(env)
        self._on_message(env)
        self._audit(
            self._host_member.member_id,
            "member.role_changed",
            f"{updated.display_name}: {previous.value} -> {new_role.value}",
        )
        self._on_roster_changed()
        return True, ""

    def set_member_muted(
        self,
        member_id: str,
        muted: bool,
        reason: str = "",
    ) -> tuple[bool, str]:
        if not self._running.is_set():
            return False, "No active session."
        if member_id == self._host_member.member_id:
            return False, "The host cannot be muted."
        target = self._state.get_member(member_id)
        if target is None:
            return False, "Member is not connected."

        updated = TeamMemberProfile.from_dict({**target.to_dict(), "muted": bool(muted)})
        self._state.upsert_member(updated)
        env = create_message(
            MessageType.MEMBER_MUTED,
            self._host_member.member_id,
            {
                "member_id": member_id,
                "display_name": updated.display_name,
                "muted": bool(muted),
                "reason": reason,
            },
            session_id=self._session.session_id,
        )
        self.broadcast(env)
        self._on_message(env)
        self._audit(
            self._host_member.member_id,
            "member.muted" if muted else "member.unmuted",
            f"{updated.display_name}" + (f": {reason}" if reason else ""),
        )
        self._on_roster_changed()
        return True, ""

    def set_member_watch(
        self,
        member_id: str,
        allowed: bool,
        reason: str = "",
    ) -> tuple[bool, str]:
        """Allow or block a member from watching camera / screen-share streams."""
        if not self._running.is_set():
            return False, "No active session."
        if member_id == self._host_member.member_id:
            return False, "The host's watch access cannot be changed."
        target = self._state.get_member(member_id)
        if target is None:
            return False, "Member is not connected."

        updated = TeamMemberProfile.from_dict(
            {**target.to_dict(), "watch_allowed": bool(allowed)}
        )
        self._state.upsert_member(updated)
        env = create_message(
            MessageType.MEMBER_WATCH_CHANGED,
            self._host_member.member_id,
            {
                "member_id": member_id,
                "display_name": updated.display_name,
                "watch_allowed": bool(allowed),
                "allowed": bool(allowed),
                "reason": reason,
            },
            session_id=self._session.session_id,
        )
        self.broadcast(env)
        self._on_message(env)
        self._audit(
            self._host_member.member_id,
            "member.watch_allowed" if allowed else "member.watch_blocked",
            f"{updated.display_name}" + (f": {reason}" if reason else ""),
        )
        self._on_roster_changed()
        return True, ""

    def kick_member(
        self,
        member_id: str,
        reason: str = "",
        *,
        ban: bool = False,
    ) -> tuple[bool, str]:
        if not self._running.is_set():
            return False, "No active session."
        if member_id == self._host_member.member_id:
            return False, "The host cannot be removed."

        target = self._state.get_member(member_id)
        with self._clients_lock:
            conn = self._clients.pop(member_id, None)
        if target is None and conn is None:
            return False, "Member is not connected."

        display_name = target.display_name if target is not None else member_id
        if ban:
            self._auth.ban_member(
                member_id=member_id,
                display_name=display_name,
                ip=conn.addr[0] if conn is not None else "",
            )
            self._deny_pending_for_banned()

        self._state.remove_member(member_id)
        self._auth.revoke_member(member_id)
        with self._transfers_lock:
            stale = [
                tid for tid, owner in self._authorized_transfers.items()
                if owner == member_id
            ]
            for tid in stale:
                self._authorized_transfers.pop(tid, None)

        if conn is not None:
            conn.member_id = ""
            conn.pending_request_id = ""

        msg_type = MessageType.MEMBER_BANNED if ban else MessageType.MEMBER_KICKED
        env = create_message(
            msg_type,
            self._host_member.member_id,
            {
                "member_id": member_id,
                "display_name": display_name,
                "reason": reason or ("Removed by host." if not ban else "Blocked by host."),
                "banned": bool(ban),
            },
            session_id=self._session.session_id,
        )
        if conn is not None:
            conn.send_envelope(env)
        self.broadcast(env, exclude_member_id=member_id)
        self._on_message(env)
        self._audit(
            self._host_member.member_id,
            "member.banned" if ban else "member.kicked",
            f"{display_name}" + (f": {reason}" if reason else ""),
        )
        self._on_roster_changed()
        if conn is not None:
            conn.close()
        return True, ""

    def _handle_disconnect(self, conn: _ClientConn) -> None:
        conn.close()
        pending_rid = conn.pending_request_id
        if pending_rid:
            with self._pending_lock:
                removed_pending = self._pending.pop(pending_rid, None)
            conn.pending_request_id = ""
            if removed_pending is not None:
                self._audit(
                    removed_pending.member_id,
                    "lobby.cancelled",
                    f"{removed_pending.display_name} disconnected before approval",
                )
                self._notify_lobby_changed()

        mid = conn.member_id
        if not mid:
            return

        with self._clients_lock:
            if self._clients.get(mid) is not conn:
                return
            del self._clients[mid]

        removed = self._state.remove_member(mid)
        self._auth.revoke_member(mid)
        with self._transfers_lock:
            stale = [
                tid for tid, owner in self._authorized_transfers.items()
                if owner == mid
            ]
            for tid in stale:
                self._authorized_transfers.pop(tid, None)
        if removed:
            self._audit(
                mid,
                "member.left",
                f"{removed.display_name} disconnected",
            )
            left_msg = create_message(
                MessageType.MEMBER_LEFT,
                self._host_member.member_id,
                {"member_id": mid, "display_name": removed.display_name},
                session_id=self._session.session_id,
            )
            self.broadcast(left_msg)
            self._on_roster_changed()
