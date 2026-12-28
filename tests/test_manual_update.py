# DevRoom — tests/test_manual_update.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Manual update flow: Check for Updates → Update Now! → progress → silent install."""
from __future__ import annotations

import hashlib
import http.server
import os
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

import pytest  # noqa: E402

from _minisign_test_utils import TEST_PUBLIC_KEY, sign_checksums  # noqa: E402
from app.updater import checker, controller, state as state_mod  # noqa: E402
from app.updater.downloader import sha256_file  # noqa: E402


@pytest.fixture(autouse=True)
def _test_minisign_public_key(monkeypatch):
    import app.version as version_mod

    monkeypatch.setattr(version_mod, "MINISIGN_PUBLIC_KEY", TEST_PUBLIC_KEY)


@pytest.fixture()
def local_server():
    payload = b"DevRoom fake installer payload" * 4096
    digest = hashlib.sha256(payload).hexdigest()
    checksums_text = f"{digest}  DevRoom-Setup-0.0.8.exe\n"
    signature_text = sign_checksums(checksums_text)

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path == "/checksums.txt":
                body = checksums_text.encode()
            elif self.path == "/checksums.txt.minisig":
                body = signature_text.encode()
            elif self.path == "/installer.exe":
                body = payload
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", digest, payload
    finally:
        server.shutdown()
        server.server_close()


def _pending_release(tmp_path, *, version: str = "0.0.8") -> tuple[dict, Path]:
    installer = tmp_path / "updates" / f"DevRoom-Setup-{version}.exe"
    installer.parent.mkdir(parents=True, exist_ok=True)
    installer.write_bytes(b"verified installer payload")
    pending = {
        "version": version,
        "notes": "## What's new\n- Manual update",
        "page_url": "https://example.invalid/release",
        "installer": str(installer),
        "installer_name": installer.name,
        "sha256": sha256_file(installer),
    }
    state_mod.save_state(
        {
            "etag": "etag-1",
            "last_check": 0,
            "pending": pending,
            "whats_new": None,
        }
    )
    return pending, installer


