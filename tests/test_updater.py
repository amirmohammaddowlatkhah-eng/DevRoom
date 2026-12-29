# DevRoom — tests/test_updater.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Unit tests for the silent auto-updater (no network, no Qt required)."""
from __future__ import annotations

import hashlib
import http.server
import json
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

from _minisign_test_utils import TEST_PUBLIC_KEY, sign_checksums  # noqa: E402
from app.updater import changelog as changelog_mod  # noqa: E402
from app.updater import checker, controller, state as state_mod  # noqa: E402
from app.updater import versioning  # noqa: E402
from app.updater.downloader import download_file, fetch_checksums, sha256_file  # noqa: E402


@pytest.fixture(autouse=True)
def _test_minisign_public_key(monkeypatch):
    """Use the deterministic test public key instead of the release key."""
    import app.version as version_mod

    monkeypatch.setattr(version_mod, "MINISIGN_PUBLIC_KEY", TEST_PUBLIC_KEY)


# ── versioning ───────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "remote,current,expected",
    [
        ("0.0.4", "0.0.1", True),
        ("v0.1.0", "0.0.9", True),
        ("1.0.0", "0.9.9", True),
        ("0.0.1", "0.0.1", False),
        ("0.0.0", "0.0.1", False),
        ("0.0.10", "0.0.9", True),
        ("0.0.4", "0.0.4-beta", True),
        ("0.0.4-beta", "0.0.4", False),
        ("0.0.4-beta", "0.0.4-beta", False),
        ("nonsense", "0.0.1", False),
        ("0.0.4", "nonsense", False),
    ],
)
def test_is_newer(remote, current, expected):
    assert versioning.is_newer(remote, current) is expected


def test_normalize_version():
    assert versioning.normalize_version("v1.2.3-beta") == "1.2.3"
    assert versioning.normalize_version("0.0.1") == "0.0.1"
    assert versioning.normalize_version("junk") == ""


def test_version_key_keeps_prerelease_identity():
    assert versioning.version_key("v1.2.3-beta") == "1.2.3-beta"
    assert versioning.version_key("0.0.1") == "0.0.1"
    assert versioning.version_key("junk") == ""
    assert versioning.version_key("0.0.9-beta") != versioning.version_key("0.0.9")


def test_prerelease_skip_and_snooze_do_not_defer_stable(monkeypatch, tmp_path):
    import app.config as config_mod

    cfg = config_mod.Config(tmp_path / "config.json")
    monkeypatch.setattr(config_mod, "get_config", lambda: cfg)

    cfg.set("skipped_update_version", "0.0.9-beta", save=False)
    assert controller.update_deferred_reason("0.0.9-beta") == "skipped"
    assert controller.update_deferred_reason("v0.0.9-beta") == "skipped"
    assert controller.update_deferred_reason("0.0.9") == ""

    cfg.set("skipped_update_version", "", save=False)
    cfg.set("update_snooze_version", "0.0.9-rc1", save=False)
    cfg.set("update_snooze_until", time.time() + 3600, save=False)
    assert controller.update_deferred_reason("0.0.9-rc1") == "snoozed"
    assert controller.update_deferred_reason("0.0.9") == ""
    assert controller.update_deferred_reason("0.0.9-rc2") == ""

    # Stable skip configs written by older versions still defer stable releases.
    cfg.set("update_snooze_until", 0.0, save=False)
    cfg.set("skipped_update_version", "0.0.9", save=False)
    assert controller.update_deferred_reason("0.0.9") == "skipped"
    assert controller.update_deferred_reason("0.0.9-beta") == ""


