"""
Code analysis, symbol navigation and Python execution/test tools for the agent.

Every path and command runs inside the active project root (see
``agent.tools.scope``).
"""
from __future__ import annotations

import ast
import importlib.util
import logging
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Optional

from agent.tools.registry import Tool, ToolRegistry
from agent.tools.scope import (
    iter_project_files,
    relative_project_path,
    require_project_root,
    resolve_project_path,
)
from app.python_runtime import get_python_executable

logger = logging.getLogger(__name__)

MAX_OUTPUT = 5000
MAX_TEST_OUTPUT = 12_000


def _err(exc: Exception) -> dict:
    data = {"ok": False, "error": str(exc)}
    code = getattr(exc, "code", None)
    if code:
        data["code"] = code
    return data


def _clip_tail(text: str, limit: int = MAX_OUTPUT) -> str:
    text = text or ""
    return text if len(text) <= limit else text[-limit:]


def _tool_analyze_code(path: str) -> dict:
    try:
        p = resolve_project_path(path, must_exist=True)
        if p.is_dir():
            return {"ok": False, "error": f"Path is a directory: {p}"}
        source = p.read_text(encoding="utf-8")
        tree = ast.parse(source)
    except SyntaxError as exc:
        return {"ok": False, "error": f"Syntax error: {exc}"}
    except Exception as exc:  # noqa: BLE001
        return _err(exc)

    classes = []
    functions = []
    imports = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            classes.append(node.name)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.append(node.name)
        elif isinstance(node, ast.Import):
            for n in node.names:
                imports.append(n.name)
        elif isinstance(node, ast.ImportFrom):
            imports.append(f"{node.module}.{node.names[0].name}" if node.module else node.names[0].name)

    return {
        "ok": True,
        "path": str(p),
        "relative_path": relative_project_path(p),
        "classes": classes,
        "functions": functions,
        "imports": imports,
        "lines": len(source.splitlines()),
    }


def _tool_list_symbols(path: str) -> dict:
    """Return Python classes/functions/methods with line numbers."""
    try:
        p = resolve_project_path(path, must_exist=True)
        if p.is_dir():
            return {"ok": False, "error": f"Path is a directory: {p}"}
        source = p.read_text(encoding="utf-8")
        tree = ast.parse(source)
    except SyntaxError as exc:
        return {"ok": False, "error": f"Syntax error: {exc}"}
    except Exception as exc:  # noqa: BLE001
        return _err(exc)

    symbols: list[dict] = []

    def visit(node: ast.AST, parent: str = "") -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                symbols.append({
                    "kind": "class",
                    "name": child.name,
                    "line": child.lineno,
                    "end_line": getattr(child, "end_lineno", child.lineno),
                    "parent": parent,
                })
                visit(child, child.name)
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                kind = "method" if isinstance(node, ast.ClassDef) else "function"
                symbols.append({
                    "kind": kind,
                    "name": child.name,
                    "line": child.lineno,
                    "end_line": getattr(child, "end_lineno", child.lineno),
                    "parent": parent,
                })
                visit(child, child.name)
            else:
                visit(child, parent)

    visit(tree)
    symbols.sort(key=lambda s: s["line"])
    return {
        "ok": True,
        "path": str(p),
        "relative_path": relative_project_path(p),
        "count": len(symbols),
        "symbols": symbols,
    }


