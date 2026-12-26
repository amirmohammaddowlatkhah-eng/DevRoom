# DevRoom — tests/test_agent_loop.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Unit tests for the agent loop (no Qt, no model required)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import loop as loop_mod  # noqa: E402


class _FakeConfig:
    def get(self, _key, default=None):
        return default


class _FakeContext:
    def to_prompt(self):
        return ""


class _FakeClient:
    """Returns tool calls for the first ``tool_steps`` requests, then a final answer."""

    def __init__(self, tool_steps: int, final: str = "all done"):
        self.tool_steps = tool_steps
        self.final = final
        self.calls = 0

    def chat(self, messages, tools=None):
        self.calls += 1
        if self.calls <= self.tool_steps:
            n = self.calls
            return {
                "choices": [{
                    "finish_reason": "tool_calls",
                    "message": {
                        "content": "",
                        "tool_calls": [{
                            "id": f"call_{n}",
                            "type": "function",
                            "function": {
                                "name": "remember",
                                "arguments": json.dumps({"key": "k", "value": str(n)}),
                            },
                        }],
                    },
                }]
            }
        return {
            "choices": [{
                "finish_reason": "stop",
                "message": {"content": self.final},
            }]
        }


def _patch_loop(monkeypatch):
    monkeypatch.setattr(loop_mod, "get_config", lambda: _FakeConfig())
    monkeypatch.setattr(loop_mod, "build_system_prompt", lambda _mode: "system")
    monkeypatch.setattr(loop_mod, "get_context", lambda: _FakeContext())
    monkeypatch.setattr(
        loop_mod.AgentLoop, "_get_tools_for_mode", lambda self, _mode: []
    )
    monkeypatch.setattr(
        loop_mod.AgentLoop, "_execute_tool", lambda self, _name, _args: {"ok": True}
    )


def test_agent_loop_runs_past_old_30_step_limit(monkeypatch):
    _patch_loop(monkeypatch)
    client = _FakeClient(tool_steps=35, final="finished after 35 tools")
    statuses: list[str] = []

    loop = loop_mod.AgentLoop(client, on_status=statuses.append)
    reply = loop.run("complete the task")

    assert client.calls == 36  # 35 tool-calling steps + 1 final answer turn
    assert statuses[-1] == "🧠 Reasoning (step 36)..."
    assert "finished after 35 tools" in reply
    assert "Reached maximum reasoning steps" not in reply
    assert loop_mod.TRUNCATION_MARKER not in reply


def test_agent_loop_still_cancels(monkeypatch):
    _patch_loop(monkeypatch)
    client = _FakeClient(tool_steps=100, final="never reached")

    loop = loop_mod.AgentLoop(client, is_cancelled=lambda: client.calls >= 3)
    reply = loop.run("stop me")

    assert reply == "⏹️ Cancelled by user."
    assert client.calls == 3


def test_agent_loop_emits_tool_events(monkeypatch):
    _patch_loop(monkeypatch)
    client = _FakeClient(tool_steps=2, final="done")
    events: list[dict] = []

    loop = loop_mod.AgentLoop(client, on_tool_event=events.append)
    reply = loop.run("use tools")

    assert "done" in reply
    assert [e["phase"] for e in events] == ["start", "end", "start", "end"]
    assert all(e["name"] == "remember" for e in events)
    ends = [e for e in events if e["phase"] == "end"]
    assert all(e["ok"] is True and isinstance(e["result"], dict) for e in ends)
    assert all(isinstance(e["duration_ms"], int) for e in ends)
