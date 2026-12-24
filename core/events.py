"""
Internal Event Bus.
Decouples modules: UI publishes events, services subscribe.
Designed so a network layer can subscribe later (Phase 2: collaboration).

Thread-safe: publishing is allowed from any thread; subscribers are called on
the publisher's thread. UI subscribers should marshal to the Qt main thread.
"""
from __future__ import annotations

import logging
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from app.constants import EventTopic

logger = logging.getLogger(__name__)


@dataclass
class Event:
    """A single event dispatched on the bus."""
    topic: str
    payload: dict[str, Any] = field(default_factory=dict)
    source: Optional[str] = None  # module name for debugging


Subscriber = Callable[[Event], None]


class EventBus:
    """Simple synchronous pub/sub bus with thread-safe registration."""

    def __init__(self) -> None:
        self._subs: dict[str, list[Subscriber]] = defaultdict(list)
        self._lock = threading.RLock()

    def subscribe(self, topic: str | EventTopic, handler: Subscriber) -> None:
        key = topic.value if isinstance(topic, EventTopic) else topic
        with self._lock:
            if handler not in self._subs[key]:
                self._subs[key].append(handler)

    def unsubscribe(self, topic: str | EventTopic, handler: Subscriber) -> None:
        key = topic.value if isinstance(topic, EventTopic) else topic
        with self._lock:
            if handler in self._subs[key]:
                self._subs[key].remove(handler)

    def publish(self, topic: str | EventTopic, payload: dict[str, Any] | None = None,
                source: str | None = None) -> None:
        key = topic.value if isinstance(topic, EventTopic) else topic
        event = Event(topic=key, payload=payload or {}, source=source)

        with self._lock:
            handlers = list(self._subs.get(key, ()))
            # Also notify wildcard "*" subscribers
            handlers.extend(self._subs.get("*", ()))

        for handler in handlers:
            try:
                handler(event)
            except Exception:  # noqa: BLE001
                logger.exception("Subscriber failed for topic '%s'", key)


# Module-level singleton
_bus: Optional[EventBus] = None


def get_bus() -> EventBus:
    """Return the process-wide event bus."""
    global _bus
    if _bus is None:
        _bus = EventBus()
    return _bus