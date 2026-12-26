# DevRoom — tests/test_compaction.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Tests for context compaction, checkpoint files and agent continuation."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import compaction  # noqa: E402
from agent import loop as loop_mod  # noqa: E402
from ai.client import AIClientError  # noqa: E402


# ── helpers ─────────────────────────────────────────────────────────────
class _FakeConfig:
    def get(self, _key, default=None):
        return default


class _FakeContext:
    def to_prompt(self):
        return ""


class _CompactionFakeClient:
    """Fake LlamaClient that distinguishes summary calls from normal calls."""

    def __init__(
        self,
        *,
        context_size: int = 2048,
        tool_steps: int = 0,
        final: str = "final answer after compaction",
        summary_text: str = "## Goal\nFinish ORIGINAL_TASK\n## Next step\nContinue the remaining work.",
        summary_error: Exception | None = None,
        overflow_first: bool = False,
        on_summary=None,
    ) -> None:
        self.context_size = context_size
        self.tool_steps = tool_steps
        self.final = final
        self.summary_text = summary_text
        self.summary_error = summary_error
        self.overflow_first = overflow_first
        self.on_summary = on_summary
        self.calls: list[dict] = []
        self._normal_calls = 0
        self._overflowed = False

    @staticmethod
    def _is_summary(messages) -> bool:
        first = messages[0].get("content", "") if messages else ""
        return "internal working memory" in first or "continuation brief" in first.lower()

    def chat(self, messages, tools=None, **kwargs):
        if self._is_summary(messages):
            self.calls.append({"kind": "summary", "messages": messages, "tools": tools, "kwargs": kwargs})
            if self.on_summary is not None:
                self.on_summary()
            if self.summary_error is not None:
                raise self.summary_error
            return {
                "choices": [{
                    "finish_reason": "stop",
                    "message": {"content": self.summary_text},
                }]
            }

        self.calls.append({"kind": "normal", "messages": messages, "tools": tools, "kwargs": kwargs})
        self._normal_calls += 1
        if self.overflow_first and not self._overflowed:
            self._overflowed = True
            raise AIClientError(
                "Chat request failed: 400 Bad Request: request (999 tokens) exceeds "
                "the available context size (1024 tokens)"
            )
        if self._normal_calls <= self.tool_steps:
            n = self._normal_calls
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


def _patch_loop(monkeypatch, tool_result=None):
    monkeypatch.setattr(loop_mod, "get_config", lambda: _FakeConfig())
    monkeypatch.setattr(loop_mod, "build_system_prompt", lambda _mode: "system")
    monkeypatch.setattr(loop_mod, "get_context", lambda: _FakeContext())
    monkeypatch.setattr(
        loop_mod.AgentLoop, "_get_tools_for_mode", lambda self, _mode: []
    )
    if tool_result is None:
        tool_result = {"ok": True}
    monkeypatch.setattr(
        loop_mod.AgentLoop, "_execute_tool", lambda self, _name, _args: tool_result
    )


# ── token estimation & budgets ──────────────────────────────────────────
def test_token_estimate_counts_non_ascii_conservatively():
    ascii_text = "hello world"
    persian_text = "سلام دنیا"
    assert compaction.estimate_text_tokens(persian_text) > compaction.estimate_text_tokens(ascii_text)
    assert compaction.estimate_prompt_tokens(
        [{"role": "user", "content": "hi"}], [{"type": "function"}]
    ) > compaction.estimate_prompt_tokens([{"role": "user", "content": "hi"}])


def test_trigger_is_below_usable_budget_and_configurable_by_window():
    for window in (1024, 2048, 4096, 8192, 32768):
        usable = compaction.usable_prompt_tokens(window)
        trigger = compaction.compaction_trigger_tokens(window)
        assert 0 < trigger < usable < window


def test_can_compact_prompt_requires_room_beyond_fixed_prompt():
    big_system = "SYSTEM " * 1200
    assert compaction.can_compact_prompt(big_system, None, 1024) is False
    assert compaction.can_compact_prompt(big_system, None, 1024, reactive=True) is False
    # When the fixed prompt cannot go below the proactive trigger but still
    # fits the context window, reactive compaction after an overflow is allowed.
    assert compaction.can_compact_prompt(big_system, None, 4096) is False
    assert compaction.can_compact_prompt(big_system, None, 4096, reactive=True) is True
    # A normal tiny prompt still has plenty of room in the same window.
    assert compaction.can_compact_prompt("system", None, 1024) is True
    assert compaction.can_compact_prompt("system", None, 1024, reactive=True) is True
    # Tool schemas count toward the fixed prompt too.
    huge_tools = [{"type": "function", "function": {"name": f"t{i}", "description": "d " * 800}} for i in range(4)]
    assert compaction.can_compact_prompt("system", huge_tools, 4096) is False


