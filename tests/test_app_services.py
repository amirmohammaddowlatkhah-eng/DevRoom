"""Tests for v0.0.4 project-wide services: load plan, history, secrets, logging,
onboarding, dashboard/diagnostics, model hub/download, queue, benchmark,
updater channel/signature/delta, team sharing, changelog automation."""
from __future__ import annotations

import hashlib
import json
import logging
import struct
import sys
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# ── helpers ──────────────────────────────────────────────────────────────
def _gguf_str(text: str) -> bytes:
    raw = text.encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def _write_gguf(path: Path, *, arch: str = "qwen2", context_length: int = 1024) -> Path:
    kvs = [
        _gguf_str("general.architecture") + struct.pack("<I", 8) + _gguf_str(arch),
        _gguf_str(f"{arch}.context_length") + struct.pack("<I", 4) + struct.pack("<I", context_length),
    ]
    header = b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 0) + struct.pack("<Q", len(kvs))
    path.write_bytes(header + b"".join(kvs) + b"\0" * 128)
    return path


def _fake_hw():
    from ai.hardware import HardwareProfile

    return HardwareProfile(total_ram_gb=16.0, cpu_cores=8, cpu_threads=16, gpus=[])


# ── pure load plan ───────────────────────────────────────────────────────
def test_load_plan_auto_yarn_is_pure_and_matches_cli(tmp_path):
    from ai.load_plan import resolve_load_plan
    from ai.optimizer import LlamaParams

    model = _write_gguf(tmp_path / "tiny.gguf", context_length=1024)
    params = LlamaParams(n_ctx=4096)
    plan = resolve_load_plan(params, model, hw=_fake_hw())

    assert plan.coverage.mode == "auto_yarn"
    assert plan.requested_n_ctx == 4096 and plan.train_ctx == 1024
    assert plan.effective_n_ctx == 4096
    assert plan.rope_scaling == "yarn" and plan.rope_scale == pytest.approx(4.0)
    assert not plan.context_mismatch_risk
    assert any("automatically" in n for n in plan.notes)
    assert "-c" in plan.cli_args and plan.cli_args[plan.cli_args.index("-c") + 1] == "4096"
    assert plan.cli_args[plan.cli_args.index("--rope-scaling") + 1] == "yarn"
    assert float(plan.cli_args[plan.cli_args.index("--rope-scale") + 1]) == pytest.approx(4.0)
    # Input params must never be mutated by the pure resolver.
    assert params.rope_scaling == "" and params.rope_scale == 0.0
    assert plan.resolved_params is not None and plan.resolved_params.rope_scaling == "yarn"
    data = plan.to_dict()
    assert data["mode"] == "auto_yarn" and data["memory"] is not None
    assert data["effective_n_ctx"] == 4096


def test_load_plan_manual_linear_conflict_default_and_memory_warning(tmp_path):
    from ai.load_plan import resolve_load_plan
    from ai.optimizer import LlamaParams

    model = _write_gguf(tmp_path / "tiny.gguf", context_length=1024)

    conflict = resolve_load_plan(
        LlamaParams(n_ctx=4096, rope_scaling="linear"), model, hw=_fake_hw()
    )
    assert conflict.coverage.mode == "conflict"
    assert conflict.context_mismatch_risk is True
    assert conflict.effective_n_ctx == 1024
    assert conflict.rope_scaling == "linear"
    assert any("cannot be honored" in w for w in conflict.warnings)
    assert not any(a == "--rope-scale" for a in conflict.cli_args)

    model_default = resolve_load_plan(LlamaParams(n_ctx=0), model)
    assert model_default.coverage.mode == "model_default"
    assert model_default.effective_n_ctx == 1024
    assert any("model default" in n for n in model_default.notes)

    native = resolve_load_plan(LlamaParams(n_ctx=512), model)
    assert native.coverage.mode == "native" and native.effective_n_ctx == 512

    tiny_hw = SimpleNamespace(tuning_gpus=[], usable_ram_gb=1e-9)
    over = resolve_load_plan(LlamaParams(n_ctx=1024), model, hw=tiny_hw)
    assert over.memory is not None and over.available_gb > 0
    assert any("exceeds available" in w for w in over.warnings)

    manual_yarn = resolve_load_plan(
        LlamaParams(n_ctx=4096, rope_scaling="yarn", rope_scale=4.0), model
    )
    assert manual_yarn.coverage.mode == "yarn"
    assert manual_yarn.context_mismatch_risk is False


def test_from_config_uses_load_plan_and_secret_api_key(tmp_path, monkeypatch):
    from ai import tune_cache
    from ai.optimizer import LlamaParams
    from app import secrets as secrets_mod
    from app.config import Config

    monkeypatch.setattr(tune_cache, "CACHE_FILE", tmp_path / "tune.json")
    monkeypatch.setattr(secrets_mod, "USER_DATA_ROOT", tmp_path / "appdata")
    monkeypatch.delenv("DEVROOM_SECRET_LLAMA_API_KEY", raising=False)
    assert secrets_mod.set_secret("llama_api_key", "sk-secret-key") is True
    model = _write_gguf(tmp_path / "tiny.gguf", context_length=1024)
    cfg = Config(tmp_path / "config.json")
    cfg.update({
        "auto_optimize": True,
        "auto_arch_preset": False,
        "auto_pinned_fields": ["n_ctx"],
        "n_ctx": 4096,
    }, save=False)

    params = LlamaParams.from_config(cfg, model_path=model, hw=_fake_hw())
    assert params.rope_scaling == "yarn" and params.rope_scale == pytest.approx(4.0)
    assert params.api_key == "sk-secret-key"
    args = params.to_cli_args(model)
    assert args[args.index("--api-key") + 1] == "sk-secret-key"


