"""Approval gate + read-only whitelist for agent shell commands.

The policy is configured by ``shell_execution_mode``:

* ``always_ask`` (default) — read-only whitelisted commands run immediately;
  every other command asks the user first.
* ``whitelist_only`` — only whitelisted / previously allowed commands run;
  anything else is denied without prompting.
* ``deny_all`` — no shell command is allowed.

"Allow always" decisions are stored per project outside the project folder
(under the app's user-data directory, keyed by the project path) so the agent
cannot edit its own approval policy through file tools or shell redirection.
Commands themselves are never composed by string concatenation here; the
whitelist is parsed into an argument vector for validation.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import shlex
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.constants import AGENT_DATA_DIR

logger = logging.getLogger(__name__)

SHELL_MODES = ("always_ask", "whitelist_only", "deny_all")
DEFAULT_SHELL_MODE = "always_ask"
ALLOWLIST_DIR = "shell_allowlists"

_LOCK = threading.Lock()

# Characters that make a command a compound shell expression.  Whitelisted
# commands must be a single simple command with no chaining/redirection and no
# environment-variable expansion (``%NAME%`` / ``!NAME!``).
_SHELL_META_CHARS = set("&|<>;()^`!%\r\n\x00")

# Simple read-only commands that are safe to run without prompting.
_SIMPLE_READONLY = frozenset({
    "ls", "dir", "cat", "type", "pwd", "cd", "echo", "which", "where",
    "whoami", "hostname",
})
# Interpreters/pseudo-commands allowed only in their explicit version form.
_PYTHON_NAMES = frozenset({"python", "python3", "py"})
_GIT_READONLY_SUBCOMMANDS = frozenset({"status", "log"})


def normalize_shell_mode(value: Any) -> str:
    text = str(value or DEFAULT_SHELL_MODE).strip().lower()
    return text if text in SHELL_MODES else DEFAULT_SHELL_MODE


def _strip_quotes(token: str) -> str:
    token = token.strip()
    if len(token) >= 2 and token[0] == token[-1] and token[0] in ("'", '"'):
        return token[1:-1]
    return token


def _command_basename(token: str) -> str:
    name = _strip_quotes(token).replace("/", "\\").rsplit("\\", 1)[-1].lower()
    for ext in (".exe", ".cmd", ".bat", ".com"):
        if name.endswith(ext):
            name = name[: -len(ext)]
    return name


def parse_argv(command: str) -> list[str]:
    """Split *command* into an argument vector (Windows-safe, no execution)."""
    if not command or not command.strip():
        return []
    return [_strip_quotes(tok) for tok in shlex.split(command, posix=False)]


def is_whitelisted_command(command: str) -> bool:
    """Return True when *command* is a single safe read-only command."""
    raw = (command or "").strip()
    if not raw:
        return False
    # ``%CD%`` only expands to the current working directory (the project
    # root); every other ``%VAR%`` reference must go through approval.
    checked = re.sub(r"%cd%", "", raw, flags=re.IGNORECASE)
    if any(ch in _SHELL_META_CHARS for ch in checked):
        return False
    try:
        argv = parse_argv(raw)
    except ValueError:
        return False
    if not argv:
        return False
    head = _command_basename(argv[0])
    if head in _SIMPLE_READONLY:
        return True
    if head in _PYTHON_NAMES:
        # Only `python --version` / `python -V`; never arbitrary code.
        return len(argv) == 2 and argv[1].lower() in ("--version", "-v")
    if head == "git":
        if len(argv) < 2:
            return False
        sub = argv[1].lower()
        if sub not in _GIT_READONLY_SUBCOMMANDS:
            return False
        # Reject flags that write files; status/log are otherwise read-only.
        for arg in argv[2:]:
            if arg.lower().startswith("--output"):
                return False
        return True
    return False


@dataclass(frozen=True)
class ShellGateDecision:
    action: str  # "allow" | "ask" | "deny"
    source: str  # "whitelist" | "allowlist" | "mode" | "ask"
    reason: str = ""
    mode: str = DEFAULT_SHELL_MODE

    @property
    def allowed(self) -> bool:
        return self.action == "allow"


# ── project allowlist ────────────────────────────────────────────────────
def _allowlist_path(project_root: Path | str) -> Path:
    try:
        resolved = str(Path(project_root).resolve()).lower()
    except OSError:
        resolved = str(project_root).lower()
    key = hashlib.sha1(resolved.encode("utf-8")).hexdigest()[:16]
    return Path(AGENT_DATA_DIR) / ALLOWLIST_DIR / f"{key}.json"


def load_project_allowlist(project_root: Path | str) -> list[str]:
    path = _allowlist_path(project_root)
    try:
        if not path.is_file():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — corrupt allowlist behaves as empty
        logger.debug("Could not read shell allowlist at %s", path, exc_info=True)
        return []
    if isinstance(data, dict):
        items = data.get("commands", [])
    elif isinstance(data, list):
        items = data
    else:
        items = []
    out: list[str] = []
    for item in items:
        text = str(item or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def is_command_allowed_for_project(project_root: Path | str, command: str) -> bool:
    return (command or "").strip() in load_project_allowlist(project_root)


def allow_command_for_project(project_root: Path | str, command: str) -> bool:
    """Persist *command* in the project's shell allowlist ("Allow always")."""
    text = (command or "").strip()
    if not text:
        return False
    path = _allowlist_path(project_root)
    with _LOCK:
        commands = load_project_allowlist(project_root)
        if text not in commands:
            commands.append(text)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"commands": commands}
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
            return True
        except Exception:  # noqa: BLE001
            logger.warning("Could not save shell allowlist at %s", path, exc_info=True)
            return False


# ── policy evaluation ────────────────────────────────────────────────────
def evaluate_shell_command(
    command: str,
    *,
    project_root: Path | str,
    mode: Any = DEFAULT_SHELL_MODE,
    allowlist: list[str] | None = None,
) -> ShellGateDecision:
    """Decide what to do with *command* before it is executed."""
    mode_norm = normalize_shell_mode(mode)
    text = (command or "").strip()
    if not text:
        return ShellGateDecision("deny", "mode", "Empty command.", mode_norm)
    if mode_norm == "deny_all":
        return ShellGateDecision(
            "deny",
            "mode",
            "Shell execution is disabled (shell_execution_mode = deny_all).",
            mode_norm,
        )
    if allowlist is None:
        allowlist = load_project_allowlist(project_root)
    if text in {str(c).strip() for c in allowlist}:
        return ShellGateDecision("allow", "allowlist", "Command is in the project allowlist.", mode_norm)
    if is_whitelisted_command(text):
        return ShellGateDecision("allow", "whitelist", "Read-only whitelisted command.", mode_norm)
    if mode_norm == "whitelist_only":
        return ShellGateDecision(
            "deny",
            "mode",
            "Command is not in the read-only shell whitelist and shell_execution_mode is whitelist_only.",
            mode_norm,
        )
    return ShellGateDecision(
        "ask", "ask", "Command requires user approval.", mode_norm
    )


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()