def test_check_now_preserves_update_staged_during_fetch(monkeypatch, tmp_path):
    monkeypatch.setattr(state_mod, "STATE_FILE", tmp_path / "updater_state.json")
    pending = {
        "version": "0.0.9",
        "notes": "notes",
        "installer": str(tmp_path / "DevRoom-Setup-0.0.9.exe"),
        "installer_name": "DevRoom-Setup-0.0.9.exe",
        "sha256": "a" * 64,
    }

    def fake_fetch(etag=None, timeout=10.0, *, channel="stable"):
        # The background worker finishes staging while check_now is blocked
        # waiting for GitHub's response.
        state_mod.save_state(
            {
                "etag": "etag-from-worker",
                "last_check": 1.0,
                "pending": pending,
                "whats_new": None,
            }
        )
        return checker.CheckResponse(status="latest", etag="etag-from-check")

    monkeypatch.setattr(controller, "fetch_latest_release", fake_fetch)
    response = controller.check_now(timeout=1.0)
    assert response.status == "latest"

    state = state_mod.load_state()
    assert state["pending"] == pending
    assert state["last_check"] > 1.0
    assert state["etag"] == "etag-from-check"


# ── changelog / release notes extraction ─────────────────────────────────
def test_changelog_for_version():
    notes = changelog_mod.changelog_for_version("0.0.1")
    assert "First public release" in notes
    assert "Silent auto-update" in notes
    assert changelog_mod.changelog_for_version("9.9.9") == ""


def test_release_notes_script(tmp_path):
    sys.path.insert(0, str(ROOT / "scripts"))
    import extract_release_notes  # type: ignore

    out = tmp_path / "notes.md"
    rc = extract_release_notes.main(["extract_release_notes.py", "0.0.1", str(out)])
    assert rc == 0
    assert "First public release" in out.read_text(encoding="utf-8")
    assert extract_release_notes.extract("v0.0.1") == extract_release_notes.extract("0.0.1")


# ── download + checksum ──────────────────────────────────────────────────
@pytest.fixture()
def local_server(tmp_path):
    payload = b"DevRoom fake installer payload" * 4096
    digest = hashlib.sha256(payload).hexdigest()
    checksums_text = f"{digest}  DevRoom-Setup-0.0.4.exe\n"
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

        def log_message(self, *args):  # silence test output
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", digest, payload
    finally:
        server.shutdown()
        server.server_close()


def test_fetch_checksums_and_download(local_server, tmp_path):
    base, digest, payload = local_server
    checksums = fetch_checksums(base + "/checksums.txt")
    assert checksums["DevRoom-Setup-0.0.4.exe"] == digest

    progress: list[tuple[int, int]] = []
    dest = tmp_path / "DevRoom-Setup-0.0.4.exe"
    download_file(base + "/installer.exe", dest, digest, progress=lambda d, t: progress.append((d, t)))
    assert dest.read_bytes() == payload
    assert sha256_file(dest) == digest
    assert progress and progress[-1][0] == len(payload)
    assert not dest.with_name(dest.name + ".part").exists()


def test_download_rejects_bad_hash(local_server, tmp_path):
    base, _digest, _payload = local_server
    dest = tmp_path / "bad.exe"
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        download_file(base + "/installer.exe", dest, "0" * 64)
    assert not dest.exists()
    assert not dest.with_name(dest.name + ".part").exists()


# ── checker: release parsing with a fake response ─────────────────────────
class _FakeResponse:
    def __init__(self, status_code, data=None, headers=None):
        self.status_code = status_code
        self._data = data
        self.headers = headers or {}

    def json(self):
        return self._data


def _release_payload(tag, draft=False, prerelease=False, with_checksums=True):
    assets = [
        {
            "name": "DevRoom-Setup-0.0.4.exe",
            "size": 1234,
            "browser_download_url": "https://example.invalid/DevRoom-Setup-0.0.4.exe",
        }
    ]
    if with_checksums:
        assets.append(
            {"name": "checksums.txt", "size": 100, "browser_download_url": "https://example.invalid/checksums.txt"}
        )
        assets.append(
            {
                "name": "checksums.txt.minisig",
                "size": 220,
                "browser_download_url": "https://example.invalid/checksums.txt.minisig",
            }
        )
    return {
        "tag_name": tag,
        "body": "## Changes\n- Faster startup",
        "html_url": f"https://github.com/x/y/releases/tag/{tag}",
        "draft": draft,
        "prerelease": prerelease,
        "assets": assets,
    }


