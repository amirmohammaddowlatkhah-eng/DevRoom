"""Tests for minisign signing of checksums.txt and updater verification order."""
from __future__ import annotations

import hashlib
import http.server
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

from _minisign_test_utils import (  # noqa: E402
    TEST_KEY_ID,
    TEST_PUBLIC_KEY,
    TEST_SEED,
    sign_checksums,
)
from app.updater import checker, controller, minisign, state as state_mod  # noqa: E402
from app.updater import downloader  # noqa: E402


def _other_public_key() -> str:
    return minisign.public_key_for_seed(bytes([7] * 32), TEST_KEY_ID)


# ── Ed25519 + minisign parsing/verification ──────────────────────────────
def test_ed25519_rfc8032_test_vector():
    seed = bytes.fromhex(
        "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"
    )
    pub = bytes.fromhex(
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
    )
    sig = bytes.fromhex(
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
    )
    assert minisign.ed25519_public_key(seed) == pub
    assert minisign.ed25519_sign(b"", seed) == sig
    assert minisign.ed25519_verify(sig, b"", pub) is True
    assert minisign.ed25519_verify(sig, b"x", pub) is False
    assert minisign.ed25519_verify(sig[:-1] + b"\x00", b"", pub) is False


def test_hardcoded_release_public_key_is_a_valid_minisign_key():
    from app.version import MINISIGN_PUBLIC_KEY

    key_id, pub = minisign.parse_public_key(MINISIGN_PUBLIC_KEY)
    assert len(key_id) == 8
    assert len(pub) == 32
    # minisign prints the key id in reverse byte order in its comment.
    assert key_id[::-1].hex().upper() == "4412B7A512C3A316"


@pytest.mark.parametrize("prehashed", [True, False])
def test_verify_minisign_valid_and_tamper_cases(prehashed):
    data = b"abc  DevRoom-Setup-0.0.9.exe\n"
    sig = minisign.sign_minisign_data(
        data,
        seed=TEST_SEED,
        key_id=TEST_KEY_ID,
        trusted_comment="timestamp:1\tfile:checksums.txt",
        prehashed=prehashed,
    )
    comment = minisign.verify_minisign_data(data, sig, TEST_PUBLIC_KEY)
    assert comment == "timestamp:1\tfile:checksums.txt"

    # Checksums changed after signing → rejected.
    with pytest.raises(minisign.MinisignError, match="does not match"):
        minisign.verify_minisign_data(data + b"evil\n", sig, TEST_PUBLIC_KEY)

    # Trusted comment altered without re-signing → global signature rejected.
    lines = sig.splitlines()
    lines[2] = "trusted comment: timestamp:999\tfile:evil.txt"
    with pytest.raises(minisign.MinisignError, match="trusted comment"):
        minisign.verify_minisign_data(data, "\n".join(lines) + "\n", TEST_PUBLIC_KEY)

    # Signature made by another key id → rejected.
    other_id_sig = minisign.sign_minisign_data(
        data, seed=TEST_SEED, key_id=b"OTHERKEY", trusted_comment="x", prehashed=prehashed
    )
    with pytest.raises(minisign.MinisignError, match="different minisign key"):
        minisign.verify_minisign_data(data, other_id_sig, TEST_PUBLIC_KEY)

    # Same key id but a different public key → rejected.
    with pytest.raises(minisign.MinisignError):
        minisign.verify_minisign_data(data, sig, _other_public_key())

    # A corrupted signature line is rejected, never silently ignored.
    corrupted = sig.replace(lines[1], lines[1][:-8] + "AAAAAAA=")
    with pytest.raises(minisign.MinisignError):
        minisign.verify_minisign_data(data, corrupted, TEST_PUBLIC_KEY)


def test_malformed_signature_and_public_key_raise():
    with pytest.raises(minisign.MinisignError):
        minisign.verify_minisign_data(b"x", "not a signature", TEST_PUBLIC_KEY)
    with pytest.raises(minisign.MinisignError):
        minisign.verify_minisign_data(b"x", sign_checksums("x"), "")
    with pytest.raises(minisign.MinisignError):
        minisign.verify_minisign_data(b"x", sign_checksums("x"), "not-base64!!!")


