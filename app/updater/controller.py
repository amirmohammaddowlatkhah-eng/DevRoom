# DevRoom — app/updater/controller.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Silent auto-update orchestration.

Lifecycle
---------
1. ``bootstrap()`` calls :func:`start_background_update` after the main window
   is visible.  A daemon thread asks GitHub for the latest release, downloads
   the installer into ``%APPDATA%/DevRoom/updates`` and verifies its SHA-256.
   Nothing is shown to the user; failures are only logged.
2. When DevRoom exits normally, ``bootstrap()`` calls
   :func:`apply_pending_update_on_exit`.  A detached helper waits for the
   process to end, runs the installer silently and relaunches DevRoom.
3. On the next start the new version notices that the pending version equals
   its own version and shows the release notes once ("What's new").
"""
from __future__ import annotations

import logging
import os
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from app.constants import USER_DATA_ROOT
from app.updater.checker import CheckResponse, ReleaseInfo, fetch_latest_release
from app.updater.downloader import download_file, fetch_checksums, sha256_file
from app.updater.installer import restart_candidates, spawn_apply_update, updates_dir
from app.updater.state import load_state, save_state
from app.updater.versioning import is_newer, normalize_version, parse_version
from app.version import APP_VERSION, CHECKSUMS_ASSET_NAME, INSTALLER_ASSET_TEMPLATE

log = logging.getLogger("devroom.updater")

ProgressFn = Optional[Callable[[int, int], None]]

_STARTED = False
_THREAD: Optional[threading.Thread] = None


# ── switches ─────────────────────────────────────────────────────────────
def updates_enabled() -> bool:
    """True when the silent auto-updater may run in this process."""
    if os.environ.get("DEVROOM_NO_UPDATE_CHECK"):
        return False
    if "--no-update-check" in sys.argv:
        return False
    if not getattr(sys, "frozen", False) and os.environ.get("DEVROOM_FORCE_UPDATE") != "1":
        # Running from source (development): never install over the checkout.
        return False
    try:
        from app.config import get_config

        if not get_config().get_bool("auto_update", True):
            return False
    except Exception:  # noqa: BLE001
        pass
    return True


# ── state transitions ────────────────────────────────────────────────────
def _same_version(a: object, b: object) -> bool:
    pa, pb = parse_version(a), parse_version(b)
    if pa is None or pb is None:
        return False
    return pa[0] == pb[0] and pa[1] == pb[1]


def reconcile_state() -> dict[str, Any]:
    """Promote an applied update to "what's new" and drop stale pending data."""
    state = load_state()
    changed = False
    pending = state.get("pending")
    if isinstance(pending, dict):
        version = pending.get("version")
        installer = pending.get("installer")
        if _same_version(version, APP_VERSION):
            # The update we staged is the version now running: remember notes.
            state["whats_new"] = {
                "version": normalize_version(APP_VERSION),
                "notes": pending.get("notes") or "",
                "page_url": pending.get("page_url") or "",
            }
            state["pending"] = None
            changed = True
        elif not is_newer(version, APP_VERSION):
            # Older or unparseable pending data — discard it.
            state["pending"] = None
            changed = True
        else:
            # Still newer than us: keep it only if the installer is intact.
            path = Path(str(installer)) if installer else None
            if path is None or not path.is_file():
                state["pending"] = None
                changed = True
        if changed and installer:
            try:
                path = Path(str(installer))
                if path.is_file() and not _same_version(version, APP_VERSION):
                    path.unlink()
            except OSError:
                pass
    if changed:
        save_state(state)
    return state


def pending_update() -> Optional[dict[str, Any]]:
    """Return the staged, verified update ready to install on exit (if any)."""
    pending = load_state().get("pending")
    if not isinstance(pending, dict):
        return None
    installer = pending.get("installer")
    if not installer or not Path(str(installer)).is_file():
        return None
    if not is_newer(pending.get("version"), APP_VERSION):
        return None
    sha = str(pending.get("sha256") or "")
    if sha:
        try:
            if sha256_file(Path(str(installer))) != sha.lower():
                log.warning("Staged installer hash changed; discarding it.")
                return None
        except OSError:
            return None
    return pending


# ── checking / staging ───────────────────────────────────────────────────
def _update_channel() -> str:
    try:
        from app.config import get_config

        channel = str(get_config().get("update_channel", "stable") or "stable").strip().lower()
        return channel if channel in ("stable", "beta") else "stable"
    except Exception:  # noqa: BLE001
        return "stable"


def _record_update_event(kind: str, **data: Any) -> None:
    try:
        from app.history import record_event

        record_event(kind, **data)
    except Exception:  # noqa: BLE001
        pass


def check_now(timeout: float = 10.0) -> CheckResponse:
    """Synchronous update check (used by the Settings → Updates tab)."""
    state = reconcile_state()
    response = fetch_latest_release(
        state.get("etag"), timeout=timeout, channel=_update_channel()
    )
    if response.status in ("latest", "not_modified", "update"):
        state["last_check"] = __import__("time").time()
        if response.status == "update" and response.release is not None:
            state["etag"] = response.etag
        elif response.etag:
            state["etag"] = response.etag
        save_state(state)
    return response


def download_and_stage(
    release: ReleaseInfo,
    etag: Optional[str] = None,
    progress: ProgressFn = None,
) -> Optional[dict[str, Any]]:
    """Download + verify the installer for ``release`` and mark it pending."""
    if not release.installer_url or not release.installer_name:
        log.warning("Release %s has no installer asset; skipping.", release.version)
        return None
    if not release.checksums_url:
        log.warning("Release %s has no %s asset; refusing an unverifiable update.",
                    release.version, CHECKSUMS_ASSET_NAME)
        return None

    checksums = fetch_checksums(release.checksums_url)
    expected_sha = checksums.get(release.installer_name)
    if not expected_sha:
        log.warning("No checksum listed for %s; refusing update.", release.installer_name)
        return None

    folder = updates_dir()
    dest = folder / release.installer_name
    if dest.is_file():
        try:
            if sha256_file(dest).lower() == expected_sha.lower():
                log.info("Reusing already downloaded %s", dest.name)
            else:
                dest.unlink()
        except OSError:
            pass
    if not dest.is_file():
        download_file(release.installer_url, dest, expected_sha, progress=progress)

    # Optional stricter Authenticode check (config: verify_update_signature).
    try:
        from app.config import get_config
        from app.updater.security import verify_update_installer

        require_sig = bool(get_config().get_bool("verify_update_signature", False))
        if require_sig:
            verify_update_installer(dest, expected_sha, require_signature=True)
    except ValueError as exc:
        log.warning("Refusing update: %s", exc)
        _record_update_event(
            "update", action="rejected", version=release.version, reason=str(exc)
        )
        return None
    except Exception:  # noqa: BLE001
        log.debug("Signature verification skipped", exc_info=True)

    state = load_state()
    state["etag"] = etag if etag is not None else state.get("etag")
    state["pending"] = {
        "version": release.version,
        "notes": release.notes,
        "page_url": release.page_url,
        "installer": str(dest),
        "installer_name": release.installer_name,
        "sha256": expected_sha.lower(),
        "staged_at": __import__("time").time(),
    }
    save_state(state)
    _record_update_event(
        "update", action="staged", version=release.version,
        installer=release.installer_name, sha256=expected_sha.lower(),
    )
    log.info("Update v%s staged; it will be installed silently when DevRoom closes.", release.version)
    return state["pending"]


def _expected_installer_name(version: str) -> str:
    return INSTALLER_ASSET_TEMPLATE.format(version=version)


# ── background worker ────────────────────────────────────────────────────
def _worker() -> None:
    try:
        state = reconcile_state()
        if pending_update() is not None:
            log.info("An update is already staged for the next exit.")
            return
        response = fetch_latest_release(state.get("etag"), channel=_update_channel())
        state = load_state()
        state["last_check"] = __import__("time").time()
        if response.etag:
            state["etag"] = response.etag
        save_state(state)

        if response.status == "not_modified":
            log.info("Update check: not modified (cached).")
            return
        if response.status == "latest":
            log.info("Update check: DevRoom v%s is up to date.", APP_VERSION)
            return
        if response.status != "update" or response.release is None:
            log.info("Update check unavailable: %s", response.error or response.status)
            return

        release = response.release
        log.info("Update available: v%s → v%s", APP_VERSION, release.version)
        download_and_stage(release, response.etag)
    except Exception:  # noqa: BLE001 — never disturb the app
        log.exception("Background update check failed")


def start_background_update() -> bool:
    """Start the silent update check once per process."""
    global _STARTED, _THREAD
    if _STARTED:
        return True
    if not updates_enabled():
        log.debug("Auto-update disabled for this run.")
        return False
    _STARTED = True
    _THREAD = threading.Thread(target=_worker, name="devroom-updater", daemon=True)
    _THREAD.start()
    return True


# ── apply on exit ────────────────────────────────────────────────────────
def apply_pending_update_on_exit() -> bool:
    """Called after the Qt event loop ended (normal application exit).

    Spawns the detached helper that installs the staged update and relaunches
    DevRoom.  Returns True when the helper was started.
    """
    try:
        pending = pending_update()
        if pending is None:
            return False
        installer = Path(str(pending["installer"]))
        candidates = restart_candidates()
        started = spawn_apply_update(os.getpid(), installer, candidates)
        if started:
            # Remove the "pending" marker so a failed install doesn't loop:
            # the notes stay in "whats_new"; if the install didn't happen the
            # new check on next launch simply downloads again.
            state = load_state()
            state["whats_new"] = {
                "version": normalize_version(pending.get("version")),
                "notes": pending.get("notes") or "",
                "page_url": pending.get("page_url") or "",
            }
            state["pending"] = None
            save_state(state)
        return started
    except Exception:  # noqa: BLE001
        log.exception("Could not apply the pending update")
        return False