class _FakeSession:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get(self, url, headers=None, timeout=None):
        self.calls.append((url, headers))
        return self.response


def test_fetch_latest_release_update(monkeypatch):
    monkeypatch.setattr(checker, "APP_VERSION", "0.0.1")
    resp = _FakeResponse(200, _release_payload("v0.0.4"), {"ETag": 'W/"abc"'})
    session = _FakeSession(resp)
    monkeypatch.setattr(checker, "_session", lambda: session)
    result = checker.fetch_latest_release(etag='W/"old"')
    assert result.status == "update"
    assert result.release.version == "0.0.4"
    assert result.release.installer_name == "DevRoom-Setup-0.0.4.exe"
    assert result.release.checksums_url is not None
    assert result.release.signature_url == "https://example.invalid/checksums.txt.minisig"
    assert result.release.notes.startswith("## Changes")
    assert result.etag == 'W/"abc"'
    # Never send a conditional header: a stale ETag produced false 304s on GitHub.
    assert all("If-None-Match" not in (headers or {}) for _url, headers in session.calls)


def test_fetch_latest_release_latest_and_unexpected_304(monkeypatch):
    resp = _FakeResponse(200, _release_payload("v0.0.1"))
    monkeypatch.setattr(checker, "_session", lambda: _FakeSession(resp))
    assert checker.fetch_latest_release().status == "latest"

    # An unexpected 304 is treated as an error, never as "up to date".
    monkeypatch.setattr(checker, "_session", lambda: _FakeSession(_FakeResponse(304)))
    result = checker.fetch_latest_release(etag='W/"x"')
    assert result.status == "error"
    assert result.http_status == 304

    monkeypatch.setattr(checker, "_session", lambda: _FakeSession(_FakeResponse(200, _release_payload("v0.0.4", draft=True))))
    assert checker.fetch_latest_release().status == "latest"

    monkeypatch.setattr(checker, "_session", lambda: _FakeSession(_FakeResponse(200, _release_payload("v0.0.4", prerelease=True))))
    assert checker.fetch_latest_release().status == "latest"


def test_fetch_latest_release_errors(monkeypatch):
    monkeypatch.setattr(checker, "_session", lambda: _FakeSession(_FakeResponse(500)))
    assert checker.fetch_latest_release().status == "error"
    monkeypatch.setattr(checker, "_session", lambda: _FakeSession(_FakeResponse(404)))
    assert checker.fetch_latest_release().status == "latest"

    def boom():
        raise RuntimeError("offline")

    monkeypatch.setattr(checker, "_session", boom)
    assert checker.fetch_latest_release().status == "error"


