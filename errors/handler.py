"""
Global exception handler.
Catches unhandled exceptions, logs them, and shows a friendly dialog.
Never leaks raw tracebacks to the user.
"""
from __future__ import annotations

import logging
import sys
import traceback

from errors.messages import get_message

logger = logging.getLogger(__name__)

_installed = False


def _format_exception(exc_type, exc_value, exc_tb) -> str:
    return "".join(traceback.format_exception(exc_type, exc_value, exc_tb))


def _show_dialog(category: str, detail: str = "") -> None:
    """Show a friendly QMessageBox (if Qt is available)."""
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox

        if QApplication.instance() is None:
            return

        msg = get_message(category)
        box = QMessageBox()
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle(msg["title"])
        box.setText(msg["title"])
        body = msg["body"]
        if detail:
            body += f"\n\nDetails: {detail}"
        box.setInformativeText(body)
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.exec()
    except Exception:  # noqa: BLE001
        logger.exception("Failed to show error dialog")


def handle_exception(exc_type, exc_value, exc_tb) -> None:
    """Called for every unhandled exception."""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_tb)
        return

    formatted = _format_exception(exc_type, exc_value, exc_tb)
    logger.critical("Unhandled exception:\n%s", formatted)

    category = _categorize(exc_value)
    _show_dialog(category, detail=str(exc_value)[:300])


def _categorize(exc: BaseException) -> str:
    """Map an exception to a friendly message category."""
    text = str(exc).lower()

    if isinstance(exc, MemoryError) or "out of memory" in text or ("cuda" in text and "memory" in text):
        return "model_too_big"
    if "model" in text and ("load" in text or "gguf" in text):
        return "model_load"
    if "server" in text or "llama" in text:
        return "server_crash"
    if isinstance(exc, (OSError, PermissionError, FileNotFoundError)):
        return "file_op"
    if isinstance(exc, (ConnectionError, TimeoutError)) or "timeout" in text:
        return "network"
    return "generic"


def install_global_handler() -> None:
    """Install sys.excepthook so unhandled exceptions are handled gracefully."""
    global _installed
    if _installed:
        return
    _installed = True
    sys.excepthook = handle_exception
    logger.info("Global exception handler installed.")
