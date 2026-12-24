"""Framework-free entities for the Agent workspace.

All persistence is expressed through ``to_dict`` / ``from_dict`` so storage
adapters never need to know about domain internals.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any

DEFAULT_CONVERSATION_TITLE = "New conversation"
DEFAULT_TITLE_MAX_LENGTH = 56
MAX_MESSAGE_CHARS = 16_000
PREVIEW_MAX_LENGTH = 120

_WHITESPACE_RE = re.compile(r"\s+")


# ── Helpers ──────────────────────────────────────────────────────────────
def utc_now() -> datetime:
    """Return the current time as a timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    """Return a short, collision-resistant identifier with a readable prefix."""
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _iso(value: datetime) -> str:
    # Microsecond precision keeps lossless round-trips for freshly created entities.
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _parse_dt(raw: Any) -> datetime:
    if not isinstance(raw, str) or not raw:
        raise ValueError("Expected an ISO datetime string")
    value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def derive_title(text: str, max_length: int = DEFAULT_TITLE_MAX_LENGTH) -> str:
    """Create a readable conversation title from the first user message."""
    collapsed = _WHITESPACE_RE.sub(" ", (text or "")).strip()
    if not collapsed:
        return DEFAULT_CONVERSATION_TITLE
    # Strip the most common markdown noise from the very beginning.
    collapsed = collapsed.lstrip("#>*- ").strip() or collapsed
    if len(collapsed) <= max_length:
        return collapsed
    head = collapsed[: max_length - 1]
    if " " in head:
        head = head.rsplit(" ", 1)[0]
    return head.rstrip(" ,.;:-") + "…"


def _preview(text: str, limit: int = PREVIEW_MAX_LENGTH) -> str:
    collapsed = _WHITESPACE_RE.sub(" ", (text or "")).strip()
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1].rstrip() + "…"


# ── Enums ────────────────────────────────────────────────────────────────
class MessageRole(str, Enum):
    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"


class MessageStatus(str, Enum):
    COMPLETE = "complete"
    STREAMING = "streaming"
    CANCELLED = "cancelled"
    FAILED = "failed"

    @property
    def is_terminal(self) -> bool:
        return self is not MessageStatus.STREAMING


