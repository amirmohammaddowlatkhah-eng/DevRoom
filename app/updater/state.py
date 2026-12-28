# DevRoom — app/updater/state.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Persistent updater state stored in %APPDATA%/DevRoom/updater_state.json."""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable

from app.constants import USER_DATA_ROOT

log = logging.getLogger("devroom.updater")

STATE_FILE: Path = USER_DATA_ROOT / "updater_state.json"

_LOCK = threading.RLock()

# Shape of the state document:
# {
#   "etag": "W/\"...\"",                     # last ETag from the GitHub API
#   "last_check": 1766500000.0,              # unix time of last successful check
#   "pending": {                             # a verified update ready to install
#       "version": "0.0.4",
#       "notes": "markdown release notes",
#       "page_url": "https://github.com/...",
#       "installer": "C:/.../updates/DevRoom-Setup-0.0.4.exe",
#       "installer_name": "DevRoom-Setup-0.0.4.exe",
#       "sha256": "...",
#   } | None,
#   "whats_new": {"version": "0.0.4", "notes": "...", "page_url": "..."} | None,
# }
_EMPTY: dict[str, Any] = {"etag": None, "last_check": 0.0, "pending": None, "whats_new": None}


def load_state() -> dict[str, Any]:
    """Return the updater state (never raises)."""
    with _LOCK:
        state = dict(_EMPTY)
        try:
            if STATE_FILE.exists():
                raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    state.update(raw)
        except Exception as exc:  # noqa: BLE001
            log.debug("Could not read updater state: %s", exc)
        return state


def save_state(state: dict[str, Any]) -> None:
    """Atomically persist the updater state (never raises)."""
    with _LOCK:
        try:
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = STATE_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(STATE_FILE)
        except Exception as exc:  # noqa: BLE001
            log.debug("Could not write updater state: %s", exc)


def update_state(mutator: Callable[[dict[str, Any]], Any]) -> dict[str, Any]:
    """Atomically read, mutate in place and persist the updater state.

    The module lock is held for the whole read-modify-write cycle so a
    concurrent check and background staging cannot overwrite each other.
    """
    with _LOCK:
        state = load_state()
        mutator(state)
        save_state(state)
        return state


def touch_last_check(state: dict[str, Any] | None = None) -> None:
    """Record that a check just happened."""
    with _LOCK:
        st = state if state is not None else load_state()
        st["last_check"] = time.time()
        save_state(st)
