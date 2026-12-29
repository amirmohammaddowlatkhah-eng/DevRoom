# DevRoom — app/updater/controller.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Silent auto-update orchestration.

Lifecycle
---------
1. ``bootstrap()`` calls :func:`start_background_update` after the main window
   is visible.  A daemon thread asks GitHub for the latest release, verifies
   the minisign signature of ``checksums.txt`` against the hardcoded public
   key, downloads the installer into ``%APPDATA%/DevRoom/updates`` and
   verifies its SHA-256 from those trusted checksums.  Nothing is shown to the
   user; failures are only logged.
2. When DevRoom exits normally, ``bootstrap()`` calls
   :func:`apply_pending_update_on_exit`.  A detached helper waits for the
   process to end, runs the installer silently and relaunches DevRoom.
   Manually, Settings → Updates → Check for Updates → Update Now! downloads
   the same verified installer with progress and calls :func:`apply_update_now`;
   the caller then closes DevRoom so the helper can install and relaunch it.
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
from app.updater.downloader import (
    DownloadCancelled,
    download_file,
    fetch_signed_checksums,
    sha256_file,
)
from app.updater.installer import restart_candidates, spawn_apply_update, updates_dir
from app.updater.minisign import MinisignError
from app.updater.state import load_state, update_state
from app.updater.versioning import is_newer, normalize_version, version_key
from app.version import (
    APP_VERSION,
    CHECKSUMS_ASSET_NAME,
    CHECKSUMS_SIGNATURE_ASSET_NAME,
    INSTALLER_ASSET_TEMPLATE,
)

log = logging.getLogger("devroom.updater")

ProgressFn = Optional[Callable[[int, int], None]]
StageFn = Optional[Callable[[str], None]]
CancelFn = Optional[Callable[[], bool]]

_STARTED = False
_THREAD: Optional[threading.Thread] = None
# The startup worker and the manual "Update Now!" button may both try to
# download the same installer; serialize staging so they never write the same
# .part file at once.  The second caller reuses the already verified file.
_DOWNLOAD_LOCK = threading.Lock()
# Human-readable reason for the most recent refused/failed staging attempt.
_LAST_STAGE_ERROR = ""


def last_stage_error() -> str:
    """Return why the last ``download_and_stage`` call refused an update."""
    return _LAST_STAGE_ERROR


def _refuse_update(release: ReleaseInfo, reason: str) -> None:
    """Record a clear refusal reason, log it and skip the update."""
    global _LAST_STAGE_ERROR
    _LAST_STAGE_ERROR = reason
    log.warning("Refusing update v%s: %s", release.version, reason)
    _record_update_event(
        "update", action="rejected", version=release.version, reason=reason
    )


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
    ka, kb = version_key(a), version_key(b)
    return bool(ka) and ka == kb


