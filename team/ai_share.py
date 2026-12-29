"""
Host-shared local AI for DevRoom Team.

The host can explicitly share the local llama-server model it is running with
the other members of the LAN session.  Sharing is **off by default** and is
always started by the host (a button in the AI panel); clients never expose
their own model server.

Wire protocol (``MessageType.AI_SHARE``, host only):
  {"action": "share", "url": "http://<lan-ip>:<port>", "model": "<name>", "port": <port>, "token": "..."}
  {"action": "revoke"}

Pending-request queue (``MessageType.AI_QUEUE``): clients may enqueue/cancel
prompts on the host's shared AI; the host answers with a compact
``{"action": "state", "stats": {waiting, running, total}}`` broadcast so every
member can see queue presence.  The queue itself lives in ``team.ai_queue``.
"""
from __future__ import annotations

import logging
import secrets
import socket
import threading
from typing import Any, Optional

from core.events import Event, get_bus
from team.ai_queue import get_team_ai_queue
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
        self._share_token = ""
        self._remote_token = ""
        self._remote_queue_stats: dict[str, int] = {"waiting": 0, "running": 0, "total": 0}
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

    @property
    def share_token(self) -> str:
        """Access token for the currently shared local AI (empty when off)."""
        with self._lock:
            return self._share_token if self._host_enabled else ""

    @property
    def remote_token(self) -> str:
        """Access token received from the host for the shared remote AI."""
        with self._lock:
            return self._remote_token if self._remote_active else ""

    def status(self) -> dict[str, Any]:
        with self._lock:
            state = self._manager.state
            hosting = state.mode == TeamConnectionMode.HOSTING and state.is_active
            return {
                "hosting": hosting,
                "host_enabled": self._host_enabled,
                "shared_url": self._shared_url,
                "shared_model": self._shared_model,
                "share_token": self._share_token if self._host_enabled else "",
                "remote_active": self._remote_active,
                "remote_url": self._remote_url,
                "remote_model": self._remote_model,
                "remote_token": self._remote_token if self._remote_active else "",
                "queue": get_team_ai_queue().stats(),
                "remote_queue": dict(
                    getattr(self, "_remote_queue_stats", {}) or {"waiting": 0, "running": 0, "total": 0}
                ),
            }

    # ── shared-AI pending request queue ──────────────────────────────────
    def _broadcast_queue_state(self) -> None:
        state = self._manager.state
        if state.mode != TeamConnectionMode.HOSTING or not state.is_active:
            return
        stats = get_team_ai_queue().stats()
        env = create_message(
            MessageType.AI_QUEUE,
            state.local_member_id,
            {"action": "state", "stats": stats},
            session_id=state.session.session_id if state.session else "",
        )
        try:
            self._manager.send_message(env)
        except Exception:  # noqa: BLE001
            logger.debug("Could not broadcast AI queue state", exc_info=True)

    def enqueue_shared_request(self, prompt: str, *, priority: int = 0) -> dict[str, Any]:
        """Queue a prompt: directly on the host, or via uplink on a client."""
        text = str(prompt or "").strip()[:400]
        if not text:
            return {"ok": False, "error": "Prompt is empty."}
        state = self._manager.state
        try:
            prio = max(-10, min(10, int(priority)))
        except (TypeError, ValueError):
            prio = 0
        if state.mode == TeamConnectionMode.HOSTING and state.is_active:
            if not self.host_enabled:
                return {"ok": False, "error": "Enable “Share AI” before queueing requests."}
            try:
                item = get_team_ai_queue().enqueue(state.local_member_id, text, priority=prio)
            except RuntimeError as exc:
                return {"ok": False, "error": str(exc)}
            self._broadcast_queue_state()
            return {"ok": True, "item": item}
        if state.mode == TeamConnectionMode.CLIENT and state.is_active:
            if not self.remote_active:
                return {"ok": False, "error": "The host is not sharing an AI model right now."}
            env = create_message(
                MessageType.AI_QUEUE,
                state.local_member_id,
                {"action": "enqueue", "prompt": text, "priority": prio},
                session_id=state.session.session_id if state.session else "",
            )
            try:
                sent = bool(self._manager.send_message(env))
            except Exception:  # noqa: BLE001
                sent = False
            if not sent:
                return {"ok": False, "error": "Could not reach the host over the LAN session."}
            return {"ok": True, "queued": True}
        return {"ok": False, "error": "Host or join a team session first."}

    def cancel_shared_request(self, item_id: str) -> dict[str, Any]:
        state = self._manager.state
        state_id = str(state.local_member_id or "")
        if state.mode == TeamConnectionMode.HOSTING and state.is_active:
            removed = get_team_ai_queue().cancel(item_id)
            if removed:
                self._broadcast_queue_state()
            return {"ok": removed}
        if state.mode == TeamConnectionMode.CLIENT and state.is_active and item_id:
            env = create_message(
                MessageType.AI_QUEUE,
                state_id,
                {"action": "cancel", "item_id": item_id},
                session_id=state.session.session_id if state.session else "",
            )
            try:
                sent = bool(self._manager.send_message(env))
            except Exception:  # noqa: BLE001
                sent = False
            return {"ok": sent}
        return {"ok": False}

    def _on_queue_message(self, env: MessageEnvelope) -> None:
        state = self._manager.state
        if not state.is_active:
            return
        payload = env.payload if isinstance(env.payload, dict) else {}
        action = str(payload.get("action") or "")
        if state.mode == TeamConnectionMode.CLIENT:
            if action != "state":
                return
            host_id = str(getattr(state.session, "host_id", "") or "")
            if host_id and env.sender_id != host_id:
                return
            raw = payload.get("stats") if isinstance(payload.get("stats"), dict) else {}
            try:
                clean = {
                    key: max(0, int(raw.get(key) or 0)) for key in ("waiting", "running", "total")
                }
            except (TypeError, ValueError):
                return
            with self._lock:
                self._remote_queue_stats = clean
            try:
                get_bus().publish("team.ai.queue.state", {"stats": clean}, source="team.ai_share")
            except Exception:  # noqa: BLE001
                pass
            return
        if state.mode != TeamConnectionMode.HOSTING:
            return
        with self._lock:
            enabled = self._host_enabled
        if not enabled or action not in ("enqueue", "cancel"):
            return
        if env.sender_id == state.local_member_id:
            return
        queue = get_team_ai_queue()
        if action == "enqueue":
            prompt = str(payload.get("prompt") or "").strip()[:400]
            if not prompt:
                return
            try:
                priority = max(-10, min(10, int(payload.get("priority") or 0)))
            except (TypeError, ValueError):
                priority = 0
            try:
                item = queue.enqueue(env.sender_id, prompt, priority=priority)
            except RuntimeError:
                return
            try:
                get_bus().publish("team.ai.queue.request", {"item": item}, source="team.ai_share")
            except Exception:  # noqa: BLE001
                pass
            self._broadcast_queue_state()
            return
        if action == "cancel":
            if queue.cancel_for_member(str(payload.get("item_id") or ""), env.sender_id):
                self._broadcast_queue_state()

    def _publish(
        self, enabled: bool, url: str, model: str, *, remote: bool, token: str = ""
    ) -> None:
        state = self._manager.state
        get_bus().publish(
            "team.ai.shared",
            {
                "enabled": bool(enabled),
                "url": url,
                "model": model,
                "remote": bool(remote),
                "token": token,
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

    def _new_share_token(self) -> str:
        """Reuse the llama-server API key when set, else mint a per-share token."""
        try:
            from app.config import get_config

            configured = str(get_config().get("api_key") or "").strip()
            if configured:
                return configured
        except Exception:  # noqa: BLE001
            pass
        return secrets.token_urlsafe(18)

    def _send_host_state(
        self,
        action: str,
        url: str = "",
        model: str = "",
        port: int = 0,
        token: str = "",
    ) -> bool:
        state = self._manager.state
        if state.mode != TeamConnectionMode.HOSTING or not state.is_active:
            return False
        env = create_message(
            MessageType.AI_SHARE,
            state.local_member_id,
            {"action": action, "url": url, "model": model, "port": port, "token": token},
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
        token = self._new_share_token()
        with self._lock:
            self._host_enabled = True
            self._shared_url = url
            self._shared_model = model
            self._share_token = token
        self._send_host_state("share", url, model, port, token)
        self._publish(True, url, model, remote=False, token=token)
        logger.info("Host AI shared at %s (%s)", url, model)
        return True, ""

    def disable_sharing(self, *, announce: bool = True) -> None:
        with self._lock:
            was_enabled = self._host_enabled
            self._host_enabled = False
            self._shared_url = ""
            self._shared_model = ""
            self._share_token = ""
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
            token = self._share_token or self._new_share_token()
            self._share_token = token
        self._send_host_state("share", url, model, port, token)
        self._publish(True, url, model, remote=False, token=token)

    # ── network / bus ────────────────────────────────────────────────────
    def _on_network_message(self, env: MessageEnvelope) -> None:
        if env.msg_type == MessageType.AI_QUEUE.value:
            self._on_queue_message(env)
            return
        if env.msg_type != MessageType.AI_SHARE.value:
            return
        state = self._manager.state
        if state.mode != TeamConnectionMode.CLIENT or not state.is_active:
            return
        if env.sender_id == state.local_member_id:
            return
        host_id = str(getattr(state.session, "host_id", "") or "")
        if host_id and env.sender_id != host_id:
            # Only the session host may publish or revoke the shared AI endpoint.
            return
        payload = env.payload if isinstance(env.payload, dict) else {}
        action = str(payload.get("action") or "")
        if action == "share":
            url = str(payload.get("url") or "").strip().rstrip("/")
            if not url.startswith("http://") and not url.startswith("https://"):
                return
            model = str(payload.get("model") or "Host model")
            token = str(payload.get("token") or "")
            with self._lock:
                self._remote_active = True
                self._remote_url = url
                self._remote_model = model
                self._remote_token = token
            logger.info("Host shared AI available at %s (%s)", url, model)
            self._publish(True, url, model, remote=True, token=token)
            return
        if action == "revoke":
            with self._lock:
                was_active = self._remote_active
                self._remote_active = False
                self._remote_url = ""
                self._remote_model = ""
                self._remote_token = ""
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
                # New session: sharing always starts disabled and the queue is empty.
                self.disable_sharing(announce=False)
                get_team_ai_queue().clear()
                with self._lock:
                    self._remote_queue_stats = {"waiting": 0, "running": 0, "total": 0}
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
                        self._send_host_state("share", url, model, port, self._share_token)
                return
            return
        if mode == TeamConnectionMode.CLIENT.value:
            with self._lock:
                had_remote = self._remote_active
                self._remote_active = False
                self._remote_url = ""
                self._remote_model = ""
                self._remote_token = ""
                self._remote_queue_stats = {"waiting": 0, "running": 0, "total": 0}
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
                self._share_token = ""
                self._remote_active = False
                self._remote_url = ""
                self._remote_model = ""
                self._remote_token = ""
                self._remote_queue_stats = {"waiting": 0, "running": 0, "total": 0}
            if had_host:
                get_team_ai_queue().clear()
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