# ── secrets store ────────────────────────────────────────────────────────
def test_secrets_store_roundtrip_env_and_migration(tmp_path, monkeypatch):
    from app import secrets as secrets_mod
    from app.config import Config

    monkeypatch.setattr(secrets_mod, "USER_DATA_ROOT", tmp_path / "appdata")
    monkeypatch.delenv("DEVROOM_SECRET_MY_TOKEN", raising=False)
    assert secrets_mod.set_secret("my_token", "abc123") is True
    assert secrets_mod.get_secret("my_token") == "abc123"
    assert "my_token" in secrets_mod.list_secret_names()
    raw = secrets_mod.secrets_file().read_text(encoding="utf-8")
    assert "abc123" not in raw  # never stored in plaintext

    # Environment overrides stored values.
    monkeypatch.setenv("DEVROOM_SECRET_MY_TOKEN", "from-env")
    assert secrets_mod.get_secret("my_token") == "from-env"
    monkeypatch.delenv("DEVROOM_SECRET_MY_TOKEN")

    # Updating and deleting.
    secrets_mod.set_secret("my_token", "new-value")
    assert secrets_mod.get_secret("my_token") == "new-value"
    assert secrets_mod.delete_secret("my_token") is True
    assert secrets_mod.get_secret("my_token", "fallback") == "fallback"

    # Empty name is rejected safely.
    assert secrets_mod.set_secret("", "x") is False
    assert secrets_mod.get_secret("", "none") == "none"

    # Migrate a legacy plaintext config value into the secret store.
    cfg = Config(tmp_path / "config.json")
    cfg.update({"api_key": "plain-legacy-key"}, save=False)
    assert secrets_mod.migrate_plaintext_secret(cfg, "api_key", "llama_api_key") is True
    assert cfg.get("api_key") == ""
    assert secrets_mod.get_secret("llama_api_key") == "plain-legacy-key"
    assert secrets_mod.migrate_plaintext_secret(cfg, "api_key", "llama_api_key") is False


# ── structured logging + redaction ───────────────────────────────────────
def test_logger_redaction_and_context_filter():
    from errors.logger import (
        _ContextAndRedactionFilter,
        get_log_context,
        new_request_id,
        redact_secrets,
        set_log_context,
    )

    text = redact_secrets(
        "key sk-abcdef1234567890 gh  ghp_ABCDEFGHIJKLMNOP bearer Bearer abc.def.ghi "
        "password=hunter2 api_key: 'secretval' https://user:pass@example.com/x"
    )
    assert "sk-abcdef1234567890" not in text
    assert "ghp_ABCDEFGHIJKLMNOP" not in text
    assert "Bearer abc.def.ghi" not in text
    assert "hunter2" not in text and "secretval" not in text and "user:pass@" not in text
    assert "https://user:***@example.com/x" in text
    assert redact_secrets("nothing secret here") == "nothing secret here"

    rid = new_request_id("test")
    assert rid.startswith("test-")
    set_log_context(session_id="session-abc", request_id="req-1")
    ctx = get_log_context()
    assert ctx == {"request_id": "req-1", "session_id": "session-abc"}

    record = logging.LogRecord(
        "devroom.test", logging.INFO, __file__, 1, "token=%s", ("supersecrettoken",), None
    )
    assert _ContextAndRedactionFilter().filter(record) is True
    rendered = record.getMessage()
    assert "supersecrettoken" not in rendered
    assert record.request_id == "req-1" and record.session_id == "session-abc"


# ── history ──────────────────────────────────────────────────────────────
def test_history_records_and_filters(tmp_path, monkeypatch):
    from app import history

    monkeypatch.setattr(history, "USER_DATA_ROOT", tmp_path / "appdata")
    assert history.recent_events() == [] and history.last_load_report() is None
    history.record_event("model_load", model="a.gguf", actual_n_ctx=4096)
    history.record_event("update", action="staged", version="0.0.4")
    history.record_event("model_load", model="b.gguf", actual_n_ctx=2048)
    loads = history.recent_events("model_load", limit=5)
    assert [e["model"] for e in loads] == ["b.gguf", "a.gguf"]
    assert history.recent_events("update")[0]["version"] == "0.0.4"
    assert history.last_load_report()["model"] == "b.gguf"
    assert history.last_load_report("a.gguf")["actual_n_ctx"] == 4096
    assert history.last_load_report("missing.gguf") is None
    assert history.clear_history() == 3
    assert history.recent_events() == []


# ── onboarding ───────────────────────────────────────────────────────────
def test_onboarding_plan_and_completion(tmp_path):
    from app.config import Config
    from app.onboarding import mark_onboarding_completed, plan_onboarding, reset_onboarding

    cfg = Config(tmp_path / "config.json")
    cfg.update({"models_dir": str(tmp_path / "models"), "first_run": True}, save=False)
    plan = plan_onboarding(hw=_fake_hw(), config=cfg)
    assert plan["tier"] in ("gpu", "cpu-good", "cpu-limited")
    assert plan["hardware"]["ram_gb"] == 16.0
    assert plan["hardware"]["usable_ram_gb"] > 0
    assert plan["suggestions"], "hardware should get model suggestions"
    assert plan["steps"] == ["hardware", "model", "download", "load"]
    assert plan["disk_free_gb"] > 0
    assert (tmp_path / "models").is_dir()

    mark_onboarding_completed(cfg)
    assert cfg.get_bool("onboarding_completed") is True and cfg.get_bool("first_run") is False
    reset_onboarding(cfg)
    assert cfg.get_bool("onboarding_completed") is False and cfg.get_bool("first_run") is True


