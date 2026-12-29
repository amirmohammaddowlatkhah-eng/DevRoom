"""Per-turn undo / checkpoint support for agent file edits.

Every tool-driven file mutation made by :mod:`core.file_ops` while an agent turn
is active is journaled: existing files are snapshotted, newly created paths are
recorded, deletions are saved (files and directories) and moves are tracked.
:func:`undo_last_turn` replays the newest journal in reverse and restores the
project to its state before that turn.

Journals live under ``%APPDATA%/DevRoom/agent/checkpoints/<project>/<turn>/``.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.constants import AGENT_DATA_DIR

logger = logging.getLogger(__name__)
_LOCK = threading.RLock()
_ACTIVE: contextvars.ContextVar[Optional["TurnRecorder"]] = contextvars.ContextVar(
    "devroom_agent_checkpoint", default=None
)


def checkpoint_root() -> Path:
    return AGENT_DATA_DIR / "checkpoints"


def _project_key(root: Path) -> str:
    return hashlib.sha1(str(root.resolve()).lower().encode("utf-8")).hexdigest()[:16]


class TurnRecorder:
    """Journal for one agent turn; persists its manifest after every change."""

    def __init__(self, root: Path, user_message: str = "") -> None:
        self.root = Path(root).resolve()
        self.user_message = str(user_message or "")[:500]
        self.turn_id = uuid.uuid4().hex[:12]
        self.created_at = datetime.now(timezone.utc).isoformat()
        self.dir = checkpoint_root() / _project_key(self.root) / self.turn_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.changes: list[dict[str, Any]] = []
        self._seq = 0
        self._save()
        self._token = _ACTIVE.set(self)
        self._closed = False

    def _save(self) -> None:
        data = {
            "turn_id": self.turn_id,
            "root": str(self.root),
            "created_at": self.created_at,
            "user_message": self.user_message,
            "changes": self.changes,
        }
        try:
            tmp = self.dir / "manifest.tmp"
            tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.dir / "manifest.json")
        except OSError:
            logger.debug("Could not persist checkpoint manifest", exc_info=True)

    def _next_snapshot(self, path: Path, *, is_dir: bool = False) -> str:
        self._seq += 1
        name = f"{self._seq:03d}_{path.name}"
        dest = self.dir / name
        if is_dir:
            shutil.copytree(path, dest, dirs_exist_ok=True)
        else:
            shutil.copy2(path, dest)
        return name

    def record_update(self, path: Path | str) -> None:
        p = Path(path).resolve()
        if not p.exists():
            return
        is_dir = p.is_dir()
        try:
            self.changes.append({
                "kind": "update",
                "path": str(p),
                "snapshot": self._next_snapshot(p, is_dir=is_dir),
                "is_dir": is_dir,
            })
            self._save()
        except OSError:
            logger.debug("Could not snapshot %s for undo", p, exc_info=True)

    def record_created(self, path: Path | str, *, is_dir: bool = False) -> None:
        p = Path(path).resolve()
        if p.exists() and not is_dir:
            # Overwriting/replacing an existing file: keep its previous content.
            self.record_update(p)
            return
        self.changes.append({"kind": "created", "path": str(p), "is_dir": bool(is_dir)})
        self._save()

    def record_deleted(self, path: Path | str) -> None:
        p = Path(path).resolve()
        if p.is_dir():
            snap = self._next_snapshot(p, is_dir=True)
            self.changes.append({"kind": "deleted", "path": str(p), "is_dir": True, "snapshot": snap})
        elif p.is_file():
            snap = self._next_snapshot(p)
            self.changes.append({"kind": "deleted", "path": str(p), "is_dir": False, "snapshot": snap})
        self._save()

    def record_moved(self, src: Path | str, dst: Path | str) -> None:
        self.changes.append({
            "kind": "moved",
            "path": str(Path(src).resolve()),
            "dst": str(Path(dst).resolve()),
        })
        self._save()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            _ACTIVE.reset(self._token)
        except ValueError:
            pass
        self._save()


def current_recorder() -> Optional[TurnRecorder]:
    return _ACTIVE.get()


def begin_turn(root: Path | str, user_message: str = "") -> TurnRecorder:
    """Start a checkpoint journal for a new agent turn."""
    active = _ACTIVE.get()
    if active is not None:
        active.close()
    return TurnRecorder(Path(root), user_message)


def end_turn() -> None:
    active = _ACTIVE.get()
    if active is not None:
        active.close()


def _project_turns_dir(root: Path) -> Path:
    return checkpoint_root() / _project_key(Path(root))


def _load_manifest(turn_dir: Path) -> Optional[dict[str, Any]]:
    try:
        data = json.loads((turn_dir / "manifest.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def list_turns(root: Path | str) -> list[dict[str, Any]]:
    """Return stored turns for *root*, newest first."""
    base = _project_turns_dir(Path(root))
    if not base.is_dir():
        return []
    turns: list[dict[str, Any]] = []
    for turn_dir in base.iterdir():
        if not turn_dir.is_dir():
            continue
        manifest = _load_manifest(turn_dir)
        if manifest:
            manifest["_dir"] = str(turn_dir)
            turns.append(manifest)
    turns.sort(key=lambda m: str(m.get("created_at") or ""), reverse=True)
    return turns


def _apply_reverse(turn_dir: Path, manifest: dict[str, Any]) -> tuple[int, list[str]]:
    restored = 0
    errors: list[str] = []
    for change in reversed(manifest.get("changes") or []):
        kind = str(change.get("kind") or "")
        path = Path(str(change.get("path") or ""))
        snapshot = change.get("snapshot")
        try:
            if kind == "update" and snapshot:
                src = turn_dir / str(snapshot)
                if src.is_dir():
                    if path.exists():
                        shutil.rmtree(path, ignore_errors=True)
                    shutil.copytree(src, path)
                    restored += 1
                elif src.is_file():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, path)
                    restored += 1
            elif kind == "created":
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
                elif path.exists():
                    path.unlink()
                restored += 1
            elif kind == "deleted" and snapshot:
                src = turn_dir / str(snapshot)
                if change.get("is_dir"):
                    if src.is_dir():
                        shutil.copytree(src, path, dirs_exist_ok=True)
                        restored += 1
                elif src.is_file():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, path)
                    restored += 1
            elif kind == "moved":
                dst = Path(str(change.get("dst") or ""))
                if dst.exists() and dst != path:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    if path.is_dir() and not path.is_symlink():
                        shutil.rmtree(path)
                    elif path.exists():
                        path.unlink()
                    shutil.move(str(dst), str(path))
                    restored += 1
        except OSError as exc:
            errors.append(f"{path}: {exc}")
    return restored, errors


def undo_last_turn(root: Path | str) -> dict[str, Any]:
    """Undo the newest agent turn for *root*. Returns a summary dict."""
    root_path = Path(root).resolve()
    with _LOCK:
        active = _ACTIVE.get()
        if active is not None and active.root == root_path:
            active.close()
        turns = list_turns(root_path)
        if not turns:
            return {"ok": False, "error": "No agent checkpoint was found for this project.", "restored": 0}
        manifest = turns[0]
        turn_dir = Path(str(manifest["_dir"]))
        restored, errors = _apply_reverse(turn_dir, manifest)
        if errors:
            logger.warning("Undo finished with %d error(s)", len(errors))
        else:
            shutil.rmtree(turn_dir, ignore_errors=True)
        return {
            "ok": not errors,
            "turn_id": manifest.get("turn_id"),
            "user_message": manifest.get("user_message", ""),
            "changes": len(manifest.get("changes") or []),
            "restored": restored,
            "errors": errors,
        }


def discard_last_turn(root: Path | str) -> bool:
    """Forget (without applying) the newest checkpoint for *root*."""
    turns = list_turns(root)
    if not turns:
        return False
    shutil.rmtree(Path(str(turns[0]["_dir"])), ignore_errors=True)
    return True
