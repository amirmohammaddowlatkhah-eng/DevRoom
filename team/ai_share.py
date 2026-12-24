"""
Host-shared local AI for DevRoom Team.

The host can explicitly share the local llama-server model it is running with
the other members of the LAN session.  Sharing is **off by default** and is
always started by the host (a button in the AI panel); clients never expose
their own model server.

Wire protocol (``MessageType.AI_SHARE``, host only):
  {"action": "share", "url": "http://<lan-ip>:<port>", "model": "<name>", "port": <port>}
  {"action": "revoke"}
"""
from __future__ import annotations

import logging
import socket
import threading
from typing import Any, Optional

from core.events import Event, get_bus
from team.manager import TeamManager, get_team_manager
from team.protocol import MessageEnvelope, MessageType, create_message
from team.session import TeamConnectionMode

logger = logging.getLogger(__name__)


def local_lan_ip() -> str:
    """Best-effort primary LAN IPv4 address of this machine."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(0.5)
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return "127.0.0.1"


class TeamAIShareService:
    """Tracks host-shared AI state and relays it to/from team members."""

    def __init__(self, manager: Optional[TeamManager] = None) -> None:
        self._manager = manager or get_team_manager()
        self._lock = threading.RLock()
        self._host_enabled = False
        self._shared_url = ""
        self._shared_model = ""
        self._remote_active = False
        self._remote_url = ""
        self._remote_model = ""
        self._manager.add_message_listener(self._on_network_message)
        get_bus().subscribe("team.state_changed", self._on_state_changed)

    # ── read API ─────────────────────────────────────────────────────────
    @property
    def host_enabled(self) -> bool:
        with self._lock:
            return self._host_enabled

    @property
    def remote_active(self) -> bool:
        with self._lock:
            return self._remote_active

    @property
    def remote_url(self) -> str:
        with self._lock:
            return self._remote_url if self._remote_active else ""

    @property
    def remote_model(self) -> str:
        with self._lock:
            return self._remote_model

    def status(self) -> dict[str, Any]:
        with self._lock:
            state = self._manager.state
            hosting = state.mode == TeamConnectionMode.HOSTING and state.is_active
            return {
                "hosting": hosting,
                "host_enabled": self._host_enabled,
                "shared_url": self._shared_url,
                "shared_model": self._shared_model,
                "remote_active": self._remote_active,
                "remote_url": self._remote_url,
                "remote_model": self._remote_model,
            }

    def _publish(self, enabled: bool, url: str, model: str, *, remote: bool) -> None:
        state = self._manager.state
        get_bus().publish(
            "team.ai.shared",
            {
                "enabled": bool(enabled),
                "url": url,
                "model": model,
                "remote": bool(remote),
                "host_id": state.session.host_id if state.session else "",
            },
            source="team.ai_share",
        )

    # ── host controls ────────────────────────────────────────────────────
    def _local_server_info(self) -> tuple[Optional[str], Optional[int], str]:
        try:
            from ai.server_manager import get_server

            server = get_server()
            if not server.is_running or not server.port:
                return None, None, ""
            port = int(server.port)
            model = ""
            model_path = getattr(server, "model_path", None)
            if model_path:
                from pathlib import Path

                model = Path(model_path).stem
            return local_lan_ip(), port, model
        except Exception:  # noqa: BLE001
            logger.debug("Could not inspect local AI server", exc_info=True)
            return None, None, ""

    def _send_host_state(self, action: str, url: str = "", model: str = "", port: int = 0) -> bool:
        state = self._manager.state
        if state.mode != TeamConnectionMode.HOSTING or not state.is_active:
            return False
        env = create_message(
            MessageType.AI_SHARE,
            state.local_member_id,
            {"action": action, "url": url, "model": model, "port": port},
            session_id=state.session.session_id if state.session else "",
        )
        try:
            return bool(self._manager.send_message(env))
        except Exception:  # noqa: BLE001
            logger.exception("Failed to broadcast AI share state")
            return False

    def enable_sharing(self) -> tuple[bool, str]:
        """Host: explicitly share the running local model with the team."""
        state = self._manager.state
        if state.mode != TeamConnectionMode.HOSTING or not state.is_active:
            return False, "Only the host can share a local AI model."
        try:
            from ai.server_manager import get_server

            if not get_server().is_running:
                return False, "Load a local model first, then share it with the team."
        except Exception:  # noqa: BLE001
            return False, "Load a local model first, then share it with the team."
        ip, port, model = self._local_server_info()
        if not ip or not port:
            return False, "The local AI server is not running."
        url = f"http://{ip}:{port}"
        with self._lock:
            self._host_enabled = True
            self._shared_url = url
            self._shared_model = model
        self._send_host_state("share", url, model, port)
        self._publish(True, url, model, remote=False)
        logger.info("Host AI shared at %s (%s)", url, model)
        return True, ""

    def disable_sharing(self, *, announce: bool = True) -> None:
        with self._lock:
            was_enabled = self._host_enabled
            self._host_enabled = False
            self._shared_url = ""
            self._shared_model = ""
        if was_enabled and announce:
            self._send_host_state("revoke")
        if was_enabled:
            self._publish(False, "", "", remote=False)
            logger.info("Host AI sharing disabled")

    def refresh_after_model_change(self) -> None:
        """Re-announce (or revoke) sharing when the host loads/unloads a model."""
        state = self._manager.state
        with self._lock:
            enabled = self._host_enabled
        if state.mode != TeamConnectionMode.HOSTING or not enabled:
            return
        ip, port, model = self._local_server_info()
        if not ip or not port:
            self.disable_sharing()
            return
        url = f"http://{ip}:{port}"
        with self._lock:
            self._shared_url = url
            self._shared_model = model
        self._send_host_state("share", url, model, port)
        self._publish(True, url, model, remote=False)

    # ── network / bus ────────────────────────────────────────────────────
    def _on_network_message(self, env: MessageEnvelope) -> None:
        if env.msg_type != MessageType.AI_SHARE.value:
            return
        state = self._manager.state
        if state.mode != TeamConnectionMode.CLIENT or not state.is_active:
            return
        if env.sender_id == state.local_member_id:
            return
        payload = env.payload if isinstance(env.payload, dict) else {}
        action = str(payload.get("action") or "")
        if action == "share":
            url = str(payload.get("url") or "").strip().rstrip("/")
            if not url.startswith("http://") and not url.startswith("https://"):
                return
            model = str(payload.get("model") or "Host model")
            with self._lock:
                self._remote_active = True
                self._remote_url = url
                self._remote_model = model
            logger.info("Host shared AI available at %s (%s)", url, model)
            self._publish(True, url, model, remote=True)
            return
        if action == "revoke":
            with self._lock:
                was_active = self._remote_active
                self._remote_active = False
                self._remote_url = ""
                self._remote_model = ""
            if was_active:
                logger.info("Host revoked shared AI access")
                self._publish(False, "", "", remote=True)

    def _on_state_changed(self, event: Event) -> None:
        payload = event.payload or {}
        mode = str(payload.get("mode") or "")
        detail = str(payload.get("detail") or "")
        state = self._manager.state
        if mode == TeamConnectionMode.HOSTING.value:
            if detail.startswith("Hosting on"):
                # New session: sharing always starts disabled.
                self.disable_sharing(announce=False)
                self._publish(False, "", "", remote=False)
                return
            if detail == "Roster updated":
                with self._lock:
                    enabled = self._host_enabled
                if enabled:
                    ip, port, model = self._local_server_info()
                    if ip and port:
                        url = f"http://{ip}:{port}"
                        with self._lock:
                            self._shared_url = url
                            self._shared_model = model
                        self._send_host_state("share", url, model, port)
                return
            return
        if mode == TeamConnectionMode.CLIENT.value:
            with self._lock:
                had_remote = self._remote_active
                self._remote_active = False
                self._remote_url = ""
                self._remote_model = ""
            if had_remote:
                self._publish(False, "", "", remote=True)
            return
        if mode in (TeamConnectionMode.OFFLINE.value, TeamConnectionMode.RECONNECTING.value):
            with self._lock:
                had_host = self._host_enabled
                had_remote = self._remote_active
                self._host_enabled = False
                self._shared_url = ""
                self._shared_model = ""
                self._remote_active = False
                self._remote_url = ""
                self._remote_model = ""
            if mode == TeamConnectionMode.OFFLINE.value and (had_host or had_remote):
                self._publish(False, "", "", remote=had_remote)


_ai_share_service: Optional[TeamAIShareService] = None
_ai_share_lock = threading.Lock()


def get_ai_share_service() -> TeamAIShareService:
    global _ai_share_service
    if _ai_share_service is None:
        with _ai_share_lock:
            if _ai_share_service is None:
                _ai_share_service = TeamAIShareService()
    return _ai_share_service