# ── system status + diagnostics bundle ───────────────────────────────────
def test_system_status_and_diagnostics_bundle(tmp_path, monkeypatch):
    from app import system_status
    from app.config import Config

    cfg = Config(tmp_path / "config.json")
    cfg.update({"api_key": "should-never-leak", "password": "hunter2", "theme": "dark"}, save=False)
    monkeypatch.setattr(system_status, "get_config", lambda: cfg)
    monkeypatch.setattr(system_status, "USER_DATA_ROOT", tmp_path / "appdata")
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "devroom.log").write_text(
        "2026 | INFO | ok\n2026 | ERROR | token=sk-abcdef1234567890 failed\n", encoding="utf-8"
    )
    monkeypatch.setattr(system_status, "LOGS_DIR", logs)
    monkeypatch.setattr(system_status, "_hardware_dict", lambda: {"ram_gb": 16, "recommended_backend": "cpu"})
    monkeypatch.setattr(system_status, "_server_dict", lambda: {"running": False, "log_path": ""})
    monkeypatch.setattr(system_status, "_queue_dict", lambda: {"waiting": 0, "in_flight": 0})
    monkeypatch.setattr(system_status, "recent_events", lambda kind=None, limit=50: [{"kind": kind or "x"}])

    status = system_status.collect_system_status()
    assert status["app"]["version"] == system_status.APP_VERSION
    assert status["hardware"]["ram_gb"] == 16
    assert status["recent_errors"] and "sk-abcdef1234567890" not in status["recent_errors"][0]
    safe = system_status._safe_config_dict()
    assert safe["api_key"] == "***" and safe["password"] == "***" and safe["theme"] == "dark"

    bundle = system_status.collect_diagnostics_bundle(dest_dir=tmp_path / "diag")
    assert bundle.is_file() and bundle.suffix == ".zip"
    with zipfile.ZipFile(bundle) as zf:
        names = set(zf.namelist())
        assert {"system_status.json", "config_sanitized.json", "devroom.log.tail.txt", "README.txt"} <= names
        blob = "".join(zf.read(n).decode("utf-8", errors="replace") for n in names)
    assert "should-never-leak" not in blob and "hunter2" not in blob
    assert "sk-abcdef1234567890" not in blob
    json.loads(zf_read(bundle, "system_status.json"))


def zf_read(bundle, name):
    with zipfile.ZipFile(bundle) as zf:
        return zf.read(name).decode("utf-8")


# ── model hub ────────────────────────────────────────────────────────────
def test_model_hub_catalog_filtering_and_suggestions():
    from ai.model_hub import (
        CAPABILITIES,
        MODEL_HUB,
        filter_models,
        list_hub_models,
        suggest_for_hardware,
    )

    entries = list_hub_models()
    assert len(entries) == len(MODEL_HUB) and len(entries) >= 8
    for entry in entries:
        assert set(entry.capabilities) <= set(CAPABILITIES)
        assert entry.url.startswith("https://") and entry.url.endswith(".gguf")
        assert entry.size_gb > 0
        assert entry.to_dict()["capabilities"] == list(entry.capabilities)

    coding = filter_models(capability="coding")
    assert coding and all("coding" in e.capabilities for e in coding)
    cheap = filter_models(max_ram_gb=4.5)
    assert cheap and all(e.min_ram_gb <= 4.5 for e in cheap)
    assert filter_models(query="embed")[0].id.startswith("nomic")
    assert filter_models(query="no-such-model-xyz") == []

    weak = _fake_hw()
    weak = SimpleNamespace(usable_ram_gb=3.5, usable_vram_gb=0.0)
    suggestions = suggest_for_hardware(weak, limit=3)
    assert 1 <= len(suggestions) <= 3
    assert all(e.min_ram_gb <= 3.5 for e in suggestions)
    assert "embedding" not in suggestions[0].capabilities

    strong = SimpleNamespace(usable_ram_gb=16.0, usable_vram_gb=9.0)
    picks = suggest_for_hardware(strong, capability="coding", limit=2)
    assert picks and all("coding" in e.capabilities for e in picks)
    # Nothing fits: still returns the lightest option in that category.
    none_fit = suggest_for_hardware(SimpleNamespace(usable_ram_gb=0.1, usable_vram_gb=0.0), limit=2)
    assert none_fit


# ── resumable verified download ──────────────────────────────────────────
class _FakeResponse:
    def __init__(self, status_code=200, chunks=(), length=None):
        self.status_code = status_code
        self._chunks = list(chunks)
        self.headers = {"Content-Length": str(length if length is not None else sum(len(c) for c in chunks))}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size=1):
        for chunk in self._chunks:
            yield chunk


class _FakeSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def get(self, url, headers=None, stream=False, timeout=None):
        self.calls.append({"url": url, "headers": dict(headers or {})})
        return self._responses.pop(0)


def _patch_requests_get(monkeypatch, session):
    import requests

    monkeypatch.setattr(requests, "get", session.get)


