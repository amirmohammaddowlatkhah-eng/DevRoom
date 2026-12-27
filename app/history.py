"""Persistent load/update event history (JSON Lines under user data)."""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.constants import USER_DATA_ROOT

logger = logging.getLogger(__name__)
_LOCK = threading.Lock()


def history_file() -> Path:
    return USER_DATA_ROOT / "history.jsonl"


def record_event(kind: str, **data: Any) -> dict[str, Any]:
    """Append one event to the history log (never raises)."""
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "kind": str(kind or "event"),
        **data,
    }
    try:
        path = history_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(entry, ensure_ascii=False, default=str)
        with _LOCK:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    except Exception:  # noqa: BLE001
        logger.debug("Could not write history event", exc_info=True)
    return entry


def recent_events(kind: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    path = history_file()
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for line in reversed(lines[-max(1, limit * 4):]):
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict):
            continue
        if kind and item.get("kind") != kind:
            continue
        out.append(item)
        if len(out) >= limit:
            break
    return out


def last_load_report(model: str | Path | None = None) -> dict[str, Any] | None:
    """Newest model-load history entry (optionally filtered by model path/name)."""
    events = recent_events("model_load", limit=100)
    if model is None:
        return events[0] if events else None
    wanted = str(model)
    for event in events:
        if str(event.get("model") or "") == wanted:
            return event
    return None


def clear_history() -> int:
    path = history_file()
    if not path.is_file():
        return 0
    try:
        with _LOCK:
            count = len(path.read_text(encoding="utf-8", errors="replace").splitlines())
            path.unlink()
        return count
    except OSError:
        return 0
