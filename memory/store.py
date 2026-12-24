"""
Abstract interface for memory storage.
Allows swapping JSON storage for SQLite/cloud later.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional


class MemoryStore(ABC):
    """Abstract memory store."""

    # ── global memory ────────────────────────────────────────────────────
    @abstractmethod
    def global_get(self, key: str) -> Any:
        ...

    @abstractmethod
    def global_set(self, key: str, value: Any) -> None:
        ...

    # ── conversations ────────────────────────────────────────────────────
    @abstractmethod
    def list_conversations(self) -> list[str]:
        ...

    @abstractmethod
    def load_conversation(self, conv_id: str) -> Optional[dict]:
        ...

    @abstractmethod
    def save_conversation(self, conv_id: str, data: dict) -> None:
        ...

    @abstractmethod
    def delete_conversation(self, conv_id: str) -> None:
        ...