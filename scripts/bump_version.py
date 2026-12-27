#!/usr/bin/env python3
# DevRoom — scripts/bump_version.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Semantic-version bump + CHANGELOG.md release automation.

Usage:
    python scripts/bump_version.py patch|minor|major [--date YYYY-MM-DD]
    python scripts/bump_version.py --version 0.0.5 [--notes-file notes.md]
    python scripts/bump_version.py --check

What a bump does (single command, no manual edits):
1. Raises ``APP_VERSION`` / ``APP_VERSION_NUMERIC`` in ``app/version.py``.
2. Moves everything under ``## [Unreleased]`` into a new dated
   ``## [<version>] - <date>`` section in ``CHANGELOG.md`` and resets the
   Unreleased placeholder.
3. Adds the compare/tag links at the bottom of ``CHANGELOG.md``.

``--check`` (used by CI/release) only verifies that the current
``APP_VERSION`` has a non-empty, dated changelog section.
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import date as _date
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
VERSION_FILE = Path("app/version.py")
CHANGELOG_FILE = Path("CHANGELOG.md")
PLACEHOLDER = "_Nothing yet — new features and fixes for the next release go here._"
GITHUB_REPO_URL = "https://github.com/amirmohammaddowlatkhah-eng/DevRoom"
_SECTION_RE = re.compile(r"^## \[([^\]]+)\](?: - (\d{4}-\d{2}-\d{2}))?\s*$", re.M)