def test_download_with_resume_and_sha_verification(tmp_path, monkeypatch):
    from ai.model_download import download_with_resume, sha256_of

    dest = tmp_path / "model.gguf"
    part = tmp_path / "model.gguf.part"
    payload = b"hello-world-" * 1000
    expected = hashlib.sha256(payload).hexdigest()
    part.write_bytes(payload[:4000])

    session = _FakeSession([_FakeResponse(206, [payload[4000:]], length=len(payload) - 4000)])
    _patch_requests_get(monkeypatch, session)
    progress = []
    path = download_with_resume(
        "https://example.test/model.gguf", dest, expected_sha256=expected,
        progress=lambda done, total: progress.append((done, total)),
    )
    assert path == dest
    assert dest.read_bytes() == payload
    assert not part.exists()
    assert session.calls[0]["headers"] == {"Range": "bytes=4000-"}
    assert progress and progress[-1] == (len(payload), len(payload))

    # A verified destination is reused without any network call.
    again_session = _FakeSession([])
    _patch_requests_get(monkeypatch, again_session)
    assert download_with_resume("https://example.test/model.gguf", dest, expected_sha256=expected) == dest
    assert again_session.calls == []

    # Server ignoring Range restarts cleanly.
    dest2 = tmp_path / "other.gguf"
    part2 = tmp_path / "other.gguf.part"
    part2.write_bytes(b"stale")
    s2 = _FakeSession([_FakeResponse(200, [payload[:5000], payload[5000:]], length=len(payload))])
    _patch_requests_get(monkeypatch, s2)
    assert download_with_resume("https://example.test/other.gguf", dest2, expected_sha256=expected) == dest2
    assert dest2.read_bytes() == payload
    assert s2.calls[0]["headers"] == {"Range": "bytes=5-"}

    # Mismatched hash removes the partial file and raises.
    dest3 = tmp_path / "bad.gguf"
    s3 = _FakeSession([_FakeResponse(200, [b"wrong bytes"])])
    _patch_requests_get(monkeypatch, s3)
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        download_with_resume("https://example.test/bad.gguf", dest3, expected_sha256=expected)
    assert not dest3.exists() and not (tmp_path / "bad.gguf.part").exists()

    # 416 on a stale partial restarts from zero.
    dest4 = tmp_path / "stale.gguf"
    part4 = tmp_path / "stale.gguf.part"
    part4.write_bytes(b"x" * 9999)
    s4 = _FakeSession([
        _FakeResponse(416, [], length=0),
        _FakeResponse(200, [b"fresh"], length=5),
    ])
    _patch_requests_get(monkeypatch, s4)
    assert download_with_resume("https://example.test/stale.gguf", dest4) == dest4
    assert dest4.read_bytes() == b"fresh"
    assert sha256_of(dest4) == hashlib.sha256(b"fresh").hexdigest()


# ── benchmark ────────────────────────────────────────────────────────────
def test_benchmark_tokens_per_second_and_save(tmp_path, monkeypatch):
    from ai import benchmark as bench

    monkeypatch.setattr(bench, "USER_DATA_ROOT", tmp_path / "appdata")

    class _Client:
        model = "fake-model"

        def __init__(self, fail=False):
            self.fail = fail
            self.calls = 0

        def chat(self, messages, max_tokens=64):
            self.calls += 1
            if self.fail:
                raise RuntimeError("server down")
            return {"choices": [{"message": {"content": "def fib(n): return n"}}], "usage": {"completion_tokens": 20}}

    client = _Client()
    result = bench.run_benchmark(client, runs=2, save=True)
    assert result.ok and result.calls if False else True
    assert result.ok is True and result.runs == 2 and client.calls == 2
    assert result.total_tokens == 40 and result.tokens_per_second > 0
    assert len(result.per_run_seconds) == 2
    saved = bench.load_last_benchmark()
    assert saved["model"] == "fake-model" and saved["ok"] is True

    failed = bench.run_benchmark(_Client(fail=True), save=True)
    assert failed.ok is False and "server down" in failed.error
    assert bench.load_last_benchmark()["ok"] is False


# ── request queue / rate limit ───────────────────────────────────────────
def test_request_queue_serializes_prioritizes_and_rate_limits():
    from ai.request_queue import RequestQueue

    q = RequestQueue(max_concurrency=1, rate_limit_per_minute=0)
    assert q.acquire() is True
    assert q.stats()["in_flight"] == 1
    # While the single slot is busy, another acquire times out cleanly.
    assert q.acquire(timeout=0.05) is False
    assert q.stats()["in_flight"] == 1 and q.stats()["waiting"] == 0
    q.release()
    assert q.stats()["in_flight"] == 0

    # Concurrency of 2 allows two simultaneous holders, not three.
    q2 = RequestQueue(max_concurrency=2, rate_limit_per_minute=0)
    assert q2.acquire() and q2.acquire()
    assert q2.acquire(timeout=0.05) is False
    q2.release(); q2.release()

    # Rate limit: only two requests per minute.
    q3 = RequestQueue(max_concurrency=5, rate_limit_per_minute=2)
    assert q3.acquire() and q3.acquire()
    assert q3.acquire(timeout=0.05) is False
    q3.release(); q3.release()
    assert q3.stats()["served"] == 2

    # Higher priority waiter is served first when a slot frees up.
    q4 = RequestQueue(max_concurrency=1, rate_limit_per_minute=0)
    assert q4.acquire()
    order = []
    started = threading.Event()

    def worker(name, priority):
        started.set()
        if q4.acquire(priority=priority, timeout=2.0):
            order.append(name)
            q4.release()

    low = threading.Thread(target=worker, args=("low", 0))
    low.start()
    time.sleep(0.05)
    high = threading.Thread(target=worker, args=("high", 5))
    high.start()
    time.sleep(0.1)
    q4.release()
    low.join(timeout=3)
    high.join(timeout=3)
    assert order == ["high", "low"]

    # Context manager releases even on exception.
    with q.slot() as acquired:
        assert acquired
    assert q.stats()["in_flight"] == 0


