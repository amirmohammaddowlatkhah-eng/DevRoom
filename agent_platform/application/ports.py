"""Ports (protocols) that infrastructure and future engines implement.

The application layer only depends on these contracts, so a new model
runtime, persistence backend, or tool executor can be added without touching
the UI or the service.
"""
from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from agent_platform.domain.entities import Conversation, Message


@dataclass(frozen=True, slots=True)
class EngineInfo:
    """Metadata describing an :class:`AgentEngine` implementation."""

    id: str
    display_name: str
    description: str
    available: bool = False
    capabilities: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AgentRequest:
    """Everything an engine needs to produce one assistant turn."""

    run_id: str
    conversation_id: str
    messages: tuple[Message, ...]
    workspace_path: str = ""
    engine_options: Mapping[str, Any] = field(default_factory=dict)


# ``stream`` receives text deltas; engines should call it as tokens arrive.
# ``cancel`` is set by the service when the user stops a run.
StreamCallback = Callable[[str], None]


@runtime_checkable
class AgentEngine(Protocol):
    """A pluggable agent runtime (preview stub, local LLM, remote API, ...)."""

    @property
    def info(self) -> EngineInfo: ...

    def generate(
        self,
        request: AgentRequest,
        stream: StreamCallback,
        cancel: threading.Event,
    ) -> None:
        """Produce an assistant response.

        Implementations must be thread-safe with respect to their own state,
        call ``stream`` for each text delta, and return early when ``cancel``
        is set. Raising an exception marks the run as failed.
        """
        ...


@runtime_checkable
class ConversationRepository(Protocol):
    """Persistence boundary for conversations."""

    def load_all(self) -> list[Conversation]: ...

    def save(self, conversation: Conversation) -> None: ...

    def delete(self, conversation_id: str) -> None: ...
