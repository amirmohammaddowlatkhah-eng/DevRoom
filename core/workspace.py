"""
Workspace manager.
Tracks the currently open project folder, recent projects,
and provides a bridge between UI and file operations.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional

from app.constants import USER_DATA_ROOT, EventTopic
from core.events import get_bus

logger = logging.getLogger(__name__)

_RECENT_FILE = USER_DATA_ROOT / "recent_projects.json"
_MAX_RECENT = 20


class Workspace:
    """Holds the currently open project root and recent-project list."""

    def __init__(self) -> None:
        self._root: Optional[Path] = None
        self._recent: list[str] = []
        self._load_recent()

    # ── properties ───────────────────────────────────────────────────────
    @property
    def root(self) -> Optional[Path]:
        return self._root

    @property
    def is_open(self) -> bool:
        return self._root is not None and self._root.exists()

    @property
    def name(self) -> str:
        return self._root.name if self._root else "No project"

    # ── open / close ─────────────────────────────────────────────────────
    def open(self, path: str | Path) -> bool:
        p = Path(path).resolve()
        if not p.exists() or not p.is_dir():
            logger.warning("Cannot open workspace: %s (not a directory)", p)
            return False
        self._root = p
        self._add_recent(p)
        get_bus().publish(EventTopic.PROJECT_OPENED, {"path": str(p)}, source="workspace")
        logger.info("Workspace opened: %s", p)
        return True

    def close(self) -> None:
        if self._root:
            get_bus().publish(EventTopic.PROJECT_CLOSED, {"path": str(self._root)}, source="workspace")
            logger.info("Workspace closed: %s", self._root)
        self._root = None

    # ── recent projects ──────────────────────────────────────────────────
    def _load_recent(self) -> None:
        try:
            if _RECENT_FILE.exists():
                data = json.loads(_RECENT_FILE.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    self._recent = [p for p in data if isinstance(p, str) and Path(p).exists()]
        except Exception:  # noqa: BLE001
            logger.exception("Failed to load recent projects")

    def _save_recent(self) -> None:
        try:
            USER_DATA_ROOT.mkdir(parents=True, exist_ok=True)
            _RECENT_FILE.write_text(json.dumps(self._recent, indent=2), encoding="utf-8")
        except Exception:  # noqa: BLE001
            logger.exception("Failed to save recent projects")

    def _add_recent(self, path: Path) -> None:
        s = str(path)
        if s in self._recent:
            self._recent.remove(s)
        self._recent.insert(0, s)
        self._recent = self._recent[:_MAX_RECENT]
        self._save_recent()

    def recent(self) -> list[str]:
        return list(self._recent)


# Singleton
_workspace: Optional[Workspace] = None


def get_workspace() -> Workspace:
    global _workspace
    if _workspace is None:
        _workspace = Workspace()
    return _workspace