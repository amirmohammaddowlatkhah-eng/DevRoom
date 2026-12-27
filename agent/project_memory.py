"""Long-term per-project memory (decisions, architecture, patterns, notes).

Stored outside the project under ``%APPDATA%/DevRoom/memory/projects/`` so it is
never committed or searched as project code.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.constants import MEMORY_DIR

logger = logging.getLogger(__name__)
_LOCK = threading.RLock()

MEMORY_KINDS = ("note", "decision", "architecture", "pattern", "preference", "fix")


def _resolve_root(root: Path | str | None) -> Optional[Path]:
    if root is not None:
        return Path(root).resolve()
    try:
        from agent.tools.scope import get_project_root

        found = get_project_root()
        return Path(found).resolve() if found else None
    except Exception:  # noqa: BLE001
        return None


def _memory_file(root: Path) -> Path:
    key = hashlib.sha1(str(root).lower().encode("utf-8")).hexdigest()[:16]
    base = MEMORY_DIR / "projects"
    base.mkdir(parents=True, exist_ok=True)
    return base / f"{key}.json"


def _load(root: Path) -> dict[str, Any]:
    path = _memory_file(root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("entries"), list):
            return data
    except (OSError, ValueError):
        pass
    return {"root": str(root), "entries": []}


def _save(root: Path, data: dict[str, Any]) -> None:
    path = _memory_file(root)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def remember_project(
    key: str,
    value: str,
    kind: str = "note",
    *,
    root: Path | str | None = None,
) -> dict[str, Any]:
    key = str(key or "").strip()
    value = str(value or "").strip()
    if not key or not value:
        return {"ok": False, "error": "Both key and value are required."}
    project = _resolve_root(root)
    if project is None:
        return {"ok": False, "error": "No active project — open a project first."}
    kind = str(kind or "note").strip().lower()
    if kind not in MEMORY_KINDS:
        kind = "note"
    with _LOCK:
        data = _load(project)
        entries = data["entries"]
        for entry in entries:
            if entry.get("key", "").lower() == key.lower():
                entry.update({
                    "value": value,
                    "kind": kind,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                })
                break
        else:
            entries.append({
                "id": uuid.uuid4().hex[:10],
                "key": key,
                "value": value,
                "kind": kind,
                "created_at": datetime.now(timezone.utc).isoformat(),
            })
        _save(project, data)
    return {"ok": True, "key": key, "kind": kind, "message": f"Saved project {kind} '{key}'."}


def recall_project(key: str, *, root: Path | str | None = None) -> dict[str, Any]:
    project = _resolve_root(root)
    if project is None:
        return {"ok": False, "error": "No active project — open a project first."}
    with _LOCK:
        data = _load(project)
    wanted = str(key or "").strip().lower()
    for entry in reversed(data["entries"]):
        if entry.get("key", "").lower() == wanted:
            return {"ok": True, "entry": dict(entry)}
    return {"ok": True, "entry": None, "message": f"No project memory for '{key}'."}


def list_project_memory(
    *, root: Path | str | None = None, kind: str | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    project = _resolve_root(root)
    if project is None:
        return []
    with _LOCK:
        data = _load(project)
    entries = list(reversed(data["entries"]))
    if kind:
        entries = [e for e in entries if e.get("kind") == kind]
    return entries[: max(1, int(limit))]


def forget_project(key: str, *, root: Path | str | None = None) -> bool:
    project = _resolve_root(root)
    if project is None:
        return False
    wanted = str(key or "").strip().lower()
    with _LOCK:
        data = _load(project)
        before = len(data["entries"])
        data["entries"] = [e for e in data["entries"] if e.get("key", "").lower() != wanted]
        if len(data["entries"]) == before:
            return False
        _save(project, data)
    return True


def format_project_memory(root: Path | str | None = None, limit: int = 12) -> str:
    entries = list_project_memory(root=root, limit=limit)
    if not entries:
        return ""
    lines = [f"- [{e.get('kind', 'note')}] {e.get('key')}: {e.get('value')}" for e in entries]
    return "\n".join(lines)
