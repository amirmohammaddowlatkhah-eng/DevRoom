"""
Logging setup for DevRoom.
Writes rotating logs to %APPDATA%/DevRoom/logs/devroom.log
Also echoes to stderr for debugging.
"""
from __future__ import annotations

import contextvars
import logging
import re
import sys
from logging.handlers import RotatingFileHandler

from app.constants import LOGS_DIR

_LOG_FORMAT = "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
_MAX_BYTES = 2 * 1024 * 1024  # 2 MB
_BACKUP_COUNT = 5

_request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("devroom_request_id", default="")
_session_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("devroom_session_id", default="")

_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(sk|rk|pk)-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)\bgh[pousr]_[A-Za-z0-9]{10,}"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{8,}"),
    re.compile(
        r"(?i)\b(api[_-]?key|password|passwd|secret|token)\b(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)"
    ),
    re.compile(r"(?i)(https?://[^/\s:@]+:)[^@\s/]+(@)"),
)


def set_log_context(*, request_id: str | None = None, session_id: str | None = None) -> None:
    """Bind structured request/session ids for logs in the current context."""
    if request_id is not None:
        _request_id_var.set(str(request_id))
    if session_id is not None:
        _session_id_var.set(str(session_id))


def new_request_id(prefix: str = "req") -> str:
    import uuid

    rid = f"{prefix}-{uuid.uuid4().hex[:10]}"
    _request_id_var.set(rid)
    return rid


def get_log_context() -> dict[str, str]:
    return {"request_id": _request_id_var.get(), "session_id": _session_id_var.get()}


def redact_secrets(text: str) -> str:
    """Mask API keys, tokens, passwords and URL credentials in *text*."""
    value = str(text)
    value = _SECRET_PATTERNS[4].sub(r"\1***\2", value)
    value = _SECRET_PATTERNS[0].sub("***", value)
    value = _SECRET_PATTERNS[1].sub("***", value)
    value = _SECRET_PATTERNS[2].sub("Bearer ***", value)
    value = _SECRET_PATTERNS[3].sub(r"\1\2***", value)
    return value


class _ContextAndRedactionFilter(logging.Filter):
    """Attach request/session ids and strip secrets from every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = _request_id_var.get()
        record.session_id = _session_id_var.get()
        try:
            # Render once so secrets split between the format string and its
            # arguments are caught too, then store the safe final message.
            message = redact_secrets(record.getMessage())
            record.msg = message
            record.args = ()
        except Exception:  # noqa: BLE001 — logging must never fail
            pass
        return True


_configured = False


def setup_logging(level: int = logging.INFO) -> None:
    """Configure root logger. Safe to call multiple times."""
    global _configured
    if _configured:
        return
    _configured = True

    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_file = LOGS_DIR / "devroom.log"

    root = logging.getLogger()
    root.setLevel(level)

    # File handler (rotating)
    fh = RotatingFileHandler(
        log_file, maxBytes=_MAX_BYTES, backupCount=_BACKUP_COUNT, encoding="utf-8"
    )
    fh.setFormatter(logging.Formatter(_LOG_FORMAT, _DATE_FORMAT))
    fh.setLevel(level)
    fh.addFilter(_ContextAndRedactionFilter())
    root.addHandler(fh)

    # Console handler
    ch = logging.StreamHandler(sys.stderr)
    ch.setFormatter(logging.Formatter(_LOG_FORMAT, _DATE_FORMAT))
    ch.setLevel(level)
    ch.addFilter(_ContextAndRedactionFilter())
    root.addHandler(ch)

    logging.getLogger("devroom").info("Logging initialized → %s", log_file)