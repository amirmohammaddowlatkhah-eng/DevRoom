"""Tests for agent guardrails: permissions, audit, undo checkpoints, RAG + project memory."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# ── permissions ──────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "tool,mode,allow_web,expected",
    [
        ("read_file", "safe", True, True),
        ("search_knowledge", "safe", True, True),
        ("write_file", "safe", True, False),
        ("run_command", "safe", True, False),
        ("web_search", "safe", True, False),
        ("web_search", "trusted", False, False),
        ("web_search", "trusted", True, True),
        ("web_search", "full", False, True),
        ("write_file", "trusted", True, True),
        ("run_command", "trusted", True, True),
        ("write_file", "full", True, True),
        ("unknown_tool", "trusted", True, False),
        ("unknown_tool", "safe", True, False),
        ("unknown_tool", "full", True, True),
    ],
)
def test_permission_matrix(tool, mode, allow_web, expected):
    from agent.permissions import check_tool_permission

    decision = check_tool_permission(tool, mode, allow_web=allow_web)
    assert decision.allowed is expected
    if not expected:
        assert decision.reason


def test_permissions_normalize_and_categories():
    from agent.permissions import DEFAULT_MODE, check_tool_permission, normalize_mode, tool_category

    assert DEFAULT_MODE == "trusted"
    assert normalize_mode("bogus") == "trusted"
    assert normalize_mode(None) == "trusted"
    assert normalize_mode("SAFE") == "safe"
    assert tool_category("read_file") == "read"
    assert tool_category("write_file") == "write"
    assert tool_category("run_command") == "shell"
    assert tool_category("web_fetch") == "web"
    assert tool_category("nope") == "unknown"
    d = check_tool_permission("write_file", "safe")
    assert d.to_dict()["allowed"] is False and d.mode == "safe"


# ── audit log ────────────────────────────────────────────────────────────
def test_audit_redacts_secrets_and_reads_recent(tmp_path, monkeypatch):
    from agent import audit

    log_file = tmp_path / "audit.jsonl"
    monkeypatch.setenv("DEVROOM_AGENT_AUDIT_FILE", str(log_file))

    entry = audit.record_tool_audit(
        "run_command",
        {"command": "curl -H 'Authorization: Bearer abc'", "api_key": "sk-1234567890", "password": "hunter2"},
        allowed=True,
        mode="trusted",
        ok=True,
        project_root=str(tmp_path),
    )
    assert entry["args"]["api_key"] == "***"
    assert entry["args"]["password"] == "***"
    assert "sk-1234567890" not in log_file.read_text(encoding="utf-8")
    assert "hunter2" not in log_file.read_text(encoding="utf-8")

    audit.record_tool_audit("write_file", {"path": "a.py"}, allowed=False, mode="safe", reason="blocked")
    recent = audit.read_recent_audit(limit=10)
    assert [r["tool"] for r in recent] == ["write_file", "run_command"]
    assert recent[0]["allowed"] is False and recent[1]["ok"] is True
    # deep values are truncated safely
    big = audit.record_tool_audit("x", {"blob": "a" * 2000})
    assert len(big["args"]["blob"]) <= 501


# ── undo checkpoints ─────────────────────────────────────────────────────
def _isolate_checkpoints(tmp_path, monkeypatch):
    from agent import checkpoints

    monkeypatch.setattr(checkpoints, "AGENT_DATA_DIR", tmp_path / "agent_data")
    return checkpoints


def test_checkpoint_undo_restores_created_updated_deleted_moved(tmp_path, monkeypatch):
    from agent import checkpoints
    from core import file_ops

    _isolate_checkpoints(tmp_path, monkeypatch)
    project = tmp_path / "proj"
    project.mkdir()
    (project / "keep.txt").write_text("old", encoding="utf-8")
    (project / "gone.txt").write_text("bye", encoding="utf-8")
    (project / "move_me.txt").write_text("move", encoding="utf-8")
    src = project / "src.txt"
    src.write_text("src data", encoding="utf-8")

    rec = checkpoints.begin_turn(project, "do work")
    try:
        file_ops.create_file(project / "new.txt", "hello")
        file_ops.write_file(project / "keep.txt", "new")
        file_ops.delete_file(project / "gone.txt")
        file_ops.move_path(project / "move_me.txt", project / "moved.txt")
        file_ops.copy_path(src, project / "copy.txt")
        file_ops.create_file(project / "fresh.py", "print(1)")
    finally:
        checkpoints.end_turn()

    assert (project / "new.txt").read_text(encoding="utf-8") == "hello"
    assert not (project / "move_me.txt").exists()
    turns = checkpoints.list_turns(project)
    assert len(turns) == 1 and turns[0]["user_message"] == "do work"

    result = checkpoints.undo_last_turn(project)
    assert result["ok"] is True
    assert result["restored"] >= 5
    assert not (project / "new.txt").exists()
    assert not (project / "fresh.py").exists()
    assert (project / "keep.txt").read_text(encoding="utf-8") == "old"
    assert (project / "gone.txt").read_text(encoding="utf-8") == "bye"
    assert (project / "move_me.txt").read_text(encoding="utf-8") == "move"
    assert not (project / "moved.txt").exists()
    assert not (project / "copy.txt").exists()
    assert src.read_text(encoding="utf-8") == "src data"
    assert checkpoints.list_turns(project) == []
    # Undo with nothing left is a clean failure, not an exception.
    again = checkpoints.undo_last_turn(project)
    assert again["ok"] is False and "checkpoint" in again["error"].lower()


def test_checkpoint_undo_restores_deleted_directory_and_multiple_turns(tmp_path, monkeypatch):
    from agent import checkpoints
    from core import file_ops

    _isolate_checkpoints(tmp_path, monkeypatch)
    project = tmp_path / "proj"
    project.mkdir()
    folder = project / "pkg"
    folder.mkdir()
    (folder / "a.py").write_text("A=1", encoding="utf-8")
    (folder / "sub").mkdir()
    (folder / "sub" / "b.py").write_text("B=2", encoding="utf-8")

    checkpoints.begin_turn(project, "delete pkg")
    file_ops.delete_file(folder)
    checkpoints.end_turn()
    assert not folder.exists()

    checkpoints.begin_turn(project, "second turn")
    file_ops.write_file(project / "two.txt", "2")
    checkpoints.end_turn()

    first = checkpoints.undo_last_turn(project)
    assert first["ok"] and not (project / "two.txt").exists()
    second = checkpoints.undo_last_turn(project)
    assert second["ok"]
    assert (folder / "a.py").read_text(encoding="utf-8") == "A=1"
    assert (folder / "sub" / "b.py").read_text(encoding="utf-8") == "B=2"


def test_checkpoint_undo_move_into_existing_dir_and_rewrites(tmp_path, monkeypatch):
    from agent import checkpoints
    from core import file_ops

    _isolate_checkpoints(tmp_path, monkeypatch)
    project = tmp_path / "proj"
    project.mkdir()
    (project / "src.txt").write_text("src", encoding="utf-8")
    dest = project / "dest"
    dest.mkdir()
    (project / "old.txt").write_text("old", encoding="utf-8")
    (dest / "old.txt").write_text("dest old", encoding="utf-8")
    (project / "a.txt").write_text("new a", encoding="utf-8")
    (project / "b.txt").write_text("old b", encoding="utf-8")
    (project / "folder").mkdir()
    (project / "folder" / "f.txt").write_text("folder", encoding="utf-8")

    checkpoints.begin_turn(project, "moves and copies")
    try:
        # Moving into a folder keeps undo pointing at the actual final path.
        file_ops.move_path(project / "src.txt", dest)
        # Rewriting an existing file on move and copy is fully undoable.
        file_ops.move_path(project / "old.txt", dest / "old.txt")
        file_ops.copy_path(project / "a.txt", project / "b.txt")
        # Copying over an existing directory snapshots/restores the whole dir.
        (project / "folder" / "f.txt").write_text("changed", encoding="utf-8")
        file_ops.copy_path(project / "a.txt", project / "folder" / "f.txt")
    finally:
        checkpoints.end_turn()

    assert (dest / "src.txt").read_text(encoding="utf-8") == "src"
    assert (dest / "old.txt").read_text(encoding="utf-8") == "old"
    assert (project / "b.txt").read_text(encoding="utf-8") == "new a"
    assert (project / "folder" / "f.txt").read_text(encoding="utf-8") == "new a"

    result = checkpoints.undo_last_turn(project)
    assert result["ok"] is True
    assert not (dest / "src.txt").exists()
    assert (project / "src.txt").read_text(encoding="utf-8") == "src"
    assert (project / "old.txt").read_text(encoding="utf-8") == "old"
    assert (dest / "old.txt").read_text(encoding="utf-8") == "dest old"
    assert (project / "b.txt").read_text(encoding="utf-8") == "old b"
    # The original destination directory was overwritten by copy -> restored by journal.
    assert (project / "folder" / "f.txt").exists()


def test_backup_file_keeps_multiple_edits_within_same_second(tmp_path, monkeypatch):
    from core import file_ops

    monkeypatch.setattr(file_ops, "BACKUPS_DIR", tmp_path / "backups")
    monkeypatch.setattr(file_ops, "_last_prune_ts", 0.0)
    target = tmp_path / "doc.txt"
    target.write_text("v1", encoding="utf-8")
    b1 = file_ops.backup_file(target)
    target.write_text("v2", encoding="utf-8")
    b2 = file_ops.backup_file(target)
    assert b1 is not None and b2 is not None and b1 != b2
    assert b1.is_file() and b2.is_file()
    assert {b1.read_text(encoding="utf-8"), b2.read_text(encoding="utf-8")} == {"v1", "v2"}


def test_checkpoint_discard_and_no_active_recorder(tmp_path, monkeypatch):
    from agent import checkpoints

    _isolate_checkpoints(tmp_path, monkeypatch)
    project = tmp_path / "p"
    project.mkdir()
    assert checkpoints.current_recorder() is None
    assert checkpoints.undo_last_turn(project)["ok"] is False
    assert checkpoints.discard_last_turn(project) is False
    checkpoints.begin_turn(project, "t")
    assert checkpoints.current_recorder() is not None
    checkpoints.end_turn()
    assert checkpoints.current_recorder() is None
    assert checkpoints.discard_last_turn(project) is True
    assert checkpoints.list_turns(project) == []


# ── RAG index ────────────────────────────────────────────────────────────
def test_rag_index_refresh_search_and_incremental_update(tmp_path):
    from agent.rag import LocalProjectIndex, build_rag_context, chunk_text, format_snippets, tokenize

    project = tmp_path / "code"
    project.mkdir()
    (project / "auth.py").write_text(
        "def verify_password(user, password):\n    return check_hash(password)\n", encoding="utf-8"
    )
    (project / "readme.md").write_text("Unrelated documentation about cooking.\n", encoding="utf-8")
    index = LocalProjectIndex(project, index_dir=tmp_path / "idx")
    first = index.refresh()
    assert first["added"] == 2 and first["updated"] == 0
    assert index.stats()["files"] == 2
    assert index.refresh()["unchanged"] == 2

    hits = index.search("verify_password", top_k=3)
    assert hits and hits[0].path == "auth.py"
    assert "verify_password" in hits[0].text
    assert hits[0].to_dict()["snippet"]

    # Persisted index survives a new instance and reuses unchanged files.
    again = LocalProjectIndex(project, index_dir=tmp_path / "idx")
    assert again.refresh()["unchanged"] == 2

    # Modify one file, remove another: incremental refresh tracks both.
    (project / "auth.py").write_text(
        "def verify_password(user, password):\n    return check_hash(password)\n\n"
        "def rotate_token():\n    return 'new_token'\n",
        encoding="utf-8",
    )
    (project / "readme.md").unlink()
    stats = index.refresh()
    assert stats["updated"] == 1 and stats["removed"] == 1
    assert index.search("rotate_token")[0].path == "auth.py"
    assert index.search("cooking") == []

    # Ignored folders and non-text files never enter the index.
    cache = project / "__pycache__"
    cache.mkdir()
    (cache / "x.py").write_text("secret = 1", encoding="utf-8")
    (project / "blob.bin").write_bytes(b"\x00\x01")
    index.refresh()
    assert index.stats()["files"] == 1

    assert tokenize("verify_password") == ["verify_password", "verify", "password"]
    assert chunk_text("") == []
    long_text = "\n".join(f"line {i}" for i in range(400))
    pieces = chunk_text(long_text, max_chars=200, overlap=20)
    assert len(pieces) > 2 and all(len(p) <= 200 for p in pieces)
    assert "relevance" in format_snippets(hits)


def test_build_rag_context_uses_global_index_dir(tmp_path, monkeypatch):
    from agent import rag

    monkeypatch.setattr(rag, "USER_DATA_ROOT", tmp_path / "appdata")
    project = tmp_path / "proj"
    project.mkdir()
    (project / "app.py").write_text("def calculate_invoice_total():\n    return 42\n", encoding="utf-8")
    context = rag.build_rag_context(project, "calculate_invoice_total", top_k=2)
    assert "app.py" in context and "calculate_invoice_total" in context
    assert (tmp_path / "appdata" / "rag").is_dir()
    assert rag.build_rag_context(project, "   ") == ""
    assert rag.build_rag_context(None, "x") == ""


# ── project memory ───────────────────────────────────────────────────────
def test_project_memory_roundtrip_is_per_project(tmp_path, monkeypatch):
    from agent import project_memory as pm

    monkeypatch.setattr(pm, "MEMORY_DIR", tmp_path / "memory")
    p1, p2 = tmp_path / "one", tmp_path / "two"
    p1.mkdir()
    p2.mkdir()

    saved = pm.remember_project("database", "Use SQLite with WAL mode", "architecture", root=p1)
    assert saved["ok"] is True
    pm.remember_project("database", "Switched to Postgres", "decision", root=p1)
    pm.remember_project("style", "PEP8 + type hints", "preference", root=p1)
    assert pm.recall_project("database", root=p1)["entry"]["value"] == "Switched to Postgres"
    assert pm.recall_project("missing", root=p1)["entry"] is None
    assert len(pm.list_project_memory(root=p1)) == 2
    assert [e["key"] for e in pm.list_project_memory(root=p1, kind="preference")] == ["style"]

    # Another project has its own isolated memory.
    assert pm.list_project_memory(root=p2) == []
    assert pm.recall_project("database", root=p2)["entry"] is None
    # Invalid kind falls back to "note"; missing fields are rejected.
    pm.remember_project("k", "v", "bogus", root=p2)
    assert pm.list_project_memory(root=p2)[0]["kind"] == "note"
    assert pm.remember_project("", "v", root=p2)["ok"] is False

    text = pm.format_project_memory(p1)
    assert "database" in text and "Postgres" in text
    assert pm.forget_project("style", root=p1) is True
    assert pm.forget_project("style", root=p1) is False
    assert "style" not in pm.format_project_memory(p1)


def test_knowledge_tools_registered_and_work(tmp_path, monkeypatch):
    from agent import project_memory as pm
    from agent import rag
    from agent.tools import knowledge_tools, scope
    from agent.tools.registry import get_tool_registry

    monkeypatch.setattr(rag, "USER_DATA_ROOT", tmp_path / "appdata")
    monkeypatch.setattr(pm, "USER_DATA_ROOT", tmp_path / "appdata") if hasattr(pm, "USER_DATA_ROOT") else None
    monkeypatch.setattr(pm, "MEMORY_DIR", tmp_path / "memory")
    project = tmp_path / "proj"
    project.mkdir()
    (project / "calc.py").write_text("def add_numbers(a, b):\n    return a + b\n", encoding="utf-8")

    registry = get_tool_registry()
    names = {t.name for t in registry.list_tools()} if hasattr(registry, "list_tools") else set(registry._tools)
    assert {"search_knowledge", "remember_project", "recall_project"} <= names

    monkeypatch.setattr(knowledge_tools, "require_project_root", lambda: project)
    res = knowledge_tools._search_knowledge("add_numbers")
    assert res["ok"] is True and res["results"][0]["path"] == "calc.py"
    assert knowledge_tools._search_knowledge("")["ok"] is False

    monkeypatch.setattr("agent.tools.scope.get_project_root", lambda: project)
    assert knowledge_tools._remember_project("key", "value", "decision")["ok"] is True
    recalled = knowledge_tools._recall_project("key")
    assert recalled["ok"] is True and recalled["entry"]["value"] == "value"


# ── agent loop integration: permissions + audit + checkpoint wrapper ─────
class _FakeConfig:
    def __init__(self, mode="trusted", allow_web=True):
        self._data = {"agent_permission_mode": mode, "allow_web_search": allow_web}

    def get(self, key, default=None):
        return self._data.get(key, default)

    def get_bool(self, key, default=False):
        value = self._data.get(key, default)
        return bool(value)


def test_agent_loop_enforces_permissions_and_audits(tmp_path, monkeypatch):
    from agent import audit as audit_mod
    from agent import loop as loop_mod

    audit_file = tmp_path / "audit.jsonl"
    monkeypatch.setenv("DEVROOM_AGENT_AUDIT_FILE", str(audit_file))
    monkeypatch.setattr(loop_mod, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(loop_mod, "get_config", lambda: _FakeConfig("safe"))
    monkeypatch.setattr(loop_mod, "build_system_prompt", lambda _m: "system")
    monkeypatch.setattr(loop_mod, "get_context", lambda: SimpleNamespace(to_prompt=lambda: ""))

    project = tmp_path / "proj"
    project.mkdir()
    monkeypatch.setattr(loop_mod, "get_project_root", lambda: project)
    (project / "pkg.py").write_text("def target_fn():\n    return 1\n", encoding="utf-8")

    registry = loop_mod.get_tool_registry()

    class _FakeTool:
        def __init__(self):
            self.calls = 0

        def run(self, **kwargs):
            self.calls += 1
            return {"ok": True, "result": kwargs}

    fake_write = _FakeTool()
    fake_read = _FakeTool()
    # monkeypatch.setitem restores the real tools when the test ends, so the
    # global registry never leaks fakes into later test modules.
    monkeypatch.setitem(registry._tools, "write_file", fake_write)
    monkeypatch.setitem(registry._tools, "read_file", fake_read)

    loop = loop_mod.AgentLoop(None)
    loop._config = _FakeConfig("safe")

    denied = loop._execute_tool("write_file", {"path": "a.txt", "content": "x"})
    assert denied["ok"] is False
    assert denied["code"] == "permission_denied"
    assert fake_write.calls == 0
    entries = audit_mod.read_recent_audit(10)
    assert entries[0]["tool"] == "write_file" and entries[0]["allowed"] is False

    allowed = loop._execute_tool("read_file", {"path": "pkg.py"})
    assert allowed["ok"] is True
    assert fake_read.calls == 1
    assert audit_mod.read_recent_audit(1)[0]["allowed"] is True

    # Trusted mode allows writes again.
    loop._config = _FakeConfig("trusted")
    ok = loop._execute_tool("write_file", {"path": "a.txt", "content": "x"})
    assert ok["ok"] is True and fake_write.calls == 1

    # Web gating in trusted mode follows allow_web_search from config; Full overrides.
    loop._config = _FakeConfig("trusted", allow_web=False)
    res = loop._execute_tool("web_search", {"query": "x"})
    assert res["ok"] is False
    loop._config = _FakeConfig("full", allow_web=False)
    fake_web = _FakeTool()
    monkeypatch.setitem(registry._tools, "web_search", fake_web)
    res = loop._execute_tool("web_search", {"query": "x"})
    assert res["ok"] is True and fake_web.calls == 1


def test_agent_loop_run_wraps_turn_in_checkpoint(tmp_path, monkeypatch):
    from agent import checkpoints
    from agent import loop as loop_mod
    from core import file_ops

    _isolate_checkpoints(tmp_path, monkeypatch)
    project = tmp_path / "proj"
    project.mkdir()
    (project / "a.txt").write_text("before", encoding="utf-8")

    monkeypatch.setattr(loop_mod, "get_config", lambda: _FakeConfig())
    monkeypatch.setattr(loop_mod, "build_system_prompt", lambda _m: "system")
    monkeypatch.setattr(loop_mod, "get_context", lambda: SimpleNamespace(to_prompt=lambda: ""))
    monkeypatch.setattr(loop_mod, "get_project_root_info", lambda: {"root": str(project), "source": "test"})
    monkeypatch.setattr(loop_mod.AgentLoop, "_get_tools_for_mode", lambda self, _mode: [])

    def fake_inner(self, user_message, history=None, checkpoint=""):
        seen = checkpoints.current_recorder()
        assert seen is not None and str(seen.root) == str(project.resolve())
        file_ops.write_file(project / "a.txt", "after")
        file_ops.create_file(project / "b.txt", "new")
        return "done"

    monkeypatch.setattr(loop_mod.AgentLoop, "_run_inner", fake_inner)
    loop = loop_mod.AgentLoop(None)
    assert loop.run("change files") == "done"
    assert checkpoints.current_recorder() is None
    assert (project / "a.txt").read_text(encoding="utf-8") == "after"
    assert (project / "b.txt").exists()
    result = checkpoints.undo_last_turn(project)
    assert result["ok"] is True
    assert (project / "a.txt").read_text(encoding="utf-8") == "before"
    assert not (project / "b.txt").exists()
