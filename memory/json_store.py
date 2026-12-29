"""
JSON-based memory store.
- Global memory in %APPDATA%/DevRoom/memory/global.json
- Each conversation in %APPDATA%/DevRoom/conversations/{id}.json
- Auto-summarizes long conversations (placeholder — implemented in future)
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.constants import CONVERSATIONS_DIR, MEMORY_DIR
from memory.schema import (
    ConversationMemory,
    GlobalMemory,
    SCHEMA_VERSION,
)
from memory.store import MemoryStore

logger = logging.getLogger(__name__)

_GLOBAL_FILE = MEMORY_DIR / "global.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class JsonMemoryStore(MemoryStore):
    def __init__(self) -> None:
        MEMORY_DIR.mkdir(parents=True, exist_ok=True)
        CONVERSATIONS_DIR.mkdir(parents=True, exist_ok=True)
        self._global: GlobalMemory = self._load_global()

    # ── global memory ────────────────────────────────────────────────────
    def _load_global(self) -> GlobalMemory:
        if not _GLOBAL_FILE.exists():
            return GlobalMemory()
        try:
            raw = json.loads(_GLOBAL_FILE.read_text(encoding="utf-8"))
            return GlobalMemory(**raw)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to load global memory; resetting")
            return GlobalMemory()

    def _save_global(self) -> None:
        try:
            tmp = _GLOBAL_FILE.with_suffix(".tmp")
            tmp.write_text(self._global.model_dump_json(indent=2), encoding="utf-8")
            tmp.replace(_GLOBAL_FILE)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to save global memory")

    def global_get(self, key: str) -> Any:
        return self._global.kv.get(key)

    def global_set(self, key: str, value: Any) -> None:
        self._global.kv[key] = value
        self._save_global()

    def add_project(self, name: str, path: str) -> None:
        from memory.schema import ProjectRef
        for p in self._global.projects:
            if p.path == path:
                p.last_opened = _now()
                self._save_global()
                return
        self._global.projects.append(
            ProjectRef(id=str(uuid.uuid4()), name=name, path=path, last_opened=_now())
        )
        self._save_global()

    # ── conversations ────────────────────────────────────────────────────
    def _conv_path(self, conv_id: str) -> Path:
        return CONVERSATIONS_DIR / f"{conv_id}.json"

    def list_conversations(self) -> list[str]:
        """Return conversation ids ordered oldest-first by last update time.

        UUID filenames sort randomly, which made the history dropdown order
        arbitrary; the UI reverses this list to show the newest chat first.
        """
        try:
            paths = list(CONVERSATIONS_DIR.glob("*.json"))
        except OSError:
            return []
        keyed: list[tuple[float, str, str]] = []
        for p in paths:
            try:
                mtime = p.stat().st_mtime
            except OSError:
                mtime = 0.0
            keyed.append((mtime, p.stem, p.stem))
        keyed.sort(key=lambda item: (item[0], item[1]))
        return [stem for _mtime, _tie, stem in keyed]

    def load_conversation(self, conv_id: str) -> Optional[dict]:
        p = self._conv_path(conv_id)
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            logger.exception("Failed to load conversation %s", conv_id)
            return None

    def save_conversation(self, conv_id: str, data: dict) -> None:
        try:
            data.setdefault("version", SCHEMA_VERSION)
            data["updated_at"] = _now()
            if "created_at" not in data or not data["created_at"]:
                data["created_at"] = _now()
            p = self._conv_path(conv_id)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(p)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to save conversation %s", conv_id)

    def delete_conversation(self, conv_id: str) -> None:
        try:
            self._conv_path(conv_id).unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to delete conversation %s", conv_id)

    def clear_global(self) -> None:
        """Forget every saved global memory value and project reference."""
        self._global = GlobalMemory()
        self._save_global()

    def create_conversation(self, title: str = "New Conversation") -> str:
        conv_id = str(uuid.uuid4())
        data = ConversationMemory(id=conv_id, created_at=_now(), title=title).model_dump()
        self.save_conversation(conv_id, data)
        return conv_id


# Singleton
_store: Optional[JsonMemoryStore] = None


def get_json_store() -> JsonMemoryStore:
    global _store
    if _store is None:
        _store = JsonMemoryStore()
    return _store