class RunStatus(str, Enum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self is not RunStatus.RUNNING


# ── Message ──────────────────────────────────────────────────────────────
@dataclass(slots=True)
class Message:
    id: str
    role: MessageRole
    content: str
    created_at: datetime
    status: MessageStatus = MessageStatus.COMPLETE
    run_id: str | None = None
    error: str | None = None

    @classmethod
    def create(
        cls,
        role: MessageRole,
        content: str = "",
        *,
        created_at: datetime | None = None,
        status: MessageStatus = MessageStatus.COMPLETE,
        run_id: str | None = None,
    ) -> "Message":
        return cls(
            id=new_id("msg"),
            role=role,
            content=content,
            created_at=created_at or utc_now(),
            status=status,
            run_id=run_id,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "role": self.role.value,
            "content": self.content,
            "created_at": _iso(self.created_at),
            "status": self.status.value,
            "run_id": self.run_id,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Message":
        if not isinstance(data, dict):
            raise ValueError("Message must be an object")
        role = MessageRole(str(data.get("role", "")))
        status = MessageStatus(str(data.get("status", MessageStatus.COMPLETE.value)))
        content = data.get("content", "")
        if not isinstance(content, str):
            raise ValueError("Message content must be text")
        message_id = str(data.get("id") or "").strip()
        if not message_id:
            raise ValueError("Message id is required")
        error = data.get("error")
        return cls(
            id=message_id,
            role=role,
            content=content,
            created_at=_parse_dt(data.get("created_at")),
            status=status,
            run_id=str(data["run_id"]) if data.get("run_id") else None,
            error=str(error) if error else None,
        )


# ── Run record ───────────────────────────────────────────────────────────
@dataclass(slots=True)
class RunRecord:
    id: str
    conversation_id: str
    user_message_id: str
    assistant_message_id: str
    engine_id: str
    engine_name: str
    started_at: datetime
    status: RunStatus = RunStatus.RUNNING
    finished_at: datetime | None = None
    error: str | None = None

    @property
    def duration_ms(self) -> int | None:
        if self.finished_at is None:
            return None
        delta = self.finished_at - self.started_at
        return max(0, int(delta.total_seconds() * 1000))

    def finish(
        self,
        status: RunStatus,
        *,
        at: datetime | None = None,
        error: str | None = None,
    ) -> None:
        self.status = status
        self.finished_at = at or utc_now()
        self.error = error

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "conversation_id": self.conversation_id,
            "user_message_id": self.user_message_id,
            "assistant_message_id": self.assistant_message_id,
            "engine_id": self.engine_id,
            "engine_name": self.engine_name,
            "started_at": _iso(self.started_at),
            "finished_at": _iso(self.finished_at) if self.finished_at else None,
            "status": self.status.value,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RunRecord":
        if not isinstance(data, dict):
            raise ValueError("RunRecord must be an object")
        run_id = str(data.get("id") or "").strip()
        if not run_id:
            raise ValueError("RunRecord id is required")
        finished_raw = data.get("finished_at")
        error = data.get("error")
        return cls(
            id=run_id,
            conversation_id=str(data.get("conversation_id") or ""),
            user_message_id=str(data.get("user_message_id") or ""),
            assistant_message_id=str(data.get("assistant_message_id") or ""),
            engine_id=str(data.get("engine_id") or "unknown"),
            engine_name=str(data.get("engine_name") or "Unknown runtime"),
            started_at=_parse_dt(data.get("started_at")),
            status=RunStatus(str(data.get("status", RunStatus.SUCCEEDED.value))),
            finished_at=_parse_dt(finished_raw) if finished_raw else None,
            error=str(error) if error else None,
        )


# ── Summaries ────────────────────────────────────────────────────────────
@dataclass(frozen=True, slots=True)
class ConversationSummary:
    """Lightweight projection used by list views and navigation."""

    id: str
    title: str
    preview: str
    created_at: datetime
    updated_at: datetime
    pinned: bool = False
    message_count: int = 0
    workspace_path: str = ""
    is_running: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "preview": self.preview,
            "created_at": _iso(self.created_at),
            "updated_at": _iso(self.updated_at),
            "pinned": self.pinned,
            "message_count": self.message_count,
            "workspace_path": self.workspace_path,
            "is_running": self.is_running,
        }


# ── Conversation ─────────────────────────────────────────────────────────
@dataclass(slots=True)
class Conversation:
    id: str
    title: str
    created_at: datetime
    updated_at: datetime
    pinned: bool = False
    workspace_path: str = ""
    messages: list[Message] = field(default_factory=list)
    runs: list[RunRecord] = field(default_factory=list)

    @classmethod
    def create(
        cls,
        title: str = DEFAULT_CONVERSATION_TITLE,
        *,
        workspace_path: str = "",
        created_at: datetime | None = None,
    ) -> "Conversation":
        now = created_at or utc_now()
        return cls(
            id=new_id("conv"),
            title=title,
            created_at=now,
            updated_at=now,
            workspace_path=workspace_path,
        )

    # ── read helpers ─────────────────────────────────────────────────────
    @property
    def last_message(self) -> Message | None:
        return self.messages[-1] if self.messages else None

    @property
    def last_preview(self) -> str:
        for message in reversed(self.messages):
            if message.role is MessageRole.SYSTEM:
                continue
            if message.content.strip():
                return _preview(message.content)
            if message.status is MessageStatus.FAILED and message.error:
                return _preview(f"Run failed: {message.error}")
        return "No messages yet"

    def to_summary(self, *, is_running: bool = False) -> ConversationSummary:
        return ConversationSummary(
            id=self.id,
            title=self.title,
            preview=self.last_preview,
            created_at=self.created_at,
            updated_at=self.updated_at,
            pinned=self.pinned,
            message_count=len(self.messages),
            workspace_path=self.workspace_path,
            is_running=is_running,
        )

    # ── mutation helpers ─────────────────────────────────────────────────
    def touch(self, at: datetime | None = None) -> None:
        self.updated_at = at or utc_now()

    def message_by_id(self, message_id: str) -> Message | None:
        for message in self.messages:
            if message.id == message_id:
                return message
        return None

    def run_by_id(self, run_id: str) -> RunRecord | None:
        for run in self.runs:
            if run.id == run_id:
                return run
        return None

    # ── persistence ──────────────────────────────────────────────────────
    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "created_at": _iso(self.created_at),
            "updated_at": _iso(self.updated_at),
            "pinned": bool(self.pinned),
            "workspace_path": self.workspace_path,
            "messages": [m.to_dict() for m in self.messages],
            "runs": [r.to_dict() for r in self.runs],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Conversation":
        if not isinstance(data, dict):
            raise ValueError("Conversation must be an object")
        conv_id = str(data.get("id") or "").strip()
        if not conv_id:
            raise ValueError("Conversation id is required")
        raw_messages = data.get("messages") or []
        raw_runs = data.get("runs") or []
        if not isinstance(raw_messages, list) or not isinstance(raw_runs, list):
            raise ValueError("Conversation messages/runs must be lists")
        messages = [Message.from_dict(m) for m in raw_messages]
        runs = [RunRecord.from_dict(r) for r in raw_runs]
        title = str(data.get("title") or DEFAULT_CONVERSATION_TITLE)
        workspace = data.get("workspace_path") or ""
        return cls(
            id=conv_id,
            title=title,
            created_at=_parse_dt(data.get("created_at")),
            updated_at=_parse_dt(data.get("updated_at")),
            pinned=bool(data.get("pinned", False)),
            workspace_path=str(workspace),
            messages=messages,
            runs=runs,
        )
