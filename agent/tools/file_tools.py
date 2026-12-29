"""
File-related tools for the agent.
Every path is resolved inside the active project root by ``agent.tools.scope``;
paths outside the root are rejected.  Every file-modifying tool creates a
backup through ``core.file_ops``.
"""
from __future__ import annotations

import difflib
import hashlib
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from agent.tools.registry import Tool, ToolRegistry
from agent.tools.scope import (
    NOT_FOUND_CODE,
    OUTSIDE_PROJECT_CODE,
    ProjectScopeError,
    iter_project_files,
    relative_project_path,
    require_project_root,
    resolve_project_path,
)
from core.file_ops import (
    copy_path as _copy_path,
    create_file as _create_file,
    delete_file as _delete_file,
    list_dir as _list_dir,
    move_path as _move_path,
    read_file as _read_file,
    write_file as _write_file,
)

logger = logging.getLogger(__name__)

_PREVIEW_CHARS = 2000
_MAX_TEXT_FILE_BYTES = 2 * 1024 * 1024
_DIFF_LIMIT = 12_000


def _err(exc: Exception) -> dict:
    data = {"ok": False, "error": str(exc)}
    code = getattr(exc, "code", None)
    if code:
        data["code"] = code
    return data


def _inside(path: str = "", *, must_exist: bool = False) -> Path:
    return resolve_project_path(path, must_exist=must_exist)


def _clip(text: str, limit: int = _PREVIEW_CHARS) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return text[:limit] + "\n... [truncated] ..."