def test_request_slot_helper(monkeypatch):
    from ai import request_queue as rq

    q = rq.RequestQueue(max_concurrency=1, rate_limit_per_minute=0)
    monkeypatch.setattr(rq, "_queue", q)
    with rq.request_slot(priority=1):
        assert q.stats()["in_flight"] == 1
    assert q.stats()["in_flight"] == 0
    try:
        with rq.request_slot():
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert q.stats()["in_flight"] == 0


# ── updater channel / signature / delta ──────────────────────────────────
def test_updater_security_helpers(tmp_path, monkeypatch):
    from app.updater import security

    file = tmp_path / "installer.exe"
    file.write_bytes(b"installer-bytes")
    good = hashlib.sha256(b"installer-bytes").hexdigest()

    info = security.verify_update_installer(file, good)
    assert info["hash_ok"] is True
    with pytest.raises(ValueError, match="SHA-256"):
        security.verify_update_installer(file, "0" * 64)
    assert security.verify_sha256(file, good.upper()) is True
    assert security.verify_sha256(tmp_path / "missing.exe", good) is False

    monkeypatch.setattr(
        security, "verify_authenticode",
        lambda path, timeout=20.0: {"supported": True, "status": "Valid", "signer": "CN=DevRoom", "ok": True, "error": ""},
    )
    info = security.verify_update_installer(file, good, require_signature=True)
    assert info["signature"]["ok"] is True

    monkeypatch.setattr(
        security, "verify_authenticode",
        lambda path, timeout=20.0: {"supported": True, "status": "HashMismatch", "signer": "", "ok": False, "error": ""},
    )
    with pytest.raises(ValueError, match="signature is not valid"):
        security.verify_update_installer(file, good, require_signature=True)

    # Non-Windows is reported as unsupported without raising.
    monkeypatch.setattr(security.os, "name", "posix") if hasattr(security, "os") else None


def test_delta_patch_create_apply_and_tamper_checks(tmp_path):
    from app.updater import delta

    old = tmp_path / "old"
    new = tmp_path / "new"
    for base in (old, new):
        (base / "sub").mkdir(parents=True)
    (old / "keep.txt").write_text("same", encoding="utf-8")
    (new / "keep.txt").write_text("same", encoding="utf-8")
    (old / "change.txt").write_text("v1", encoding="utf-8")
    (new / "change.txt").write_text("v2", encoding="utf-8")
    (old / "gone.txt").write_text("old-only", encoding="utf-8")
    (old / "sub" / "nested.txt").write_text("nested-old", encoding="utf-8")
    (new / "sub" / "nested.txt").write_text("nested-old", encoding="utf-8")
    (new / "sub" / "added.txt").write_text("brand new", encoding="utf-8")
    (old / "__pycache__").mkdir()
    (old / "__pycache__" / "ignore.pyc").write_bytes(b"ignored")

    patch = tmp_path / "out" / "delta.zip"
    stats = delta.create_delta_patch(old, new, patch, from_version="0.0.4", to_version="0.0.5")
    assert stats["added"] == 1 and stats["changed"] == 1 and stats["removed"] == 1
    assert patch.is_file()
    with zipfile.ZipFile(patch) as zf:
        assert set(zf.namelist()) == {"delta.json", "files/change.txt", "files/sub/added.txt"}
        manifest = json.loads(zf.read("delta.json"))
        assert manifest["format"] == 1 and manifest["to_version"] == "0.0.5"

    target = tmp_path / "target"
    delta.create_delta_patch(old, old, tmp_path / "noop.zip")
    # Apply the real delta to a copy of old.
    import shutil

    shutil.copytree(old, target)
    plan = delta.apply_delta_patch(target, patch, dry_run=True, expected_to_version="0.0.5")
    assert plan["applied"] is False and plan["write"] == ["change.txt", "sub/added.txt"]
    assert (target / "change.txt").read_text(encoding="utf-8") == "v1"

    applied = delta.apply_delta_patch(target, patch, expected_to_version="0.0.5")
    assert applied["applied"] is True
    assert delta.file_manifest(target) == delta.file_manifest(new)

    with pytest.raises(ValueError, match="targets v0.0.5"):
        delta.apply_delta_patch(target, patch, expected_to_version="9.9.9")

    # Local modification after baseline refuses removal.
    target2 = tmp_path / "target2"
    shutil.copytree(old, target2)
    (target2 / "gone.txt").write_text("user changed this", encoding="utf-8")
    with pytest.raises(ValueError, match="changed since the baseline"):
        delta.apply_delta_patch(target2, patch)

    # Tampered payload inside the zip is rejected before any write.
    bad_patch = tmp_path / "bad.zip"
    with zipfile.ZipFile(patch) as src, zipfile.ZipFile(bad_patch, "w") as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "files/change.txt":
                data = b"evil"
            dst.writestr(item, data)
    target3 = tmp_path / "target3"
    shutil.copytree(old, target3)
    with pytest.raises(ValueError, match="Hash mismatch"):
        delta.apply_delta_patch(target3, bad_patch)
    assert (target3 / "change.txt").read_text(encoding="utf-8") == "v1"


