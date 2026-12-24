"""
Logging setup for DevRoom.
Writes rotating logs to %APPDATA%/DevRoom/logs/devroom.log
Also echoes to stderr for debugging.
"""
from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler

from app.constants import LOGS_DIR

_LOG_FORMAT = "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
_MAX_BYTES = 2 * 1024 * 1024  # 2 MB
_BACKUP_COUNT = 5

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
    root.addHandler(fh)

    # Console handler
    ch = logging.StreamHandler(sys.stderr)
    ch.setFormatter(logging.Formatter(_LOG_FORMAT, _DATE_FORMAT))
    ch.setLevel(level)
    root.addHandler(ch)

    logging.getLogger("devroom").info("Logging initialized → %s", log_file)