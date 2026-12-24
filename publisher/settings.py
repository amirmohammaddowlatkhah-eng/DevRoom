# DevRoom — publisher/settings.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Persistent settings of the Release Publisher (``%APPDATA%/DevRoom/publisher.json``)."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from app.version import APP_NAME, GITHUB_OWNER, GITHUB_RELEASES_PAGE, GITHUB_REPO, TAGLINE

DEFAULT_TITLE_TEMPLATE = f"{APP_NAME} v{{version}}"

DEFAULT_FOOTER = (
    "---\n"
    "**Download:** `DevRoom-Setup-{version}.exe` — Windows 10/11 x64 installer "
    "(per-user, silent auto-update built in)\n"
    "**Verify:** SHA-256 is in `checksums.txt`\n"
    "\n"
    f"**{TAGLINE}**"
)

DEFAULT_NOTES_TEMPLATE = (
    "### Added\n\n"
    "- \n\n"
    "### Changed\n\n"
    "- \n\n"
    "### Fixed\n\n"
    "- \n"
)

DEFAULT_DESCRIPTION = (
    "DevRoom — AI-Native Python IDE with a fully local offline AI agent (llama.cpp / GGUF), "
    "LAN team collaboration, project manager and silent auto-update. "
    "Free & open-source Windows desktop app built with PySide6 (GPL-3.0). "
    "MADE IN IRAN! Created by SoloDev."
)

DEFAULT_TOPICS = (
    "ai-ide, python-ide, ai-coding-assistant, local-llm, llama-cpp, gguf, offline-ai, "
    "pyside6, qt, desktop-app, windows, code-editor, ai-agent, open-source, free-software, "
    "gplv3, self-update"
)


def _settings_dir() -> Path:
    base = os.environ.get("APPDATA") or os.environ.get("XDG_CONFIG_HOME")
    if base:
        return Path(base) / APP_NAME
    return Path.home() / ".devroom"


SETTINGS_FILE: Path = _settings_dir() / "publisher.json"

DEFAULTS: dict[str, Any] = {
    "owner": GITHUB_OWNER,
    "repo": GITHUB_REPO,
    "branch": "main",
    # account
    "token": "",
    "remember_token": False,
    # page texts
    "title_template": DEFAULT_TITLE_TEMPLATE,
    "footer": DEFAULT_FOOTER,
    "notes_template": DEFAULT_NOTES_TEMPLATE,
    # page settings
    "draft": False,
    "prerelease": False,
    "make_latest": True,
    "save_snapshot": True,
    "update_metadata": True,
    "wait_for_workflow": True,
    "overwrite_existing": False,
    "description": DEFAULT_DESCRIPTION,
    "homepage": GITHUB_RELEASES_PAGE + "/latest",
    "topics": DEFAULT_TOPICS,
    # last used values (not defaults)
    "last_version": "",
    "last_title": "",
    "last_notes": "",
    # remembered state for the "take everything offline / make public again" switch
    "offline_state": {},
}


def load_settings(path: Path | None = None) -> dict[str, Any]:
    """Load settings merged over :data:`DEFAULTS` (never raises)."""
    target = Path(path) if path else SETTINGS_FILE
    data = dict(DEFAULTS)
    try:
        if target.is_file():
            raw = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data.update({k: v for k, v in raw.items() if k in DEFAULTS})
    except Exception:  # noqa: BLE001 — a broken settings file must never block the tool
        pass
    return data


def save_settings(settings: dict[str, Any], path: Path | None = None) -> Path:
    """Persist ``settings`` (best effort) and return the file path."""
    target = Path(path) if path else SETTINGS_FILE
    data = {k: settings.get(k, v) for k, v in DEFAULTS.items()}
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    return target


def parse_topics(value: str | list[str]) -> list[str]:
    """Normalise a comma/space separated topic string to GitHub's topic rules."""
    if isinstance(value, (list, tuple)):
        raw = [str(v) for v in value]
    else:
        raw = str(value or "").replace("\n", ",").split(",")
    topics: list[str] = []
    for item in raw:
        topic = item.strip().lower().replace(" ", "-").replace("_", "-")
        topic = "".join(ch for ch in topic if ch.isalnum() or ch == "-").strip("-")
        if topic and topic not in topics and len(topic) <= 50:
            topics.append(topic)
    return topics[:20]  # GitHub allows at most 20 topics
