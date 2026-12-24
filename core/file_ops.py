"""
Safe file operations with automatic 30-day backup.
All operations publish events on the bus and honor backup limits.
"""
from __future__ import annotations

import logging
import shutil
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable

from app.config import get_config
from app.constants import (
    BACKUPS_DIR,
    BACKUP_FILE_SIZE_LIMIT,
    BACKUP_RETENTION_DAYS,
    BACKUP_TOTAL_SIZE_LIMIT,
    EventTopic,
)
from core.events import get_bus

logger = logging.getLogger(__name__)

_last_prune_ts: float = 0.0
_PRUNE_INTERVAL_SEC = 300  # Prune at most once every 5 minutes


def _backup_root_for_today() -> Path:
    stamp = datetime.now().strftime("%Y-%m-%d")
    return BACKUPS_DIR / stamp


def _backup_path_for(original: Path) -> Path:
    """Compute the backup destination for a file."""
    root = _backup_root_for_today()
    safe_name = original.name
    stamp = datetime.now().strftime("%H%M%S")
    return root / f"{stamp}_{abs(hash(str(original.resolve()))) % 10**8}_{safe_name}"


def backup_file(path: Path) -> Path | None:
    """
    Copy a file to the backup folder if backups are enabled, file exists,
    and is under the size limit.
    """
    if not get_config().get_bool("backups_enabled", True):
        return None

    try:
        if not path.exists() or not path.is_file():
            return None
        if path.stat().st_size > BACKUP_FILE_SIZE_LIMIT:
            logger.info("Skipping backup (too large): %s", path)
            return None

        dest = _backup_path_for(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        _maybe_prune_backups()
        logger.debug("Backed up %s → %s", path, dest)
        return dest
    except Exception:  # noqa: BLE001
        logger.exception("Backup failed for %s", path)
        return None


def _maybe_prune_backups() -> None:
    global _last_prune_ts
    now = time.time()
    if now - _last_prune_ts < _PRUNE_INTERVAL_SEC:
        return
    _last_prune_ts = now
    _prune_backups()


def _prune_backups() -> None:
    """Enforce total size and retention limits."""
    try:
        if not BACKUPS_DIR.exists():
            return

        cutoff = datetime.now() - timedelta(days=BACKUP_RETENTION_DAYS)
        for day_dir in BACKUPS_DIR.iterdir():
            if not day_dir.is_dir():
                continue
            try:
                day = datetime.strptime(day_dir.name, "%Y-%m-%d")
            except ValueError:
                continue
            if day < cutoff:
                shutil.rmtree(day_dir, ignore_errors=True)

        all_files: list[tuple[float, Path]] = []
        total = 0
        for p in BACKUPS_DIR.rglob("*"):
            if p.is_file():
                try:
                    st = p.stat()
                    all_files.append((st.st_mtime, p))
                    total += st.st_size
                except OSError:
                    continue

        if total > BACKUP_TOTAL_SIZE_LIMIT:
            all_files.sort(key=lambda x: x[0])
            for _mtime, p in all_files:
                if total <= BACKUP_TOTAL_SIZE_LIMIT:
                    break
                try:
                    size = p.stat().st_size
                    p.unlink()
                    total -= size
                except OSError:
                    continue
    except Exception:  # noqa: BLE001
        logger.exception("Backup pruning failed")


def read_file(path: Path | str) -> str:
    """Read a text file as UTF-8."""
    p = Path(path)
    return p.read_text(encoding="utf-8")


def create_file(path: Path | str, content: str = "", overwrite: bool = False) -> bool:
    """Create a new file. Backs up if overwriting."""
    p = Path(path)
    if p.exists() and not overwrite:
        raise FileExistsError(f"File already exists: {p}")
    if p.exists() and overwrite:
        backup_file(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    get_bus().publish(EventTopic.FILE_CREATED, {"path": str(p)}, source="file_ops")
    logger.info("Created file: %s", p)
    return True


def write_file(path: Path | str, content: str) -> bool:
    """Overwrite a file's content (with backup of the previous version)."""
    p = Path(path)
    if p.exists():
        backup_file(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    get_bus().publish(EventTopic.FILE_MODIFIED, {"path": str(p)}, source="file_ops")
    logger.info("Wrote file: %s", p)
    return True


def delete_file(path: Path | str) -> bool:
    """Delete a file or directory (with backup for files)."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(str(p))
    if p.is_file():
        backup_file(p)
        p.unlink()
    else:
        shutil.rmtree(p)
    get_bus().publish(EventTopic.FILE_DELETED, {"path": str(p)}, source="file_ops")
    logger.info("Deleted path: %s", p)
    return True


def move_path(src: Path | str, dst: Path | str) -> bool:
    """Move or rename a file or directory."""
    s, d = Path(src), Path(dst)
    if not s.exists():
        raise FileNotFoundError(str(s))
    if s.is_file():
        backup_file(s)
    d.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(s), str(d))
    get_bus().publish(
        EventTopic.FILE_MODIFIED,
        {"path": str(d), "moved_from": str(s)},
        source="file_ops",
    )
    logger.info("Moved %s → %s", s, d)
    return True


def copy_path(src: Path | str, dst: Path | str) -> bool:
    """Copy a file or directory."""
    s, d = Path(src), Path(dst)
    if not s.exists():
        raise FileNotFoundError(str(s))
    if s.is_dir():
        shutil.copytree(s, d, dirs_exist_ok=True)
    else:
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(s, d)
    get_bus().publish(
        EventTopic.FILE_CREATED,
        {"path": str(d), "copied_from": str(s)},
        source="file_ops",
    )
    logger.info("Copied %s → %s", s, d)
    return True


def list_dir(path: Path | str) -> list[dict]:
    """List a directory. Returns sorted entries with name/is_dir/size."""
    p = Path(path)
    if not p.exists() or not p.is_dir():
        return []
    entries = []
    for entry in sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower())):
        try:
            entries.append({
                "name": entry.name,
                "path": str(entry),
                "is_dir": entry.is_dir(),
                "size": entry.stat().st_size if entry.is_file() else 0,
            })
        except OSError:
            continue
    return entries


def iter_python_files(root: Path | str) -> Iterable[Path]:
    """Yield all .py/.pyw files under root (skips hidden dirs and __pycache__)."""
    r = Path(root)
    if not r.exists():
        return
    for p in r.rglob("*"):
        if p.is_file() and p.suffix.lower() in {".py", ".pyw"}:
            if any(part.startswith(".") or part == "__pycache__" for part in p.parts):
                continue
            yield p