# ── controller: stage + reconcile + apply-on-exit ─────────────────────────
def test_stage_reconcile_and_apply(monkeypatch, tmp_path, local_server):
    base, digest, payload = local_server
    updates = tmp_path / "updates"
    monkeypatch.setattr(state_mod, "STATE_FILE", tmp_path / "updater_state.json")
    monkeypatch.setattr(controller, "updates_dir", lambda: updates)
    monkeypatch.setattr(controller, "APP_VERSION", "0.0.1")

    release = checker.ReleaseInfo(
        version="0.0.4",
        tag="v0.0.4",
        notes="## What's new\n- Shiny",
        page_url="https://example.invalid/release",
        installer_name="DevRoom-Setup-0.0.4.exe",
        installer_url=base + "/installer.exe",
        installer_size=len(payload),
        checksums_url=base + "/checksums.txt",
        signature_url=base + "/checksums.txt.minisig",
    )
    pending = controller.download_and_stage(release, etag="etag-1")
    assert pending is not None
    installer = Path(pending["installer"])
    assert installer.is_file() and sha256_file(installer) == digest
    assert state_mod.load_state()["pending"]["version"] == "0.0.4"
    assert controller.pending_update() is not None

    # Refuses releases without checksums / installer.
    no_sum = checker.ReleaseInfo(version="0.0.4", tag="v0.0.4", installer_name="x.exe", installer_url=base + "/installer.exe")
    assert controller.download_and_stage(no_sum) is None

    # Simulate the app closing: helper is spawned (fake), state marked applied.
    spawned = {}

    def fake_spawn(pid, installer_path, candidates=None, log_path=None):
        spawned["installer"] = installer_path
        return True

    monkeypatch.setattr(controller, "spawn_apply_update", fake_spawn)
    assert controller.apply_pending_update_on_exit() is True
    assert spawned["installer"] == installer
    st = state_mod.load_state()
    assert st["pending"] is None
    assert st["whats_new"]["version"] == "0.0.4"
    assert "Shiny" in st["whats_new"]["notes"]
    assert controller.pending_update() is None

    # New version starts (APP_VERSION patched to 0.0.4) → reconcile keeps notes.
    monkeypatch.setattr(controller, "APP_VERSION", "0.0.4")
    st2 = controller.reconcile_state()
    assert st2["whats_new"]["version"] == "0.0.4"


def test_reconcile_clears_stale_pending(monkeypatch, tmp_path):
    monkeypatch.setattr(state_mod, "STATE_FILE", tmp_path / "updater_state.json")
    state_mod.save_state(
        {
            "etag": None,
            "last_check": 0,
            "pending": {"version": "0.0.0", "installer": str(tmp_path / "nope.exe")},
            "whats_new": None,
        }
    )
    st = controller.reconcile_state()
    assert st["pending"] is None
    assert st["whats_new"] is None


# ── regression tests for updater edge cases ──────────────────────────────
def test_version_key_keeps_fourth_component():
    assert versioning.version_key("v0.0.9.1") == "0.0.9.1"
    assert versioning.version_key("0.0.9.0") == "0.0.9"
    assert versioning.version_key("v0.0.9.1-beta") == "0.0.9.1-beta"
    assert versioning.is_newer("0.0.9.1", "0.0.9") is True


def test_beta_channel_picks_highest_version_not_first(monkeypatch):
    monkeypatch.setattr(checker, "APP_VERSION", "0.0.9")
    releases = [
        _release_payload("v0.0.9"),
        _release_payload("v0.0.10-beta", prerelease=True),
    ]
    monkeypatch.setattr(checker, "_session", lambda: _FakeSession(_FakeResponse(200, releases)))
    res = checker.fetch_latest_release(channel="beta")
    assert res.status == "update"
    assert res.release.version == "0.0.10-beta"
    assert res.release.tag == "v0.0.10-beta"


def test_pending_update_respects_skip_and_snooze(monkeypatch, tmp_path):
    import app.config as config_mod

    monkeypatch.setattr(state_mod, "STATE_FILE", tmp_path / "updater_state.json")
    monkeypatch.setattr(controller, "APP_VERSION", "0.0.5")
    installer = tmp_path / "DevRoom-Setup-0.0.9.exe"
    installer.write_bytes(b"installer")
    pending = {
        "version": "0.0.9",
        "installer": str(installer),
        "sha256": sha256_file(installer),
    }
    state_mod.save_state({"etag": None, "last_check": 0, "pending": pending, "whats_new": None})
    cfg = config_mod.Config(tmp_path / "config.json")
    monkeypatch.setattr(config_mod, "get_config", lambda: cfg)
    assert controller.pending_update() is not None

    cfg.set("skipped_update_version", "0.0.9")
    assert controller.pending_update() is None
    assert controller.apply_pending_update_on_exit() is False

    cfg.set("skipped_update_version", "")
    cfg.set("update_snooze_version", "0.0.9")
    cfg.set("update_snooze_until", time.time() + 3600)
    assert controller.pending_update() is None

    cfg.set("update_snooze_until", 0.0)
    assert controller.pending_update() is not None