def reconcile_state() -> dict[str, Any]:
    """Promote an applied update to "what's new" and drop stale pending data."""
    stale_installer: Optional[Path] = None

    def _reconcile(state: dict[str, Any]) -> None:
        nonlocal stale_installer
        pending = state.get("pending")
        if not isinstance(pending, dict):
            return
        changed = False
        version = pending.get("version")
        installer = pending.get("installer")
        same = _same_version(version, APP_VERSION)
        if same:
            # The update we staged is the version now running: remember notes.
            state["whats_new"] = {
                "version": version_key(APP_VERSION),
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
        if changed and installer and not same:
            stale_installer = Path(str(installer))

    state = update_state(_reconcile)
    if stale_installer is not None:
        try:
            if stale_installer.is_file():
                stale_installer.unlink()
        except OSError:
            pass
    return state


def pending_update() -> Optional[dict[str, Any]]:
    """Return the staged, verified update ready to install on exit (if any)."""
    pending = load_state().get("pending")
    if not isinstance(pending, dict):
        return None
    installer = pending.get("installer")
    if not installer or not Path(str(installer)).is_file():
        return None
    if update_deferred_reason(pending.get("version")):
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
        # Merge the check result under the state lock: the background worker
        # may have staged a verified installer while this check was waiting.
        def _record_check(state: dict[str, Any]) -> None:
            state["last_check"] = __import__("time").time()
            if response.status == "update" and response.release is not None:
                state["etag"] = response.etag
            elif response.etag:
                state["etag"] = response.etag

        update_state(_record_check)
    return response


def _emit_stage(stage: StageFn, text: str) -> None:
    if stage is None:
        return
    try:
        stage(text)
    except Exception:  # noqa: BLE001 — UI callback must never break staging
        pass


def _emit_progress(progress: ProgressFn, done: int, total: int) -> None:
    if progress is None:
        return
    try:
        progress(int(done), int(total))
    except Exception:  # noqa: BLE001 — UI callback must never break staging
        pass


def update_deferred_reason(version: object) -> str:
    """Return ``skipped``/``snoozed`` when the user deferred this version."""
    try:
        from app.config import get_config

        cfg = get_config()
        target = version_key(version)
        if not target:
            return ""
        if version_key(cfg.get("skipped_update_version", "")) == target:
            return "skipped"
        snooze_version = version_key(cfg.get("update_snooze_version", ""))
        try:
            until = float(cfg.get("update_snooze_until", 0.0) or 0.0)
        except (TypeError, ValueError):
            until = 0.0
        if snooze_version == target and until > __import__("time").time():
            return "snoozed"
    except Exception:  # noqa: BLE001
        pass
    return ""


def download_and_stage(
    release: ReleaseInfo,
    etag: Optional[str] = None,
    progress: ProgressFn = None,
    *,
    stage: StageFn = None,
    cancel: CancelFn = None,
    inspect_signature: bool = False,
) -> Optional[dict[str, Any]]:
    """Download + verify the installer for ``release`` and mark it pending."""
    with _DOWNLOAD_LOCK:
        return _download_and_stage_unlocked(
            release,
            etag=etag,
            progress=progress,
            stage=stage,
            cancel=cancel,
            inspect_signature=inspect_signature,
        )


def _download_and_stage_unlocked(
    release: ReleaseInfo,
    etag: Optional[str] = None,
    progress: ProgressFn = None,
    stage: StageFn = None,
    cancel: CancelFn = None,
    inspect_signature: bool = False,
) -> Optional[dict[str, Any]]:
    global _LAST_STAGE_ERROR
    _LAST_STAGE_ERROR = ""
    if not release.installer_url or not release.installer_name:
        _LAST_STAGE_ERROR = f"Release v{release.version} has no installer asset."
        log.warning("Release %s has no installer asset; skipping.", release.version)
        return None
    if not release.checksums_url or not release.signature_url:
        _refuse_update(
            release,
            f"release is missing {CHECKSUMS_ASSET_NAME} or "
            f"{CHECKSUMS_SIGNATURE_ASSET_NAME}; refusing an unverifiable update",
        )
        return None

    # Signature FIRST: checksums.txt is only parsed/trusted after its detached
    # minisign signature verifies against the hardcoded DevRoom public key.
    _emit_stage(stage, "Verifying release signature…")
    try:
        checksums = fetch_signed_checksums(
            release.checksums_url, release.signature_url
        )
    except MinisignError as exc:
        _refuse_update(
            release,
            f"{CHECKSUMS_SIGNATURE_ASSET_NAME} verification failed: {exc}",
        )
        return None
    expected_sha = checksums.get(release.installer_name)
    if not expected_sha:
        _refuse_update(
            release,
            f"no SHA-256 checksum listed for {release.installer_name}",
        )
        return None

    previous_pending = load_state().get("pending")
    folder = updates_dir()
    dest = folder / release.installer_name
    reused = False
    if dest.is_file():
        _emit_stage(stage, "Verifying existing download…")
        try:
            if sha256_file(dest).lower() == expected_sha.lower():
                log.info("Reusing already downloaded %s", dest.name)
                reused = True
            else:
                dest.unlink()
        except OSError:
            pass
    if not dest.is_file():
        if getattr(release, "delta_url", None):
            log.info(
                "Delta patch %s is available for v%s; using the verified full installer for the silent update.",
                release.delta_name or "delta",
                release.version,
            )
        _emit_stage(stage, "Downloading installer…")
        download_file(
            release.installer_url,
            dest,
            expected_sha,
            progress=progress,
            cancel=cancel,
        )
    # Always report a full bar once the verified installer is on disk, including
    # when it was reused from an earlier background/auto download.
    if cancel is not None and cancel():
        raise DownloadCancelled("Update download cancelled by the user.")
    try:
        total = dest.stat().st_size
    except OSError:
        total = 0
    _emit_progress(progress, total, total)

    _emit_stage(stage, "Verifying installer integrity…")
    # Optional stricter Authenticode check (config: verify_update_signature).
    signature: Optional[dict[str, Any]] = None
    try:
        from app.config import get_config
        from app.updater.security import verify_authenticode, verify_update_installer

        require_sig = bool(get_config().get_bool("verify_update_signature", False))
        info = verify_update_installer(dest, expected_sha, require_signature=require_sig)
        signature = info.get("signature") if isinstance(info, dict) else None
        if signature is None and inspect_signature:
            _emit_stage(stage, "Checking Windows signature…")
            signature = verify_authenticode(dest)
    except ValueError as exc:
        _refuse_update(release, str(exc))
        return None
    except Exception:  # noqa: BLE001
        log.debug("Signature verification skipped", exc_info=True)

    _emit_stage(stage, "Preparing silent installer…")
    pending: dict[str, Any] = {
        "version": release.version,
        "notes": release.notes,
        "page_url": release.page_url,
        "installer": str(dest),
        "installer_name": release.installer_name,
        "sha256": expected_sha.lower(),
        "staged_at": __import__("time").time(),
    }
    if signature is not None:
        pending["signature"] = signature

    def _record_pending(state: dict[str, Any]) -> None:
        state["etag"] = etag if etag is not None else state.get("etag")
        state["pending"] = pending

    update_state(_record_pending)
    # A newer release replaces any older staged installer: remove the stale
    # file so the updates folder does not accumulate old installers.
    if isinstance(previous_pending, dict):
        old_installer = previous_pending.get("installer")
        old_version = version_key(previous_pending.get("version"))
        if (
            old_installer
            and old_version != version_key(release.version)
            and Path(str(old_installer)) != dest
        ):
            try:
                Path(str(old_installer)).unlink(missing_ok=True)
            except OSError:
                pass
    _record_update_event(
        "update", action="staged", version=release.version,
        installer=release.installer_name, sha256=expected_sha.lower(),
    )
    log.info(
        "Update v%s staged%s; it can be installed now or silently when DevRoom closes.",
        release.version,
        " (reused verified installer)" if reused else "",
    )
    return pending


def _expected_installer_name(version: str) -> str:
    return INSTALLER_ASSET_TEMPLATE.format(version=version)


# ── background worker ────────────────────────────────────────────────────
def _worker() -> None:
    try:
        state = reconcile_state()
        existing_pending = pending_update()
        response = fetch_latest_release(state.get("etag"), channel=_update_channel())

        def _record_check(state: dict[str, Any]) -> None:
            state["last_check"] = __import__("time").time()
            if response.etag:
                state["etag"] = response.etag

        update_state(_record_check)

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
        deferred = update_deferred_reason(release.version)
        if deferred:
            log.info("Update v%s deferred by user (%s).", release.version, deferred)
            return
        if (
            isinstance(existing_pending, dict)
            and version_key(existing_pending.get("version"))
            == version_key(release.version)
        ):
            log.info("Update v%s is already downloaded and staged for the next exit.", release.version)
            return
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


# ── apply on exit / manual install ───────────────────────────────────────
def _mark_pending_applied(pending: dict[str, Any]) -> None:
    """Consume the pending marker and remember the notes for "What's new"."""
    # Remove the "pending" marker so a failed install doesn't loop: the notes
    # stay in "whats_new"; if the install didn't happen the new check on the
    # next launch simply downloads again.
    def _remember_applied(state: dict[str, Any]) -> None:
        state["whats_new"] = {
            "version": version_key(pending.get("version")),
            "notes": pending.get("notes") or "",
            "page_url": pending.get("page_url") or "",
        }
        state["pending"] = None

    update_state(_remember_applied)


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
            _mark_pending_applied(pending)
        return started
    except Exception:  # noqa: BLE001
        log.exception("Could not apply the pending update")
        return False


def apply_update_now() -> bool:
    """Install a downloaded pending update immediately (manual Update Now!).

    The detached helper waits for the current DevRoom process to exit, runs the
    installer with ``/VERYSILENT`` (no wizard, no UAC prompt) and relaunches
    DevRoom.  The caller must close the application after this returns True.
    Returns False when nothing is staged or the helper could not be started;
    the pending update then stays staged for the next normal exit.
    """
    try:
        pending = pending_update()
        if pending is None:
            return False
        installer = Path(str(pending["installer"]))
        candidates = restart_candidates()
        started = spawn_apply_update(os.getpid(), installer, candidates)
        if started:
            _mark_pending_applied(pending)
            _record_update_event(
                "update",
                action="installing",
                version=normalize_version(pending.get("version")),
                installer=str(pending.get("installer_name") or installer.name),
            )
        return started
    except Exception:  # noqa: BLE001
        log.exception("Could not start the manual update install")
        return False
