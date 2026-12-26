"""
Project-wide search, navigation and inspection tools for the agent.

All tools operate strictly inside the active project root (resolved by
``agent.tools.scope``), skip noise folders such as ``.git``/``__pycache__``
and never follow symlinks outside the root.
"""
from __future__ import annotations

import fnmatch
import os
import platform
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

from agent.tools.registry import Tool, ToolRegistry
from agent.tools.scope import (
    IGNORED_DIRS,
    ProjectScopeError,
    get_project_root_info,
    iter_project_files,
    relative_project_path,
    require_project_root,
    resolve_project_path,
)

MAX_SEARCH_FILE_BYTES = 2 * 1024 * 1024


def _err(exc: Exception) -> dict:
    data = {"ok": False, "error": str(exc)}
    code = getattr(exc, "code", None)
    if code:
        data["code"] = code
    return data


def _clip(text: str, limit: int) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return text[:limit] + "\n... [truncated] ..."


def _tool_find_files(pattern: str = "*", max_results: int = 200, include_hidden: bool = False) -> dict:
    try:
        root = require_project_root()
        try:
            limit = max(1, min(int(max_results), 2000))
        except (TypeError, ValueError):
            limit = 200
        matches: list[str] = []
        truncated = False
        for p in iter_project_files(
            pattern or "*", include_hidden=bool(include_hidden), max_files=limit + 1, root=root
        ):
            if len(matches) >= limit:
                truncated = True
                break
            matches.append(relative_project_path(p, root=root))
        return {
            "ok": True,
            "pattern": pattern or "*",
            "root": str(root),
            "count": len(matches),
            "files": matches,
            "truncated": truncated,
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_search_code(
    query: str,
    regex: bool = False,
    case_sensitive: bool = False,
    glob: str = "*",
    context_lines: int = 0,
    max_results: int = 100,
) -> dict:
    try:
        root = require_project_root()
        if not (query or "").strip():
            return {"ok": False, "error": "`query` must not be empty."}
        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            rx = re.compile(query if regex else re.escape(query), flags)
        except re.error as exc:
            return {"ok": False, "error": f"Invalid regex: {exc}"}
        try:
            limit = max(1, min(int(max_results), 500))
        except (TypeError, ValueError):
            limit = 100
        try:
            ctx = max(0, min(int(context_lines), 5))
        except (TypeError, ValueError):
            ctx = 0

        matches: list[dict] = []
        files_scanned = 0
        truncated = False
        for p in iter_project_files(glob or "*", max_files=5000, root=root):
            try:
                st = p.stat()
                if st.st_size > MAX_SEARCH_FILE_BYTES:
                    continue
                raw = p.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw[:4096]:
                continue
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = raw.decode("utf-8", errors="replace")
            files_scanned += 1
            lines = text.splitlines()
            rel = relative_project_path(p, root=root)
            for idx, line in enumerate(lines):
                if not rx.search(line):
                    continue
                item = {
                    "file": rel,
                    "line": idx + 1,
                    "text": line.strip()[:400],
                }
                if ctx:
                    item["before"] = [ln.rstrip() for ln in lines[max(0, idx - ctx):idx]]
                    item["after"] = [ln.rstrip() for ln in lines[idx + 1: idx + 1 + ctx]]
                matches.append(item)
                if len(matches) >= limit:
                    truncated = True
                    break
            if truncated:
                break
        return {
            "ok": True,
            "query": query,
            "root": str(root),
            "count": len(matches),
            "files_scanned": files_scanned,
            "matches": matches,
            "truncated": truncated,
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_get_project_tree(
    depth: int = 3,
    max_entries: int = 500,
    include_hidden: bool = False,
) -> dict:
    try:
        root = require_project_root()
        try:
            max_depth = max(0, min(int(depth), 12))
        except (TypeError, ValueError):
            max_depth = 3
        try:
            limit = max(1, min(int(max_entries), 5000))
        except (TypeError, ValueError):
            limit = 500
        lines: list[str] = [root.name + "/"]
        count = 0
        truncated = False

        def walk(directory: Path, rel_prefix: str, level: int) -> None:
            nonlocal count, truncated
            if level > max_depth or truncated:
                return
            try:
                entries = sorted(directory.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
            except OSError:
                return
            for entry in entries:
                if count >= limit:
                    truncated = True
                    return
                name = entry.name
                if not include_hidden and name.startswith("."):
                    continue
                try:
                    if entry.is_symlink():
                        continue
                    resolved = entry.resolve()
                    resolved.relative_to(root)
                except (OSError, ValueError):
                    continue
                if entry.is_dir():
                    if name in IGNORED_DIRS:
                        continue
                    rel = f"{rel_prefix}{name}/"
                    lines.append(rel)
                    count += 1
                    if level < max_depth:
                        walk(entry, rel, level + 1)
                elif entry.is_file():
                    lines.append(f"{rel_prefix}{name}")
                    count += 1

        walk(root, "", 1)
        if truncated:
            lines.append(f"... [truncated after {limit} entries]")
        return {
            "ok": True,
            "root": str(root),
            "depth": max_depth,
            "entries": count,
            "truncated": truncated,
            "tree": "\n".join(lines),
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_analyze_project() -> dict:
    try:
        root = require_project_root()
        files = list(iter_project_files("*", max_files=5000, root=root))
        by_ext: Counter[str] = Counter()
        total_lines = 0
        text_files = 0
        todo_count = 0
        test_files = 0
        entry_points: list[str] = []
        largest: list[dict] = []
        entry_names = {
            "main.py", "app.py", "manage.py", "__main__.py", "index.js",
            "index.ts", "server.js", "server.py", "cli.py", "run.py",
        }
        for p in files:
            ext = p.suffix.lower() or "(no extension)"
            by_ext[ext] += 1
            rel = relative_project_path(p, root=root)
            if p.name in entry_names:
                entry_points.append(rel)
            rel_parts = rel.split("/")
            if p.name.startswith("test_") or p.name.endswith("_test.py") or "tests" in rel_parts:
                test_files += 1
            try:
                st = p.stat()
            except OSError:
                continue
            largest.append({"path": rel, "size": st.st_size})
            if st.st_size > MAX_SEARCH_FILE_BYTES:
                continue
            try:
                raw = p.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw[:4096]:
                continue
            text = raw.decode("utf-8", errors="replace")
            text_files += 1
            total_lines += len(text.splitlines())
            todo_count += len(re.findall(r"\b(?:TODO|FIXME|HACK|XXX)\b", text))
        largest.sort(key=lambda item: item["size"], reverse=True)
        return {
            "ok": True,
            "root": str(root),
            "project_name": root.name,
            "file_count": len(files),
            "text_files": text_files,
            "total_lines": total_lines,
            "languages": dict(by_ext.most_common()),
            "python_files": by_ext.get(".py", 0),
            "test_files": test_files,
            "todo_count": todo_count,
            "entry_points": sorted(entry_points),
            "largest_files": largest[:10],
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_get_environment_info() -> dict:
    try:
        root = require_project_root()
        info = get_project_root_info()
        return {
            "ok": True,
            "project_root": str(root),
            "project_source": info.get("source", ""),
            "project_name": root.name,
            "os": platform.system(),
            "os_release": platform.release(),
            "platform": platform.platform(),
            "python_version": platform.python_version(),
            "python_executable": sys.executable,
            "cwd": str(root),
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def register_all(registry: ToolRegistry) -> None:
    registry.register(Tool(
        name="find_files",
        description=(
            "Find files inside the project root by glob pattern (for example "
            "'*.py', '**/*.json', 'src/**/test*'). Skips noise folders such as "
            ".git, __pycache__, node_modules and virtualenvs. Returns relative paths."
        ),
        parameters={
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "default": "*"},
                "max_results": {"type": "integer", "default": 200},
                "include_hidden": {"type": "boolean", "default": False},
            },
        },
        run=_tool_find_files,
    ))

    registry.register(Tool(
        name="search_code",
        description=(
            "Search text files in the project root for a string or regular "
            "expression and return matching files, 1-based line numbers, line "
            "text and optional context lines. Supports a glob filter such as '*.py'."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Text or regex to search for"},
                "regex": {"type": "boolean", "default": False},
                "case_sensitive": {"type": "boolean", "default": False},
                "glob": {"type": "string", "default": "*"},
                "context_lines": {"type": "integer", "default": 0},
                "max_results": {"type": "integer", "default": 100},
            },
            "required": ["query"],
        },
        run=_tool_search_code,
    ))

    registry.register(Tool(
        name="get_project_tree",
        description=(
            "Show a compact directory tree of the project root down to a given "
            "depth, skipping ignored/noise folders. Useful for an overview before "
            "reading files."
        ),
        parameters={
            "type": "object",
            "properties": {
                "depth": {"type": "integer", "default": 3},
                "max_entries": {"type": "integer", "default": 500},
                "include_hidden": {"type": "boolean", "default": False},
            },
        },
        run=_tool_get_project_tree,
    ))

    registry.register(Tool(
        name="analyze_project",
        description=(
            "Summarize the project: file counts per language, total lines, "
            "Python/test file counts, entry points, TODO/FIXME count and largest files."
        ),
        parameters={"type": "object", "properties": {}},
        run=_tool_analyze_project,
    ))

    registry.register(Tool(
        name="get_environment_info",
        description=(
            "Return the active project root/source, OS details, Python version "
            "and executable for the current workspace."
        ),
        parameters={"type": "object", "properties": {}},
        run=_tool_get_environment_info,
    ))
