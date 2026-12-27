"""Tests for token usage accounting (agent loop + AI chat context meter)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from ai import token_usage  # noqa: E402


# ── pure usage extraction ───────────────────────────────────────────────
def test_extract_usage_from_openai_block():
    usage = token_usage.extract_token_usage({
        "choices": [{"message": {"content": "hi"}}],
        "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150},
    })
    assert usage.prompt_tokens == 120
    assert usage.completion_tokens == 30
    assert usage.total_tokens == 150
    assert usage.used_tokens == 150


def test_extract_usage_from_llama_timings_and_derives_totals():
    usage = token_usage.extract_token_usage({
        "timings": {"prompt_n": 512, "predicted_n": 64},
    })
    assert usage.prompt_tokens == 512
    assert usage.completion_tokens == 64
    assert usage.total_tokens == 576
    assert usage.used_tokens == 576


def test_usage_percent_remaining_and_formatting():
    usage = token_usage.TokenUsage(
        prompt_tokens=0, completion_tokens=0, total_tokens=1024, context_window=4096
    )
    assert usage.used_tokens == 1024
    assert usage.percent == pytest.approx(25.0)
    assert usage.remaining_tokens == 3072
    data = usage.to_dict()
    assert data["used_tokens"] == 1024 and data["percent"] == pytest.approx(25.0)
    assert token_usage.format_token_count(12345) == "12,345"


# ── agent loop emits live usage ─────────────────────────────────────────
class _FakeConfig:
    def get(self, _key, default=None):
        return default

    def effective_context_size(self):
        return 4096


class _FakeContext:
    def to_prompt(self):
        return ""


class _UsageFakeClient:
    context_size = 4096

    def __init__(self):
        self.calls = 0

    def chat(self, messages, tools=None):
        self.calls += 1
        if self.calls == 1:
            return {
                "choices": [{
                    "finish_reason": "tool_calls",
                    "message": {
                        "content": "",
                        "tool_calls": [{
                            "id": "call-1",
                            "type": "function",
                            "function": {"name": "remember", "arguments": "{\"key\":\"k\",\"value\":\"v\"}"},
                        }],
                    },
                }],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
            }
        return {
            "choices": [{"finish_reason": "stop", "message": {"content": "done"}}],
            "usage": {"prompt_tokens": 150, "completion_tokens": 10, "total_tokens": 160},
        }


def test_agent_loop_emits_usage_per_step_and_cumulative(monkeypatch):
    from agent import loop as loop_mod

    monkeypatch.setattr(loop_mod, "get_config", lambda: _FakeConfig())
    monkeypatch.setattr(loop_mod, "build_system_prompt", lambda _mode: "system")
    monkeypatch.setattr(loop_mod, "get_context", lambda: _FakeContext())
    monkeypatch.setattr(loop_mod.AgentLoop, "_get_tools_for_mode", lambda self, _mode: [])
    monkeypatch.setattr(
        loop_mod.AgentLoop, "_execute_tool", lambda self, _name, _args: {"ok": True}
    )

    seen: list[dict] = []
    loop = loop_mod.AgentLoop(_UsageFakeClient(), on_usage=seen.append)
    reply = loop.run("use a tool")

    assert "done" in reply
    assert len(seen) == 2
    first, second = seen
    assert first["used_tokens"] == 120 and first["context_window"] == 4096
    assert first["step"] == 1 and first["estimated"] is False
    assert second["used_tokens"] == 160 and second["step"] == 2
    assert second["cumulative_prompt_tokens"] == 250
    assert second["cumulative_completion_tokens"] == 30
    assert second["cumulative_total_tokens"] == 280
    assert loop.last_usage["used_tokens"] == 160


def test_agent_loop_estimates_usage_when_server_omits_it(monkeypatch):
    from agent import loop as loop_mod

    class _NoUsageClient:
        context_size = 4096

        def chat(self, messages, tools=None):
            return {"choices": [{"finish_reason": "stop", "message": {"content": "hello there"}}]}

    monkeypatch.setattr(loop_mod, "get_config", lambda: _FakeConfig())
    monkeypatch.setattr(loop_mod, "build_system_prompt", lambda _mode: "system")
    monkeypatch.setattr(loop_mod, "get_context", lambda: _FakeContext())
    monkeypatch.setattr(loop_mod.AgentLoop, "_get_tools_for_mode", lambda self, _mode: [])

    seen: list[dict] = []
    loop_mod.AgentLoop(_NoUsageClient(), on_usage=seen.append).run("hi")
    assert len(seen) == 1
    assert seen[0]["estimated"] is True
    assert seen[0]["used_tokens"] > 0
    assert seen[0]["context_window"] == 4096


# ── AI chat panel token meter ───────────────────────────────────────────
@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


class _FakeStore:
    def __init__(self) -> None:
        self.items: dict[str, dict] = {}

    def list_conversations(self):
        return list(self.items)

    def load_conversation(self, conv_id):
        return self.items.get(conv_id)

    def save_conversation(self, conv_id, data):
        self.items[conv_id] = dict(data)

    def delete_conversation(self, conv_id):
        self.items.pop(conv_id, None)

    def create_conversation(self, title="New Chat"):
        conv_id = f"conv-{len(self.items) + 1}"
        self.items[conv_id] = {"id": conv_id, "title": title, "messages": []}
        return conv_id


def _make_panel(qapp, tmp_path, monkeypatch, **cfg_values):
    from app.config import Config
    from ui import theme_manager as tm
    from ui.widgets import ai_panel as ap

    cfg = Config(tmp_path / "config.json")
    values = {"models_dir": str(tmp_path / "models"), "n_ctx": 4096}
    values.update(cfg_values)
    cfg.update(values, save=False)
    monkeypatch.setattr(ap, "get_config", lambda: cfg)
    monkeypatch.setattr(ap, "get_json_store", lambda: _FakeStore())
    tm.apply_theme(qapp, "dark")
    return ap.AIPanel(), tm, ap


def test_ai_panel_token_meter_shows_used_over_total_and_tone(qapp, tmp_path, monkeypatch):
    panel, tm, _ap = _make_panel(qapp, tmp_path, monkeypatch)
    try:
        assert panel.token_count_label.text() == "0 / 4,096 tokens"
        assert panel.token_percent_label.text() == "0%"
        assert panel.token_usage_bar.tone() == "accent"

        panel._on_usage_updated({
            "used_tokens": 1024, "prompt_tokens": 900, "completion_tokens": 124,
            "total_tokens": 1024, "context_window": 4096, "estimated": False,
            "cumulative_prompt_tokens": 900, "cumulative_completion_tokens": 124,
        })
        assert panel.token_count_label.text() == "1,024 / 4,096 tokens"
        assert panel.token_percent_label.text() == "25%"
        assert panel.token_usage_bar.percent() == pytest.approx(25.0)
        assert panel.token_usage_bar.tone() == "accent"
        assert "Last call: 900 in / 124 out" in panel.token_meter.toolTip()
        assert "Remaining: 3,072 tokens" in panel.token_meter.toolTip()

        panel._on_usage_updated({"used_tokens": 2700, "context_window": 4096})
        assert panel.token_percent_label.text() == "66%"
        assert panel.token_usage_bar.tone() == "warn"
        assert tm.active_colors()["warn"] in panel.token_percent_label.styleSheet()

        panel._on_usage_updated({"used_tokens": 3800, "context_window": 4096})
        assert panel.token_percent_label.text() == "93%"
        assert panel.token_usage_bar.tone() == "danger"
        assert tm.active_colors()["danger"] in panel.token_percent_label.styleSheet()

        # Estimated usage is marked so it is never mistaken for exact numbers.
        panel._on_usage_updated({
            "used_tokens": 1000, "context_window": 4096, "estimated": True
        })
        assert panel.token_count_label.text().startswith("~1,000 / 4,096 tokens")
        assert "Estimated" in panel.token_meter.toolTip()

        # Theme switches recolour the meter card and its badge live.
        tm.apply_theme(qapp, "light")
        qapp.processEvents()
        light = tm.active_colors()
        assert light["base"] in panel.token_meter.styleSheet()
        panel._on_usage_updated({"used_tokens": 3800, "context_window": 4096})
        assert light["danger"] in panel.token_percent_label.styleSheet()
        for widget in [panel.token_meter, panel.token_percent_label, panel.token_count_label]:
            assert "{base}" not in widget.styleSheet() and "{danger}" not in widget.styleSheet()
    finally:
        panel.deleteLater()


def test_ai_panel_token_meter_follows_live_server_context(qapp, tmp_path, monkeypatch):
    panel, _tm, _ap = _make_panel(qapp, tmp_path, monkeypatch)
    try:
        class _Client:
            def get_context_size(self):
                return 2048

        panel.set_client(_Client())
        assert panel.token_count_label.text() == "0 / 2,048 tokens"
        # Even if stale usage reports another window, the live /props value wins.
        panel._on_usage_updated({
            "used_tokens": 1024, "prompt_tokens": 900, "completion_tokens": 124,
            "total_tokens": 1024, "context_window": 4096, "estimated": False,
        })
        assert panel.token_count_label.text() == "1,024 / 2,048 tokens"
        assert panel.token_percent_label.text() == "50%"
    finally:
        panel.deleteLater()


def test_ai_panel_token_meter_estimates_history_and_resets_on_new_chat(qapp, tmp_path, monkeypatch):
    panel, _tm, _ap = _make_panel(qapp, tmp_path, monkeypatch)
    try:
        panel._messages = [
            {"role": "user", "content": "Hello " * 40},
            {"role": "assistant", "content": "World " * 40},
        ]
        panel._sync_token_usage_estimate()
        assert panel._token_usage.get("estimated") is True
        assert panel.token_usage_bar.percent() > 0
        assert "/ 4,096 tokens" in panel.token_count_label.text()

        panel._on_new_chat()
        assert panel._messages == []
        assert panel._token_usage == {}
        assert panel.token_count_label.text() == "0 / 4,096 tokens"
        assert panel.token_usage_bar.percent() == 0

        # Worker exposes the usage signal and the panel listens during a send.
        from ui.widgets.ai_panel import _AgentWorker

        assert hasattr(_AgentWorker, "usage_updated")
        src = Path(_ap.__file__).read_text(encoding="utf-8")
        assert "usage_updated.connect(self._on_usage_updated)" in src
        assert "on_usage=self.usage_updated.emit" in src
    finally:
        panel.deleteLater()
