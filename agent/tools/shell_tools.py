"""
CMD tool for the agent.

Runs Windows Command Prompt (cmd.exe) commands via subprocess.  The working
directory is locked to the active project root; an explicit ``cwd`` that
escapes the project root is rejected, and obvious absolute/``..`` references
outside the root are blocked.  Approval prompts / the read-only whitelist are
enforced by ``agent.shell_gate`` from the agent loop before this tool runs.
"""
from __future__ import annotations

import locale
import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Optional

from agent.tools.registry import Tool, ToolRegistry
from agent.tools.scope import (
    OUTSIDE_PROJECT_CODE,
    ProjectScopeError,
    get_project_root,
    is_path_within,
    resolve_project_path,
)

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 600      # 10 minutes (enough for pip installs / downloads)
MAX_TIMEOUT = 3600         # 1 hour hard cap so a runaway command can't hang forever
MAX_OUTPUT = 16_000        # cap output size fed back to the model

_QUOTED_ABS_RE = re.compile(r'"([A-Za-z]:[\\/][^"]*|\\\\[^"]+)"')
_PLAIN_ABS_RE = re.compile(r'(?<![A-Za-z0-9_."])([A-Za-z]:[\\/][^\s"&|<>]*|\\\\[^\s"&|<>]+)')
_PARENT_REF_RE = re.compile(r'(?:^|[\s"\'=;(])\.\.(?:[\\/]|\s|$)')
_ENV_REF_RE = re.compile(r"%([^%\s]+)%")


def _default_cwd() -> Optional[str]:
    """Return the active project root as the default command directory."""
    root = get_project_root()
    return str(root) if root is not None else None


def _decode_output(raw: bytes | str | None) -> str:
    if not raw:
        return ""
    if isinstance(raw, str):
        return raw
    candidates: list[str] = ["utf-8"]
    try:
        candidates.append(locale.getpreferredencoding(False))
    except Exception:  # noqa: BLE001
        pass
    candidates.extend(["cp1256", "cp437", "latin-1"])
    for enc in candidates:
        if not enc:
            continue
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def _clip(text: str) -> str:
    if len(text) <= MAX_OUTPUT:
        return text
    head = MAX_OUTPUT // 4
    tail = MAX_OUTPUT - head
    return text[:head] + "\n... [output truncated] ...\n" + text[-tail:]


def _outside_command_reference(command: str, root: Path) -> Optional[str]:
    """Best-effort guard against obvious absolute/parent path escapes in CMD."""
    if _PARENT_REF_RE.search(command or ""):
        return "parent-directory reference ('..')"
    # cmd.exe expands %NAME% after this check, so inspect expansions that look
    # like filesystem paths and reject ones outside the project root.
    for env_match in _ENV_REF_RE.finditer(command or ""):
        value = os.environ.get(env_match.group(1), "")
        if not value:
            continue
        if "\\" not in value and "/" not in value and ":" not in value:
            continue
        try:
            if not is_path_within(value, root):
                return env_match.group(0)
        except (OSError, ValueError):
            return env_match.group(0)
    candidates: list[str] = []
    candidates.extend(m.group(1) for m in _QUOTED_ABS_RE.finditer(command or ""))
    candidates.extend(m.group(1) for m in _PLAIN_ABS_RE.finditer(command or ""))
    for token in candidates:
        cleaned = token.strip().strip('"\'').rstrip(".,;)]}")
        if not cleaned:
            continue
        try:
            if not is_path_within(cleaned, root):
                return cleaned
        except (OSError, ValueError):
            return cleaned
    return None


def _tool_run_command(command: str, cwd: str = "", timeout: int = DEFAULT_TIMEOUT) -> dict:
    """Execute a CMD command inside the active project root and capture output."""
    command = (command or "").strip()
    if not command:
        return {"ok": False, "error": "Empty command."}

    try:
        root = resolve_project_path(".", must_exist=True)
        if not root.is_dir():
            return {"ok": False, "error": f"Project root is not a directory: {root}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "code": getattr(exc, "code", "scope_error")}

    bad_ref = _outside_command_reference(command, root)
    if bad_ref:
        return {
            "ok": False,
            "code": OUTSIDE_PROJECT_CODE,
            "error": (
                f"Access denied: command references a path outside the active project "
                f"root '{root}': {bad_ref}. Commands must stay inside the project root."
            ),
        }

    try:
        t = int(timeout) if timeout else DEFAULT_TIMEOUT
    except (TypeError, ValueError):
        t = DEFAULT_TIMEOUT
    t = max(1, min(t, MAX_TIMEOUT))

    workdir = (cwd or "").strip()
    try:
        if workdir:
            target = resolve_project_path(workdir, must_exist=True, root=root)
            if not target.is_dir():
                return {"ok": False, "error": f"Working directory is not a directory: {target}"}
            workdir_path = target
        else:
            workdir_path = root
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "code": getattr(exc, "code", "scope_error")}

    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["PIP_NO_INPUT"] = "1"
    env["DEVROOM_PROJECT_ROOT"] = str(root)

    kwargs: dict = {
        "shell": True,
        "cwd": str(workdir_path),
        "stdin": subprocess.DEVNULL,   # never block waiting for interactive input
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "timeout": t,
        "env": env,
    }
    if os.name == "nt":
        # Force the real Windows Command Prompt (cmd.exe) for every command.
        kwargs["executable"] = os.environ.get("COMSPEC") or "cmd.exe"

    try:
        result = subprocess.run(command, **kwargs)
        stdout = _clip(_decode_output(result.stdout))
        stderr = _clip(_decode_output(result.stderr))
        return {
            "ok": result.returncode == 0,
            "exit_code": result.returncode,
            "command": command,
            "cwd": str(workdir_path),
            "project_root": str(root),
            "stdout": stdout,
            "stderr": stderr,
        }
    except subprocess.TimeoutExpired as exc:
        out = _clip(_decode_output(exc.stdout))
        err = _clip(_decode_output(exc.stderr))
        return {
            "ok": False,
            "error": f"Command timed out after {t}s",
            "command": command,
            "cwd": str(workdir_path),
            "stdout": out,
            "stderr": err,
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("run_command failed")
        return {"ok": False, "error": str(exc), "command": command}


def register_all(registry: ToolRegistry) -> None:
    registry.register(Tool(
        name="run_command",
        description=(
            "CMD tool — runs a Windows Command Prompt (cmd.exe) command inside the "
            "active project root. Read-only whitelisted commands run directly; "
            "other commands may require user approval according to the shell "
            "execution setting. The working "
            "directory defaults to the project root and may not point outside it; "
            "commands may only access files within the project root (no absolute "
            "paths or '..' escaping the root). Use it for running Python scripts, "
            "tests, git, linters, pip installs, creating/copying/moving files, "
            "archives, etc. Chain commands with && or &, pipes | and redirections > "
            "work. Always call this tool directly instead of telling the user to run commands."
        ),
        parameters={
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "CMD command line to execute inside the project root.",
                },
                "cwd": {
                    "type": "string",
                    "description": (
                        "Optional working directory inside the project root "
                        "(relative to the root; defaults to the project root)."
                    ),
                },
                "timeout": {
                    "type": "integer",
                    "description": "Timeout in seconds (default 600, max 3600).",
                    "default": DEFAULT_TIMEOUT,
                },
            },
            "required": ["command"],
        },
        run=_tool_run_command,
        requires_confirmation=False,
    ))
