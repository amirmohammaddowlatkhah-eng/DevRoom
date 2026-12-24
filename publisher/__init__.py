# DevRoom — publisher/__init__.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""DevRoom Release Publisher — publish a new GitHub Release with one click.

A small standalone PySide6 tool that ships with every version of the project
(and every ``V<version>/`` snapshot):

1. Write the release page texts (title, release notes, footer).
2. Choose the page settings (version, tag, repository, draft / pre-release /
   latest, description, homepage, topics, snapshot ...).
3. Press **Publish Release** — it bumps ``app/version.py``, updates
   ``CHANGELOG.md``, archives the whole project (including this publisher)
   into ``V<version>/``, commits, pushes, tags, waits for the Release workflow
   and finalises the GitHub Release page with your texts.

Run it with ``python publish_release.py`` from the project root.
"""
from __future__ import annotations

from publisher.release_ops import (  # noqa: F401
    ReleaseError,
    ReleaseRequest,
    bump_version_py,
    compose_release_body,
    next_patch,
    restore_public_access,
    run_release,
    snapshot_project,
    take_everything_offline,
    upsert_changelog,
)

__all__ = [
    "ReleaseError",
    "ReleaseRequest",
    "bump_version_py",
    "compose_release_body",
    "next_patch",
    "restore_public_access",
    "run_release",
    "snapshot_project",
    "take_everything_offline",
    "upsert_changelog",
]
