"""Immutable events emitted by the Agent application service."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class AgentEventKind(str, Enum):
    CONVERSATION_CREATED = "conversation.created"
    CONVERSATION_UPDATED = "conversation.updated"
    CONVERSATION_DELETED = "conversation.deleted"
    RUN_STARTED = "run.started"
    RUN_DELTA = "run.delta"
    RUN_FINISHED = "run.finished"


@dataclass(frozen=True, slots=True)
class AgentEvent:
    """A single fact published by :class:`AgentService`.

    Events are deliberately data-only. Listeners (such as the Qt bridge in
    ``ui.agent.workspace``) decide how to marshal them onto their own thread.
    """

    kind: AgentEventKind
    conversation_id: str
    run_id: str | None = None
    message_id: str | None = None
    delta: str = ""
    status: str = ""
    error: str | None = None
    title: str = ""
