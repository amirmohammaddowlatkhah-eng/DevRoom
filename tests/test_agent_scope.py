"""Tests for agent project-scope restriction and the extended toolset."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import loop as loop_mod  # noqa: E402
from agent.tools import registry as registry_mod  # noqa: E402
from agent.tools import scope  # noqa: E402


class _Agent:
    """Small helper: an AgentLoop wired to a fake project root."""

    def __init__(self, monkeypatch, root: Path):
        monkeypatch.setattr(loop_mod, "get_project_root", lambda: root)
        self.loop = loop_mod.AgentLoop(None)

    def call(self, tool_name: str, **args) -> dict:
        return self.loop._execute_tool(tool_name, args)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# ── root resolution priority ─────────────────────────────────────────────
def test_project_root_priority_main_pm_local(tmp_path, monkeypatch):
    main = tmp_path / "main"
    pm = tmp_path / "pm"
    local = tmp_path / "local"
    for d in (main, pm, local):
        d.mkdir()

    monkeypatch.setattr(scope, "_main_project_root", lambda: main.resolve())
    monkeypatch.setattr(scope, "_pm_selected_project_root", lambda: pm.resolve())
    monkeypatch.setattr(scope, "_local_file_tree_root", lambda: local.resolve())

    assert scope.get_project_root() == main.resolve()
    info = scope.get_project_root_info()
    assert info["source"] == "main_project"
    assert info["root"] == str(main.resolve())

    # Missing/invalid main project falls through to PM-selected project.
    monkeypatch.setattr(scope, "_main_project_root", lambda: None)
    assert scope.get_project_root() == pm.resolve()
    assert scope.get_project_root_info()["source"] == "project_management"

    # Missing/invalid PM project falls through to the local file tree.
    monkeypatch.setattr(scope, "_pm_selected_project_root", lambda: None)
    assert scope.get_project_root() == local.resolve()
    assert scope.get_project_root_info()["source"] == "local_file_tree"

    # No source at all -> None.
    monkeypatch.setattr(scope, "_local_file_tree_root", lambda: None)
    assert scope.get_project_root() is None
    assert scope.get_project_root_info()["root"] == ""


def test_project_root_sources_read_real_runtime_state(tmp_path, monkeypatch):
    main = tmp_path / "main"
    pm = tmp_path / "pm"
    local = tmp_path / "local"
    for d in (main, pm, local):
        d.mkdir()

    class _Cfg:
        def get(self, key, default=None):
            return "proj-1" if key == "pm_selected_project" else default

    class _Proj:
        workspace_path = str(pm)

    class _Store:
        def get_project(self, pid):
            return _Proj() if pid == "proj-1" else None

    class _Ws:
        is_open = True
        root = local

    import app.config as cfg_mod
    import core.project_management as pm_mod
    import core.workspace as ws_mod

    monkeypatch.setattr(cfg_mod, "get_config", lambda: _Cfg())
    monkeypatch.setattr(pm_mod, "get_project_store", lambda: _Store())
    monkeypatch.setattr(ws_mod, "get_workspace", lambda: _Ws())

    # PM selection is picked when no shared main project exists.
    monkeypatch.setattr(scope, "_main_project_root", lambda: None)
    assert scope.get_project_root() == pm.resolve()

    # Local workspace is used when the selected PM project has no valid folder.
    _Proj.workspace_path = str(tmp_path / "does_not_exist")
    assert scope.get_project_root() == local.resolve()

    # PM selection empty -> local workspace.
    monkeypatch.setattr(cfg_mod, "get_config", lambda: type("C", (), {"get": lambda self, k, d=None: d})())
    assert scope.get_project_root() == local.resolve()

    # Local workspace closed/invalid -> None.
    _Ws.is_open = False
    assert scope.get_project_root() is None


def test_valid_dir_rejects_missing_and_files(tmp_path):
    f = tmp_path / "file.txt"
    f.write_text("x", encoding="utf-8")
    assert scope._valid_dir(None) is None
    assert scope._valid_dir("") is None
    assert scope._valid_dir(tmp_path / "missing") is None
    assert scope._valid_dir(f) is None
    assert scope._valid_dir(tmp_path) == tmp_path.resolve()


# ── no project path blocks every tool ───────────────────────────────────
def test_no_project_blocks_every_tool(monkeypatch):
    monkeypatch.setattr(loop_mod, "get_project_root", lambda: None)
    agent = loop_mod.AgentLoop(None)
    registry = registry_mod.get_tool_registry()
    names = [tool.name for tool in registry.all()] + ["remember", "recall"]
    assert len(names) >= 35

    def _boom(*_a, **_k):
        raise AssertionError("Tool must not execute when no project root exists")

    for tool in registry.all():
        monkeypatch.setattr(tool, "run", _boom)

    for name in names:
        res = agent._execute_tool(name, {})
        assert res["ok"] is False, name
        assert res["code"] == "no_project", name
        assert "no project path" in res["error"].lower(), name
        assert "project management" in res["error"].lower(), name


# ── path escape protection ───────────────────────────────────────────────
def test_outside_project_paths_are_rejected(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    inside = _write(project / "inside.txt", "INSIDE\n")
    secret = _write(tmp_path / "secret.txt", "SECRET\n")
    evil_new = tmp_path / "evil_new.txt"
    evil_dir = tmp_path / "evil_dir"
    agent = _Agent(monkeypatch, project)

    cases = [
        ("read_file", {"path": str(secret)}),
        ("read_file", {"path": "../secret.txt"}),
        ("read_file_lines", {"path": str(secret)}),
        ("create_file", {"path": str(evil_new), "content": "x"}),
        ("apply_edit", {"path": str(secret), "old": "SECRET", "new": "HACKED"}),
        ("edit_file_lines", {"path": str(secret), "start_line": 1, "end_line": 1, "new_content": "x"}),
        ("delete_file", {"path": str(secret)}),
        ("move_path", {"src": str(inside), "dst": str(evil_new)}),
        ("copy_path", {"src": str(inside), "dst": str(evil_new)}),
        ("make_dir", {"path": str(evil_dir)}),
        ("list_dir", {"path": str(tmp_path)}),
        ("get_file_info", {"path": str(secret)}),
        ("diff_files", {"path_a": str(inside), "path_b": str(secret)}),
        ("analyze_code", {"path": str(secret)}),
        ("list_symbols", {"path": str(secret)}),
        ("debug_run", {"path": str(secret)}),
        ("check_syntax", {"path": str(secret)}),
        ("run_tests", {"target": str(secret)}),
        ("git_diff", {"path": str(secret)}),
        ("git_log", {"path": str(secret)}),
        ("git_show", {"path": str(secret)}),
        ("run_command", {"command": "echo hi", "cwd": str(tmp_path)}),
        ("run_command", {"command": f'type "{secret}"'}),
        ("run_command", {"command": "cd .. && dir"}),
    ]
    for name, args in cases:
        res = agent.call(name, **args)
        assert res["ok"] is False, (name, args, res)
        err = res["error"].lower()
        assert ("outside" in err or "access denied" in err or "parent-directory" in err), (name, res)

    assert secret.read_text(encoding="utf-8") == "SECRET\n"
    assert inside.exists()
    assert not evil_new.exists()
    assert not evil_dir.exists()


def test_relative_paths_resolve_against_project_root(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    _write(project / "src" / "app.py", "x = 1\n")
    agent = _Agent(monkeypatch, project)

    res = agent.call("read_file", path="src/app.py")
    assert res["ok"] is True
    assert res["content"] == "x = 1\n"

    created = agent.call("create_file", path="pkg/new.txt", content="hello")
    assert created["ok"] is True
    assert (project / "pkg" / "new.txt").read_text(encoding="utf-8") == "hello"

    # Absolute path inside the root is also accepted.
    res = agent.call("read_file", path=str(project / "src" / "app.py"))
    assert res["ok"] is True


def test_shell_runs_inside_project_root_and_blocks_escapes(tmp_path, monkeypatch):
    project = tmp_path / "project"
    (project / "sub").mkdir(parents=True)
    _write(tmp_path / "outside.txt", "no")
    agent = _Agent(monkeypatch, project)

    res = agent.call("run_command", command="echo %CD%")
    assert res["ok"] is True, res
    assert Path(res["stdout"].strip()).resolve() == project.resolve()
    assert res["cwd"] == str(project.resolve())
    assert res["project_root"] == str(project.resolve())

    res = agent.call("run_command", command="cd", cwd="sub")
    assert res["ok"] is True
    assert Path(res["stdout"].strip()).resolve() == (project / "sub").resolve()

    assert agent.call("run_command", command="cd", cwd="..")["ok"] is False
    assert agent.call("run_command", command="cd", cwd=str(tmp_path))["ok"] is False
    assert agent.call("run_command", command=f'type "{tmp_path / "outside.txt"}"')["ok"] is False
    assert agent.call("run_command", command="dir ..")["ok"] is False


# ── extended toolset ─────────────────────────────────────────────────────
def _sample_project(root: Path) -> None:
    _write(
        root / "src" / "app.py",
        "class Greeter:\n"
        "    def greet(self, name):\n"
        "        return add_prefix(name)\n\n"
        "def add_prefix(name):\n"
        "    return f'Hello {name}'\n",
    )
    _write(
        root / "src" / "utils.py",
        "def add(a, b):\n"
        "    return a + b\n",
    )
    _write(
        root / "tests" / "test_app.py",
        "from src.utils import add\n\n"
        "def test_add():\n"
        "    assert add(2, 3) == 5\n",
    )
    _write(root / "README.md", "# Sample\nTODO: document add\n")
    _write(root / "notes.txt", "First line\nSecond line\nTODO: refactor\n")
    _write(root / ".hidden" / "secret.py", "HIDDEN = True\n")
    _write(root / "__pycache__" / "junk.py", "JUNK = True\n")
    _write(root / "node_modules" / "pkg" / "index.js", "module.exports = 1;\n")


def test_extended_project_and_file_tools(tmp_path, monkeypatch):
    project = tmp_path / "project"
    _sample_project(project)
    agent = _Agent(monkeypatch, project)

    found = agent.call("find_files", pattern="*.py")
    assert found["ok"] is True
    files = set(found["files"])
    assert {"src/app.py", "src/utils.py", "tests/test_app.py"} <= files
    assert "notes.txt" not in files
    assert not any("__pycache__" in f or "node_modules" in f or ".hidden" in f for f in files)
    assert found["truncated"] is False

    found_hidden = agent.call("find_files", pattern="*.py", include_hidden=True)
    assert ".hidden/secret.py" in found_hidden["files"]

    matches = agent.call("search_code", query="TODO", case_sensitive=False)
    assert matches["ok"] is True
    hit_files = {m["file"] for m in matches["matches"]}
    assert {"README.md", "notes.txt"} <= hit_files

    regex_hits = agent.call("search_code", query=r"def\s+add", regex=True, glob="*.py", context_lines=1)
    assert regex_hits["ok"] is True
    assert regex_hits["count"] == 2
    app_hit = next(m for m in regex_hits["matches"] if m["file"] == "src/utils.py")
    assert app_hit["line"] == 1
    assert "context" not in app_hit and "after" in app_hit

    lines = agent.call("read_file_lines", path="notes.txt", start_line=2, end_line=3)
    assert lines["ok"] is True
    assert lines["content"] == "Second line\nTODO: refactor"
    assert lines["total_lines"] == 3 and lines["truncated"] is False
    assert agent.call("read_file_lines", path="notes.txt", start_line=9)["ok"] is False

    made = agent.call("make_dir", path="docs/api")
    assert made["ok"] is True and (project / "docs" / "api").is_dir()

    copied = agent.call("copy_path", src="notes.txt", dst="docs/notes_copy.txt")
    assert copied["ok"] is True
    assert (project / "docs" / "notes_copy.txt").read_text(encoding="utf-8").startswith("First line")
    assert agent.call("copy_path", src="notes.txt", dst="docs/notes_copy.txt")["ok"] is False
    assert agent.call("copy_path", src="notes.txt", dst="docs/notes_copy.txt", overwrite=True)["ok"] is True

    info = agent.call("get_file_info", path="notes.txt")
    assert info["ok"] is True and info["is_file"] is True and info["lines"] == 3
    assert len(info["sha256"]) == 64

    diff = agent.call("diff_files", path_a="notes.txt", path_b="docs/notes_copy.txt")
    assert diff["ok"] is True and diff["equal"] is True

    dry = agent.call("replace_in_files", pattern="TODO", replacement="DONE", glob="*.txt", dry_run=True)
    assert dry["ok"] is True and dry["files_changed"] == 2 and dry["replacements"] == 2
    assert "TODO" in (project / "notes.txt").read_text(encoding="utf-8")
    applied = agent.call("replace_in_files", pattern="TODO", replacement="DONE", glob="*.txt")
    assert applied["ok"] is True and applied["files_changed"] == 2
    assert "DONE: refactor" in (project / "notes.txt").read_text(encoding="utf-8")

    tree = agent.call("get_project_tree", depth=2)
    assert tree["ok"] is True
    assert "src/" in tree["tree"] and "app.py" in tree["tree"]
    assert "__pycache__" not in tree["tree"] and "node_modules" not in tree["tree"]

    summary = agent.call("analyze_project")
    assert summary["ok"] is True
    assert summary["python_files"] >= 3
    assert summary["test_files"] == 1
    assert summary["todo_count"] >= 1

    env = agent.call("get_environment_info")
    assert env["ok"] is True and env["project_root"] == str(project.resolve())
    assert env["project_source"]


def test_code_tools_and_tests_runner(tmp_path, monkeypatch):
    project = tmp_path / "project"
    _sample_project(project)
    agent = _Agent(monkeypatch, project)

    outline = agent.call("list_symbols", path="src/app.py")
    assert outline["ok"] is True
    names = [(s["kind"], s["name"], s["line"]) for s in outline["symbols"]]
    assert ("class", "Greeter", 1) in names
    assert ("method", "greet", 2) in names
    assert ("function", "add_prefix", 5) in names

    sym = agent.call("find_symbol", name="add")
    assert sym["ok"] is True
    assert any(d["file"] == "src/utils.py" and d["line"] == 1 for d in sym["definitions"])
    assert any(r["file"] == "tests/test_app.py" for r in sym["references"])

    syntax = agent.call("check_syntax")
    assert syntax["ok"] is True and syntax["error_count"] == 0
    broken = _write(project / "src" / "broken.py", "def nope(:\n    pass\n")
    bad = agent.call("check_syntax", path="src/broken.py")
    assert bad["ok"] is False and bad["error_count"] == 1
    assert bad["errors"][0]["file"] == "src/broken.py"
    broken.unlink()

    analyzed = agent.call("analyze_code", path="src/app.py")
    assert analyzed["ok"] is True
    assert "Greeter" in analyzed["classes"] and "add_prefix" in analyzed["functions"]

    run = agent.call("debug_run", path="src/utils.py")
    assert run["ok"] is True and run["exit_code"] == 0

    tests = agent.call("run_tests", target="tests", timeout=120)
    assert tests["ok"] is True, tests
    assert tests["runner"] == "pytest"
    assert "1 passed" in tests["stdout"]


def test_git_tools_inside_project(tmp_path, monkeypatch):
    if not shutil.which("git"):
        pytest.skip("git is not installed")
    project = tmp_path / "project"
    project.mkdir()
    _write(project / "hello.txt", "hello\n")

    def git(*args):
        proc = subprocess.run(
            ["git", *args], cwd=project, capture_output=True, text=True, encoding="utf-8"
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stdout

    git("init", "-q")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test User")
    git("add", "hello.txt")
    git("commit", "-q", "-m", "initial commit")

    agent = _Agent(monkeypatch, project)
    status = agent.call("git_status")
    assert status["ok"] is True and status["clean"] is True

    log = agent.call("git_log", limit=5)
    assert log["ok"] is True and log["count"] == 1
    assert log["commits"][0]["subject"] == "initial commit"

    shown = agent.call("git_show", ref="HEAD")
    assert shown["ok"] is True and "initial commit" in shown["output"]

    _write(project / "hello.txt", "hello\nworld\n")
    status = agent.call("git_status")
    assert status["clean"] is False
    assert any(c["path"] == "hello.txt" for c in status["changes"])

    diff = agent.call("git_diff")
    assert diff["ok"] is True and "+world" in diff["diff"]


def test_registry_exposes_all_extended_tools():
    registry = registry_mod.get_tool_registry()
    names = {tool.name for tool in registry.all()}
    expected = {
        "read_file_lines", "make_dir", "copy_path", "get_file_info", "diff_files",
        "replace_in_files", "find_files", "search_code", "get_project_tree",
        "analyze_project", "get_environment_info", "list_symbols", "find_symbol",
        "check_syntax", "run_tests", "git_status", "git_diff", "git_log", "git_show",
    }
    assert expected <= names
    schema = registry.to_openai_schema()
    assert len(schema) == len(registry.all())
    for item in schema:
        fn = item["function"]
        assert fn["name"] and fn["description"]
        assert isinstance(fn["parameters"], dict)
        json.dumps(item)  # schema must be JSON serialisable


def test_move_into_existing_folder_reports_real_destination(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    _write(project / "a.txt", "hello")
    (project / "dest").mkdir()
    agent = _Agent(monkeypatch, project)

    res = agent.call("move_path", src="a.txt", dst="dest")
    assert res["ok"] is True, res
    assert Path(res["dst"]).resolve() == (project / "dest" / "a.txt").resolve()
    assert (project / "dest" / "a.txt").read_text(encoding="utf-8") == "hello"
    assert not (project / "a.txt").exists()


def test_replace_in_files_literal_backslashes_and_invalid_regex_template(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    _write(project / "win.txt", "path=C:\\old\\file\n")
    _write(project / "note.txt", "value=abc\n")
    agent = _Agent(monkeypatch, project)

    res = agent.call(
        "replace_in_files",
        pattern="\\old\\",
        replacement="\\new\\",
        glob="win.txt",
        regex=False,
    )
    assert res["ok"] is True, res
    assert (project / "win.txt").read_text(encoding="utf-8") == "path=C:\\new\\file\n"

    # A literal backslash-digit replacement must not be read as a backreference.
    res = agent.call(
        "replace_in_files",
        pattern="C:",
        replacement="C:\\1",
        glob="win.txt",
        regex=False,
    )
    assert res["ok"] is True, res
    assert (project / "win.txt").read_text(encoding="utf-8") == "path=C:\\1\\new\\file\n"

    # Invalid regex replacement template is rejected before writing anything.
    before = (project / "note.txt").read_text(encoding="utf-8")
    bad = agent.call(
        "replace_in_files",
        pattern="value=([a-z]+)",
        replacement="\\9",
        regex=True,
        glob="note.txt",
    )
    assert bad["ok"] is False
    assert (project / "note.txt").read_text(encoding="utf-8") == before
