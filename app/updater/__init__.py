# DevRoom — app/updater/__init__.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Silent auto-update from GitHub Releases + one-time 'What's new' notes.

Public API used by the rest of the app:
    start_background_update()        background check + silent download (startup)
    apply_pending_update_on_exit()   silent install + relaunch (after app.exec())
    apply_update_now()               silent install immediately (Settings → Update Now!)
    maybe_show_whats_new(window)     one-time changelog dialog after an update
    check_now() / notes_for_current_version() / ...  (Settings → Updates)
"""
from __future__ import annotations

from app.updater.changelog import changelog_for_version, changelog_text
from app.updater.checker import CheckResponse, ReleaseInfo, fetch_latest_release
from app.updater.controller import (
    apply_pending_update_on_exit,
    apply_update_now,
    check_now,
    pending_update,
    reconcile_state,
    start_background_update,
    updates_enabled,
)
from app.updater.state import load_state, save_state
from app.updater.versioning import is_newer, normalize_version, parse_version
from app.updater.whats_new import (
    get_pending_whats_new,
    mark_whats_new_seen,
    maybe_show_whats_new,
    notes_for_current_version,
    show_changelog_dialog,
)

__all__ = [
    "CheckResponse",
    "ReleaseInfo",
    "apply_pending_update_on_exit",
    "apply_update_now",
    "changelog_for_version",
    "changelog_text",
    "check_now",
    "fetch_latest_release",
    "get_pending_whats_new",
    "is_newer",
    "load_state",
    "mark_whats_new_seen",
    "maybe_show_whats_new",
    "normalize_version",
    "notes_for_current_version",
    "parse_version",
    "pending_update",
    "reconcile_state",
    "save_state",
    "show_changelog_dialog",
    "start_background_update",
    "updates_enabled",
]