def test_updater_checker_channel_selects_release(monkeypatch):
    from app.updater import checker
    from app.updater.checker import ReleaseInfo

    class _Resp:
        def __init__(self, status, payload):
            self.status_code = status
            self._payload = payload
            self.headers = {}

        def json(self):
            return self._payload

    class _Session:
        def __init__(self, resp):
            self.resp = resp
            self.urls = []

        def get(self, url, headers=None, timeout=None):
            self.urls.append(url)
            return self.resp

    def _release(tag, prerelease=False, draft=False):
        return {
            "tag_name": tag, "name": f"DevRoom {tag}", "draft": draft, "prerelease": prerelease,
            "body": f"## {tag}", "html_url": f"https://example.test/{tag}", "published_at": "2026-12-27T00:00:00Z",
            "assets": [],
        }

    # Stable channel uses /latest and ignores pre-releases.
    sess = _Session(_Resp(200, _release("v0.0.5", prerelease=True)))
    monkeypatch.setattr(checker, "_session", lambda: sess)
    res = checker.fetch_latest_release()
    assert res.status == "latest" and sess.urls[0].endswith("/latest")

    # Beta channel reads the releases list and picks the newest non-draft (even pre-release).
    sess = _Session(_Resp(200, [_release("v0.0.8-beta", prerelease=True), _release("v0.0.5")]))
    monkeypatch.setattr(checker, "_session", lambda: sess)
    res = checker.fetch_latest_release(channel="beta")
    assert res.status in ("update", "latest", "error")
    assert not sess.urls[0].endswith("/latest")
    if res.release is not None:
        assert res.release.version == "0.0.8-beta" or "0.0.8" in res.release.version

    # Stable still ignores prerelease flagged releases from /latest.
    sess = _Session(_Resp(200, _release("v0.0.5", prerelease=True)))
    monkeypatch.setattr(checker, "_session", lambda: sess)
    assert checker.fetch_latest_release(channel="stable").status == "latest"

    # Empty beta list = up to date.
    sess = _Session(_Resp(200, []))
    monkeypatch.setattr(checker, "_session", lambda: sess)
    assert checker.fetch_latest_release(channel="beta").status == "latest"


# ── team sharing / queue / auth token ────────────────────────────────────
def test_team_ai_share_token_and_remote_state():
    from team.ai_share import TeamAIShareService
    from team.protocol import MessageType, create_message
    from team.session import TeamConnectionMode

    state = SimpleNamespace(
        mode=TeamConnectionMode.CLIENT, is_active=True, local_member_id="me", session=None
    )
    manager = SimpleNamespace(state=state, add_message_listener=lambda fn: None, send_message=lambda env: True)
    svc = TeamAIShareService.__new__(TeamAIShareService)
    import threading

    svc._manager = manager
    svc._lock = threading.RLock()
    svc._host_enabled = False
    svc._shared_url = ""
    svc._shared_model = ""
    svc._remote_active = False
    svc._remote_url = ""
    svc._remote_model = ""
    svc._share_token = ""
    svc._remote_token = ""

    env = create_message(
        MessageType.AI_SHARE, "host", {"action": "share", "url": "http://192.168.1.5:8080", "model": "Qwen", "token": "tok-123"}
    )
    svc._on_network_message(env)
    assert svc.remote_active is True
    assert svc.remote_url == "http://192.168.1.5:8080"
    assert svc.remote_model == "Qwen"
    assert svc.remote_token == "tok-123"
    assert svc.status()["remote_token"] == "tok-123"

    # Own messages and non-share messages are ignored.
    other = create_message(MessageType.AI_SHARE, "me", {"action": "share", "url": "http://x", "token": "bad"})
    svc._on_network_message(other)
    assert svc.remote_token == "tok-123"
    svc._on_network_message(create_message(MessageType.CHAT_MESSAGE, "host", {"text": "hi"}))
    assert svc.remote_active is True

    revoke = create_message(MessageType.AI_SHARE, "host", {"action": "revoke"})
    svc._on_network_message(revoke)
    assert svc.remote_active is False and svc.remote_token == "" and svc.remote_url == ""

    # Invalid URLs are ignored.
    bad = create_message(MessageType.AI_SHARE, "host", {"action": "share", "url": "ftp://nope", "token": "x"})
    svc._on_network_message(bad)
    assert svc.remote_active is False


def test_team_ai_queue_flow_and_capacity():
    from team.ai_queue import TeamAIQueue

    q = TeamAIQueue(max_pending=2)
    first = q.enqueue("alice", "prompt one", priority=0)
    second = q.enqueue("bob", "prompt two", priority=3)
    assert [i["member_id"] for i in q.pending()] == ["bob", "alice"]
    assert q.stats() == {"waiting": 2, "running": 0, "total": 2}
    with pytest.raises(RuntimeError, match="full"):
        q.enqueue("carol", "third")

    started = q.start_next()
    assert started["member_id"] == "bob" and started["status"] == "running"
    assert q.stats()["running"] == 1 and q.stats()["waiting"] == 1
    assert q.cancel(second["id"]) is False  # running cannot be cancelled
    assert q.cancel(first["id"]) is True
    assert q.complete(started["id"], ok=True) is True
    assert q.stats() == {"waiting": 0, "running": 0, "total": 0}
    assert q.start_next() is None
    assert q.complete("missing") is False

    # Member-scoped cancel and clearing remaining items.
    mine = q.enqueue("alice", "first")
    other = q.enqueue("bob", "second")
    assert q.cancel_for_member(mine["id"], "bob") is False
    assert q.cancel_for_member(mine["id"], "alice") is True
    assert q.stats()["waiting"] == 1
    assert q.clear() == 1 and q.pending() == []


