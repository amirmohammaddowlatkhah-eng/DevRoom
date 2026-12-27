"""Pending-request queue for the host-shared AI (team visibility)."""
from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from core.events import get_bus


class TeamAIQueue:
    def __init__(self, *, max_pending: int = 50) -> None:
        self._lock = threading.RLock()
        self._items: list[dict[str, Any]] = []
        self._max_pending = max(1, int(max_pending))

    def _publish(self, action: str, item: Optional[dict[str, Any]] = None) -> None:
        try:
            get_bus().publish(
                "team.ai.queue",
                {"action": action, "item": item, "stats": self.stats()},
                source="team.ai_queue",
            )
        except Exception:  # noqa: BLE001
            pass

    def enqueue(self, member_id: str, prompt: str = "", *, priority: int = 0) -> dict[str, Any]:
        with self._lock:
            if len(self._items) >= self._max_pending:
                raise RuntimeError("The shared AI request queue is full — try again shortly.")
            item = {
                "id": uuid.uuid4().hex[:10],
                "member_id": str(member_id or "unknown"),
                "prompt": str(prompt or "")[:400],
                "priority": int(priority),
                "status": "waiting",
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            self._items.append(item)
            self._items.sort(key=lambda it: (-it["priority"], it["created_at"]))
        self._publish("enqueued", item)
        return dict(item)

    def start_next(self) -> Optional[dict[str, Any]]:
        with self._lock:
            for item in self._items:
                if item["status"] == "waiting":
                    item["status"] = "running"
                    started = dict(item)
                    break
            else:
                return None
        self._publish("started", started)
        return started

    def complete(self, item_id: str, *, ok: bool = True) -> bool:
        with self._lock:
            for item in self._items:
                if item["id"] == item_id:
                    item["status"] = "done" if ok else "failed"
                    done = dict(item)
                    self._items = [it for it in self._items if it["id"] != item_id]
                    break
            else:
                return False
        self._publish("completed", done)
        return True

    def cancel(self, item_id: str) -> bool:
        with self._lock:
            for item in self._items:
                if item["id"] == item_id and item["status"] == "waiting":
                    self._items = [it for it in self._items if it["id"] != item_id]
                    break
            else:
                return False
        self._publish("cancelled", item)
        return True

    def clear(self) -> int:
        """Remove every pending/running item (e.g. when a team session ends)."""
        with self._lock:
            removed = len(self._items)
            self._items = []
        if removed:
            self._publish("cleared", None)
        return removed

    def cancel_for_member(self, item_id: str, member_id: str) -> bool:
        """Cancel a waiting item only when it belongs to *member_id*."""
        with self._lock:
            for item in self._items:
                if (
                    item["id"] == item_id
                    and item["status"] == "waiting"
                    and item["member_id"] == str(member_id)
                ):
                    self._items = [it for it in self._items if it["id"] != item_id]
                    break
            else:
                return False
        self._publish("cancelled", item)
        return True

    def pending(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(it) for it in self._items]

    def stats(self) -> dict[str, Any]:
        with self._lock:
            waiting = sum(1 for it in self._items if it["status"] == "waiting")
            running = sum(1 for it in self._items if it["status"] == "running")
            return {"waiting": waiting, "running": running, "total": len(self._items)}


_queue: Optional[TeamAIQueue] = None
_lock = threading.Lock()


def get_team_ai_queue() -> TeamAIQueue:
    global _queue
    if _queue is None:
        with _lock:
            if _queue is None:
                _queue = TeamAIQueue()
    return _queue