# ── signed checksums download helper ─────────────────────────────────────
class _Server:
    """Tiny configurable HTTP server for signed-checksum/installer tests."""

    def __init__(self) -> None:
        self.routes: dict[str, bytes] = {}
        self.requests: list[str] = []
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                owner.requests.append(self.path)
                body = owner.routes.get(self.path)
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture()
def signed_server():
    server = _Server()
    try:
        yield server
    finally:
        server.close()


@pytest.fixture()
def test_minisign_key(monkeypatch):
    import app.version as version_mod

    monkeypatch.setattr(version_mod, "MINISIGN_PUBLIC_KEY", TEST_PUBLIC_KEY)


def test_fetch_signed_checksums_verifies_signature_before_parsing(
    signed_server, monkeypatch
):
    payload = b"installer payload"
    digest = hashlib.sha256(payload).hexdigest()
    text = f"{digest}  DevRoom-Setup-0.0.9.exe\n"
    signed_server.routes["/checksums.txt"] = text.encode()
    signed_server.routes["/checksums.txt.minisig"] = sign_checksums(text).encode()

    order: list[str] = []
    real_verify = minisign.verify_minisign_data
    real_parse = downloader.parse_checksums

    def spy_verify(*args, **kwargs):
        order.append("verify")
        return real_verify(*args, **kwargs)

    def spy_parse(*args, **kwargs):
        order.append("parse")
        return real_parse(*args, **kwargs)

    monkeypatch.setattr(minisign, "verify_minisign_data", spy_verify)
    monkeypatch.setattr(downloader, "parse_checksums", spy_parse)

    result = downloader.fetch_signed_checksums(
        signed_server.base + "/checksums.txt",
        signed_server.base + "/checksums.txt.minisig",
        public_key_text=TEST_PUBLIC_KEY,
    )
    assert result == {"DevRoom-Setup-0.0.9.exe": digest}
    assert order == ["verify", "parse"]

    # If checksums.txt is tampered, parse_checksums is never reached.
    order.clear()
    signed_server.routes["/checksums.txt"] = (text + "evil\n").encode()
    with pytest.raises(minisign.MinisignError):
        downloader.fetch_signed_checksums(
            signed_server.base + "/checksums.txt",
            signed_server.base + "/checksums.txt.minisig",
            public_key_text=TEST_PUBLIC_KEY,
        )
    assert order == ["verify"]

    # Missing signature asset URL is refused outright.
    with pytest.raises(minisign.MinisignError, match="minisig"):
        downloader.fetch_signed_checksums(
            signed_server.base + "/checksums.txt", "", public_key_text=TEST_PUBLIC_KEY
        )


# ── controller integration (signature first, then installer SHA-256) ─────
def _release(base: str, *, signature: bool = True) -> checker.ReleaseInfo:
    return checker.ReleaseInfo(
        version="0.0.9",
        tag="v0.0.9",
        installer_name="DevRoom-Setup-0.0.9.exe",
        installer_url=base + "/installer.exe",
        checksums_url=base + "/checksums.txt",
        signature_url=base + "/checksums.txt.minisig" if signature else None,
    )


