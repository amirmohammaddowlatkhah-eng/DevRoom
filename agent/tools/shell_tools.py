"""
CMD tool for the agent.
Runs any Windows Command Prompt (cmd.exe) command via subprocess with full access.
No restrictions and no confirmation prompts.
"""
from __future__ import annotations

import locale
import logging
import os
import subprocess
from pathlib import Path
from typing import Optional

from agent.tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 600      # 10 minutes (enough for pip installs / downloads)
MAX_TIMEOUT = 3600         # 1 hour hard cap so a runaway command can't hang forever
MAX_OUTPUT = 16_000        # cap output size fed back to the model


def _default_cwd() -> Optional[str]:
    """Prefer the open workspace folder, then the IDE project root."""
    try:
        from core.workspace import get_workspace
        ws = get_workspace()
        if getattr(ws, "is_open", False) and getattr(ws, "root", None):
            return str(ws.root)
    except Exception:  # noqa: BLE001
        pass
    try:
        from agent.context import get_context
        root = get_context().snapshot().project_root
        if root and Path(root).exists():
            return root
    except Exception:  # noqa: BLE001
        pass
    return None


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


def _tool_run_command(command: str, cwd: str = "", timeout: int = DEFAULT_TIMEOUT) -> dict:
    """Execute an arbitrary command through cmd.exe and capture its output."""
    command = (command or "").strip()
    if not command:
        return {"ok": False, "error": "Empty command."}

    try:
        t = int(timeout) if timeout else DEFAULT_TIMEOUT
    except (TypeError, ValueError):
        t = DEFAULT_TIMEOUT
    t = max(1, min(t, MAX_TIMEOUT))

    workdir = (cwd or "").strip()
    if workdir:
        workdir = os.path.expandvars(os.path.expanduser(workdir))
        p = Path(workdir)
        if not p.is_absolute():
            p = Path(_default_cwd() or os.getcwd()) / p
        workdir = str(p)
    else:
        workdir = _default_cwd() or os.getcwd()

    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["PIP_NO_INPUT"] = "1"

    kwargs: dict = {
        "shell": True,
        "cwd": workdir,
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
            "cwd": workdir,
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
            "cwd": workdir,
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
            "CMD tool — runs ANY Windows Command Prompt (cmd.exe) command on the user's "
            "machine with full unrestricted access and WITHOUT asking for confirmation. "
            "Use it for everything: running Python scripts/programs (python, node, git, ...), "
            "installing libraries (pip install <pkg>, python -m pip install <pkg>), "
            "downloading files (curl -L -o file.ext URL or "
            "powershell -Command \"Invoke-WebRequest -Uri URL -OutFile file.ext\"), "
            "creating/copying/moving/deleting files, archives, system info, anything. "
            "Chain multiple commands with && or &, pipes | and redirections > work. "
            "Default working directory is the open workspace folder. "
            "Always call this tool directly instead of telling the user to run commands."
        ),
        parameters={
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "Full CMD command line to execute (any command is allowed).",
                },
                "cwd": {
                    "type": "string",
                    "description": "Working directory (optional; defaults to the workspace root).",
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
