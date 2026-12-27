"""
Versioned LAN protocol definitions and serialization helpers for DevRoom Team.
Designed for local network (Host-Client) communication without internet dependency.
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Optional

PROTOCOL_VERSION = "1.0.0"
DEFAULT_MAX_PAYLOAD_BYTES = 1024 * 1024  # 1 MB per control/chat frame

# Voice & video frame guard rails (base64 payload lengths on the wire).
MAX_AUDIO_FRAME_B64 = 4096
MAX_VIDEO_FRAME_B64 = 450_000


class ProtocolError(ValueError):
    """Raised when a network message is malformed, unsupported, or invalid."""


class MessageType(str, Enum):
    """Core LAN protocol message types across session, presence, chat, and transfer."""

    # Session & discovery
    HELLO = "session.hello"
    AUTH_REQUEST = "session.auth_request"
    AUTH_RESPONSE = "session.auth_response"
    HEARTBEAT = "session.heartbeat"
    DISCONNECT = "session.disconnect"
    SESSION_CLOSED = "session.closed"
    ERROR = "system.error"

    # Members & permissions
    MEMBER_JOINED = "member.joined"
    MEMBER_LEFT = "member.left"
    MEMBER_ROLE_CHANGED = "member.role_changed"
    MEMBER_COLOR_CHANGED = "member.color_changed"
    MEMBER_MUTED = "member.muted"
    MEMBER_WATCH_CHANGED = "member.watch_changed"
    MEMBER_KICKED = "member.kicked"
    MEMBER_BANNED = "member.banned"

    # Presence & collaboration (for upcoming phases)
    PRESENCE_UPDATE = "presence.update"
    FOLLOW_STATE = "presence.follow_state"
    DOC_SYNC = "collab.doc_sync"

    # Messaging & file transfer (for upcoming phases)
    CHAT_MESSAGE = "chat.message"
    CHAT_ACK = "chat.ack"
    FILE_TRANSFER_META = "transfer.meta"
    FILE_TRANSFER_CHUNK = "transfer.chunk"
    FILE_TRANSFER_COMPLETE = "transfer.complete"

    # Voice, camera & screen-share rooms (low-latency relayed media)
    VOICE_ROOM = "voice.room"
    VOICE_AUDIO = "voice.audio"
    VOICE_VIDEO = "voice.video"

    # Host-shared project tree + host-shared local AI access
    PROJECT_SHARE = "project.share"
    PROJECT_REQUEST = "project.request"
    AI_SHARE = "ai.share"
    # Team shared AI chats and the shared-AI pending request queue
    SESSION_SHARE = "session.share"
    AI_QUEUE = "ai.queue"


@dataclass
class MessageEnvelope:
    """Standard wire envelope for LAN messages."""

    msg_type: str
    sender_id: str
    payload: dict[str, Any] = field(default_factory=dict)
    session_id: str = ""
    token: str = ""
    msg_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: float = field(default_factory=time.time)
    protocol_version: str = PROTOCOL_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self, max_bytes: int = DEFAULT_MAX_PAYLOAD_BYTES) -> str:
        raw = json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":"))
        encoded = raw.encode("utf-8")
        if len(encoded) > max_bytes:
            raise ProtocolError(
                f"Serialized message exceeds limit ({len(encoded)} > {max_bytes} bytes)."
            )
        return raw

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MessageEnvelope":
        if not isinstance(data, dict):
            raise ProtocolError("Message data must be a JSON object.")

        version = str(data.get("protocol_version") or "")
        if not version:
            raise ProtocolError("Missing protocol_version.")
        major = version.split(".", 1)[0]
        expected_major = PROTOCOL_VERSION.split(".", 1)[0]
        if major != expected_major:
            raise ProtocolError(
                f"Incompatible protocol version: {version} (expected {PROTOCOL_VERSION})."
            )

        msg_type = str(data.get("msg_type") or "").strip()
        if not msg_type:
            raise ProtocolError("Missing msg_type.")

        sender_id = str(data.get("sender_id") or "").strip()
        if not sender_id:
            raise ProtocolError("Missing sender_id.")

        payload = data.get("payload")
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            raise ProtocolError("Payload must be a dictionary.")

        msg_id = str(data.get("msg_id") or "").strip()
        if not msg_id:
            raise ProtocolError("Missing msg_id.")

        try:
            ts = float(data.get("timestamp", time.time()))
        except (TypeError, ValueError) as exc:
            raise ProtocolError("Invalid timestamp.") from exc

        return cls(
            msg_type=msg_type,
            sender_id=sender_id,
            payload=payload,
            session_id=str(data.get("session_id") or ""),
            token=str(data.get("token") or ""),
            msg_id=msg_id,
            timestamp=ts,
            protocol_version=version,
        )

    @classmethod
    def from_json(
        cls,
        raw_text: str | bytes,
        max_bytes: int = DEFAULT_MAX_PAYLOAD_BYTES,
    ) -> "MessageEnvelope":
        if isinstance(raw_text, bytes):
            if len(raw_text) > max_bytes:
                raise ProtocolError(
                    f"Incoming frame exceeds size limit ({len(raw_text)} > {max_bytes} bytes)."
                )
            try:
                text = raw_text.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ProtocolError("Invalid UTF-8 frame.") from exc
        elif isinstance(raw_text, str):
            if len(raw_text.encode("utf-8")) > max_bytes:
                raise ProtocolError(
                    f"Incoming frame exceeds size limit ({max_bytes} bytes)."
                )
            text = raw_text
        else:
            raise ProtocolError("Unsupported raw message type.")

        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ProtocolError(f"Malformed JSON frame: {exc}") from exc

        return cls.from_dict(parsed)


def create_message(
    msg_type: MessageType | str,
    sender_id: str,
    payload: Optional[dict[str, Any]] = None,
    *,
    session_id: str = "",
    token: str = "",
) -> MessageEnvelope:
    """Create a normalized protocol envelope."""
    t_val = msg_type.value if isinstance(msg_type, MessageType) else str(msg_type)
    return MessageEnvelope(
        msg_type=t_val,
        sender_id=sender_id,
        payload=dict(payload or {}),
        session_id=session_id,
        token=token,
    )


def parse_message(
    raw: str | bytes | dict[str, Any],
    max_bytes: int = DEFAULT_MAX_PAYLOAD_BYTES,
) -> MessageEnvelope:
    """Parse JSON text, bytes, or a dict into a validated MessageEnvelope."""
    if isinstance(raw, dict):
        return MessageEnvelope.from_dict(raw)
    return MessageEnvelope.from_json(raw, max_bytes=max_bytes)
