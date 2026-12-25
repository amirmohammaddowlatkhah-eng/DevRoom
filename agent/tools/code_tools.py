"""
Code analysis and debug tools.
- analyze_code: returns basic structure of a Python file
- debug_run: executes a Python file and captures the traceback
"""
from __future__ import annotations

import ast
import logging
import subprocess
from pathlib import Path

from agent.tools.registry import Tool, ToolRegistry
from app.python_runtime import get_python_executable

logger = logging.getLogger(__name__)

MAX_OUTPUT = 5000


def _tool_analyze_code(path: str) -> dict:
    try:
        source = Path(path).read_text(encoding="utf-8")
        tree = ast.parse(source)
    except SyntaxError as exc:
        return {"ok": False, "error": f"Syntax error: {exc}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}

    classes = []
    functions = []
    imports = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            classes.append(node.name)
        elif isinstance(node, ast.FunctionDef):
            functions.append(node.name)
        elif isinstance(node, ast.Import):
            for n in node.names:
                imports.append(n.name)
        elif isinstance(node, ast.ImportFrom):
            imports.append(f"{node.module}.{node.names[0].name}" if node.module else node.names[0].name)

    return {
        "ok": True,
        "classes": classes,
        "functions": functions,
        "imports": imports,
        "lines": len(source.splitlines()),
    }


def _tool_debug_run(path: str, timeout: int = 30) -> dict:
    try:
        result = subprocess.run(
            [get_python_executable(), path],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return {
            "ok": result.returncode == 0,
            "exit_code": result.returncode,
            "stdout": (result.stdout or "")[-MAX_OUTPUT:],
            "stderr": (result.stderr or "")[-MAX_OUTPUT:],
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"Timed out after {timeout}s"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def register_all(registry: ToolRegistry) -> None:
    registry.register(Tool(
        name="analyze_code",
        description="Analyze a Python file: list classes, functions, imports.",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        run=_tool_analyze_code,
    ))

    registry.register(Tool(
        name="debug_run",
        description="Run a Python file and return its stdout/stderr (useful for debugging).",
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