# ── implementations ──────────────────────────────────────────────────────
def _tool_create_file(path: str, content: str, overwrite: bool = False) -> dict:
    try:
        p = resolve_project_path(path)
        if p.exists() and p.is_dir():
            return {"ok": False, "error": f"Path is a directory: {p}"}
        p.parent.mkdir(parents=True, exist_ok=True)
        _create_file(p, content, overwrite=bool(overwrite))
        return {
            "ok": True,
            "message": (
                f"Created {relative_project_path(p) or p}"
                if not overwrite
                else f"Overwrote {relative_project_path(p) or p}"
            ),
            "path": str(p),
            "relative_path": relative_project_path(p),
            "content": (content or "")[:_PREVIEW_CHARS],
            "lines": len((content or "").splitlines()),
        }
    except FileExistsError:
        return {
            "ok": False,
            "error": f"File already exists: {path} (pass overwrite=true to replace it)",
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_read_file(path: str) -> dict:
    try:
        p = resolve_project_path(path, must_exist=True)
        if p.is_dir():
            return {"ok": False, "error": f"Path is a directory: {p} (use list_dir)"}
        return {
            "ok": True,
            "path": str(p),
            "relative_path": relative_project_path(p),
            "content": _read_file(p),
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_read_file_lines(
    path: str,
    start_line: int = 1,
    end_line: Optional[int] = None,
    max_lines: int = 400,
) -> dict:
    """Read a 1-based inclusive line range from a text file."""
    try:
        p = resolve_project_path(path, must_exist=True)
        if p.is_dir():
            return {"ok": False, "error": f"Path is a directory: {p}"}
        current = _read_file(p)
        lines = current.splitlines()
        total = len(lines)
        try:
            start = int(start_line)
        except (TypeError, ValueError):
            return {"ok": False, "error": "start_line must be an integer."}
        if start < 1:
            return {"ok": False, "error": "start_line must be >= 1."}
        if total == 0:
            return {
                "ok": True, "path": str(p), "relative_path": relative_project_path(p),
                "start_line": 1, "end_line": 0, "total_lines": 0,
                "content": "", "truncated": False,
            }
        if start > total:
            return {
                "ok": False,
                "error": f"start_line={start} is beyond the end of the file ({total} lines).",
            }
        if end_line is None:
            try:
                cap = max(1, min(int(max_lines), 1000))
            except (TypeError, ValueError):
                cap = 400
            end = min(total, start + cap - 1)
        else:
            try:
                end = int(end_line)
            except (TypeError, ValueError):
                return {"ok": False, "error": "end_line must be an integer."}
            if end < start:
                return {"ok": False, "error": "end_line must be >= start_line."}
            end = min(end, total)
        selected = lines[start - 1:end]
        return {
            "ok": True,
            "path": str(p),
            "relative_path": relative_project_path(p),
            "start_line": start,
            "end_line": end,
            "total_lines": total,
            "content": "\n".join(selected),
            "truncated": end < total,
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_apply_edit(
    path: str,
    old: str,
    new: str,
    replace_all: bool = False,
    occurrence: int = 1,
) -> dict:
    """Replace an exact text snippet (only that part of the file is changed)."""
    try:
        p = resolve_project_path(path, must_exist=True)
        if p.is_dir():
            return {"ok": False, "error": f"Path is a directory: {p}"}
        if old == "":
            return {"ok": False, "error": "`old` must not be empty."}
        current = _read_file(p)
        count = current.count(old)
        if count == 0:
            return {
                "ok": False,
                "error": "Old text not found in file. Read the file again and copy the exact text.",
            }

        if replace_all:
            updated = current.replace(old, new)
            replacements = count
        else:
            try:
                occ = max(1, int(occurrence))
            except (TypeError, ValueError):
                occ = 1
            if occ > count:
                return {
                    "ok": False,
                    "error": f"Occurrence {occ} requested but the text only appears {count} time(s).",
                }
            start = -1
            for _ in range(occ):
                start = current.find(old, start + 1)
            updated = current[:start] + new + current[start + len(old):]
            replacements = 1

        _write_file(p, updated)
        rel = relative_project_path(p)
        return {
            "ok": True,
            "message": f"Edited {rel or p} — replaced {replacements} occurrence(s)",
            "path": str(p),
            "relative_path": rel,
            "replacements": replacements,
            "old": old[:_PREVIEW_CHARS],
            "new": new[:_PREVIEW_CHARS],
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_edit_file_lines(
    path: str,
    start_line: int,
    end_line: Optional[int] = None,
    new_content: str = "",
) -> dict:
    """Replace only a 1-based inclusive line range of an existing file.

    Setting ``start_line = end_line + 1`` inserts ``new_content`` between lines
    without removing anything. ``start_line = total_lines + 1`` appends.
    """
    try:
        p = resolve_project_path(path, must_exist=True)
        if p.is_dir():
            return {"ok": False, "error": f"Path is a directory: {p}"}
        current = _read_file(p)
        had_trailing_newline = current.endswith("\n")
        lines = current.splitlines()
        total = len(lines)

        try:
            start = int(start_line)
            end = start if end_line is None else int(end_line)
        except (TypeError, ValueError):
            return {"ok": False, "error": "start_line and end_line must be integers."}

        if start < 1 or start > total + 1:
            return {
                "ok": False,
                "error": f"start_line={start} is out of range (file has {total} lines).",
            }
        if end < start - 1 or end > total:
            return {
                "ok": False,
                "error": (
                    f"Invalid range {start}-{end} for a file with {total} lines "
                    "(use end_line = start_line - 1 to insert without deleting)."
                ),
            }

        replacement_lines = (new_content or "").splitlines()
        old_lines = lines[start - 1:end]
        new_lines = lines[: start - 1] + replacement_lines + lines[end:]
        updated = "\n".join(new_lines)
        if had_trailing_newline and updated:
            updated += "\n"

        _write_file(p, updated)
        removed = max(0, end - start + 1)
        rel = relative_project_path(p)
        return {
            "ok": True,
            "message": (
                f"Edited {rel or p}: lines {start}-{max(start, end)} replaced "
                f"({removed} line(s) → {len(replacement_lines)} line(s))"
            ),
            "path": str(p),
            "relative_path": rel,
            "start_line": start,
            "end_line": end,
            "removed_lines": removed,
            "inserted_lines": len(replacement_lines),
            "lines_before": total,
            "lines_after": len(new_lines),
            "old": "\n".join(old_lines)[:_PREVIEW_CHARS],
            "new": (new_content or "")[:_PREVIEW_CHARS],
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_list_dir(path: str = "") -> dict:
    try:
        p = resolve_project_path(path or ".", must_exist=True)
        if not p.is_dir():
            return {"ok": False, "error": f"Not a directory: {p}"}
        return {
            "ok": True,
            "path": str(p),
            "relative_path": relative_project_path(p),
            "entries": _list_dir(p),
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_delete_file(path: str) -> dict:
    try:
        p = resolve_project_path(path, must_exist=True)
        if p.is_dir():
            return {
                "ok": False,
                "error": f"Path is a directory: {p} (delete_file only removes files).",
            }
        _delete_file(p)
        return {"ok": True, "message": f"Deleted {relative_project_path(p) or p}", "path": str(p)}
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_move_path(src: str, dst: str) -> dict:
    try:
        s = resolve_project_path(src, must_exist=True)
        d = resolve_project_path(dst)
        if d.exists() and d.is_dir():
            # Moving into an existing folder puts the item inside it.
            d = d / s.name
        if s.resolve() == d.resolve():
            return {"ok": False, "error": "Source and destination are the same path."}
        if d == require_project_root():
            return {"ok": False, "error": "Destination cannot be the project root itself."}
        if d.exists():
            return {
                "ok": False,
                "error": f"Destination already exists: {d} (refusing to overwrite on move).",
            }
        if s.is_dir():
            try:
                d.relative_to(s)
                return {"ok": False, "error": "Cannot move a directory inside itself."}
            except ValueError:
                pass
        d.parent.mkdir(parents=True, exist_ok=True)
        _move_path(s, d)
        return {
            "ok": True,
            "message": f"Moved {relative_project_path(s) or s} → {relative_project_path(d) or d}",
            "src": str(s),
            "dst": str(d),
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_make_dir(path: str) -> dict:
    try:
        p = resolve_project_path(path)
        if p.exists() and not p.is_dir():
            return {"ok": False, "error": f"A file already exists at {p}"}
        p.mkdir(parents=True, exist_ok=True)
        rel = relative_project_path(p)
        return {"ok": True, "message": f"Created directory {rel or '.'}", "path": str(p)}
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_copy_path(src: str, dst: str, overwrite: bool = False) -> dict:
    try:
        s = resolve_project_path(src, must_exist=True)
        d = resolve_project_path(dst)
        if s.resolve() == d.resolve():
            return {"ok": False, "error": "Source and destination are the same path."}
        if d.exists() and not overwrite:
            return {"ok": False, "error": f"Destination already exists: {d} (pass overwrite=true)"}
        if s.is_dir():
            try:
                d.relative_to(s)
                return {"ok": False, "error": "Cannot copy a directory inside itself."}
            except ValueError:
                pass
            if d.exists() and not d.is_dir():
                return {"ok": False, "error": f"Destination is a file: {d}"}
            d.parent.mkdir(parents=True, exist_ok=True)
            _copy_path(s, d)
            kind = "directory"
        else:
            if d.exists() and d.is_dir():
                return {"ok": False, "error": f"Destination is a directory: {d}"}
            d.parent.mkdir(parents=True, exist_ok=True)
            _copy_path(s, d)
            kind = "file"
        return {
            "ok": True,
            "message": f"Copied {relative_project_path(s)} → {relative_project_path(d)}",
            "src": str(s),
            "dst": str(d),
            "kind": kind,
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_get_file_info(path: str) -> dict:
    try:
        p = resolve_project_path(path, must_exist=True)
        st = p.stat()
        info = {
            "ok": True,
            "path": str(p),
            "relative_path": relative_project_path(p),
            "name": p.name,
            "is_file": p.is_file(),
            "is_dir": p.is_dir(),
            "size": st.st_size,
            "modified": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
            "suffix": p.suffix,
        }
        if p.is_dir():
            try:
                info["entries"] = len(list(p.iterdir()))
            except OSError:
                info["entries"] = None
        else:
            digest = hashlib.sha256()
            with p.open("rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    digest.update(chunk)
            info["sha256"] = digest.hexdigest()
            if st.st_size <= 5 * 1024 * 1024:
                try:
                    raw = p.read_bytes()
                    if b"\x00" not in raw[:4096]:
                        info["lines"] = len(raw.decode("utf-8", errors="replace").splitlines())
                        info["is_text"] = True
                    else:
                        info["is_text"] = False
                except OSError:
                    pass
        return info
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_diff_files(path_a: str, path_b: str, context: int = 3) -> dict:
    try:
        a = resolve_project_path(path_a, must_exist=True)
        b = resolve_project_path(path_b, must_exist=True)
        if a.is_dir() or b.is_dir():
            return {"ok": False, "error": "diff_files only compares two files."}
        try:
            n = max(0, min(int(context), 10))
        except (TypeError, ValueError):
            n = 3
        text_a = _read_file(a)
        text_b = _read_file(b)
        rel_a = relative_project_path(a)
        rel_b = relative_project_path(b)
        gen = difflib.unified_diff(
            text_a.splitlines(keepends=True),
            text_b.splitlines(keepends=True),
            fromfile=rel_a or str(a),
            tofile=rel_b or str(b),
            n=n,
        )
        diff = "".join(gen)
        added = sum(1 for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++"))
        removed = sum(1 for line in diff.splitlines() if line.startswith("-") and not line.startswith("---"))
        return {
            "ok": True,
            "equal": diff == "",
            "files": [rel_a, rel_b],
            "lines_added": added,
            "lines_removed": removed,
            "diff": _clip(diff, _DIFF_LIMIT),
            "truncated": len(diff) > _DIFF_LIMIT,
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _tool_replace_in_files(
    pattern: str,
    replacement: str = "",
    regex: bool = False,
    glob: str = "*",
    case_sensitive: bool = True,
    max_files: int = 100,
    dry_run: bool = False,
) -> dict:
    """Bulk literal/regex replacement across text files inside the project."""
    try:
        root = require_project_root()
        if not pattern:
            return {"ok": False, "error": "`pattern` must not be empty."}
        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            rx = re.compile(pattern if regex else re.escape(pattern), flags)
        except re.error as exc:
            return {"ok": False, "error": f"Invalid regex: {exc}"}
        if regex:
            try:
                rx.sub(replacement, "")  # validate the template before touching files
            except re.error as exc:
                return {"ok": False, "error": f"Invalid replacement: {exc}"}
        try:
            limit = max(1, min(int(max_files), 1000))
        except (TypeError, ValueError):
            limit = 100
        changed: list[dict] = []
        total_replacements = 0
        scanned = 0
        for p in iter_project_files(glob, max_files=5000, root=root):
            try:
                size = p.stat().st_size
                if size > _MAX_TEXT_FILE_BYTES:
                    continue
                raw = p.read_bytes()
                if b"\x00" in raw[:4096]:
                    continue
                text = raw.decode("utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            scanned += 1
            if regex:
                updated, count = rx.subn(replacement, text)
            else:
                # Literal mode: backslashes in the replacement (e.g. C:\new) must stay literal.
                updated, count = rx.subn(lambda _match: replacement, text)
            if count == 0 or updated == text:
                continue
            rel = relative_project_path(p, root=root)
            changed.append({"path": rel, "replacements": count})
            total_replacements += count
            if not dry_run:
                # We decoded raw bytes (keeping CRLF); normalize before the
                # text-mode writer, otherwise Windows writes "\r\r\n".
                normalized = updated.replace("\r\n", "\n").replace("\r", "\n")
                _write_file(p, normalized)
            if len(changed) >= limit:
                break
        return {
            "ok": True,
            "dry_run": bool(dry_run),
            "files_scanned": scanned,
            "files_changed": len(changed),
            "replacements": total_replacements,
            "files": changed,
            "truncated": len(changed) >= limit,
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


# ── registration ─────────────────────────────────────────────────────────
def register_all(registry: ToolRegistry) -> None:
    registry.register(Tool(
        name="create_file",
        description=(
            "Create a new file inside the project root with the given content "
            "(creates parent folders). By default it fails if the file already "
            "exists; pass overwrite=true to replace it. Relative paths resolve "
            "against the project root."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path inside the project root (relative or absolute)"},
                "content": {"type": "string", "description": "File content"},
                "overwrite": {
                    "type": "boolean",
                    "description": "Overwrite the file if it already exists (default false).",
                    "default": False,
                },
            },
            "required": ["path", "content"],
        },
        run=_tool_create_file,
        requires_confirmation=True,
    ))

    registry.register(Tool(
        name="read_file",
        description="Read the full contents of a text file inside the project root.",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        run=_tool_read_file,
    ))

    registry.register(Tool(
        name="read_file_lines",
        description=(
            "Read a specific 1-based inclusive line range of a file inside the "
            "project root (use this for large files). Returns the range, total "
            "line count and truncation flag."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "start_line": {"type": "integer", "default": 1},
                "end_line": {"type": "integer", "description": "Inclusive end line (defaults to start+max_lines-1)"},
                "max_lines": {"type": "integer", "default": 400},
            },
            "required": ["path"],
        },
        run=_tool_read_file_lines,
    ))

    registry.register(Tool(
        name="apply_edit",
        description=(
            "Partially edit an existing file by replacing an exact snippet. "
            "Only the matched part is changed; the rest of the file stays untouched. "
            "Use replace_all=true to replace every occurrence, or occurrence=N for the Nth one."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old": {"type": "string", "description": "Exact existing text to replace"},
                "new": {"type": "string", "description": "Replacement text"},
                "replace_all": {"type": "boolean", "default": False},
                "occurrence": {"type": "integer", "default": 1},
            },
            "required": ["path", "old", "new"],
        },
        run=_tool_apply_edit,
        requires_confirmation=True,
    ))

    registry.register(Tool(
        name="edit_file_lines",
        description=(
            "Partially edit an existing file by replacing a 1-based inclusive line range "
            "(start_line..end_line) with new_content. Everything outside that range is kept. "
            "To insert without deleting, set end_line = start_line - 1; to append, use "
            "start_line = total_lines + 1 and end_line = total_lines."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "start_line": {"type": "integer", "description": "First line to replace (1-based)"},
                "end_line": {"type": "integer", "description": "Last line to replace (inclusive)"},
                "new_content": {"type": "string", "description": "Replacement content"},
            },
            "required": ["path", "start_line", "end_line", "new_content"],
        },
        run=_tool_edit_file_lines,
        requires_confirmation=True,
    ))

    registry.register(Tool(
        name="list_dir",
        description="List entries in a directory inside the project root (omit path for the root).",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string", "default": ""}},
        },
        run=_tool_list_dir,
    ))

    registry.register(Tool(
        name="delete_file",
        description="Delete a file inside the project root (backed up automatically).",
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
        description="Move/rename a file or directory inside the project root.",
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

    registry.register(Tool(
        name="make_dir",
        description="Create a directory (including parent folders) inside the project root.",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        run=_tool_make_dir,
        requires_confirmation=True,
    ))

    registry.register(Tool(
        name="copy_path",
        description="Copy a file or directory to another location inside the project root.",
        parameters={
            "type": "object",
            "properties": {
                "src": {"type": "string"},
                "dst": {"type": "string"},
                "overwrite": {"type": "boolean", "default": False},
            },
            "required": ["src", "dst"],
        },
        run=_tool_copy_path,
        requires_confirmation=True,
    ))

    registry.register(Tool(
        name="get_file_info",
        description=(
            "Get metadata for a file or directory inside the project root: "
            "size, modified time, type, entry/line count and SHA-256 for files."
        ),
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        run=_tool_get_file_info,
    ))

    registry.register(Tool(
        name="diff_files",
        description="Show a unified diff between two text files inside the project root.",
        parameters={
            "type": "object",
            "properties": {
                "path_a": {"type": "string"},
                "path_b": {"type": "string"},
                "context": {"type": "integer", "default": 3},
            },
            "required": ["path_a", "path_b"],
        },
        run=_tool_diff_files,
    ))

    registry.register(Tool(
        name="replace_in_files",
        description=(
            "Bulk replace a literal string or regular expression across text files "
            "in the project root (optionally filtered by a glob such as '*.py'). "
            "Use dry_run=true to preview counts without writing; each changed file "
            "is backed up automatically. Prefer apply_edit for single-file edits."
        ),
        parameters={
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Text (or regex when regex=true) to find"},
                "replacement": {"type": "string", "default": ""},
                "regex": {"type": "boolean", "default": False},
                "glob": {"type": "string", "default": "*"},
                "case_sensitive": {"type": "boolean", "default": True},
                "max_files": {"type": "integer", "default": 100},
                "dry_run": {"type": "boolean", "default": False},
            },
            "required": ["pattern", "replacement"],
        },
        run=_tool_replace_in_files,
        requires_confirmation=True,
    ))