# ── controller: manual immediate install ─────────────────────────────────
def test_apply_update_now_spawns_silent_helper_and_clears_pending(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(state_mod, "STATE_FILE", tmp_path / "updater_state.json")
    monkeypatch.setattr(controller, "APP_VERSION", "0.0.5")
    pending, installer = _pending_release(tmp_path, version="0.0.8")
    assert controller.pending_update() is not None

    calls: list[tuple] = []

    def fake_spawn(pid, installer_path, candidates=None, log_path=None):
        calls.append((pid, installer_path, candidates))
        return True

    monkeypatch.setattr(controller, "spawn_apply_update", fake_spawn)
    assert controller.apply_update_now() is True
    assert calls and calls[0][0] == os.getpid()
    assert calls[0][1] == installer
    # The helper owns the verified installer now; the marker became notes.
    state = state_mod.load_state()
    assert state["pending"] is None
    assert state["whats_new"]["version"] == "0.0.8"
    assert "Manual update" in state["whats_new"]["notes"]
    assert controller.pending_update() is None
    assert controller.apply_update_now() is False


def test_apply_update_now_keeps_pending_when_helper_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(state_mod, "STATE_FILE", tmp_path / "updater_state.json")
    monkeypatch.setattr(controller, "APP_VERSION", "0.0.5")
    _pending_release(tmp_path, version="0.0.8")
    monkeypatch.setattr(controller, "spawn_apply_update", lambda *a, **k: False)
    assert controller.apply_update_now() is False
    assert controller.pending_update() is not None
    assert state_mod.load_state()["pending"] is not None


def test_download_and_stage_reports_full_progress_for_reused_installer(
    monkeypatch, tmp_path, local_server
):
    base, digest, payload = local_server
    monkeypatch.setattr(state_mod, "STATE_FILE", tmp_path / "updater_state.json")
    monkeypatch.setattr(controller, "APP_VERSION", "0.0.1")
    monkeypatch.setattr(controller, "updates_dir", lambda: tmp_path / "updates")
    release = checker.ReleaseInfo(
        version="0.0.8",
        tag="v0.0.8",
        notes="notes",
        installer_name="DevRoom-Setup-0.0.8.exe",
        installer_url=base + "/installer.exe",
        installer_size=len(payload),
        checksums_url=base + "/checksums.txt",
        signature_url=base + "/checksums.txt.minisig",
    )
    progress: list[tuple[int, int]] = []
    # First call downloads and verifies the installer.
    assert controller.download_and_stage(release) is not None
    # Second call (the manual Update Now! after the background download) reuses
    # the verified file but must still drive the bar to 100%.
    pending = controller.download_and_stage(
        release, progress=lambda done, total: progress.append((done, total))
    )
    assert pending is not None
    assert progress and progress[-1] == (len(payload), len(payload))


# ── Settings → Updates UI ────────────────────────────────────────────────
@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _temp_config(tmp_path):
    from app.config import Config

    cfg = Config(tmp_path / "config.json")
    cfg.update({"models_dir": str(tmp_path / "models")}, save=False)
    return cfg


def _release() -> checker.ReleaseInfo:
    return checker.ReleaseInfo(
        version="0.0.8",
        tag="v0.0.8",
        notes="## What's new\n- Manual update",
        page_url="https://example.invalid/release",
        installer_name="DevRoom-Setup-0.0.8.exe",
        installer_url="https://example.invalid/DevRoom-Setup-0.0.8.exe",
        installer_size=8 * 1048576,
        checksums_url="https://example.invalid/checksums.txt",
        signature_url="https://example.invalid/checksums.txt.minisig",
    )


def _dialog(tmp_path, monkeypatch):
    from ui.widgets import settings_dialog as sd

    monkeypatch.setattr(sd, "get_config", lambda: _temp_config(tmp_path))
    return sd, sd.SettingsDialog()


def test_check_for_updates_reveals_update_now_button(qapp, tmp_path, monkeypatch):
    sd, dlg = _dialog(tmp_path, monkeypatch)
    try:
        dlg.show()
        qapp.processEvents()
        assert dlg.check_updates_btn.text() == "Check for Updates"
        assert dlg.update_now_btn.text() == "Update Now!"
        assert dlg.update_progress.isHidden()

        monkeypatch.setattr(
            "app.updater.check_now",
            lambda timeout=10.0: checker.CheckResponse(
                status="update", release=_release(), etag="etag-2"
            ),
        )
        dlg.check_updates_btn.click()
        qapp.processEvents()

        assert not dlg.update_now_btn.isHidden()
        assert dlg.update_now_btn.isEnabled()
        assert "Update available" in dlg.update_status.text()
        assert "0.0.8" in dlg.update_status.text()
        assert dlg._available_release is not None

        # No update: the button disappears again.
        monkeypatch.setattr(
            "app.updater.check_now",
            lambda timeout=10.0: checker.CheckResponse(status="latest"),
        )
        dlg.check_updates_btn.click()
        qapp.processEvents()
        assert dlg.update_now_btn.isHidden()
        assert "latest version" in dlg.update_status.text()
    finally:
        dlg.deleteLater()


def test_prerelease_skip_and_snooze_do_not_affect_stable_release(
    qapp, tmp_path, monkeypatch
):
    sd, dlg = _dialog(tmp_path, monkeypatch)
    cfg = sd.get_config()
    monkeypatch.setattr(sd, "get_config", lambda: cfg)
    monkeypatch.setattr("app.config.get_config", lambda: cfg)
    beta = replace(
        _release(),
        version="0.0.8-beta",
        tag="v0.0.8-beta",
        installer_name="DevRoom-Setup-0.0.8-beta.exe",
        installer_url="https://example.invalid/DevRoom-Setup-0.0.8-beta.exe",
    )
    stable = _release()
    offered = {"release": beta}
    monkeypatch.setattr(
        "app.updater.check_now",
        lambda timeout=10.0: checker.CheckResponse(
            status="update", release=offered["release"], etag="etag-2"
        ),
    )
    try:
        dlg.show()
        qapp.processEvents()
        dlg.check_updates_btn.click()
        qapp.processEvents()
        assert dlg._available_release is beta

        # Skipping the beta stores its full identity.
        dlg.skip_version_btn.click()
        qapp.processEvents()
        assert cfg.get("skipped_update_version") == "0.0.8-beta"

        dlg.check_updates_btn.click()
        qapp.processEvents()
        assert dlg._update_available_skipped is True
        assert dlg.update_now_btn.text() == "Install Anyway"

        # The later stable release with the same numbers must still be offered.
        offered["release"] = stable
        dlg.check_updates_btn.click()
        qapp.processEvents()
        assert dlg._update_available_skipped is False
        assert dlg.update_now_btn.text() == "Update Now!"
        assert "Update available" in dlg.update_status.text()

        # Snoozing the stable release only defers the stable identity.
        dlg.remind_later_btn.click()
        qapp.processEvents()
        assert cfg.get("update_snooze_version") == "0.0.8"
        # Clear the beta skip to check its snooze state in isolation.
        cfg.set("skipped_update_version", "")
        cfg.set("update_snooze_version", "0.0.8-beta")
        cfg.set("update_snooze_until", time.time() + 3600)
        offered["release"] = beta
        dlg.check_updates_btn.click()
        qapp.processEvents()
        assert "Reminder is snoozed" in dlg.update_status.text()

        offered["release"] = stable
        dlg.check_updates_btn.click()
        qapp.processEvents()
        assert "Update available" in dlg.update_status.text()
        assert "snoozed" not in dlg.update_status.text()
    finally:
        dlg.deleteLater()


def test_update_now_progress_then_installing_and_silent_apply(
    qapp, tmp_path, monkeypatch
):
    sd, dlg = _dialog(tmp_path, monkeypatch)
    progress_seen: list[tuple[int, int]] = []

    def fake_download(release, etag=None, progress=None, stage=None, cancel=None, **kwargs):
        progress_seen.append((10 * 1048576, 10 * 1048576))
        if stage is not None:
            stage("Downloading installer…")
        if progress is not None:
            progress(10 * 1048576, 10 * 1048576)
        return {
            "version": release.version,
            "installer": str(tmp_path / "DevRoom-Setup-0.0.8.exe"),
            "installer_name": release.installer_name,
            "notes": release.notes,
        }

    monkeypatch.setattr(controller, "download_and_stage", fake_download)
    monkeypatch.setattr(
        "app.updater.check_now",
        lambda timeout=10.0: checker.CheckResponse(
            status="update", release=_release(), etag="etag-2"
        ),
    )

    scheduled: list[tuple[int, object]] = []

    class _FakeTimer:
        @staticmethod
        def singleShot(ms, callback):
            scheduled.append((int(ms), callback))

    monkeypatch.setattr(sd, "QTimer", _FakeTimer)

    try:
        dlg.show()
        qapp.processEvents()
        dlg.check_updates_btn.click()
        qapp.processEvents()
        dlg.update_now_btn.click()
        qapp.processEvents()

        # Progress bar is visible while the download worker runs.
        assert not dlg.update_progress.isHidden()
        deadline = time.time() + 5.0
        while time.time() < deadline and not dlg._update_installing:
            qapp.processEvents()
            time.sleep(0.01)
        assert dlg._update_installing is True
        # ... and the worker/signals are fully drained.
        while time.time() < deadline and dlg._update_worker is not None:
            qapp.processEvents()
            time.sleep(0.01)
        assert dlg._update_worker is None

        assert progress_seen == [(10 * 1048576, 10 * 1048576)]
        assert not dlg.update_progress.isHidden()
        assert dlg.update_progress.value() == 100
        assert dlg.update_progress.text() == "Installing new version, please wait."
        assert "Installing silently" in dlg.update_status.text()
        assert scheduled and scheduled[0][0] == 1500
        assert scheduled[0][1] == dlg._finish_manual_update

        # The timer callback starts the hidden installer helper, closes the
        # dialog and asks the main window/app to shut down for the silent swap.
        applied: list[bool] = []
        closed: list[bool] = []

        class _Parent:
            def close(self):
                closed.append(True)
                return True

        monkeypatch.setattr(dlg, "parent", lambda: _Parent())
        monkeypatch.setattr(
            "app.updater.apply_update_now",
            lambda: applied.append(True) or True,
        )
        scheduled[0][1]()
        assert applied == [True]
        assert dlg.result() == sd.QDialog.DialogCode.Accepted
        assert scheduled[-1][0] == 200
        scheduled[-1][1]()
        assert closed == [True]
    finally:
        dlg.deleteLater()


def test_update_now_download_failure_allows_retry(qapp, tmp_path, monkeypatch):
    sd, dlg = _dialog(tmp_path, monkeypatch)

    def failing_download(release, etag=None, progress=None, **kwargs):
        raise RuntimeError("network down")

    monkeypatch.setattr(controller, "download_and_stage", failing_download)
    monkeypatch.setattr(
        "app.updater.check_now",
        lambda timeout=10.0: checker.CheckResponse(
            status="update", release=_release(), etag="etag-2"
        ),
    )
    try:
        dlg.show()
        qapp.processEvents()
        dlg.check_updates_btn.click()
        qapp.processEvents()
        dlg.update_now_btn.click()
        qapp.processEvents()

        deadline = time.time() + 5.0
        while time.time() < deadline and (dlg._update_busy or dlg._update_worker is not None):
            qapp.processEvents()
            time.sleep(0.01)

        assert dlg._update_busy is False
        assert dlg._update_worker is None
        assert dlg.update_progress.isHidden()
        assert "could not be downloaded" in dlg.update_status.text()
        assert "network down" in dlg.update_status.text()
        assert dlg.check_updates_btn.isEnabled()
        assert dlg.update_now_btn.isEnabled()
        assert not dlg.update_now_btn.isHidden()
    finally:
        dlg.deleteLater()


def test_settings_dialog_cannot_close_while_update_is_installing(
    qapp, tmp_path, monkeypatch
):
    _sd, dlg = _dialog(tmp_path, monkeypatch)
    try:
        dlg._update_installing = True
        assert dlg._busy_guard() is True
        # Normal reject/accept are blocked so the silent install isn't orphaned.
        dlg.reject()
        assert dlg.result() == 0
    finally:
        dlg._update_installing = False
        dlg.deleteLater()