def _tool_find_symbol(name: str, include_references: bool = True, max_results: int = 100) -> dict:
    """Find Python definitions and (optionally) references to a symbol by name."""
    try:
        root = require_project_root()
        symbol = (name or "").strip()
        if not symbol or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", symbol):
            return {"ok": False, "error": "`name` must be a valid Python identifier."}
        try:
            limit = max(1, min(int(max_results), 500))
        except (TypeError, ValueError):
            limit = 100
        word_re = re.compile(rf"\b{re.escape(symbol)}\b")
        definitions: list[dict] = []
        references: list[dict] = []
        for p in iter_project_files("*.py", max_files=2000, root=root):
            try:
                source = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            rel = relative_project_path(p, root=root)
            try:
                tree = ast.parse(source)
                for node in ast.walk(tree):
                    if isinstance(node, ast.ClassDef) and node.name == symbol:
                        definitions.append({
                            "kind": "class", "name": symbol,
                            "file": rel, "line": node.lineno,
                        })
                    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == symbol:
                        definitions.append({
                            "kind": "function", "name": symbol,
                            "file": rel, "line": node.lineno,
                        })
            except SyntaxError:
                pass
            if include_references:
                for idx, line in enumerate(source.splitlines(), 1):
                    if len(references) >= _safe_limit(max_results):
                        break
                    if word_re.search(line):
                        references.append({"file": rel, "line": idx, "text": line.strip()[:300]})
        return {
            "ok": True,
            "name": symbol,
            "definitions": definitions[:_safe_limit(max_results)],
            "references": references[:_safe_limit(max_results)],
            "reference_count": len(references),
            "truncated": len(references) >= _safe_limit(max_results),
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _safe_limit(value, default: int = 100) -> int:
    try:
        return max(1, min(int(value), 500))
    except (TypeError, ValueError):
        return default


def _tool_check_syntax(path: str = "") -> dict:
    """Parse Python files inside the project and report syntax errors."""
    try:
        root = require_project_root()
        files: list[Path] = []
        rels: dict[Path, str] = {}
        raw = (path or "").strip()
        if raw:
            target = resolve_project_path(raw, must_exist=True)
            if target.is_file():
                files = [target]
                rels[target] = relative_project_path(target, root=root)
            else:
                for p in iter_project_files("*.py", max_files=5000, root=root):
                    try:
                        p.relative_to(target)
                    except ValueError:
                        continue
                    files.append(p)
                    rels[p] = relative_project_path(p, root=root)
                    if len(files) >= 500:
                        break
        else:
            for p in iter_project_files("*.py", max_files=500, root=root):
                files.append(p)
                rels[p] = relative_project_path(p, root=root)
        errors: list[dict] = []
        for p in files:
            try:
                ast.parse(p.read_text(encoding="utf-8"))
            except SyntaxError as exc:
                errors.append({
                    "file": rels.get(p, relative_project_path(p, root=root)),
                    "line": exc.lineno,
                    "offset": exc.offset,
                    "message": exc.msg,
                })
            except (OSError, UnicodeDecodeError) as exc:
                errors.append({
                    "file": rels.get(p, relative_project_path(p, root=root)),
                    "line": None,
                    "offset": None,
                    "message": str(exc),
                })
        return {
            "ok": not errors,
            "files_checked": len(files),
            "error_count": len(errors),
            "errors": errors[:100],
            "root": str(root),
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_debug_run(path: str, timeout: int = 30) -> dict:
    try:
        root = require_project_root()
        p = resolve_project_path(path, must_exist=True)
        if p.is_dir():
            return {"ok": False, "error": f"Path is a directory: {p}"}
        try:
            t = max(1, min(int(timeout or 30), 300))
        except (TypeError, ValueError):
            t = 30
        env = os.environ.copy()
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("PYTHONUTF8", "1")
        env["DEVROOM_PROJECT_ROOT"] = str(root)
        result = subprocess.run(
            [get_python_executable(), str(p)],
            cwd=str(root),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=t,
            env=env,
        )
        return {
            "ok": result.returncode == 0,
            "exit_code": result.returncode,
            "path": str(p),
            "relative_path": relative_project_path(p),
            "stdout": _clip_tail(result.stdout or ""),
            "stderr": _clip_tail(result.stderr or ""),
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"Timed out after {timeout}s"}
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_run_tests(target: str = "", timeout: int = 180, extra_args: str = "") -> dict:
    """Run pytest (or unittest discover as fallback) inside the project root."""
    try:
        root = require_project_root()
        try:
            t = max(5, min(int(timeout or 180), 600))
        except (TypeError, ValueError):
            t = 180
        extra: list[str] = []
        if (extra_args or "").strip():
            try:
                extra = shlex.split(extra_args)
            except ValueError as exc:
                return {"ok": False, "error": f"Invalid extra_args: {exc}"}
        runner = "pytest" if importlib.util.find_spec("pytest") is not None else "unittest"
        if runner == "pytest":
            cmd = [get_python_executable(), "-m", "pytest", "-q"]
            if (target or "").strip():
                rel = relative_project_path(target)
                cmd.append(rel or ".")
            cmd.extend(extra)
        else:
            cmd = [get_python_executable(), "-m", "unittest", "discover", "-v"]
            if (target or "").strip():
                rel = relative_project_path(target)
                cmd.extend(["-s", rel or "."])
            cmd.extend(extra)
        env = os.environ.copy()
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("PYTHONUTF8", "1")
        env["DEVROOM_PROJECT_ROOT"] = str(root)
        proc = subprocess.run(
            cmd,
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
        return {
            "ok": proc.returncode == 0,
            "runner": runner,
            "exit_code": proc.returncode,
            "command": cmd,
            "cwd": str(root),
            "stdout": _clip_tail(proc.stdout or "", MAX_TEST_OUTPUT),
            "stderr": _clip_tail(proc.stderr or "", MAX_TEST_OUTPUT),
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"Tests timed out after {timeout}s"}
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def register_all(registry: ToolRegistry) -> None:
    registry.register(Tool(
        name="analyze_code",
        description="Analyze a Python file: list classes, functions, imports and line count.",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        run=_tool_analyze_code,
    ))

    registry.register(Tool(
        name="list_symbols",
        description=(
            "List Python classes, functions and methods with their 1-based line "
            "numbers and parent scope (file outline)."
        ),
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        run=_tool_list_symbols,
    ))

    registry.register(Tool(
        name="find_symbol",
        description=(
            "Find definitions and references of a Python symbol name across the "
            "project (classes/functions with line numbers plus matching lines)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "include_references": {"type": "boolean", "default": True},
                "max_results": {"type": "integer", "default": 100},
            },
            "required": ["name"],
        },
        run=_tool_find_symbol,
    ))

    registry.register(Tool(
        name="check_syntax",
        description=(
            "Check Python files in the project for syntax errors using the ast "
            "module. Pass a file or directory path to limit the check, or leave "
            "empty to check all .py files in the project root."
        ),
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string", "default": ""}},
        },
        run=_tool_check_syntax,
    ))

    registry.register(Tool(
        name="debug_run",
        description="Run a Python file inside the project root and return stdout/stderr (useful for debugging).",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "timeout": {"type": "integer", "default": 30},
            },
            "required": ["path"],
        },
        run=_tool_debug_run,
        requires_confirmation=True,
    ))

    registry.register(Tool(
        name="run_tests",
        description=(
            "Run the project's test suite with pytest (falls back to unittest "
            "discover) in the project root. Optionally pass a test file/folder "
            "target and extra CLI arguments; returns exit code and output."
        ),
        parameters={
            "type": "object",
            "properties": {
                "target": {"type": "string", "default": ""},
                "timeout": {"type": "integer", "default": 180},
                "extra_args": {"type": "string", "default": ""},
            },
        },
        run=_tool_run_tests,
        requires_confirmation=True,
    ))
