"""
User-data storage helpers used by Settings → Backups and Storage.

Everything here is intentionally defensive: reporting sizes or cleaning a
folder must never raise into the UI.
"""
from __future__ import annotations

import logging
import shutil
from pathlib import Path

logger = logging.getLogger(__name__)


def format_bytes(num: int | float) -> str:
    """Human-readable size such as ``1.2 MB``."""
    try:
        value = float(max(0, int(num)))
    except (TypeError, ValueError):
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} TB"


def dir_stats(path: Path | str) -> tuple[int, int]:
    """Return ``(total_bytes, file_count)`` for all files under *path*."""
    root = Path(path)
    total = 0
    count = 0
    try:
        if not root.exists():
            return (0, 0)
        for item in root.rglob("*"):
            try:
                if item.is_file():
                    total += item.stat().st_size
                    count += 1
            except OSError:
                continue
    except OSError:
        logger.debug("Could not inspect %s", root, exc_info=True)
    return (total, count)


def clear_files(path: Path | str, pattern: str = "*") -> int:
    """Delete files matching *pattern* directly inside *path*; return count."""
    root = Path(path)
    removed = 0
    try:
        if not root.exists():
            return 0
        for item in root.glob(pattern):
            if not item.is_file():
                continue
            try:
                item.unlink()
                removed += 1
            except OSError:
                logger.warning("Could not delete %s", item, exc_info=True)
    except OSError:
        logger.warning("Could not clean %s", root, exc_info=True)
    return removed


def clear_directory(path: Path | str) -> int:
    """Delete every file and sub-folder inside *path*; return removed file count."""
    root = Path(path)
    removed = 0
    try:
        if not root.exists():
            return 0
        for child in list(root.iterdir()):
            try:
                if child.is_dir():
                    _, count = dir_stats(child)
                    shutil.rmtree(child)
                    removed += count
                else:
                    child.unlink()
                    removed += 1
            except OSError:
                logger.warning("Could not delete %s", child, exc_info=True)
    except OSError:
        logger.warning("Could not clean %s", root, exc_info=True)
    return removed