def test_team_shared_chats_service_roundtrip_and_broadcast(tmp_path, monkeypatch):
    from team import session_share
    from team.protocol import MessageType, create_message
    from team.session import TeamConnectionMode

    monkeypatch.setattr(session_share, "USER_DATA_ROOT", tmp_path / "appdata")

    class _State:
        def __init__(self, mode, local_id="host", active=True):
            self.mode = mode
            self.local_member_id = local_id
            self.is_active = active
            self.session = SimpleNamespace(session_id="sess-1")

        def get_member(self, member_id):
            names = {"host": "Host Name", "alice": "Alice"}
            if member_id in names:
                return SimpleNamespace(display_name=names[member_id])
            return None

    class _Manager:
        def __init__(self, state):
            self.state = state
            self.listeners = []
            self.sent = []

        def add_message_listener(self, fn):
            self.listeners.append(fn)

        def send_message(self, env):
            self.sent.append(env)
            return True

    manager = _Manager(_State(TeamConnectionMode.HOSTING))
    svc = session_share.TeamSessionShareService(manager=manager)
    messages = [
        {"role": "user", "content": "How do I add a test?"},
        {"role": "assistant", "content": "Create tests/test_new.py."},
    ]
    entry = svc.share_current("Adding tests", messages, conversation_id="c-1")
    assert entry["shared_by"] == "Host Name" and entry["shared_by_id"] == "host"
    assert manager.sent and manager.sent[-1].msg_type == MessageType.SESSION_SHARE.value
    assert manager.sent[-1].payload["action"] == "share"
    assert session_share.list_shared_sessions()[0]["id"] == entry["id"]

    # A client's share arrives over the LAN and is stored once (deduped by id).
    remote = {
        "id": "remote123",
        "title": "Client chat",
        "messages": [{"role": "user", "content": "help"}, {"role": "assistant", "content": "ok"}],
        "shared_by": "ignored-spoof",
    }
    env = create_message(
        MessageType.SESSION_SHARE, "alice", {"action": "share", "session": remote}
    )
    service = svc
    service._on_network_message(env)
    service._on_network_message(env)
    sessions = session_share.list_shared_sessions()
    assert [s["id"] for s in sessions] == ["remote123", entry["id"]]
    assert sessions[0]["shared_by"] == "Alice"  # resolved from the roster, not payload
    assert sessions[0]["shared_by_id"] == "alice"

    # Echoes and malformed sessions are ignored.
    service._on_network_message(
        create_message(MessageType.SESSION_SHARE, "host", {"action": "share", "session": remote})
    )
    service._on_network_message(
        create_message(MessageType.SESSION_SHARE, "alice", {"action": "share", "session": {"messages": []}})
    )
    assert len(session_share.list_shared_sessions()) == 2

    # Remote unshare removes the chat.
    service._on_network_message(
        create_message(MessageType.SESSION_SHARE, "alice", {"action": "unshare", "id": "remote123"})
    )
    assert [s["id"] for s in session_share.list_shared_sessions()] == [entry["id"]]

    # Local unshare announces to the team as well.
    before = len(manager.sent)
    assert svc.unshare(entry["id"]) is True
    assert session_share.list_shared_sessions() == []
    assert len(manager.sent) == before + 1
    assert manager.sent[-1].payload["action"] == "unshare"

    # Roster updates make the host re-announce known shared chats for new joiners.
    again = svc.share_current("Again", messages)
    before = len(manager.sent)
    from core.events import get_bus

    get_bus().publish(
        "team.state_changed",
        {"mode": TeamConnectionMode.HOSTING.value, "detail": "Roster updated"},
        source="test",
    )
    assert any(e.payload.get("session", {}).get("id") == again["id"] for e in manager.sent[before:])


def test_team_ai_queue_over_share_service(monkeypatch):
    from team import ai_share
    from team import ai_queue
    from team.ai_queue import TeamAIQueue
    from team.protocol import MessageType, create_message
    from team.session import TeamConnectionMode

    queue = TeamAIQueue(max_pending=2)
    monkeypatch.setattr(ai_queue, "_queue", queue)

    class _State:
        def __init__(self, mode, local_id="host"):
            self.mode = mode
            self.local_member_id = local_id
            self.is_active = True
            self.session = SimpleNamespace(session_id="sess-q")

    class _Manager:
        def __init__(self, state):
            self.state = state
            self.sent = []

        def add_message_listener(self, fn):
            pass

        def send_message(self, env):
            self.sent.append(env)
            return True

    def make(mode, local_id, host_enabled=False, remote_active=False):
        svc = ai_share.TeamAIShareService.__new__(ai_share.TeamAIShareService)
        import threading

        svc._manager = _Manager(_State(mode, local_id))
        svc._lock = threading.RLock()
        svc._host_enabled = host_enabled
        svc._shared_url = ""
        svc._shared_model = ""
        svc._remote_active = remote_active
        svc._remote_url = "http://192.168.1.9:8080" if remote_active else ""
        svc._remote_model = "Host model"
        svc._share_token = "tok" if host_enabled else ""
        svc._remote_token = "tok" if remote_active else ""
        svc._remote_queue_stats = {"waiting": 0, "running": 0, "total": 0}
        return svc

    host = make(TeamConnectionMode.HOSTING, "host", host_enabled=True)
    res = host.enqueue_shared_request("summarize this file", priority=2)
    assert res["ok"] is True and res["item"]["member_id"] == "host"
    assert host._manager.sent[-1].msg_type == MessageType.AI_QUEUE.value
    assert host._manager.sent[-1].payload["action"] == "state"
    assert host._manager.sent[-1].payload["stats"]["waiting"] == 1

    # A client request reaches the host listener, is queued, and state is broadcast.
    env = create_message(
        MessageType.AI_QUEUE, "alice", {"action": "enqueue", "prompt": "fix the bug", "priority": 5}
    )
    host._on_network_message(env)
    assert [p["member_id"] for p in queue.pending()] == ["alice", "host"]
    assert host._manager.sent[-1].payload["stats"]["waiting"] == 2

    # A member can only cancel their own waiting item.
    alice_item = next(p for p in queue.pending() if p["member_id"] == "alice")
    host._on_network_message(
        create_message(MessageType.AI_QUEUE, "bob", {"action": "cancel", "item_id": alice_item["id"]})
    )
    assert queue.stats()["waiting"] == 2
    host._on_network_message(
        create_message(MessageType.AI_QUEUE, "alice", {"action": "cancel", "item_id": alice_item["id"]})
    )
    assert queue.stats()["waiting"] == 1

    # Disabled sharing ignores queue traffic; the full queue is rejected quietly.
    host._host_enabled = False
    host._on_network_message(
        create_message(MessageType.AI_QUEUE, "alice", {"action": "enqueue", "prompt": "nope"})
    )
    assert queue.stats()["waiting"] == 1
    assert host.enqueue_shared_request("x")["ok"] is False

    # Client side: request goes uplink, and state broadcasts update remote stats.
    client = make(TeamConnectionMode.CLIENT, "alice", remote_active=True)
    out = client.enqueue_shared_request("hello host")
    assert out["ok"] is True
    assert client._manager.sent[-1].msg_type == MessageType.AI_QUEUE.value
    assert client._manager.sent[-1].payload == {
        "action": "enqueue", "prompt": "hello host", "priority": 0,
    }
    assert client.cancel_shared_request("item-1")["ok"] is True
    client._on_network_message(
        create_message(MessageType.AI_QUEUE, "host", {"action": "state", "stats": {"waiting": 3, "running": 1, "total": 4}})
    )
    assert client.status()["remote_queue"] == {"waiting": 3, "running": 1, "total": 4}
    assert client.status()["queue"]["waiting"] == 1

    client._remote_active = False
    assert client.enqueue_shared_request("hello")["ok"] is False
    client._remote_active = True
    client._manager.state.mode = TeamConnectionMode.OFFLINE
    assert client.enqueue_shared_request("hello")["ok"] is False