def test_should_compact_uses_estimate_and_threshold():
    window = 8192
    trigger = compaction.compaction_trigger_tokens(window)
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]

    assert compaction.should_compact(messages, None, window, estimated_tokens=trigger - 1) is False
    assert compaction.should_compact(messages, None, window, estimated_tokens=trigger) is True


def test_resolve_context_window_prefers_client_then_config():
    class WithGetter:
        def get_context_size(self):
            return 16384

    class WithAttr:
        context_size = 4096

    class Cfg:
        def __init__(self, size):
            self.size = size

        def effective_context_size(self):
            return self.size

    assert compaction.resolve_context_window(WithGetter(), Cfg(2048)) == 16384
    assert compaction.resolve_context_window(WithAttr(), Cfg(2048)) == 4096

    class Broken:
        def get_context_size(self):
            raise RuntimeError("offline")

    assert compaction.resolve_context_window(Broken(), Cfg(2048)) == 2048
    assert compaction.resolve_context_window(object(), _FakeConfig()) == 8192


def test_overflow_error_detection_and_usage_extraction():
    assert compaction.is_context_overflow_error(
        AIClientError("request (1629 tokens) exceeds the available context size (512 tokens)")
    )
    assert not compaction.is_context_overflow_error(AIClientError("connection refused"))
    assert compaction.extract_prompt_tokens({"usage": {"prompt_tokens": 1234}}) == 1234
    assert compaction.extract_prompt_tokens({"timings": {"prompt_n": 777}}) == 777
    assert compaction.extract_prompt_tokens({}) == 0


def test_clip_text_to_tokens_shortens_to_budget():
    text = "line\n" * 2000
    clipped = compaction.clip_text_to_tokens(text, 100)
    assert len(clipped) < len(text)
    assert compaction.estimate_text_tokens(clipped) <= 100
    assert compaction.clip_text_to_tokens("short", 100) == "short"


# ── checkpoint files ────────────────────────────────────────────────────
def test_checkpoint_file_roundtrip_and_delete(tmp_path):
    assert compaction.read_checkpoint("conv/../weird id", directory=tmp_path) == ""
    path = compaction.save_checkpoint("conv/../weird id", "# brief\nstep 1", directory=tmp_path)
    assert path.parent == tmp_path
    assert ".." not in path.name and "/" not in path.name and "\\" not in path.name
    assert compaction.read_checkpoint("conv/../weird id", directory=tmp_path).strip() == "# brief\nstep 1"

    compaction.delete_checkpoint("conv/../weird id", directory=tmp_path)
    assert not path.exists()
    compaction.delete_checkpoint("does-not-exist", directory=tmp_path)  # no error


def test_continuation_prompt_contains_checkpoint_and_resume_rules():
    prompt = compaction.build_continuation_prompt("## Goal\nShip it")
    assert "## Goal\nShip it" in prompt
    assert "Continue now" in prompt
    assert "Do not restart" in prompt
    assert "Never mention" in prompt


def test_fallback_checkpoint_captures_goal_files_and_next_step():
    messages = [
        {"role": "user", "content": "Fix the parser bug in parser.py"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "c1",
                "type": "function",
                "function": {
                    "name": "apply_edit",
                    "arguments": json.dumps({
                        "path": r"C:\proj\parser.py",
                        "old_string": "old",
                        "new_string": "new",
                    }),
                },
            }],
        },
        {
            "role": "tool",
            "tool_call_id": "c1",
            "content": json.dumps({"ok": True, "message": "Edited parser.py"}),
        },
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "c2",
                "type": "function",
                "function": {
                    "name": "run_command",
                    "arguments": json.dumps({"command": "python -m pytest tests -q"}),
                },
            }],
        },
        {
            "role": "tool",
            "tool_call_id": "c2",
            "content": json.dumps({"ok": False, "error": "1 test failed", "exit_code": 1}),
        },
    ]

    brief = compaction._build_fallback_checkpoint(messages)
    assert "Fix the parser bug in parser.py" in brief
    assert r"C:\proj\parser.py" in brief
    assert "edited" in brief
    assert "python -m pytest tests -q" in brief
    assert "1 test failed" in brief
    assert "## Next step" in brief


