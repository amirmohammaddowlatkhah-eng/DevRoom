"""
File-related tools for the agent.
All file-modifying tools require confirmation.
"""
from __future__ import annotations

import logging
from pathlib import Path

from agent.tools.registry import Tool, ToolRegistry
from core.file_ops import (
    create_file as _create_file,
    delete_file as _delete_file,
    list_dir as _list_dir,
    move_path as _move_path,
    read_file as _read_file,
    write_file as _write_file,
)

logger = logging.getLogger(__name__)


# ── implementations ──────────────────────────────────────────────────────
def _tool_create_file(path: str, content: str) -> dict:
    try:
        _create_file(Path(path), content, overwrite=False)
        return {"ok": True, "message": f"Created {path}"}
    except FileExistsError:
        return {"ok": False, "error": f"File already exists: {path}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def _tool_read_file(path: str) -> dict:
    try:
        return {"ok": True, "content": _read_file(Path(path))}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def _tool_apply_edit(path: str, old: str, new: str) -> dict:
    try:
        p = Path(path)
        current = _read_file(p)
        if old not in current:
            return {"ok": False, "error": "Old text not found in file."}
        _write_file(p, current.replace(old, new, 1))
        return {"ok": True, "message": f"Edited {path}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def _tool_list_dir(path: str) -> dict:
    try:
        return {"ok": True, "entries": _list_dir(Path(path))}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def _tool_delete_file(path: str) -> dict:
    try:
        _delete_file(Path(path))
        return {"ok": True, "message": f"Deleted {path}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def _tool_move_path(src: str, dst: str) -> dict:
    try:
        _move_path(Path(src), Path(dst))
        return {"ok": True, "message": f"Moved {src} → {dst}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


# ── registration ─────────────────────────────────────────────────────────
def register_all(registry: ToolRegistry) -> None:
    registry.register(Tool(
        name="create_file",
        description="Create a new file with the given content. Fails if it already exists.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute file path"},
                "content": {"type": "string", "description": "File content"},
            },
            "required": ["path", "content"],
        },
        run=_tool_create_file,
        requires_confirmation=True,
    ))

    registry.register(Tool(
        name="read_file",
        description="Read the contents of a file.",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        run=_tool_read_file,
    ))

    registry.register(Tool(
        name="apply_edit",
        description="Replace the first occurrence of `old` with `new` in a file.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old": {"type": "string"},
                "new": {"type": "string"},
            },
            "required": ["path", "old", "new"],
        },
        run=_tool_apply_edit,
        requires_confirmation=True,
    ))

    registry.register(Tool(
        name="list_dir",
        description="List entries in a directory.",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        run=_tool_list_dir,
    ))

    registry.register(Tool(
        name="delete_file",
        description="Delete a file (backed up automatically).",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        run=_tool_delete_file,
        requires_confirmation=True,
    ))

    registry.register(Tool(
        name="move_path",
        description="Move a file or directory.",
        parameters={
            "type": "object",
            "properties": {
                "src": {"type": "string"},
                "dst": {"type": "string"},
            },
            "required": ["src", "dst"],
        },
        run=_tool_move_path,
        requires_confirmation=True,
    ))