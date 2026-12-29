# DevRoom — app/updater/versioning.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Semantic version helpers used by the silent auto-updater."""
from __future__ import annotations

import re
from typing import Optional

# "0.0.1", "v0.0.4", "1.2.3-beta", "1.2", "1.2.3.4"
_VERSION_RE = re.compile(
    r"^\s*[vV]?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:\.(\d+))?(?:[-+._\s]?([0-9A-Za-z.\-]+))?\s*$"
)

ParsedVersion = tuple[tuple[int, int, int, int], str]


def parse_version(text: object) -> Optional[ParsedVersion]:
    """Parse a version string into ((major, minor, patch, build), prerelease)."""
    if text is None:
        return None
    match = _VERSION_RE.match(str(text))
    if not match:
        return None
    numbers = tuple(int(match.group(i) or 0) for i in range(1, 5))
    prerelease = (match.group(5) or "").strip().lower()
    return numbers, prerelease  # type: ignore[return-value]


def normalize_version(text: object) -> str:
    """Return a clean ``major.minor.patch`` string (or '' when unparseable)."""
    parsed = parse_version(text)
    if parsed is None:
        return ""
    numbers, _ = parsed
    return ".".join(str(n) for n in numbers[:3])


def version_key(text: object) -> str:
    """Return a release identity that keeps the pre-release tag.

    ``normalize_version`` intentionally drops pre-release tags for display and
    installer naming, but ``0.0.9-beta`` and ``0.0.9`` are different releases.
    Keys stored in config (skip/snooze) and compared in updater state use this
    helper so skipping a pre-release does not also skip its final release.
    """
    parsed = parse_version(text)
    if parsed is None:
        return ""
    numbers, prerelease = parsed
    base = ".".join(str(n) for n in numbers[:3])
    if numbers[3]:
        base = f"{base}.{numbers[3]}"
    return f"{base}-{prerelease}" if prerelease else base


def is_newer(remote: object, current: object) -> bool:
    """True when ``remote`` is strictly newer than ``current``.

    * Numeric parts are compared left to right.
    * For identical numbers, a stable release beats a pre-release
      (``0.0.4`` > ``0.0.4-beta``); different pre-release tags are not
      considered an upgrade over each other.
    """
    remote_parsed = parse_version(remote)
    current_parsed = parse_version(current)
    if remote_parsed is None or current_parsed is None:
        return False
    r_nums, r_pre = remote_parsed
    c_nums, c_pre = current_parsed
    if r_nums != c_nums:
        return r_nums > c_nums
    return bool(c_pre) and not r_pre