def test_compact_conversation_uses_summary_and_saved_file(tmp_path):
    client = _CompactionFakeClient(
        summary_text="```markdown\n## Goal\nRewrite loader\n## Next step\nRun tests\n```"
    )
    messages = [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "Rewrite the loader"},
        {"role": "assistant", "content": "working on it"},
    ]
    result = compaction.compact_conversation(
        client,
        messages,
        context_window=4096,
        session_id="sess-1",
        directory=tmp_path,
    )
    assert result.used_fallback is False
    assert result.checkpoint.startswith("## Goal\nRewrite loader")
    assert "```" not in result.checkpoint
    assert result.saved_path
    assert Path(result.saved_path).read_text(encoding="utf-8") == result.checkpoint
    # Summarizer is called without tools.
    summary_calls = [c for c in client.calls if c["kind"] == "summary"]
    assert len(summary_calls) == 1
    assert summary_calls[0]["tools"] is None
    assert len(client.calls) == 1


def test_compact_conversation_falls_back_on_summary_failure(tmp_path):
    client = _CompactionFakeClient(summary_error=RuntimeError("model unavailable"))
    messages = [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "UNIQUE_GOAL_MARKER please finish"},
        {"role": "assistant", "content": "still working"},
    ]
    result = compaction.compact_conversation(
        client,
        messages,
        context_window=4096,
        session_id="sess-fail",
        directory=tmp_path,
    )
    assert result.used_fallback is True
    assert "UNIQUE_GOAL_MARKER" in result.checkpoint
    assert "## Next step" in result.checkpoint
    assert Path(result.saved_path).read_text(encoding="utf-8") == result.checkpoint


def test_compact_conversation_cancelled_produces_no_checkpoint(tmp_path):
    client = _CompactionFakeClient(on_summary=lambda: None)
    messages = [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "task"},
    ]
    result = compaction.compact_conversation(
        client,
        messages,
        context_window=4096,
        session_id="sess-cancel",
        directory=tmp_path,
        is_cancelled=lambda: True,
    )
    assert result.checkpoint == ""
    assert not list(tmp_path.glob("*"))


# ── AgentLoop integration ───────────────────────────────────────────────
def test_agent_loop_skips_compaction_when_fixed_prompt_fills_tiny_context(monkeypatch, tmp_path):
    _patch_loop(monkeypatch)
    monkeypatch.setattr(loop_mod, "build_system_prompt", lambda _mode: "SYSTEM " * 1200)
    client = _CompactionFakeClient(context_size=1024, final="سلام! چطور می‌تونم کمک کنم؟")
    statuses: list[str] = []
    resets: list[dict] = []

    loop = loop_mod.AgentLoop(
        client,
        on_status=statuses.append,
        on_context_reset=resets.append,
        session_id="conv-tiny",
        checkpoint_dir=tmp_path,
    )
    reply = loop.run("سلام")

    # A greeting must not trigger a doomed compaction every single message.
    assert "سلام" in reply
    assert [c["kind"] for c in client.calls] == ["normal"]
    assert "Compacting..." not in statuses
    assert resets == []
    assert not list(tmp_path.glob("*.md"))


def test_agent_loop_does_not_reactive_compact_when_context_cannot_fit_fixed_prompt(
    monkeypatch, tmp_path
):
    _patch_loop(monkeypatch)
    monkeypatch.setattr(loop_mod, "build_system_prompt", lambda _mode: "SYSTEM " * 1200)
    client = _CompactionFakeClient(context_size=1024, overflow_first=True)
    statuses: list[str] = []
    resets: list[dict] = []

    loop = loop_mod.AgentLoop(
        client,
        on_status=statuses.append,
        on_context_reset=resets.append,
        session_id="conv-tiny-overflow",
        checkpoint_dir=tmp_path,
    )
    reply = loop.run("hello")

    # Compaction cannot shrink the fixed prompt, so report the model error
    # directly instead of summarizing and overflowing again forever.
    assert "Model error" in reply
    assert [c["kind"] for c in client.calls] == ["normal"]
    assert "Compacting..." not in statuses
    assert resets == []
    assert not list(tmp_path.glob("*.md"))


def test_agent_loop_compacts_wipes_context_and_continues(monkeypatch, tmp_path):
    huge_result = {"ok": True, "output": "TOOL_OUTPUT_MARKER " * 400}
    _patch_loop(monkeypatch, tool_result=huge_result)
    client = _CompactionFakeClient(tool_steps=1, final="finished after compaction")
    statuses: list[str] = []
    resets: list[dict] = []

    loop = loop_mod.AgentLoop(
        client,
        on_status=statuses.append,
        on_context_reset=resets.append,
        session_id="conv-1",
        checkpoint_dir=tmp_path,
    )
    reply = loop.run("ORIGINAL_USER_TASK_MARKER please do the job")

    assert "finished after compaction" in reply
    assert "Compacting..." in statuses
    assert [c["kind"] for c in client.calls] == ["normal", "summary", "normal"]

    # After compaction the context is completely wiped and rebuilt from the brief.
    resumed = client.calls[-1]["messages"]
    assert len(resumed) == 2
    assert resumed[0]["role"] == "system"
    assert resumed[1]["role"] == "user"
    serialized = json.dumps(resumed)
    assert "ORIGINAL_USER_TASK_MARKER" not in serialized
    assert "TOOL_OUTPUT_MARKER" not in serialized
    assert "remember" not in serialized
    assert "Finish ORIGINAL_TASK" in resumed[1]["content"]
    assert "Continue now" in resumed[1]["content"]

    assert len(resets) == 1
    assert resets[0]["checkpoint"] == loop.last_checkpoint
    assert resets[0]["cleared_messages"] == 3
    saved = list(tmp_path.glob("*.md"))
    assert len(saved) == 1
    assert saved[0].read_text(encoding="utf-8") == loop.last_checkpoint


