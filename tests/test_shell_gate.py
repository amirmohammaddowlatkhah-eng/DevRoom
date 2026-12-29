"""Tests for the agent shell approval gate, read-only whitelist and allowlist."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import loop as loop_mod  # noqa: E402
from agent import shell_gate  # noqa: E402


class _FakeConfig:
    def __init__(self, mode: str = "always_ask", permission: str = "trusted"):
        self._data = {
            "agent_permission_mode": permission,
            "allow_web_search": True,
            "shell_execution_mode": mode,
        }

    def get(self, key, default=None):
        return self._data.get(key, default)

    def get_bool(self, key, default=False):
        value = self._data.get(key, default)
        return bool(value)


def _make_agent(monkeypatch, project: Path, *, mode="always_ask", approval=None, audit_file=None):
    if audit_file is not None:
        monkeypatch.setenv("DEVROOM_AGENT_AUDIT_FILE", str(audit_file))
    monkeypatch.setattr(loop_mod, "get_project_root", lambda: project)
    loop = loop_mod.AgentLoop(None, shell_approval=approval)
    loop._config = _FakeConfig(mode)
    return loop


# ── whitelist classification ─────────────────────────────────────────────
@pytest.mark.parametrize(
    "command",
    [
        "ls",
        "ls -la",
        "cat README.md",
        "pwd",
        "git status",
        "git status --short",
        "git log --oneline -n 5",
        "echo hello",
        'echo "hello world"',
        "which python",
        "python --version",
        "python -V",
        "dir",
        "type notes.txt",
        "cd",
        "where git",
        "whoami",
    ],
)
def test_readonly_commands_are_whitelisted(command):
    assert shell_gate.is_whitelisted_command(command) is True


@pytest.mark.parametrize(
    "command",
    [
        "",
        "rm -rf .",
        "python -c \"print(1)\"",
        "python script.py",
        "git push",
        "git commit -m x",
        "git -C sub status",
        "echo hi && del file.txt",
        "echo hi & whoami",
        "echo hi > out.txt",
        "cat a.txt | more",
        "git log --output=leak.txt",
        "ls; whoami",
        "echo `whoami`",
        "echo %CD% && calc",
        r"type %USERPROFILE%\.ssh\id_rsa",
    ],
)
def test_non_readonly_or_compound_commands_are_not_whitelisted(command):
    assert shell_gate.is_whitelisted_command(command) is False


def test_parse_argv_never_executes_and_strips_quotes():
    assert shell_gate.parse_argv('echo "hello world"') == ["echo", "hello world"]


def test_env_expansion_outside_project_is_blocked_for_shell_tools(tmp_path, monkeypatch):
    from agent.tools import shell_tools

    project = tmp_path / "proj"
    project.mkdir()
    outside = tmp_path / "outside-secret"
    outside.mkdir()
    monkeypatch.setenv("DEVROOM_TEST_OUTSIDE", str(outside))
    assert shell_gate.is_whitelisted_command("type %DEVROOM_TEST_OUTSIDE%\\secret.txt") is False
    bad = shell_tools._outside_command_reference("type %DEVROOM_TEST_OUTSIDE%\\secret.txt", project)
    assert bad == "%DEVROOM_TEST_OUTSIDE%"
    # Expansion that stays inside the project is still allowed.
    monkeypatch.setenv("DEVROOM_TEST_INSIDE", str(project / "docs"))
    assert shell_tools._outside_command_reference("type %DEVROOM_TEST_INSIDE%\\a.txt", project) is None


def test_audit_redacts_secrets_embedded_in_commands(tmp_path, monkeypatch):
    from agent import audit

    log_file = tmp_path / "audit.jsonl"
    monkeypatch.setenv("DEVROOM_AGENT_AUDIT_FILE", str(log_file))
    audit.record_shell_decision(
        'curl -H "Authorization: Basic dXNlcjpwYXNz" "https://x" && set API_KEY=sk-supersecret123',
        decision="once",
    )
    audit.record_tool_audit("run_command", {"command": "curl -H 'Authorization: Bearer abc12345'"})
    raw = log_file.read_text(encoding="utf-8")
    assert "dXNlcjpwYXNz" not in raw
    assert "sk-supersecret123" not in raw
    assert "abc12345" not in raw
    saved = [json.loads(line) for line in raw.splitlines()]
    assert saved[0]["command"].startswith("curl ")


# ── policy modes ─────────────────────────────────────────────────────────
def test_gate_modes(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()

    d = shell_gate.evaluate_shell_command("echo hi", project_root=project, mode="always_ask")
    assert d.action == "allow" and d.source == "whitelist"

    d = shell_gate.evaluate_shell_command("echo a && echo b", project_root=project, mode="always_ask")
    assert d.action == "ask"

    d = shell_gate.evaluate_shell_command("echo a && echo b", project_root=project, mode="whitelist_only")
    assert d.action == "deny"

    d = shell_gate.evaluate_shell_command("echo hi", project_root=project, mode="whitelist_only")
    assert d.action == "allow"

    for cmd in ("echo hi", "echo a && echo b"):
        d = shell_gate.evaluate_shell_command(cmd, project_root=project, mode="deny_all")
        assert d.action == "deny"

    # Unknown values fall back to the safe default.
    assert shell_gate.normalize_shell_mode("bogus") == "always_ask"


def test_allowlist_is_saved_per_project(tmp_path, monkeypatch):
    monkeypatch.setattr(shell_gate, "AGENT_DATA_DIR", tmp_path / "agentdata")
    project = tmp_path / "proj"
    project.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    command = "echo a && echo b"

    assert shell_gate.is_command_allowed_for_project(project, command) is False
    assert shell_gate.allow_command_for_project(project, command) is True
    # Idempotent.
    assert shell_gate.allow_command_for_project(project, command) is True
    assert shell_gate.load_project_allowlist(project) == [command]
    assert shell_gate.is_command_allowed_for_project(project, command) is True
    assert shell_gate.is_command_allowed_for_project(other, command) is False
    saved = shell_gate._allowlist_path(project)
    assert saved.is_file()
    assert (tmp_path / "agentdata") in saved.parents
    assert project not in saved.parents
    assert not (project / ".devroom").exists()
    assert command in json.loads(saved.read_text(encoding="utf-8"))["commands"]

    # Allowlisted commands bypass the prompt and whitelist_only mode.
    for mode in ("always_ask", "whitelist_only"):
        d = shell_gate.evaluate_shell_command(command, project_root=project, mode=mode)
        assert d.action == "allow" and d.source == "allowlist"
    # deny_all still wins over the allowlist.
    d = shell_gate.evaluate_shell_command(command, project_root=project, mode="deny_all")
    assert d.action == "deny"


def test_shell_decision_audit_contains_command_timestamp_and_decision(tmp_path, monkeypatch):
    from agent import audit

    log_file = tmp_path / "audit.jsonl"
    monkeypatch.setenv("DEVROOM_AGENT_AUDIT_FILE", str(log_file))
    entry = audit.record_shell_decision(
        "echo a && echo b",
        cwd=str(tmp_path),
        project_root=str(tmp_path),
        mode="always_ask",
        decision="deny",
        reason="Denied by user.",
    )
    assert entry["ts"] and entry["command"] == "echo a && echo b" and entry["decision"] == "deny"
    saved = json.loads(log_file.read_text(encoding="utf-8").splitlines()[0])
    assert saved["command"] == "echo a && echo b"
    assert saved["decision"] == "deny"
    assert saved["ts"]
    assert saved["type"] == "shell_decision"


# ── agent loop integration ───────────────────────────────────────────────
def test_agent_loop_deny_all_blocks_even_whitelisted_without_prompt(tmp_path, monkeypatch):
    project = tmp_path / "proj"
    project.mkdir()
    calls = []
    agent = _make_agent(
        monkeypatch,
        project,
        mode="deny_all",
        approval=lambda req: calls.append(req) or "once",
        audit_file=tmp_path / "audit.jsonl",
    )
    res = agent._execute_tool("run_command", {"command": "echo hi"})
    assert res["ok"] is False and res["code"] == "shell_denied"
    assert calls == []


def test_agent_loop_whitelist_only_runs_whitelist_and_denies_others(tmp_path, monkeypatch):
    project = tmp_path / "proj"
    project.mkdir()
    calls = []
    agent = _make_agent(
        monkeypatch,
        project,
        mode="whitelist_only",
        approval=lambda req: calls.append(req) or "once",
        audit_file=tmp_path / "audit.jsonl",
    )
    ok = agent._execute_tool("run_command", {"command": "echo gate-ok"})
    assert ok["ok"] is True, ok
    assert "gate-ok" in ok["stdout"]

    denied = agent._execute_tool("run_command", {"command": "echo a && echo b"})
    assert denied["ok"] is False and denied["code"] == "shell_denied"
    assert calls == []


def test_agent_loop_always_ask_prompts_and_supports_all_choices(tmp_path, monkeypatch):
    project = tmp_path / "proj"
    project.mkdir()
    audit_file = tmp_path / "audit.jsonl"
    command = "echo gate-a && echo gate-b"
    seen = []

    def approve_once(request):
        seen.append(request)
        return "once"

    agent = _make_agent(monkeypatch, project, mode="always_ask", approval=approve_once, audit_file=audit_file)
    res = agent._execute_tool("run_command", {"command": command})
    assert res["ok"] is True, res
    assert "gate-a" in res["stdout"] and "gate-b" in res["stdout"]
    assert seen and seen[0]["command"] == command
    assert Path(seen[0]["cwd"]).resolve() == project.resolve()
    assert Path(seen[0]["project_root"]).resolve() == project.resolve()

    # Deny: command does not run.
    denier = _make_agent(monkeypatch, project, mode="always_ask", approval=lambda req: "deny", audit_file=audit_file)
    denied = denier._execute_tool("run_command", {"command": command})
    assert denied["ok"] is False and denied["code"] == "shell_denied"
    assert "denied" in denied["error"].lower()

    # No approval callback => deny safely.
    headless = _make_agent(monkeypatch, project, mode="always_ask", approval=None, audit_file=audit_file)
    no_handler = headless._execute_tool("run_command", {"command": command})
    assert no_handler["ok"] is False and no_handler["code"] == "shell_denied"

    # Allow always: saved for this project, later calls skip the prompt.
    always_calls = []
    always = _make_agent(
        monkeypatch,
        project,
        mode="always_ask",
        approval=lambda req: always_calls.append(req) or "always",
        audit_file=audit_file,
    )
    first = always._execute_tool("run_command", {"command": command})
    assert first["ok"] is True, first
    assert len(always_calls) == 1
    assert shell_gate.is_command_allowed_for_project(project, command) is True
    second = always._execute_tool("run_command", {"command": command})
    assert second["ok"] is True
    assert len(always_calls) == 1

    # Scope errors still win before any approval prompt.
    outside_calls = []
    scope_agent = _make_agent(
        monkeypatch,
        project,
        mode="always_ask",
        approval=lambda req: outside_calls.append(req) or "once",
        audit_file=audit_file,
    )
    escape = scope_agent._execute_tool("run_command", {"command": "cd .. && dir"})
    assert escape["ok"] is False and escape["code"] == "outside_project"
    assert outside_calls == []

    # Decisions are logged with command, timestamp and decision.
    entries = [json.loads(line) for line in audit_file.read_text(encoding="utf-8").splitlines()]
    shell_entries = [e for e in entries if e.get("type") == "shell_decision"]
    decisions = [e["decision"] for e in shell_entries]
    assert "allow" in decisions and "deny" in decisions and "always" in decisions
    assert all(e["ts"] and e["command"] for e in shell_entries)
    assert any(e["command"] == command and e["decision"] == "always" for e in shell_entries)
