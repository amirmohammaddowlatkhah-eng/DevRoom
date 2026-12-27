"""
LAN Client TCP Connector for DevRoom Team.
Supports direct IP:Port authentication, heartbeats, incoming message callbacks,
and controlled auto-reconnect without blocking the Qt UI thread.
"""
from __future__ import annotations

import logging
import socket
import threading
import time
from typing import Callable, Optional

from team.protocol import (
    DEFAULT_MAX_PAYLOAD_BYTES,
    MessageEnvelope,
    MessageType,
    ProtocolError,
    create_message,
    parse_message,
)
from team.session import (
    SessionInfo,
    TeamConnectionMode,
    TeamMemberProfile,
    TeamSessionState,
)

logger = logging.getLogger(__name__)


class TeamClientError(RuntimeError):
    """Raised when connecting or authenticating to a LAN Host fails."""


class TeamClientRejected(TeamClientError):
    """Raised when the host explicitly rejects a join request (do not retry)."""


class TeamClientLink:
    """Manages a client's TCP session to a DevRoom Team Host."""

    def __init__(
        self,
        *,
        state: TeamSessionState,
        on_message: Optional[Callable[[MessageEnvelope], None]] = None,
        on_state_changed: Optional[Callable[[TeamConnectionMode, str], None]] = None,
        on_approval_pending: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._state = state
        self._on_message = on_message or (lambda env: None)
        self._on_state_changed = on_state_changed or (lambda mode, msg: None)
        self._on_approval_pending = on_approval_pending or (lambda request_id: None)

        self._sock: Optional[socket.socket] = None
        self._send_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._recv_thread: Optional[threading.Thread] = None

        # Saved connection params for controlled auto-reconnect
        self._host_ip = ""
        self._port = 0
        self._member_id = ""
        self._display_name = ""
        self._color = ""
        self._password = ""
        self._invite_code = ""
        self._auto_reconnect = True

    def connect(
        self,
        *,
        host_ip: str,
        port: int,
        member_id: str,
        display_name: str,
        color: str = "",
        password: str = "",
        invite_code: str = "",
        auto_reconnect: bool = True,
        timeout_sec: float = 5.0,
        approval_timeout_sec: float = 120.0,
    ) -> SessionInfo:
        self.disconnect(notify_server=False)
        self._stop_event.clear()

        self._host_ip = host_ip.strip()
        self._port = int(port)
        self._member_id = member_id.strip()
        self._display_name = display_name.strip() or self._member_id
        self._color = color.strip()
        self._password = password
        self._invite_code = invite_code
        self._auto_reconnect = auto_reconnect

        session_info = self._perform_handshake(
            timeout_sec=timeout_sec,
            approval_timeout_sec=approval_timeout_sec,
        )
        if self._stop_event.is_set():
            self._close_socket_only()
            raise TeamClientError("Connection cancelled.")

        self._stop_event.clear()
        self._recv_thread = threading.Thread(
            target=self._io_loop,
            name="DevRoom-Team-ClientIO",
            daemon=True,
        )
        self._recv_thread.start()
        self._on_state_changed(TeamConnectionMode.CLIENT, f"Connected to {self._host_ip}:{self._port}")
        return session_info

    def _perform_handshake(
        self,
        timeout_sec: float = 5.0,
        approval_timeout_sec: float = 120.0,
    ) -> SessionInfo:
        try:
            sock = socket.create_connection((self._host_ip, self._port), timeout=timeout_sec)
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            sock.settimeout(timeout_sec)
        except OSError as exc:
            raise TeamClientError(
                f"Could not connect to {self._host_ip}:{self._port} ({exc})"
            ) from exc

        self._sock = sock

        auth_req = create_message(
            MessageType.AUTH_REQUEST,
            self._member_id,
            {
                "display_name": self._display_name,
                "color": self._color,
                "password": self._password,
                "invite_code": self._invite_code,
            },
        )
        try:
            sock.sendall((auth_req.to_json() + "\n").encode("utf-8"))
            line = self._read_single_line(sock, timeout_sec)
            resp = parse_message(line)
            if resp.msg_type != MessageType.AUTH_RESPONSE.value:
                raise TeamClientError("Unexpected handshake response from host.")

            if resp.payload.get("pending") and not resp.payload.get("ok"):
                request_id = str(resp.payload.get("request_id") or "")
                try:
                    self._on_approval_pending(request_id)
                except Exception:  # noqa: BLE001
                    logger.exception("Approval-pending callback failed")
                resp = self._await_lobby_approval(sock, approval_timeout_sec)

            if resp.msg_type != MessageType.AUTH_RESPONSE.value:
                raise TeamClientError("Unexpected handshake response from host.")
        except Exception as exc:  # noqa: BLE001
            self._close_handshake_sock(sock)
            if isinstance(exc, TeamClientError):
                raise
            raise TeamClientError(f"Handshake failed: {exc}") from exc

        if not resp.payload.get("ok"):
            reason = str(resp.payload.get("reason") or "Authentication rejected.")
            self._close_handshake_sock(sock)
            raise TeamClientRejected(reason)

        token = str(resp.payload.get("token") or "")
        sess_raw = resp.payload.get("session") or {}
        session_info = SessionInfo(
            session_id=str(sess_raw.get("session_id") or resp.session_id),
            session_name=str(sess_raw.get("session_name") or "DevRoom Team"),
            host_id=str(sess_raw.get("host_id") or ""),
            bind_ip=self._host_ip,
            port=self._port,
            requires_password=bool(self._password),
        )

        local_profile = TeamMemberProfile(
            member_id=self._member_id,
            display_name=self._display_name,
            color=self._color,
            online=True,
        )
        self._state.start(
            mode=TeamConnectionMode.CLIENT,
            session=session_info,
            local_member=local_profile,
            token=token,
        )

        for m_raw in resp.payload.get("members") or []:
            prof = TeamMemberProfile.from_dict(m_raw)
            self._state.upsert_member(prof)

        sock.settimeout(1.0)
        self._sock = sock
        return session_info

    def _close_handshake_sock(self, sock: socket.socket) -> None:
        if self._sock is sock:
            self._sock = None
        try:
            sock.close()
        except OSError:
            pass

    def _await_lobby_approval(self, sock: socket.socket, timeout_sec: float) -> MessageEnvelope:
        deadline = time.time() + max(1.0, float(timeout_sec))
        buf = bytearray()
        while True:
            if self._stop_event.is_set():
                raise TeamClientError("Connection cancelled while waiting for host approval.")
            now = time.time()
            if now >= deadline:
                raise TeamClientError(
                    "Timed out waiting for host approval. Please try joining again."
                )
            sock.settimeout(min(0.25, max(0.05, deadline - now)))
            try:
                chunk = sock.recv(16384)
            except socket.timeout:
                continue
            except OSError as exc:
                raise TeamClientError(
                    f"Connection lost while waiting for host approval ({exc})."
                ) from exc
            if not chunk:
                raise TeamClientRejected(
                    "Host closed the connection before approving the join request."
                )
            buf.extend(chunk)
            if len(buf) > DEFAULT_MAX_PAYLOAD_BYTES:
                raise TeamClientError("Approval frame exceeded maximum size.")
            while b"\n" in buf:
                raw_line, _, rest = buf.partition(b"\n")
                buf = bytearray(rest)
                if not raw_line.strip():
                    continue
                try:
                    env = parse_message(bytes(raw_line))
                except ProtocolError as exc:
                    raise TeamClientError(f"Malformed approval response: {exc}") from exc
                if env.msg_type != MessageType.AUTH_RESPONSE.value:
                    continue
                payload = env.payload
                if payload.get("ok"):
                    return env
                if payload.get("pending"):
                    continue
                code = str(payload.get("code") or "")
                reason = str(
                    payload.get("reason")
                    or (
                        "Host declined the join request."
                        if code == "denied"
                        else "Authentication rejected by host."
                    )
                )
                raise TeamClientRejected(reason)

    @staticmethod
    def _read_single_line(sock: socket.socket, timeout_sec: float = 5.0) -> bytes:
        deadline = time.time() + max(0.5, float(timeout_sec))
        buf = bytearray()
        while b"\n" not in buf:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise TeamClientError("Timed out waiting for host handshake response.")
            sock.settimeout(min(0.5, max(0.05, remaining)))
            try:
                chunk = sock.recv(16384)
            except socket.timeout:
                continue
            if not chunk:
                raise TeamClientError("Host closed connection during handshake.")
            buf.extend(chunk)
            if len(buf) > DEFAULT_MAX_PAYLOAD_BYTES:
                raise TeamClientError("Handshake frame exceeded maximum size.")
        line, _, _ = buf.partition(b"\n")
        return bytes(line)

    def send(self, env: MessageEnvelope) -> bool:
        if not self._sock:
            return False
        env.session_id = self._state.session.session_id if self._state.session else env.session_id
        env.token = self._state.local_token
        try:
            wire = (env.to_json() + "\n").encode("utf-8")
            with self._send_lock:
                self._sock.sendall(wire)
            return True
        except OSError:
            return False

    def disconnect(self, notify_server: bool = True) -> None:
        self._auto_reconnect = False
        self._stop_event.set()
        if notify_server and self._sock and self._state.is_active:
            bye = create_message(
                MessageType.DISCONNECT,
                self._state.local_member_id,
                {},
            )
            self.send(bye)

        if self._sock:
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

        if self._recv_thread and self._recv_thread is not threading.current_thread():
            self._recv_thread.join(timeout=1.5)
        self._recv_thread = None

    def _io_loop(self) -> None:
        buf = bytearray()
        last_ping = time.time()

        while not self._stop_event.is_set():
            sock = self._sock
            if sock is None:
                if not self._try_reconnect():
                    break
                buf.clear()
                last_ping = time.time()
                continue

            now = time.time()
            if now - last_ping >= 5.0:
                hb = create_message(MessageType.HEARTBEAT, self._state.local_member_id, {})
                if not self.send(hb):
                    self._close_socket_only()
                    continue
                last_ping = now

            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                self._close_socket_only()
                continue

            if not chunk:
                self._close_socket_only()
                continue

            buf.extend(chunk)
            while b"\n" in buf:
                raw_line, _, rest = buf.partition(b"\n")
                buf = bytearray(rest)
                if not raw_line.strip():
                    continue
                if not self._dispatch_incoming(bytes(raw_line)):
                    return

    def _close_socket_only(self) -> None:
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _try_reconnect(self) -> bool:
        if not self._auto_reconnect or self._stop_event.is_set():
            self._state.reset()
            self._on_state_changed(TeamConnectionMode.OFFLINE, "Disconnected from host.")
            return False

        self._state.set_mode(TeamConnectionMode.RECONNECTING)
        self._on_state_changed(TeamConnectionMode.RECONNECTING, "Reconnecting to host…")

        for attempt in range(1, 6):
            if self._stop_event.is_set():
                return False
            try:
                self._perform_handshake(timeout_sec=3.0, approval_timeout_sec=30.0)
                self._on_state_changed(
                    TeamConnectionMode.CLIENT,
                    f"Reconnected on attempt {attempt}.",
                )
                return True
            except TeamClientRejected:
                break
            except TeamClientError:
                self._stop_event.wait(min(1.5 * attempt, 5.0))

        self._state.reset()
        self._on_state_changed(TeamConnectionMode.OFFLINE, "Could not reconnect to host.")
        return False

    def reconnect_now(self) -> bool:
        """User-triggered immediate reconnect attempt using the saved session params."""
        if not self._host_ip or not self._port:
            return False
        self._stop_event.clear()
        self._close_socket_only()
        ok = self._try_reconnect()
        if ok and (self._recv_thread is None or not self._recv_thread.is_alive()):
            self._recv_thread = threading.Thread(
                target=self._io_loop,
                name="DevRoom-Team-ClientIO",
                daemon=True,
            )
            self._recv_thread.start()
        return ok

    def _dispatch_incoming(self, raw_line: bytes) -> bool:
        try:
            env = parse_message(raw_line)
        except ProtocolError as exc:
            logger.warning("Ignoring malformed message from host: %s", exc)
            return True

        if env.msg_type == MessageType.SESSION_CLOSED.value:
            self._auto_reconnect = False
            self._stop_event.set()
            self._close_socket_only()
            self._state.reset()
            self._on_state_changed(TeamConnectionMode.OFFLINE, "Host closed the session.")
            return False

        if env.msg_type in (
            MessageType.MEMBER_KICKED.value,
            MessageType.MEMBER_BANNED.value,
        ):
            target = str(env.payload.get("member_id") or "")
            local_id = self._state.local_member_id
            if target and target != local_id:
                self._state.remove_member(target)
                try:
                    self._on_message(env)
                except Exception:  # noqa: BLE001
                    logger.exception("Client message handler error")
                return True
            banned = env.msg_type == MessageType.MEMBER_BANNED.value
            reason = str(
                env.payload.get("reason")
                or ("You were blocked from this session." if banned else "You were kicked from this session.")
            )
            self._auto_reconnect = False
            self._stop_event.set()
            self._close_socket_only()
            self._state.reset()
            try:
                self._on_message(env)
            except Exception:  # noqa: BLE001
                logger.exception("Client message handler error")
            self._on_state_changed(TeamConnectionMode.OFFLINE, reason)
            return False

        if env.msg_type == MessageType.MEMBER_JOINED.value:
            m_data = env.payload.get("member")
            if isinstance(m_data, dict):
                self._state.upsert_member(TeamMemberProfile.from_dict(m_data))
        elif env.msg_type == MessageType.MEMBER_LEFT.value:
            mid = str(env.payload.get("member_id") or "")
            if mid:
                self._state.remove_member(mid)
        elif env.msg_type == MessageType.MEMBER_ROLE_CHANGED.value:
            mid = str(env.payload.get("member_id") or "")
            prof = self._state.get_member(mid)
            if prof:
                updated = TeamMemberProfile.from_dict({**prof.to_dict(), "role": env.payload.get("role")})
                self._state.upsert_member(updated)
        elif env.msg_type == MessageType.MEMBER_COLOR_CHANGED.value:
            mid = str(env.payload.get("member_id") or "")
            prof = self._state.get_member(mid)
            if prof:
                updated = TeamMemberProfile.from_dict({**prof.to_dict(), "color": env.payload.get("color")})
                self._state.upsert_member(updated)
        elif env.msg_type == MessageType.MEMBER_MUTED.value:
            mid = str(env.payload.get("member_id") or "")
            prof = self._state.get_member(mid)
            if prof:
                updated = TeamMemberProfile.from_dict(
                    {**prof.to_dict(), "muted": bool(env.payload.get("muted"))}
                )
                self._state.upsert_member(updated)
        elif env.msg_type == MessageType.MEMBER_WATCH_CHANGED.value:
            mid = str(env.payload.get("member_id") or "")
            prof = self._state.get_member(mid)
            if prof:
                allowed = bool(
                    env.payload.get("watch_allowed", env.payload.get("allowed", True))
                )
                updated = TeamMemberProfile.from_dict(
                    {**prof.to_dict(), "watch_allowed": allowed}
                )
                self._state.upsert_member(updated)

        try:
            self._on_message(env)
        except Exception:  # noqa: BLE001
            logger.exception("Client message handler error")
        return True