def parse_semver(text: str) -> tuple[int, int, int]:
    match = re.match(r"^\s*v?(\d+)\.(\d+)\.(\d+)", str(text))
    if not match:
        raise ValueError(f"Not a semantic version: {text!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def semver_bump(current: str, part: str) -> str:
    major, minor, patch = parse_semver(current)
    part = str(part or "patch").strip().lower()
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    if part == "patch":
        return f"{major}.{minor}.{patch + 1}"
    raise ValueError("part must be major, minor or patch")


def update_version_source(text: str, new_version: str) -> str:
    major, minor, patch = parse_semver(new_version)
    text, count = re.subn(
        r'^APP_VERSION\s*=\s*"[^"]*"', f'APP_VERSION = "{new_version}"', text, count=1, flags=re.M
    )
    if count != 1:
        raise ValueError("APP_VERSION assignment not found in app/version.py")
    text, count = re.subn(
        r"^APP_VERSION_NUMERIC\s*=\s*\([^)]*\)",
        f"APP_VERSION_NUMERIC = ({major}, {minor}, {patch}, 0)",
        text,
        count=1,
        flags=re.M,
    )
    if count != 1:
        raise ValueError("APP_VERSION_NUMERIC assignment not found in app/version.py")
    return text


def _section_span(text: str, heading: str) -> tuple[int, int] | None:
    """Return (body_start, section_end) for ``## [heading]`` if present."""
    pattern = re.compile(rf"^## \[{re.escape(heading)}\][^\n]*\n", re.M)
    match = pattern.search(text)
    if not match:
        return None
    body_start = match.end()
    next_match = _SECTION_RE.search(text, body_start)
    end = next_match.start() if next_match else len(text)
    return body_start, end


def extract_unreleased(text: str) -> str:
    span = _section_span(text, "Unreleased")
    if span is None:
        return ""
    return text[span[0]:span[1]].strip()


def is_placeholder(body: str) -> bool:
    clean = "\n".join(line.strip() for line in str(body or "").splitlines() if line.strip())
    return not clean or clean == PLACEHOLDER


def prepare_changelog(
    text: str, old_version: str, new_version: str, release_date: str, notes: Optional[str] = None
) -> str:
    """Return CHANGELOG.md text with the Unreleased section promoted."""
    if _section_span(text, new_version) is not None:
        raise ValueError(f"CHANGELOG.md already has a section for {new_version}")
    body = (notes or "").strip() or extract_unreleased(text)
    if is_placeholder(body):
        raise ValueError(
            "No Unreleased entries found in CHANGELOG.md — add notes first "
            "(or pass --notes-file)."
        )
    body = body.replace(PLACEHOLDER, "").strip()
    # Reset Unreleased to placeholder.
    unreleased_pattern = re.compile(r"(^## \[Unreleased\][^\n]*\n)(.*?)(?=^## \[)", re.M | re.S)
    replacement = f"## [Unreleased]\n\n{PLACEHOLDER}\n\n"
    if not unreleased_pattern.search(text):
        raise ValueError("CHANGELOG.md has no '## [Unreleased]' section")
    text = unreleased_pattern.sub(lambda m: replacement, text, count=1)
    # Insert the new release section right after Unreleased.
    new_section = f"## [{new_version}] - {release_date}\n\n{body}\n\n"
    marker = f"## [Unreleased]\n\n{PLACEHOLDER}\n\n"
    text = text.replace(marker, marker + new_section, 1)
    # Update links at the bottom, keeping the repository URL already used.
    unreleased_link = re.search(r"^\[Unreleased\]:\s*(\S+)", text, re.M)
    if unreleased_link:
        old_url = unreleased_link.group(1)
        new_url = old_url.replace(f"v{old_version}", f"v{new_version}")
        if new_url == old_url:
            new_url = f"{GITHUB_REPO_URL}/compare/v{new_version}...HEAD"
        text = text[:unreleased_link.start(1)] + new_url + text[unreleased_link.end(1):]
    else:
        text = text.rstrip() + f"\n[Unreleased]: {GITHUB_REPO_URL}/compare/v{new_version}...HEAD\n"
    # Derive the new tag URL from the previous tag link when one exists.
    tag_base = f"{GITHUB_REPO_URL}/releases/tag"
    old_tag = re.search(rf"^\[{re.escape(old_version)}\]:\s*(\S+)", text, re.M)
    if old_tag:
        candidate = old_tag.group(1).replace(f"v{old_version}", f"v{new_version}")
        if candidate != old_tag.group(1):
            tag_base = candidate[: candidate.rfind("/")]
    tag_link = f"[{new_version}]: {tag_base}/v{new_version}"
    if tag_link not in text:
        text = text.rstrip() + "\n" + tag_link + "\n"
    return text


def check_changelog(text: str, version: str) -> tuple[bool, str]:
    span = _section_span(text, version)
    if span is None:
        return False, f"CHANGELOG.md has no section for version {version}"
    heading_match = re.search(rf"^## \[{re.escape(version)}\] - (\d{{4}}-\d{{2}}-\d{{2}})", text, re.M)
    if not heading_match:
        return False, f"CHANGELOG.md section [{version}] has no date"
    body = text[span[0]:span[1]].strip()
    if is_placeholder(body):
        return False, f"CHANGELOG.md section [{version}] is empty"
    return True, f"CHANGELOG.md has notes for {version} ({heading_match.group(1)})"


def _read_version(root: Path) -> str:
    text = (root / VERSION_FILE).read_text(encoding="utf-8")
    match = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', text, re.M)
    if not match:
        raise ValueError("APP_VERSION not found")
    return match.group(1)


def bump_version(
    root: Path | str = ROOT,
    *,
    part: Optional[str] = None,
    version: Optional[str] = None,
    date: Optional[str] = None,
    notes: Optional[str] = None,
    dry_run: bool = False,
) -> dict[str, str]:
    root = Path(root)
    old_version = _read_version(root)
    new_version = str(version).strip().lstrip("vV") if version else semver_bump(old_version, part or "patch")
    parse_semver(new_version)
    release_date = date or _date.today().isoformat()
    version_path = root / VERSION_FILE
    changelog_path = root / CHANGELOG_FILE
    new_version_text = update_version_source(version_path.read_text(encoding="utf-8"), new_version)
    new_changelog = prepare_changelog(
        changelog_path.read_text(encoding="utf-8"), old_version, new_version, release_date, notes
    )
    if not dry_run:
        version_path.write_text(new_version_text, encoding="utf-8")
        changelog_path.write_text(new_changelog, encoding="utf-8")
    return {
        "old_version": old_version,
        "new_version": new_version,
        "date": release_date,
        "version_file": str(version_path),
        "changelog": str(changelog_path),
        "dry_run": str(dry_run),
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("part", nargs="?", choices=("patch", "minor", "major"))
    parser.add_argument("--version", help="Explicit new version (overrides part)")
    parser.add_argument("--date", help="Release date YYYY-MM-DD (default: today)")
    parser.add_argument("--notes-file", help="Release notes to use instead of Unreleased entries")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--check", action="store_true", help="Validate current version has changelog notes")
    parser.add_argument("--root", default=str(ROOT))
    args = parser.parse_args(argv)
    root = Path(args.root)

    if args.check:
        version = _read_version(root)
        ok, message = check_changelog((root / CHANGELOG_FILE).read_text(encoding="utf-8"), version)
        print(message)
        return 0 if ok else 1
    if not args.part and not args.version:
        parser.error("provide a part (patch|minor|major), --version, or --check")
    notes = None
    if args.notes_file:
        notes = Path(args.notes_file).read_text(encoding="utf-8")
    try:
        result = bump_version(
            root, part=args.part, version=args.version, date=args.date, notes=notes, dry_run=args.dry_run
        )
    except ValueError as exc:
        print(f"bump_version: {exc}", file=sys.stderr)
        return 1
    verb = "Would bump" if args.dry_run else "Bumped"
    print(
        f"{verb} DevRoom {result['old_version']} → {result['new_version']} "
        f"({result['date']}); updated app/version.py and CHANGELOG.md."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