def test_whats_new_distinguishes_prerelease_from_final(monkeypatch, tmp_path):
    import app.config as config_mod
    from app.updater import whats_new

    monkeypatch.setattr(state_mod, "STATE_FILE", tmp_path / "updater_state.json")
    cfg = config_mod.Config(tmp_path / "config.json")
    monkeypatch.setattr(config_mod, "get_config", lambda: cfg)
    state_mod.save_state(
        {
            "etag": None,
            "last_check": 0,
            "pending": None,
            "whats_new": {"version": "0.0.9-beta", "notes": "beta notes", "page_url": ""},
        }
    )
    monkeypatch.setattr(whats_new, "APP_VERSION", "0.0.9-beta")
    info = whats_new.get_pending_whats_new()
    assert info and info["notes"] == "beta notes"
    whats_new.mark_whats_new_seen(info["version"])
    assert cfg.get("whats_new_seen_version") == "0.0.9-beta"
    assert whats_new.get_pending_whats_new() is None

    state_mod.save_state(
        {
            "etag": None,
            "last_check": 0,
            "pending": None,
            "whats_new": {"version": "0.0.9", "notes": "final notes", "page_url": ""},
        }
    )
    monkeypatch.setattr(whats_new, "APP_VERSION", "0.0.9")
    info = whats_new.get_pending_whats_new()
    assert info and info["notes"] == "final notes"


def test_mark_whats_new_seen_does_not_clear_pending_concurrently(monkeypatch, tmp_path):
    import app.config as config_mod
    from app.updater import whats_new

    monkeypatch.setattr(state_mod, "STATE_FILE", tmp_path / "updater_state.json")
    cfg = config_mod.Config(tmp_path / "config.json")
    monkeypatch.setattr(config_mod, "get_config", lambda: cfg)
    pending = {"version": "0.0.9", "installer": str(tmp_path / "x.exe")}
    state_mod.save_state(
        {
            "etag": None,
            "last_check": 0,
            "pending": pending,
            "whats_new": {"version": "0.0.9", "notes": "n"},
        }
    )
    whats_new.mark_whats_new_seen("0.0.9")
    st = state_mod.load_state()
    assert st["whats_new"] is None
    assert st["pending"] == pending


def test_changelog_and_delta_keep_prerelease_identity(monkeypatch, tmp_path):
    from app.updater import delta

    monkeypatch.setattr(
        changelog_mod,
        "changelog_text",
        lambda: "## [0.0.9-beta]\nBeta notes\n## [0.0.9]\nFinal notes\n",
    )
    assert "Beta notes" in changelog_mod.changelog_for_version("0.0.9-beta")
    final = changelog_mod.changelog_for_version("0.0.9")
    assert "Final notes" in final and "Beta notes" not in final

    old = tmp_path / "old"
    new = tmp_path / "new"
    old.mkdir()
    new.mkdir()
    (old / "a.txt").write_text("old", encoding="utf-8")
    (new / "a.txt").write_text("new", encoding="utf-8")
    patch = tmp_path / "delta.zip"
    delta.create_delta_patch(old, new, patch, from_version="0.0.8", to_version="0.0.9-beta")
    assert delta.read_delta_manifest(patch)["to_version"] == "0.0.9-beta"
    target = tmp_path / "target"
    target.mkdir()
    (target / "a.txt").write_text("old", encoding="utf-8")
    with pytest.raises(ValueError, match="targets v0.0.9-beta"):
        delta.apply_delta_patch(target, patch, expected_to_version="0.0.9")
    assert (target / "a.txt").read_text(encoding="utf-8") == "old"
    applied = delta.apply_delta_patch(target, patch, expected_to_version="0.0.9-beta")
    assert applied["applied"] is True
