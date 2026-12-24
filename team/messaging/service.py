"""
LAN Messaging Service for DevRoom Team.
Supports General channel, custom channels, Direct (private) messages,
Reply/Quote, Mentions, Pinning, Search, and SQLite persistence.
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

from core.events import Event, get_bus
from team.manager import TeamManager, get_team_manager
from team.protocol import MessageEnvelope, MessageType, create_message
from team.storage.db import TeamStorage


@dataclass
class ChatMessageItem:
    msg_id: str
    session_id: str
    sender_id: str
    sender_name: str
    sender_color: str
    content: str
    channel: str = "general"
    recipient_id: str = ""
    msg_type: str = "text"  # "text" | "code" | "attachment"
    code_lang: str = "python"
    reply_to_id: str = ""
    reply_preview: str = ""
    mentions: list[str] = field(default_factory=list)
    attachment: Optional[dict[str, Any]] = None
    pinned: bool = False
    delivery_status: str = "sent"  # "sending" | "sent" | "delivered"
    created_at: float = field(default_factory=time.time)

    def to_payload(self) -> dict[str, Any]:
        return {
            "msg_id": self.msg_id,
            "sender_name": self.sender_name,
            "sender_color": self.sender_color,
            "content": self.content,
            "channel": self.channel,
            "recipient_id": self.recipient_id,
            "msg_type": self.msg_type,
            "code_lang": self.code_lang,
            "reply_to_id": self.reply_to_id,
            "reply_preview": self.reply_preview,
            "mentions": list(self.mentions),
            "attachment": self.attachment,
            "pinned": self.pinned,
            "delivery_status": self.delivery_status,
            "created_at": self.created_at,
        }

    @classmethod
    def from_envelope(cls, env: MessageEnvelope, default_name: str = "", default_color: str = "") -> "ChatMessageItem":
        p = env.payload or {}
        return cls(
            msg_id=str(p.get("msg_id") or env.msg_id),
            session_id=env.session_id,
            sender_id=env.sender_id,
            sender_name=str(p.get("sender_name") or default_name or env.sender_id),
            sender_color=str(p.get("sender_color") or default_color or ""),
            content=str(p.get("content") or ""),
            channel=str(p.get("channel") or "general"),
            recipient_id=str(p.get("recipient_id") or ""),
            msg_type=str(p.get("msg_type") or "text"),
            code_lang=str(p.get("code_lang") or "python"),
            reply_to_id=str(p.get("reply_to_id") or ""),
            reply_preview=str(p.get("reply_preview") or ""),
            mentions=[str(m) for m in (p.get("mentions") or [])],
            attachment=p.get("attachment") if isinstance(p.get("attachment"), dict) else None,
            pinned=bool(p.get("pinned", False)),
            delivery_status=str(p.get("delivery_status") or "delivered"),
            created_at=float(p.get("created_at", env.timestamp)),
        )


def extract_mentions(text: str) -> list[str]:
    return sorted({m.strip() for m in re.findall(r"@([A-Za-z0-9_.-]+)", text or "") if m.strip()})


class MessagingService:
    """Manages channels, direct messages, pins, search, and history."""

    def __init__(
        self,
        manager: Optional[TeamManager] = None,
        storage: Optional[TeamStorage] = None,
    ) -> None:
        self._manager = manager or get_team_manager()
        self._storage = storage or self._manager.storage
        self._lock = threading.RLock()
        self._channels: list[str] = ["general", "code-review"]
        self._messages: dict[str, list[ChatMessageItem]] = {}  # thread_key -> messages
        self._pinned_ids: dict[str, set[str]] = {}             # thread_key -> set(msg_id)

        self._manager.add_message_listener(self._on_network_message)
        get_bus().subscribe("team.state_changed", self._on_session_state_changed)

    def _on_session_state_changed(self, _event: Event) -> None:
        if not self._manager.state.is_active:
            with self._lock:
                self._messages.clear()
                self._pinned_ids.clear()
                self._channels = ["general", "code-review"]
            get_bus().publish("team.chat.updated", {}, source="messaging")
            return

        sess = self._manager.state.session
        if sess:
            rows = self._storage.list_messages(sess.session_id, channel="general", limit=200)
            with self._lock:
                if rows and "general" not in self._messages:
                    restored: list[ChatMessageItem] = []
                    for r in rows:
                        meta = {}
                        try:
                            meta = json.loads(r.get("metadata_json") or "{}")
                        except Exception:  # noqa: BLE001
                            pass
                        restored.append(
                            ChatMessageItem(
                                msg_id=r["msg_id"],
                                session_id=r["session_id"],
                                sender_id=r["sender_id"],
                                sender_name=str(meta.get("sender_name") or r["sender_id"]),
                                sender_color=str(meta.get("sender_color") or ""),
                                content=r["content"],
                                channel=r.get("channel") or "general",
                                recipient_id=r.get("recipient_id") or "",
                                msg_type=r.get("msg_type") or "text",
                                code_lang=str(meta.get("code_lang") or "python"),
                                reply_to_id=str(meta.get("reply_to_id") or ""),
                                reply_preview=str(meta.get("reply_preview") or ""),
                                mentions=list(meta.get("mentions") or []),
                                attachment=meta.get("attachment"),
                                pinned=bool(meta.get("pinned", False)),
                                delivery_status="delivered",
                                created_at=float(r.get("created_at") or time.time()),
                            )
                        )
                    self._messages["general"] = restored
        get_bus().publish("team.chat.updated", {}, source="messaging")

    @staticmethod
    def thread_key(channel: str = "general", recipient_id: str = "") -> str:
        if recipient_id:
            return f"dm:{recipient_id}"
        return f"ch:{(channel or 'general').strip().lower()}"

    def channels(self) -> list[str]:
        with self._lock:
            return list(self._channels)

    def create_channel(self, name: str) -> str:
        clean = re.sub(r"[^a-zA-Z0-9_-]+", "-", (name or "").strip().lower()).strip("-")
        if not clean:
            clean = "general"
        with self._lock:
            if clean not in self._channels:
                self._channels.append(clean)
        get_bus().publish("team.chat.updated", {"channel": clean}, source="messaging")
        return clean

    def messages_for(self, channel: str = "general", recipient_id: str = "") -> list[ChatMessageItem]:
        key = self.thread_key(channel, recipient_id)
        with self._lock:
            return list(self._messages.get(key, []))

    def pinned_messages(self, channel: str = "general", recipient_id: str = "") -> list[ChatMessageItem]:
        key = self.thread_key(channel, recipient_id)
        with self._lock:
            pins = self._pinned_ids.get(key, set())
            return [m for m in self._messages.get(key, []) if m.msg_id in pins or m.pinned]

    def search_messages(self, query: str, channel: str = "general", recipient_id: str = "") -> list[ChatMessageItem]:
        q = (query or "").strip().lower()
        if not q:
            return self.messages_for(channel, recipient_id)
        return [
            m for m in self.messages_for(channel, recipient_id)
            if q in m.content.lower() or q in m.sender_name.lower()
        ]

    def send_chat(
        self,
        content: str,
        *,
        channel: str = "general",
        recipient_id: str = "",
        msg_type: str = "text",
        code_lang: str = "python",
        reply_to_id: str = "",
        reply_preview: str = "",
        attachment: Optional[dict[str, Any]] = None,
    ) -> Optional[ChatMessageItem]:
        if not self._manager.state.is_active:
            return None
        text = (content or "").strip()
        if not text and not attachment:
            return None

        local_id = self._manager.state.local_member_id
        prof = self._manager.state.get_member(local_id)
        sess = self._manager.state.session
        sid = sess.session_id if sess else ""

        ch_clean = (channel or "general").strip().lower()
        if ch_clean not in self._channels and not recipient_id:
            self.create_channel(ch_clean)

        item = ChatMessageItem(
            msg_id=str(uuid.uuid4()),
            session_id=sid,
            sender_id=local_id,
            sender_name=prof.display_name if prof else local_id,
            sender_color=prof.color if prof else "",
            content=text,
            channel=ch_clean,
            recipient_id=recipient_id,
            msg_type=msg_type,
            code_lang=code_lang or "python",
            reply_to_id=reply_to_id,
            reply_preview=reply_preview[:120],
            mentions=extract_mentions(text),
            attachment=attachment,
            delivery_status="sent",
        )

        self._store_message(item)

        payload = item.to_payload()
        payload["action"] = "post"
        env = create_message(
            MessageType.CHAT_MESSAGE,
            local_id,
            payload,
            session_id=sid,
        )
        self._manager.send_message(env)
        get_bus().publish("team.chat.updated", {"msg_id": item.msg_id}, source="messaging")
        return item

    def toggle_pin(self, msg_id: str, channel: str = "general", recipient_id: str = "") -> bool:
        key = self.thread_key(channel, recipient_id)
        pinned_now = False
        with self._lock:
            pins = self._pinned_ids.setdefault(key, set())
            if msg_id in pins:
                pins.remove(msg_id)
                pinned_now = False
            else:
                pins.add(msg_id)
                pinned_now = True
            for m in self._messages.get(key, []):
                if m.msg_id == msg_id:
                    m.pinned = pinned_now

        sess = self._manager.state.session
        env = create_message(
            MessageType.CHAT_MESSAGE,
            self._manager.state.local_member_id,
            {
                "action": "pin",
                "msg_id": msg_id,
                "channel": channel,
                "recipient_id": recipient_id,
                "pinned": pinned_now,
            },
            session_id=sess.session_id if sess else "",
        )
        self._manager.send_message(env)
        get_bus().publish("team.chat.updated", {"msg_id": msg_id, "pinned": pinned_now}, source="messaging")
        return pinned_now

    def _store_message(self, item: ChatMessageItem) -> None:
        key = self.thread_key(item.channel, item.recipient_id)
        with self._lock:
            bucket = self._messages.setdefault(key, [])
            if any(existing.msg_id == item.msg_id for existing in bucket):
                return
            bucket.append(item)
            if item.pinned:
                self._pinned_ids.setdefault(key, set()).add(item.msg_id)

        try:
            self._storage.record_message(
                item.msg_id,
                item.session_id or "lan-session",
                item.sender_id,
                item.content,
                channel=item.channel,
                recipient_id=item.recipient_id,
                msg_type=item.msg_type,
                metadata={
                    "sender_name": item.sender_name,
                    "sender_color": item.sender_color,
                    "code_lang": item.code_lang,
                    "reply_to_id": item.reply_to_id,
                    "reply_preview": item.reply_preview,
                    "mentions": item.mentions,
                    "attachment": item.attachment,
                    "pinned": item.pinned,
                },
            )
        except Exception:  # noqa: BLE001
            pass

    def _on_network_message(self, env: MessageEnvelope) -> None:
        if env.msg_type != MessageType.CHAT_MESSAGE.value:
            return

        p = env.payload or {}
        action = str(p.get("action") or "post")

        if action == "pin":
            target_id = str(p.get("msg_id") or "")
            is_pinned = bool(p.get("pinned", False))
            key = self.thread_key(str(p.get("channel") or "general"), str(p.get("recipient_id") or ""))
            with self._lock:
                pins = self._pinned_ids.setdefault(key, set())
                if is_pinned:
                    pins.add(target_id)
                else:
                    pins.discard(target_id)
                for m in self._messages.get(key, []):
                    if m.msg_id == target_id:
                        m.pinned = is_pinned
            get_bus().publish("team.chat.updated", {"msg_id": target_id}, source="messaging")
            return

        # Ignore echo of our own already-stored message
        if env.sender_id == self._manager.state.local_member_id:
            return

        # If direct message is addressed to someone else, ignore
        recipient = str(p.get("recipient_id") or "")
        local_id = self._manager.state.local_member_id
        if recipient and recipient != local_id and env.sender_id != local_id:
            return

        prof = self._manager.state.get_member(env.sender_id)
        item = ChatMessageItem.from_envelope(
            env,
            default_name=prof.display_name if prof else env.sender_id,
            default_color=prof.color if prof else "",
        )
        # For DM received from peer, store under thread dm:<sender_id>
        if item.recipient_id == local_id:
            item.recipient_id = env.sender_id

        ch_clean = (item.channel or "general").strip().lower()
        with self._lock:
            if ch_clean not in self._channels and not item.recipient_id:
                self._channels.append(ch_clean)

        self._store_message(item)
        get_bus().publish(
            "team.chat.received",
            {"message": item.to_payload(), "sender_id": item.sender_id},
            source="messaging",
        )
        get_bus().publish("team.chat.updated", {"msg_id": item.msg_id}, source="messaging")


_messaging_service: Optional[MessagingService] = None


def get_messaging_service() -> MessagingService:
    global _messaging_service
    if _messaging_service is None:
        _messaging_service = MessagingService()
    return _messaging_service
