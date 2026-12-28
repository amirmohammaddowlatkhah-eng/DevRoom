"""Tests for external OpenAI-compatible model server support."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ai import client as client_mod  # noqa: E402


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("", ""),
        ("  ", ""),
        ("localhost:1234", "http://localhost:1234"),
        ("http://127.0.0.1:1234/", "http://127.0.0.1:1234"),
        ("http://127.0.0.1:1234/v1", "http://127.0.0.1:1234/v1"),
        ("https://api.example.com/v1/", "https://api.example.com/v1"),
    ],
)
def test_normalize_server_url(raw, expected):
    assert client_mod.normalize_server_url(raw) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("http://127.0.0.1:1234", "http://127.0.0.1:1234/v1/chat/completions"),
        ("http://127.0.0.1:1234/", "http://127.0.0.1:1234/v1/chat/completions"),
        ("http://127.0.0.1:1234/v1", "http://127.0.0.1:1234/v1/chat/completions"),
        ("http://127.0.0.1:1234/v1/", "http://127.0.0.1:1234/v1/chat/completions"),
        (
            "http://127.0.0.1:1234/v1/chat/completions",
            "http://127.0.0.1:1234/v1/chat/completions",
        ),
        ("https://host.example/api/v1", "https://host.example/api/v1/chat/completions"),
        (
            "https://generativelanguage.googleapis.com/v1beta/openai",
            "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        ),
        ("localhost:11434", "http://localhost:11434/v1/chat/completions"),
    ],
)
def test_chat_completions_url_is_normalized(raw, expected):
    assert client_mod.chat_completions_url(raw) == expected


def test_client_sends_to_normalized_url_and_bearer_auth(monkeypatch):
    calls = []

    class _Resp:
        status_code = 200
        reason = "OK"

        def json(self):
            return {"choices": [{"message": {"content": "hi"}}], "model": "remote-model"}

    def fake_post(url, json=None, headers=None, timeout=None, **kwargs):
        calls.append({"url": url, "json": json, "headers": headers})
        return _Resp()

    monkeypatch.setattr(client_mod.requests, "post", fake_post)
    client = client_mod.LlamaClient("http://remote.test:8000/v1", api_key="sk-test")
    result = client.chat([{"role": "user", "content": "hello"}])
    assert result["model"] == "remote-model"
    assert calls[0]["url"] == "http://remote.test:8000/v1/chat/completions"
    assert calls[0]["headers"]["Authorization"] == "Bearer sk-test"

    # Without an API key no Authorization header is added.
    client2 = client_mod.LlamaClient("http://remote.test:8000")
    client2.chat([{"role": "user", "content": "hello"}])
    assert calls[1]["url"] == "http://remote.test:8000/v1/chat/completions"
    assert "Authorization" not in calls[1]["headers"]


def test_test_connection_reports_success_and_failure(monkeypatch):
    class _OkResp:
        status_code = 200
        reason = "OK"

        def json(self):
            return {"choices": [{"message": {"content": "pong"}}], "model": "demo-model"}

    monkeypatch.setattr(client_mod.requests, "post", lambda *a, **k: _OkResp())
    ok, message = client_mod.test_server_connection("http://host:1234/v1", "key")
    assert ok is True
    assert "Connected" in message
    assert "demo-model" in message
    assert "/v1/chat/completions" in message

    class _ErrResp:
        status_code = 401
        reason = "Unauthorized"
        text = '{"error": {"message": "invalid api key"}}'

        def json(self):
            return {"error": {"message": "invalid api key"}}

    monkeypatch.setattr(client_mod.requests, "post", lambda *a, **k: _ErrResp())
    ok, message = client_mod.test_server_connection("http://host:1234/v1", "bad")
    assert ok is False
    assert "Connection failed" in message
    assert "invalid api key" in message


def test_local_server_start_is_blocked_when_external_url_is_set(tmp_path, monkeypatch):
    from ai import server_manager as sm
    from ai.hardware import HardwareProfile
    from app.config import Config

    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    cfg = Config(tmp_path / "config.json")
    cfg.update({"model_server_url": "http://127.0.0.1:9999/v1"}, save=False)
    monkeypatch.setattr(sm, "get_config", lambda: cfg)

    launched = []
    monkeypatch.setattr(
        sm.LlamaServer,
        "_launch_once",
        lambda self, *a, **k: launched.append((a, k)),
    )
    hw = HardwareProfile(total_ram_gb=8.0, cpu_cores=4, cpu_threads=8, gpus=[])
    server = sm.LlamaServer()
    with pytest.raises(sm.ServerError) as exc:
        server.start(model, hw)
    assert "external model server" in str(exc.value).lower()
    assert launched == []
    assert server.is_running is False

    # Clearing the URL restores the existing local behavior.
    cfg.set("model_server_url", "", save=False)
    server.start(model, hw)
    assert len(launched) == 1


def test_model_manager_external_server_ui_and_settings(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    import ui.widgets.model_manager as mm
    from app.config import Config

    app = QApplication.instance() or QApplication([])  # noqa: F841
    cfg = Config(tmp_path / "config.json")
    cfg.update(
        {"auto_optimize": True, "auto_arch_preset": False, "n_ctx": 4096},
        save=False,
    )
    monkeypatch.setattr(mm, "ensure_models_dir", lambda *a, **k: tmp_path)
    monkeypatch.setattr(mm, "resolve_models_dir", lambda *a, **k: tmp_path)
    monkeypatch.setattr(mm, "scan_models", lambda *a, **k: [])
    hw = mm.HardwareProfile(total_ram_gb=8.0, cpu_cores=4, cpu_threads=8, gpus=[])
    panel = mm.ModelManagerPanel(config=cfg, hw=hw)

    # Default: local bundled llama-server indicator.
    assert "Local" in panel.server_status_label.text()
    assert panel.server_url_edit.text() == ""

    # Typing an external URL updates the indicator immediately.
    panel.server_url_edit.setText("https://api.example.com/v1")
    assert "External" in panel.server_status_label.text()
    assert "https://api.example.com/v1" in panel.server_status_label.text()
    assert panel.load_btn.isEnabled() is False

    # Test Connection button shows the result message.
    seen = {}

    def fake_test(url, api_key="", timeout=15.0):
        seen["url"] = url
        seen["key"] = api_key
        return True, f"Connected to {client_mod.chat_completions_url(url)} — model: test"

    monkeypatch.setattr(mm, "test_server_connection", fake_test)
    panel.server_api_key_edit.setText("sk-secret")
    panel._on_test_connection()
    assert seen == {"url": "https://api.example.com/v1", "key": "sk-secret"}
    assert "✓" in panel.server_test_label.text()
    assert "Connected" in panel.server_test_label.text()

    # Saving the panel persists normalized URL + optional key.
    panel.apply_settings_to_config()
    assert cfg.get("model_server_url") == "https://api.example.com/v1"
    assert cfg.get("model_server_api_key") == "sk-secret"

    # Clearing the URL returns to the local indicator.
    panel.server_url_edit.setText("")
    assert "Local" in panel.server_status_label.text()
    panel._on_test_connection()
    assert "Enter a server URL" in panel.server_test_label.text()


def test_external_server_settings_helper():
    class _Cfg:
        def __init__(self, url="", key=""):
            self._d = {"model_server_url": url, "model_server_api_key": key}

        def get(self, key, default=None):
            return self._d.get(key, default)

    assert client_mod.external_server_settings(_Cfg()) == ("", "")
    assert client_mod.external_server_settings(
        _Cfg("http://host:1234/v1/", "  abc  ")
    ) == ("http://host:1234/v1", "abc")