def test_stage_rejects_missing_signature_before_downloading_installer(
    signed_server, tmp_path, monkeypatch, test_minisign_key
):
    monkeypatch.setattr(state_mod, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(controller, "updates_dir", lambda: tmp_path / "updates")
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(controller, "_record_update_event", lambda kind, **kw: events.append((kind, kw)))

    signed_server.routes["/checksums.txt"] = b"0" * 64 + b"  DevRoom-Setup-0.0.9.exe\n"
    signed_server.routes["/installer.exe"] = b"installer"

    release = _release(signed_server.base, signature=False)
    assert controller.download_and_stage(release) is None
    assert "minisig" in controller.last_stage_error()
    assert signed_server.requests == []  # nothing downloaded without a signature
    assert state_mod.load_state().get("pending") is None
    assert any(e[1].get("action") == "rejected" for e in events)


def test_stage_rejects_tampered_checksums_and_never_downloads_installer(
    signed_server, tmp_path, monkeypatch, test_minisign_key
):
    monkeypatch.setattr(state_mod, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(controller, "updates_dir", lambda: tmp_path / "updates")
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(controller, "_record_update_event", lambda kind, **kw: events.append((kind, kw)))

    payload = b"real installer"
    good = f"{hashlib.sha256(payload).hexdigest()}  DevRoom-Setup-0.0.9.exe\n"
    tampered = f"{'f' * 64}  DevRoom-Setup-0.0.9.exe\n"
    signed_server.routes["/checksums.txt.minisig"] = sign_checksums(good).encode()
    signed_server.routes["/checksums.txt"] = tampered.encode()
    signed_server.routes["/installer.exe"] = payload

    assert controller.download_and_stage(_release(signed_server.base)) is None
    err = controller.last_stage_error()
    assert "checksums.txt.minisig verification failed" in err
    # Signature is checked before the installer URL is ever requested.
    assert "/checksums.txt.minisig" in signed_server.requests
    assert "/checksums.txt" in signed_server.requests
    assert "/installer.exe" not in signed_server.requests
    assert state_mod.load_state().get("pending") is None
    rejected = [e for e in events if e[1].get("action") == "rejected"]
    assert rejected and "verification failed" in rejected[-1][1]["reason"]


def test_stage_rejects_signature_from_wrong_key(
    signed_server, tmp_path, monkeypatch, test_minisign_key
):
    monkeypatch.setattr(state_mod, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(controller, "updates_dir", lambda: tmp_path / "updates")
    monkeypatch.setattr(controller, "_record_update_event", lambda *a, **k: None)
    payload = b"installer"
    text = f"{hashlib.sha256(payload).hexdigest()}  DevRoom-Setup-0.0.9.exe\n"
    signed_server.routes["/checksums.txt"] = text.encode()
    signed_server.routes["/checksums.txt.minisig"] = sign_checksums(text).encode()
    signed_server.routes["/installer.exe"] = payload

    import app.version as version_mod

    monkeypatch.setattr(version_mod, "MINISIGN_PUBLIC_KEY", _other_public_key())
    assert controller.download_and_stage(_release(signed_server.base)) is None
    assert "verification failed" in controller.last_stage_error()
    assert "/installer.exe" not in signed_server.requests


def test_stage_verifies_signature_then_installer_sha256(
    signed_server, tmp_path, monkeypatch, test_minisign_key
):
    monkeypatch.setattr(state_mod, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(controller, "updates_dir", lambda: tmp_path / "updates")
    monkeypatch.setattr(controller, "_record_update_event", lambda *a, **k: None)
    payload = b"genuine installer payload"
    digest = hashlib.sha256(payload).hexdigest()
    text = f"{digest}  DevRoom-Setup-0.0.9.exe\n"
    signed_server.routes["/checksums.txt"] = text.encode()
    signed_server.routes["/checksums.txt.minisig"] = sign_checksums(text).encode()

    # Signature is valid, but the served installer does not match the signed hash:
    # the second check (SHA-256) must also fail and nothing may be staged.
    signed_server.routes["/installer.exe"] = b"tampered installer payload"
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        controller.download_and_stage(_release(signed_server.base))
    assert state_mod.load_state().get("pending") is None
    assert not (tmp_path / "updates" / "DevRoom-Setup-0.0.9.exe").exists()

    # With the genuine installer both checks pass.
    signed_server.routes["/installer.exe"] = payload
    pending = controller.download_and_stage(_release(signed_server.base))
    assert pending is not None
    assert pending["sha256"] == digest
    assert Path(pending["installer"]).is_file()
    assert controller.last_stage_error() == ""
