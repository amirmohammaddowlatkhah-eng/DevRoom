#!/usr/bin/env python3
# DevRoom — scripts/extract_release_notes.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Extract one version's section from CHANGELOG.md.

Usage:
    python scripts/extract_release_notes.py <version> <output.md>

Used by the Release workflow to fill the GitHub Release body (which is also
what DevRoom's updater shows in the "What's new" dialog after an update).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

# Windows consoles / CI runners may default to a legacy code page (cp1252, cp437).
# Never let a log line crash the release build because of a non-ASCII character.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent
CHANGELOG = ROOT / "CHANGELOG.md"
_HEADING = re.compile(r"^##\s+\[?v?([0-9][0-9A-Za-z.\-]*)\]?")


def _norm(value: str) -> str:
    parts = re.findall(r"\d+", value or "")[:3]
    while len(parts) < 3:
        parts.append("0")
    return ".".join(parts)


def extract(version: str) -> str:
    wanted = _norm(version.lstrip("vV"))
    if not CHANGELOG.is_file():
        return ""
    collected: list[str] = []
    inside = False
    for line in CHANGELOG.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            if inside:
                break
            match = _HEADING.match(line)
            if match and _norm(match.group(1)) == wanted:
                inside = True
            continue
        if inside:
            collected.append(line)
    return "\n".join(collected).strip()


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    version = argv[1].strip()
    notes = extract(version)
    if not notes:
        notes = f"DevRoom v{version.lstrip('vV')}"
    if len(argv) >= 3:
        out = Path(argv[2])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(notes + "\n", encoding="utf-8")
        print(f"Wrote release notes for v{version} -> {out} ({len(notes)} chars)")
    else:
        print(notes)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
