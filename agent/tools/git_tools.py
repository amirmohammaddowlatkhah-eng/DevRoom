"""
Git inspection tools for the agent.

Commands run with ``cwd`` set to the active project root and with path
arguments restricted to the project root (``git ... -- .`` or a safe relative
path).  The tools are read-oriented (status / diff / log / show); for staging
or committing use ``run_command`` with git inside the project root.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
from pathlib import Path

from agent.tools.registry import Tool, ToolRegistry
from agent.tools.scope import (
    ProjectScopeError,
    relative_project_path,
    require_project_root,
    resolve_project_path,
)

logger = logging.getLogger(__name__)

MAX_OUTPUT = 12_000
DEFAULT_TIMEOUT = 30


def _err(exc: Exception) -> dict:
    data = {"ok": False, "error": str(exc)}
    code = getattr(exc, "code", None)
    if code:
        data["code"] = code
    return data


def _clip(text: str, limit: int = MAX_OUTPUT) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    head = limit // 4
    tail = limit - head
    return text[:head] + "\n... [output truncated] ...\n" + text[-tail:]


def _safe_rel(path: str, *, must_exist: bool = False) -> str:
    if not (path or "").strip():
        return "."
    rel = relative_project_path(path)
    _ = must_exist  # resolution already validates containment
    return rel or "."


def _run_git(args: list[str], timeout: int = DEFAULT_TIMEOUT) -> dict:
    root = require_project_root()
    exe = shutil.which("git")
    if not exe:
        return {"ok": False, "error": "git executable was not found on PATH."}
    try:
        t = max(1, min(int(timeout or DEFAULT_TIMEOUT), 120))
    except (TypeError, ValueError):
        t = DEFAULT_TIMEOUT
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        proc = subprocess.run(
            [exe, *args],
            cwd=str(root),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=t,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"git {' '.join(args[:2])} timed out after {t}s"}
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": proc.stdout or "",
        "stderr": proc.stderr or "",
        "root": str(root),
    }


def _ensure_repo() -> tuple[bool, dict]:
    res = _run_git(["rev-parse", "--is-inside-work-tree"])
    if not res.get("ok") or res.get("stdout", "").strip().lower() != "true":
        err = (res.get("stderr") or res.get("error") or "Not a git repository").strip()
        return False, {"ok": False, "error": f"Not a git repository (or git failed): {err}"}
    return True, res


def _tool_git_status() -> dict:
    try:
        ok, base = _ensure_repo()
        if not ok:
            return base
        res = _run_git(["status", "--porcelain=v1", "-b", "--", "."])
        if not res.get("ok"):
            return {"ok": False, "error": (res.get("stderr") or "git status failed").strip()}
        branch = ""
        changes: list[dict] = []
        for line in (res.get("stdout") or "").splitlines():
            if line.startswith("## "):
                branch = line[3:].strip()
                continue
            if not line.strip():
                continue
            code = line[:2].strip()
            path = line[3:].strip()
            changes.append({"status": code, "path": path})
        return {
            "ok": True,
            "root": str(require_project_root()),
            "branch": branch,
            "clean": not changes,
            "changes": changes,
            "raw": _clip(res.get("stdout") or ""),
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_git_diff(path: str = "", staged: bool = False, stat_only: bool = False) -> dict:
    try:
        rel = _safe_rel(path)
        ok, base = _ensure_repo()
        if not ok:
            return base
        args = ["diff"]
        if staged:
            args.append("--cached")
        if stat_only:
            args.append("--stat")
        args.extend(["--", rel])
        res = _run_git(args)
        if not res.get("ok"):
            return {"ok": False, "error": (res.get("stderr") or "git diff failed").strip()}
        output = res.get("stdout") or ""
        return {
            "ok": True,
            "path": rel,
            "staged": bool(staged),
            "stat_only": bool(stat_only),
            "empty": not output.strip(),
            "diff": _clip(output),
            "truncated": len(output) > MAX_OUTPUT,
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_git_log(limit: int = 10, path: str = "") -> dict:
    try:
        rel = _safe_rel(path)
        ok, base = _ensure_repo()
        if not ok:
            return base
        try:
            n = max(1, min(int(limit), 100))
        except (TypeError, ValueError):
            n = 10
        res = _run_git([
            "log",
            f"-n{n}",
            "--date=iso",
            "--pretty=format:%h%x1f%an%x1f%ad%x1f%s",
            "--",
            rel,
        ])
        if not res.get("ok"):
            err = (res.get("stderr") or "git log failed").strip()
            if "does not have any commits" in err:
                return {"ok": True, "commits": [], "count": 0, "message": "Repository has no commits yet."}
            return {"ok": False, "error": err}
        commits: list[dict] = []
        for line in (res.get("stdout") or "").splitlines():
            parts = line.split("\x1f")
            if len(parts) == 4:
                commits.append({
                    "hash": parts[0],
                    "author": parts[1],
                    "date": parts[2],
                    "subject": parts[3],
                })
        return {"ok": True, "path": rel, "count": len(commits), "commits": commits}
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_git_show(ref: str = "HEAD", path: str = "") -> dict:
    try:
        rel = _safe_rel(path)
        ok, base = _ensure_repo()
        if not ok:
            return base
        rev = (ref or "HEAD").strip()
        if not rev or rev.startswith("-") or any(ch in rev for ch in "\r\n\x00"):
            return {"ok": False, "error": "Invalid git ref."}
        res = _run_git(["show", "--stat", "--patch", rev, "--", rel])
        if not res.get("ok"):
            return {"ok": False, "error": (res.get("stderr") or "git show failed").strip()}
        output = res.get("stdout") or ""
        return {
            "ok": True,
            "ref": rev,
            "path": rel,
            "output": _clip(output),
            "truncated": len(output) > MAX_OUTPUT,
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def register_all(registry: ToolRegistry) -> None:
    registry.register(Tool(
        name="git_status",
        description=(
            "Show the branch and working-tree changes (porcelain status) of the "
            "project's git repository."
        ),
        parameters={"type": "object", "properties": {}},
        run=_tool_git_status,
    ))

    registry.register(Tool(
        name="git_diff",
        description=(
            "Show the unified diff of uncommitted changes (or staged changes with "
            "staged=true) in the project, optionally limited to one file and/or "
            "summary stats only."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "default": "", "description": "Optional file path inside the project root"},
                "staged": {"type": "boolean", "default": False},
                "stat_only": {"type": "boolean", "default": False},
            },
        },
        run=_tool_git_diff,
    ))

    registry.register(Tool(
        name="git_log",
        description="Show recent commits (hash, author, date, subject) for the project.",
        parameters={
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 10},
                "path": {"type": "string", "default": ""},
            },
        },
        run=_tool_git_log,
    ))

    registry.register(Tool(
        name="git_show",
        description="Show a commit (or ref) with its stat and patch for the project.",
        parameters={
            "type": "object",
            "properties": {
                "ref": {"type": "string", "default": "HEAD"},
                "path": {"type": "string", "default": ""},
            },
        },
        run=_tool_git_show,
    ))
