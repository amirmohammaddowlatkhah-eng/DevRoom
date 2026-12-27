"""Share selected team chats/sessions and persist them for the team workspace.

Shared chats are stored under ``%APPDATA%/DevRoom/team/shared_sessions.json``
and published on the bus (``team.session.shared``).  They can be imported into
the local conversation memory as a normal conversation.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.constants import USER_DATA_ROOT
from core.events import Event, get_bus
from team.manager import TeamManager, get_team_manager
from team.protocol import MessageEnvelope, MessageType, create_message
from team.session import TeamConnectionMode

logger = logging.getLogger(__name__)
_LOCK = threading.RLock()
_MAX_MESSAGES = 60
_MAX_CONTENT = 12000


def shared_sessions_file() -> Path:
    base = USER_DATA_ROOT / "team"
    base.mkdir(parents=True, exist_ok=True)
    return base / "shared_sessions.json"


def _load() -> list[dict[str, Any]]:
    try:
        data = json.loads(shared_sessions_file().read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
    except (OSError, ValueError):
        pass
    return []


def _save(items: list[dict[str, Any]]) -> None:
    path = shared_sessions_file()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def share_session(
    title: str,
    messages: list[dict[str, Any]],
    *,
    shared_by: str = "",
    conversation_id: str = "",
) -> dict[str, Any]:
    """Publish a sanitized copy of a conversation for team members."""
    clean: list[dict[str, Any]] = []
    for msg in list(messages or [])[-_MAX_MESSAGES:]:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "user")
        content = str(msg.get("content") or "")[:_MAX_CONTENT]
        if content:
            clean.append({"role": role, "content": content})
    entry = {
        "id": uuid.uuid4().hex[:12],
        "title": str(title or "Shared chat")[:200],
        "messages": clean,
        "shared_by": str(shared_by or ""),
        "conversation_id": str(conversation_id or ""),
        "shared_at": datetime.now(timezone.utc).isoformat(),
    }
    with _LOCK:
        items = _load()
        items.insert(0, entry)
        _save(items[:50])
    try:
        get_bus().publish(
            "team.session.shared", {"session": entry, "remote": False}, source="team.session_share"
        )
    except Exception:  # noqa: BLE001
        pass
    return entry


def _normalize_remote_entry(
    raw: Any, *, sender_id: str = "", sender_name: str = ""
) -> Optional[dict[str, Any]]:
    """Validate a session received over the LAN before it touches the store."""
    if not isinstance(raw, dict):
        return None
    clean: list[dict[str, Any]] = []
    for msg in list(raw.get("messages") or [])[-_MAX_MESSAGES:]:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "user")
        content = str(msg.get("content") or "")[:_MAX_CONTENT]
        if content:
            clean.append({"role": role, "content": content})
    if not clean:
        return None
    share_id = str(raw.get("id") or uuid.uuid4().hex[:12])[:32]
    return {
        "id": share_id,
        "title": str(raw.get("title") or "Shared chat")[:200],
        "messages": clean,
        "shared_by": str(sender_name or raw.get("shared_by") or sender_id or "Team member")[:80],
        "shared_by_id": str(sender_id or ""),
        "conversation_id": str(raw.get("conversation_id") or "")[:64],
        "shared_at": str(raw.get("shared_at") or datetime.now(timezone.utc).isoformat())[:64],
    }


def store_shared_session(entry: dict[str, Any]) -> dict[str, Any]:
    """Insert or update a received session without duplicating by id."""
    with _LOCK:
        items = _load()
        kept = [item for item in items if item.get("id") != entry.get("id")]
        kept.insert(0, entry)
        _save(kept[:50])
    return entry


def list_shared_sessions(limit: int = 50) -> list[dict[str, Any]]:
    with _LOCK:
        return _load()[: max(1, int(limit))]


def get_shared_session(share_id: str) -> Optional[dict[str, Any]]:
    for item in list_shared_sessions(100):
        if item.get("id") == share_id:
            return item
    return None


def unshare_session(share_id: str) -> bool:
    with _LOCK:
        items = _load()
        kept = [item for item in items if item.get("id") != share_id]
        if len(kept) == len(items):
            return False
        _save(kept)
    return True


def import_shared_session(share_id: str, *, target_store: Any = None) -> Optional[str]:
    """Copy a shared chat into the local conversation memory; returns its id."""
    entry = get_shared_session(share_id)
    if not entry:
        return None
    try:
        store = target_store or __import__("memory.json_store", fromlist=["get_json_store"]).get_json_store()
        conv_id = store.create_conversation(title=f"[Team] {entry.get('title') or 'Shared chat'}")
        data = store.load_conversation(conv_id) or {"id": conv_id}
        data["messages"] = list(entry.get("messages") or [])
        data["shared_from"] = entry.get("shared_by", "")
        data["shared_at"] = entry.get("shared_at", "")
        store.save_conversation(conv_id, data)
        return conv_id
    except Exception:  # noqa: BLE001
        logger.exception("Could not import shared session")
        return None


def session_fingerprint(messages: list[dict[str, Any]]) -> str:
    payload = json.dumps(messages or [], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


class TeamSessionShareService:
    """Share AI chats with the LAN team and receive chats shared by others.

    Locally-created and remote sessions live in the same hub (persisted under
    the user's AppData, never inside the project).  Network traffic uses the
    ``session.share`` message: clients send an uplink frame that the host relays
    to the other peers; the host broadcasts its own shares directly.  When a
    new member joins, the host re-announces known shared chats.
    """

    def __init__(self, manager: Optional[TeamManager] = None) -> None:
        self._manager = manager or get_team_manager()
        self._lock = threading.RLock()
        self._manager.add_message_listener(self._on_network_message)
        get_bus().subscribe("team.state_changed", self._on_state_changed)

    # ── local actions ────────────────────────────────────────────────────
    def share_current(
        self,
        title: str,
        messages: list[dict[str, Any]],
        *,
        conversation_id: str = "",
    ) -> dict[str, Any]:
        """Share the given conversation locally and (when in a session) to the team."""
        name = self._local_display_name()
        entry = share_session(
            title,
            messages,
            shared_by=name,
            conversation_id=conversation_id,
        )
        entry["shared_by_id"] = self._local_id()
        self._broadcast({"action": "share", "session": entry})
        return entry

    def unshare(self, share_id: str, *, announce: bool = True) -> bool:
        removed = unshare_session(share_id)
        if removed and announce:
            self._broadcast({"action": "unshare", "id": share_id})
        return removed

    def shared_sessions(self) -> list[dict[str, Any]]:
        return list_shared_sessions()

    # ── network ──────────────────────────────────────────────────────────
    def _local_id(self) -> str:
        return str(getattr(self._manager.state, "local_member_id", "") or "")

    def _local_display_name(self) -> str:
        state = self._manager.state
        local_id = self._local_id()
        prof = state.get_member(local_id) if local_id else None
        return str(getattr(prof, "display_name", "") or local_id or "You")

    def _active(self) -> bool:
        state = self._manager.state
        return bool(getattr(state, "is_active", False)) and bool(self._local_id())

    def _broadcast(self, payload: dict[str, Any]) -> bool:
        if not self._active():
            return False
        state = self._manager.state
        env = create_message(
            MessageType.SESSION_SHARE,
            self._local_id(),
            payload,
            session_id=state.session.session_id if state.session else "",
        )
        try:
            return bool(self._manager.send_message(env))
        except Exception:  # noqa: BLE001
            logger.debug("Could not broadcast shared chat", exc_info=True)
            return False

    def _on_network_message(self, env: MessageEnvelope) -> None:
        if env.msg_type != MessageType.SESSION_SHARE.value:
            return
        state = self._manager.state
        if not state.is_active or env.sender_id == self._local_id():
            return
        payload = env.payload if isinstance(env.payload, dict) else {}
        action = str(payload.get("action") or "share")
        if action == "share":
            prof = state.get_member(env.sender_id)
            entry = _normalize_remote_entry(
                payload.get("session"),
                sender_id=env.sender_id,
                sender_name=str(getattr(prof, "display_name", "") or ""),
            )
            if entry is None:
                return
            stored = store_shared_session(entry)
            try:
                get_bus().publish(
                    "team.session.shared",
                    {"session": stored, "remote": True},
                    source="team.session_share",
                )
            except Exception:  # noqa: BLE001
                pass
            return
        if action == "unshare":
            share_id = str(payload.get("id") or "")
            if share_id and unshare_session(share_id):
                try:
                    get_bus().publish(
                        "team.session.removed",
                        {"id": share_id, "remote": True},
                        source="team.session_share",
                    )
                except Exception:  # noqa: BLE001
                    pass

    def _on_state_changed(self, event: Event) -> None:
        payload = event.payload or {}
        mode = str(payload.get("mode") or "")
        detail = str(payload.get("detail") or "")
        state = self._manager.state
        if mode == TeamConnectionMode.HOSTING.value and detail == "Roster updated":
            # A new member (or reconnected client) needs the chats shared so far.
            for entry in list_shared_sessions():
                self._broadcast({"action": "share", "session": entry})
        elif mode == TeamConnectionMode.OFFLINE.value and not state.is_active:
            # Keep local history; nothing else to do on leave.
            return


_session_share_service: Optional[TeamSessionShareService] = None
_service_lock = threading.Lock()


def get_session_share_service() -> TeamSessionShareService:
    global _session_share_service
    if _session_share_service is None:
        with _service_lock:
            if _session_share_service is None:
                _session_share_service = TeamSessionShareService()
    return _session_share_service
