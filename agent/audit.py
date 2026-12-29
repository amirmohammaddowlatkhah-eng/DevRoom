"""Append-only audit log for every agent tool call.

Entries are JSON lines written to ``%APPDATA%/DevRoom/logs/agent_audit.jsonl``
(override with ``DEVROOM_AGENT_AUDIT_FILE``).  Secrets in arguments are
redacted before writing.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.constants import LOGS_DIR
from errors.logger import redact_secrets

logger = logging.getLogger(__name__)
_LOCK = threading.Lock()
_SECRET_KEYS = re.compile(r"(password|passwd|secret|token|api[_-]?key|authorization)", re.I)
_AUTH_HEADER_RE = re.compile(
    r"(?i)\b(authorization)\b(\s*[:=]\s*)(?:(?:bearer|basic|token|digest)\s+)?([^\s\"';]+)"
)


def _redact_text(value: Any) -> str:
    """Mask secrets embedded in a free-form string (e.g. a shell command)."""
    try:
        text = redact_secrets(str(value))
        text = _AUTH_HEADER_RE.sub(r"\1\2***", text)
    except Exception:  # noqa: BLE001 — redaction must never fail a caller
        text = str(value)
    if len(text) > 500:
        text = text[:500] + "…"
    return text


def audit_log_path() -> Path:
    override = os.environ.get("DEVROOM_AGENT_AUDIT_FILE")
    if override:
        return Path(override)
    return LOGS_DIR / "agent_audit.jsonl"


def _redact(value: Any, depth: int = 0) -> Any:
    if depth > 4:
        return "..."
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if _SECRET_KEYS.search(str(key)):
                out[str(key)] = "***"
            else:
                out[str(key)] = _redact(item, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_redact(v, depth + 1) for v in value[:40]]
    if isinstance(value, str):
        return _redact_text(value)
    return value


def record_tool_audit(
    tool_name: str,
    args: dict[str, Any] | None,
    *,
    allowed: bool = True,
    mode: str = "trusted",
    reason: str = "",
    ok: bool | None = None,
    project_root: str = "",
) -> dict[str, Any]:
    """Append one audit entry and return it (never raises)."""
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "tool": str(tool_name or ""),
        "args": _redact(args or {}),
        "allowed": bool(allowed),
        "mode": str(mode or ""),
        "reason": str(reason or ""),
        "ok": ok,
        "project_root": str(project_root or ""),
    }
    try:
        path = audit_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(entry, ensure_ascii=False)
        with _LOCK:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    except Exception:  # noqa: BLE001 — auditing must never break a tool
        logger.debug("Could not write agent audit entry", exc_info=True)
    return entry


def record_shell_decision(
    command: str,
    *,
    cwd: str = "",
    project_root: str = "",
    mode: str = "",
    decision: str = "",
    reason: str = "",
) -> dict[str, Any]:
    """Append one shell-approval decision (command, timestamp, decision)."""
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "type": "shell_decision",
        "tool": "run_command",
        "command": _redact_text(command or ""),
        "cwd": str(cwd or ""),
        "project_root": str(project_root or ""),
        "mode": str(mode or ""),
        "decision": str(decision or ""),
        "allowed": str(decision or "") in ("allow", "once", "always", "whitelist", "allowlist"),
        "reason": str(reason or ""),
    }
    try:
        path = audit_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(entry, ensure_ascii=False)
        with _LOCK:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    except Exception:  # noqa: BLE001 — auditing must never break a tool
        logger.debug("Could not write shell decision audit entry", exc_info=True)
    return entry


def read_recent_audit(limit: int = 50) -> list[dict[str, Any]]:
    path = audit_log_path()
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for line in reversed(lines[-max(1, limit * 4):]):
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            out.append(item)
        if len(out) >= limit:
            break
    return out
