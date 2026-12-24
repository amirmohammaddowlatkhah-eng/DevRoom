"""Atomic JSON persistence for Agent conversations.

Storage format (schema version 1)::

    {
      "schema_version": 1,
      "updated_at": "2026-12-21T10:00:00.000+00:00",
      "conversations": [ ...Conversation.to_dict()... ]
    }

The repository keeps an in-memory copy and rewrites the file atomically
(write to a sibling temp file, then ``os.replace``) on every change. A corrupt
or newer-schema file is quarantined instead of silently overwritten.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_platform.domain.entities import Conversation, utc_now

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1


class JsonConversationRepository:
    """File-backed :class:`ConversationRepository` implementation."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._lock = threading.RLock()
        self._items: dict[str, dict[str, Any]] = {}
        self._load()

    @property
    def path(self) -> Path:
        return self._path

    # ── Protocol ─────────────────────────────────────────────────────────
    def load_all(self) -> list[Conversation]:
        with self._lock:
            raw_items = [copy.deepcopy(raw) for raw in self._items.values()]
        conversations: list[Conversation] = []
        for raw in raw_items:
            try:
                conversations.append(Conversation.from_dict(raw))
            except Exception:  # noqa: BLE001 - skip damaged records, keep the rest
                logger.warning("Skipping unreadable conversation record", exc_info=True)
        return conversations

    def save(self, conversation: Conversation) -> None:
        with self._lock:
            self._items[conversation.id] = copy.deepcopy(conversation.to_dict())
            self._flush_locked()

    def delete(self, conversation_id: str) -> None:
        with self._lock:
            if conversation_id not in self._items:
                return
            self._items.pop(conversation_id, None)
            self._flush_locked()

    # ── Loading / recovery ───────────────────────────────────────────────
    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            raw_text = self._path.read_text(encoding="utf-8")
            payload = json.loads(raw_text)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            logger.exception("Agent conversation store is unreadable; quarantining it")
            self._quarantine("corrupt")
            return

        if not isinstance(payload, dict):
            logger.error("Agent conversation store has an unexpected root type; quarantining it")
            self._quarantine("corrupt")
            return

        version = payload.get("schema_version", 1)
        if not isinstance(version, int) or version > SCHEMA_VERSION:
            logger.error(
                "Agent conversation store schema v%s is newer than supported v%s; quarantining it",
                version,
                SCHEMA_VERSION,
            )
            self._quarantine(f"unsupported-v{version}")
            return

        raw_items = payload.get("conversations", [])
        if not isinstance(raw_items, list):
            logger.error("Agent conversation store 'conversations' is not a list; quarantining it")
            self._quarantine("corrupt")
            return

        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            conversation_id = raw.get("id")
            if isinstance(conversation_id, str) and conversation_id.strip():
                self._items[conversation_id] = copy.deepcopy(raw)

    def _quarantine(self, reason: str) -> None:
        """Move an unusable store aside so new data never overwrites it."""
        self._items.clear()
        if not self._path.exists():
            return
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        target = self._path.with_name(f"{self._path.name}.{reason}-{stamp}.bak")
        try:
            os.replace(self._path, target)
            logger.warning("Quarantined agent conversation store to %s", target)
        except OSError:
            logger.exception("Could not quarantine agent conversation store")

    # ── Persistence ──────────────────────────────────────────────────────
    def _flush_locked(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": SCHEMA_VERSION,
            "updated_at": utc_now().isoformat(timespec="milliseconds"),
            "conversations": list(self._items.values()),
        }
        tmp_path = self._path.with_name(f"{self._path.name}.{os.getpid()}.tmp")
        try:
            tmp_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp_path, self._path)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
