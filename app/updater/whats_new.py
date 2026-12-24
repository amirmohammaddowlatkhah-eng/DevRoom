# DevRoom — app/updater/whats_new.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""'What's new' dialog shown once after DevRoom updates itself.

Where do the notes come from?
  * The GitHub Release body of the version that was installed (saved by the
    updater before it closed the app).
  * Bundled ``CHANGELOG.md`` section for the running version (fallback for
    manual installs / upgrades done with the installer by hand).
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from app.updater.changelog import changelog_for_version
from app.updater.state import load_state, save_state
from app.updater.versioning import normalize_version
from app.version import APP_NAME, APP_VERSION, GITHUB_RELEASES_PAGE, TAGLINE

log = logging.getLogger("devroom.updater")


def get_pending_whats_new() -> Optional[dict[str, str]]:
    """Notes that must be shown once for the currently running version."""
    current = normalize_version(APP_VERSION)
    seen_raw: Any = None
    try:
        from app.config import get_config

        seen_raw = get_config().get("whats_new_seen_version")
    except Exception:  # noqa: BLE001
        pass
    seen = normalize_version(seen_raw) if seen_raw else ""

    state = load_state()
    whats_new = state.get("whats_new")
    if isinstance(whats_new, dict):
        version = normalize_version(whats_new.get("version"))
        notes = str(whats_new.get("notes") or "").strip()
        if version == current and notes and seen != current:
            return {
                "version": current,
                "notes": notes,
                "page_url": str(whats_new.get("page_url") or GITHUB_RELEASES_PAGE),
            }

    # Fallback: the user is known to have used an older version (seen is set),
    # so read the notes bundled in CHANGELOG.md for this version.
    if seen and seen != current:
        notes = changelog_for_version(current)
        if notes:
            return {"version": current, "notes": notes, "page_url": GITHUB_RELEASES_PAGE}
    return None


def mark_whats_new_seen(version: str) -> None:
    """Persist that the notes for ``version`` have been shown."""
    try:
        from app.config import get_config

        get_config().set("whats_new_seen_version", normalize_version(version))
    except Exception:  # noqa: BLE001
        log.debug("Could not store whats_new_seen_version", exc_info=True)
    try:
        state = load_state()
        state["whats_new"] = None
        save_state(state)
    except Exception:  # noqa: BLE001
        pass


def notes_for_current_version() -> str:
    """Changelog text for the running version (release notes preferred)."""
    current = normalize_version(APP_VERSION)
    whats_new = load_state().get("whats_new")
    if isinstance(whats_new, dict) and normalize_version(whats_new.get("version")) == current:
        notes = str(whats_new.get("notes") or "").strip()
        if notes:
            return notes
    return changelog_for_version(current)


def _build_dialog(parent, version: str, notes: str, page_url: str, *, just_updated: bool):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import (
        QDialog,
        QHBoxLayout,
        QLabel,
        QPushButton,
        QTextBrowser,
        QVBoxLayout,
    )

    from ui.common.icons import set_icon

    dialog = QDialog(parent)
    dialog.setObjectName("whatsNewDialog")
    dialog.setWindowTitle(f"What's new in {APP_NAME} v{version}")
    dialog.setMinimumSize(720, 560)
    dialog.resize(760, 600)

    root = QVBoxLayout(dialog)
    root.setContentsMargins(22, 20, 22, 18)
    root.setSpacing(12)

    title = QLabel(
        f"<h2 style='margin:0 0 4px 0;'>What's new in {APP_NAME} v{version}</h2>"
        + (
            "<p style='margin:0;color:#a6adc8;'>DevRoom updated itself silently in the background — "
            "here is what changed since the previous version.</p>"
            if just_updated
            else "<p style='margin:0;color:#a6adc8;'>Changes and improvements in this version.</p>"
        )
    )
    title.setWordWrap(True)
    title.setTextFormat(Qt.TextFormat.RichText)
    root.addWidget(title)

    banner = QLabel(
        f"<span style='color:#89b4fa;font-weight:600;'>v{version}</span>"
        f"<span style='color:#6c7086;'> &nbsp;·&nbsp; {TAGLINE}</span>"
    )
    banner.setTextFormat(Qt.TextFormat.RichText)
    root.addWidget(banner)

    browser = QTextBrowser(dialog)
    browser.setObjectName("whatsNewBrowser")
    browser.setOpenExternalLinks(True)
    browser.setMarkdown(notes.strip() or "_No release notes were published for this version._")
    browser.setStyleSheet("QTextBrowser { padding: 10px 14px; border-radius: 8px; }")
    root.addWidget(browser, stretch=1)

    row = QHBoxLayout()
    if page_url:
        github_btn = QPushButton("View release on GitHub")
        set_icon(github_btn, "external-link", None, 14)
        github_btn.clicked.connect(lambda: QDesktopServices.openUrl(page_url))
        row.addWidget(github_btn)
    row.addStretch()
    ok_btn = QPushButton("Got it")
    ok_btn.setObjectName("primary")
    ok_btn.setDefault(True)
    set_icon(ok_btn, "check", "on-accent", 14)
    ok_btn.clicked.connect(dialog.accept)
    row.addWidget(ok_btn)
    root.addLayout(row)

    return dialog


def show_changelog_dialog(parent, version: str, notes: str, page_url: str = "", *, just_updated: bool = False) -> None:
    """Show the release-notes dialog (modal)."""
    from PySide6.QtGui import QDesktopServices

    dialog = _build_dialog(parent, version, notes, page_url, just_updated=just_updated)
    dialog.exec()


def maybe_show_whats_new(window) -> bool:
    """Show the one-time post-update changelog if there is something to show."""
    try:
        info = get_pending_whats_new()
        if not info:
            return False
        dialog = _build_dialog(
            window,
            info["version"],
            info["notes"],
            info.get("page_url") or GITHUB_RELEASES_PAGE,
            just_updated=True,
        )
        dialog.exec()
        mark_whats_new_seen(info["version"])
        return True
    except Exception:  # noqa: BLE001 — a broken dialog must never block startup
        log.exception("Could not show the what's-new dialog")
        return False
