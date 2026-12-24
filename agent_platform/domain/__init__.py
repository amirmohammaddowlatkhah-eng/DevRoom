"""Domain entities and events for the standalone Agent workspace."""
from __future__ import annotations

from agent_platform.domain.entities import (
    DEFAULT_CONVERSATION_TITLE,
    DEFAULT_TITLE_MAX_LENGTH,
    MAX_MESSAGE_CHARS,
    Conversation,
    ConversationSummary,
    Message,
    MessageRole,
    MessageStatus,
    RunRecord,
    RunStatus,
    derive_title,
    new_id,
    utc_now,
)
from agent_platform.domain.events import AgentEvent, AgentEventKind

__all__ = [
    "AgentEvent",
    "AgentEventKind",
    "Conversation",
    "ConversationSummary",
    "DEFAULT_CONVERSATION_TITLE",
    "DEFAULT_TITLE_MAX_LENGTH",
    "MAX_MESSAGE_CHARS",
    "Message",
    "MessageRole",
    "MessageStatus",
    "RunRecord",
    "RunStatus",
    "derive_title",
    "new_id",
    "utc_now",
]