def test_agent_loop_compacts_reactively_on_context_overflow(monkeypatch, tmp_path):
    _patch_loop(monkeypatch)
    client = _CompactionFakeClient(overflow_first=True, context_size=1024)
    statuses: list[str] = []
    resets: list[dict] = []

    loop = loop_mod.AgentLoop(
        client,
        on_status=statuses.append,
        on_context_reset=resets.append,
        session_id="conv-overflow",
        checkpoint_dir=tmp_path,
    )
    reply = loop.run("tiny request")

    assert "final answer after compaction" in reply
    assert [c["kind"] for c in client.calls] == ["normal", "summary", "normal"]
    assert "Compacting..." in statuses
    assert len(resets) == 1
    resumed = client.calls[-1]["messages"]
    assert len(resumed) == 2 and "Finish ORIGINAL_TASK" in resumed[1]["content"]


def test_agent_loop_uses_deterministic_brief_when_summarizer_fails(monkeypatch, tmp_path):
    _patch_loop(monkeypatch, tool_result={"ok": True, "output": "RESULT " * 500})
    client = _CompactionFakeClient(
        tool_steps=1,
        summary_error=RuntimeError("summarizer offline"),
        final="kept going",
    )
    resets: list[dict] = []
    loop = loop_mod.AgentLoop(
        client,
        on_context_reset=resets.append,
        session_id="conv-fallback",
        checkpoint_dir=tmp_path,
    )
    reply = loop.run("FALLBACK_GOAL_MARKER finish the work")

    assert "kept going" in reply
    assert [c["kind"] for c in client.calls] == ["normal", "summary", "normal"]
    assert len(resets) == 1
    checkpoint = resets[0]["checkpoint"]
    assert "FALLBACK_GOAL_MARKER" in checkpoint
    assert "## Next step" in checkpoint
    assert list(tmp_path.glob("*.md"))


def test_agent_loop_cancellation_during_compaction(monkeypatch, tmp_path):
    _patch_loop(monkeypatch, tool_result={"ok": True, "output": "X" * 3000})
    cancel = {"flag": False}

    def cancel_now():
        cancel["flag"] = True

    client = _CompactionFakeClient(tool_steps=1, on_summary=cancel_now)
    statuses: list[str] = []
    loop = loop_mod.AgentLoop(
        client,
        on_status=statuses.append,
        is_cancelled=lambda: cancel["flag"],
        session_id="conv-cancel",
        checkpoint_dir=tmp_path,
    )
    reply = loop.run("cancel me during compaction")

    assert reply == "⏹️ Cancelled by user."
    assert "Compacting..." in statuses
    assert [c["kind"] for c in client.calls] == ["normal", "summary"]
    assert not list(tmp_path.glob("*.md"))


def test_agent_loop_seeds_next_turn_from_saved_checkpoint(monkeypatch):
    _patch_loop(monkeypatch)
    client = _CompactionFakeClient(context_size=8192, final="ok")
    restored: list[dict] = []
    loop = loop_mod.AgentLoop(
        client,
        on_context_reset=restored.append,
        session_id="conv-seed",
    )
    reply = loop.run(
        "follow-up question",
        history=[
            {"role": "assistant", "content": "The reply after the earlier checkpoint"},
            {"role": "user", "content": "follow-up question"},
        ],
        checkpoint="## Goal\nEarlier goal\n## Next step\nAnswer follow-up",
    )

    assert "ok" in reply
    assert [c["kind"] for c in client.calls] == ["normal"]
    sent = client.calls[0]["messages"]
    assert sent[0]["role"] == "system"
    assert sent[1]["role"] == "user"
    assert "## Goal\nEarlier goal" in sent[1]["content"]
    assert "The reply after the earlier checkpoint" in sent[1]["content"]
    # Only one user message should follow (the current one folded by normalisation
    # happens inside the client, so the raw list keeps both roles clearly).
    roles = [m["role"] for m in sent]
    assert roles[0] == "system" and roles[-1] == "user"
    assert "follow-up question" in sent[-1]["content"]
