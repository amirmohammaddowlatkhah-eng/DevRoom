# DevRoom — app/updater/changelog.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Read per-version release notes from the bundled CHANGELOG.md (fallback)."""
from __future__ import annotations

import logging
import re
from typing import Optional

from app.constants import PROJECT_ROOT
from app.updater.versioning import normalize_version

log = logging.getLogger("devroom.updater")


def _changelog_candidates():
    return (
        PROJECT_ROOT / "assets" / "CHANGELOG.md",
        PROJECT_ROOT / "CHANGELOG.md",
    )


def changelog_text() -> str:
    """Return the bundled CHANGELOG.md content, or '' when unavailable."""
    for path in _changelog_candidates():
        try:
            if path.is_file():
                return path.read_text(encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            log.debug("Could not read %s: %s", path, exc)
    return ""


def changelog_for_version(version: str) -> str:
    """Extract the markdown section for ``version`` from CHANGELOG.md."""
    wanted = normalize_version(version) or str(version).strip().lstrip("vV")
    text = changelog_text()
    if not text or not wanted:
        return ""
    lines = text.splitlines()
    collected: list[str] = []
    inside = False
    heading = re.compile(r"^##\s+\[?v?([0-9][0-9A-Za-z.\-]*)\]?")
    for line in lines:
        if line.startswith("## "):
            if inside:
                break
            match = heading.match(line)
            if match and normalize_version(match.group(1)) == wanted:
                inside = True
                continue
            continue
        if inside:
            collected.append(line)
    return "\n".join(collected).strip()