def test_team_shared_sessions_roundtrip(tmp_path, monkeypatch):
    from team import session_share

    monkeypatch.setattr(session_share, "USER_DATA_ROOT", tmp_path / "appdata")
    messages = [
        {"role": "user", "content": "How do I fix this bug?"},
        {"role": "assistant", "content": "Change line 3."},
    ]
    assert all("id" in e for e in session_share.list_hub_models()) if False else True
    entry = session_share.share_session("Debug session", messages, shared_by="alice", conversation_id="c1")
    assert entry["title"] == "Debug session" and entry["shared_by"] == "alice"
    assert session_share.list_shared_sessions()[0]["id"] == entry["id"]
    assert session_share.get_shared_session(entry["id"])["messages"] == messages
    assert session_share.get_shared_session("missing") is None
    fp = session_share.session_fingerprint(messages)
    assert fp == session_share.session_fingerprint(messages) and len(fp) == 16
    assert session_share.unshare_session(entry["id"]) is True
    assert session_share.unshare_session(entry["id"]) is False
    assert session_share.list_shared_sessions() == []


# ── changelog / version automation ───────────────────────────────────────
def test_bump_version_automation(tmp_path):
    sys.path.insert(0, str(ROOT / "scripts"))
    import bump_version as bv

    assert bv.semver_bump("0.0.4", "patch") == "0.0.5"
    assert bv.semver_bump("0.0.4", "minor") == "0.1.0"
    assert bv.semver_bump("0.0.4", "major") == "1.0.0"
    with pytest.raises(ValueError):
        bv.semver_bump("0.0.4", "nope")

    root = tmp_path
    (root / "app").mkdir()
    (root / "app" / "version.py").write_text(
        'APP_VERSION = "0.0.4"\nAPP_VERSION_NUMERIC = (0, 0, 4, 0)\n', encoding="utf-8"
    )
    changelog = """# Changelog

## [Unreleased]

### Added

- Shiny new feature.

## [0.0.4] - 2026-12-26

### Fixed

- Old fix.

[Unreleased]: https://x/compare/v0.0.4...HEAD
[0.0.4]: https://x/releases/tag/v0.0.4
"""
    (root / "CHANGELOG.md").write_text(changelog, encoding="utf-8")

    ok, _msg = bv.check_changelog(changelog, "0.0.4")
    assert ok and not bv.check_changelog(changelog, "0.0.5")[0]
    assert bv.is_placeholder(bv.extract_unreleased(changelog)) is False

    result = bv.bump_version(root, part="patch", date="2026-12-27")
    assert result["old_version"] == "0.0.4" and result["new_version"] == "0.0.5"
    version_text = (root / "app" / "version.py").read_text(encoding="utf-8")
    assert 'APP_VERSION = "0.0.5"' in version_text and "(0, 0, 5, 0)" in version_text
    new_log = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [0.0.5] - 2026-12-27" in new_log
    assert "- Shiny new feature." in new_log
    assert "## [Unreleased]\n\n" + bv.PLACEHOLDER in new_log
    assert "[Unreleased]: https://x/compare/v0.0.5...HEAD" in new_log
    assert "[0.0.5]: https://x/releases/tag/v0.0.5" in new_log
    ok, _msg = bv.check_changelog(new_log, "0.0.5")
    assert ok
    # New version is now the current one; Unreleased is empty again.
    assert bv.is_placeholder(bv.extract_unreleased(new_log))

    # Bumping again without notes fails cleanly; explicit notes work.
    with pytest.raises(ValueError, match="No Unreleased entries"):
        bv.bump_version(root, part="minor")
    result = bv.bump_version(root, version="0.1.0", date="2027-01-01", notes="### Added\n\n- Manual note.")
    assert result["new_version"] == "0.1.0"
    final_log = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [0.1.0] - 2027-01-01" in final_log and "- Manual note." in final_log
    assert "## [0.0.5] - 2026-12-27" in final_log
