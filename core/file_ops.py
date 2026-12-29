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


def _record_agent_change(method: str, *args, **kwargs) -> None:
    """Journal a mutation for the active agent turn (if any) for undo support."""
    try:
        from agent import checkpoints

        recorder = checkpoints.current_recorder()
        if recorder is not None:
            getattr(recorder, method)(*args, **kwargs)
    except Exception:  # noqa: BLE001 — undo journaling must never break file ops
        logger.debug("Could not record agent checkpoint change", exc_info=True)


def _clamp_int(value, default: int, minimum: int, maximum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(minimum, min(maximum, number))


def _backup_retention_days() -> int:
    try:
        raw = get_config().get_int("backup_retention_days", BACKUP_RETENTION_DAYS)
    except Exception:  # noqa: BLE001
        raw = BACKUP_RETENTION_DAYS
    return _clamp_int(raw, BACKUP_RETENTION_DAYS, 1, 3650)


def _backup_max_file_bytes() -> int:
    try:
        raw_mb = get_config().get_int(
            "backup_max_file_mb", BACKUP_FILE_SIZE_LIMIT // (1024 * 1024)
        )
    except Exception:  # noqa: BLE001
        raw_mb = BACKUP_FILE_SIZE_LIMIT // (1024 * 1024)
    return _clamp_int(raw_mb, 50, 1, 2048) * 1024 * 1024


def _backup_max_total_bytes() -> int:
    try:
        raw_mb = get_config().get_int(
            "backup_max_total_mb", BACKUP_TOTAL_SIZE_LIMIT // (1024 * 1024)
        )
    except Exception:  # noqa: BLE001
        raw_mb = BACKUP_TOTAL_SIZE_LIMIT // (1024 * 1024)
    return _clamp_int(raw_mb, 500, 1, 10240) * 1024 * 1024


def _backup_root_for_today() -> Path:
    stamp = datetime.now().strftime("%Y-%m-%d")
    return BACKUPS_DIR / stamp


def _backup_path_for(original: Path) -> Path:
    """Compute a unique backup destination for a file."""
    root = _backup_root_for_today()
    safe_name = original.name
    stamp = datetime.now().strftime("%H%M%S")
    base = root / f"{stamp}_{abs(hash(str(original.resolve()))) % 10**8}_{safe_name}"
    dest = base
    counter = 1
    # Multiple edits to the same file within one second must not overwrite
    # the earlier backup (that would lose the pre-edit version).
    while dest.exists():
        dest = base.with_name(f"{base.stem}_{counter}{base.suffix}")
        counter += 1
    return dest


def _backup_directory(directory: Path) -> Path | None:
    """Archive a directory into the backup store so folder deletes are recoverable."""
    if not get_config().get_bool("backups_enabled", True):
        return None
    try:
        if not directory.exists() or not directory.is_dir():
            return None
        root = _backup_root_for_today()
        root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%H%M%S")
        base = root / f"{stamp}_{abs(hash(str(directory.resolve()))) % 10**8}_{directory.name}"
        dest = base.with_suffix(".zip")
        counter = 1
        while dest.exists():
            dest = base.with_name(f"{base.name}_{counter}").with_suffix(".zip")
            counter += 1
        archive_base = dest.with_suffix("")
        created = shutil.make_archive(str(archive_base), "zip", root_dir=str(directory))
        _maybe_prune_backups()
        return Path(created)
    except Exception:  # noqa: BLE001
        logger.exception("Backup failed for directory %s", directory)
        return None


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
        if path.stat().st_size > _backup_max_file_bytes():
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


def _prune_backups(
    retention_days: int | None = None,
    max_total_bytes: int | None = None,
) -> int:
    """Enforce total size and retention limits. Returns removed file count."""
    removed = 0
    try:
        if not BACKUPS_DIR.exists():
            return 0

        days = (
            _clamp_int(retention_days, BACKUP_RETENTION_DAYS, 1, 3650)
            if retention_days is not None
            else _backup_retention_days()
        )
        total_limit = (
            max(1, int(max_total_bytes))
            if max_total_bytes is not None
            else _backup_max_total_bytes()
        )
        cutoff = datetime.now() - timedelta(days=days)
        for day_dir in BACKUPS_DIR.iterdir():
            if not day_dir.is_dir():
                continue
            try:
                day = datetime.strptime(day_dir.name, "%Y-%m-%d")
            except ValueError:
                continue
            if day < cutoff:
                try:
                    removed += sum(1 for p in day_dir.rglob("*") if p.is_file())
                    shutil.rmtree(day_dir, ignore_errors=True)
                except OSError:
                    continue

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

        if total > total_limit:
            all_files.sort(key=lambda x: x[0])
            for _mtime, p in all_files:
                if total <= total_limit:
                    break
                try:
                    size = p.stat().st_size
                    p.unlink()
                    total -= size
                    removed += 1
                except OSError:
                    continue
    except Exception:  # noqa: BLE001
        logger.exception("Backup pruning failed")
    return removed


def prune_backups_now(
    retention_days: int | None = None,
    max_total_bytes: int | None = None,
) -> int:
    """Run backup pruning immediately with optional limit overrides."""
    global _last_prune_ts
    _last_prune_ts = time.time()
    return _prune_backups(retention_days=retention_days, max_total_bytes=max_total_bytes)


def clear_all_backups() -> int:
    """Delete every backup file/folder. Returns the number of removed files."""
    from app.storage import clear_directory

    return clear_directory(BACKUPS_DIR)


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
        _record_agent_change("record_update", p)
        backup_file(p)
    else:
        _record_agent_change("record_created", p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    get_bus().publish(EventTopic.FILE_CREATED, {"path": str(p)}, source="file_ops")
    logger.info("Created file: %s", p)
    return True


def write_file(path: Path | str, content: str) -> bool:
    """Overwrite a file's content (with backup of the previous version)."""
    p = Path(path)
    if p.exists():
        _record_agent_change("record_update", p)
        backup_file(p)
    else:
        _record_agent_change("record_created", p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    get_bus().publish(EventTopic.FILE_MODIFIED, {"path": str(p)}, source="file_ops")
    logger.info("Wrote file: %s", p)
    return True


def delete_file(path: Path | str) -> bool:
    """Delete a file or directory (with a backup taken first)."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(str(p))
    _record_agent_change("record_deleted", p)
    if p.is_file():
        backup_file(p)
        p.unlink()
    else:
        _backup_directory(p)
        shutil.rmtree(p)
    get_bus().publish(EventTopic.FILE_DELETED, {"path": str(p)}, source="file_ops")
    logger.info("Deleted path: %s", p)
    return True


def move_path(src: Path | str, dst: Path | str) -> bool:
    """Move or rename a file or directory."""
    s, d = Path(src), Path(dst)
    if not s.exists():
        raise FileNotFoundError(str(s))
    if s.resolve() == d.resolve():
        raise ValueError(f"Source and destination are the same path: {s}")
    # When the destination is an existing directory the item lands *inside* it.
    target = d / s.name if d.is_dir() else d
    if s.is_dir() and s.resolve() in target.resolve().parents:
        raise ValueError(f"Cannot move a directory inside itself: {s} -> {target}")
    if target.exists():
        if target.is_dir():
            raise FileExistsError(f"Destination already exists: {target}")
        # Keep the overwritten file recoverable (undo restores the snapshot).
        _record_agent_change("record_update", target)
        backup_file(target)
    elif s.is_file():
        backup_file(s)
    if target.resolve() == s.resolve():
        raise ValueError(f"Source and destination are the same path: {s}")
    _record_agent_change("record_moved", s, target)
    d.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(s), str(d))
    get_bus().publish(
        EventTopic.FILE_MODIFIED,
        {"path": str(target), "moved_from": str(s)},
        source="file_ops",
    )
    logger.info("Moved %s → %s", s, target)
    return True


def copy_path(src: Path | str, dst: Path | str) -> bool:
    """Copy a file or directory."""
    s, d = Path(src), Path(dst)
    if not s.exists():
        raise FileNotFoundError(str(s))
    if s.resolve() == d.resolve():
        raise ValueError(f"Source and destination are the same path: {s}")
    if d.exists():
        # Overwriting/merging into an existing path: snapshot it for undo first.
        _record_agent_change("record_update", d)
        if d.is_file():
            backup_file(d)
    else:
        _record_agent_change("record_created", d, is_dir=s.is_dir())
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
