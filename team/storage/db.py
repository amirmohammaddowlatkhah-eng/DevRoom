"""
SQLite-backed versioned storage for DevRoom Team metadata, members,
sessions, messages, file transfers, and audit logs.
Stored under %APPDATA%/DevRoom/team/team.db (or custom path for tests).
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Optional

from app.constants import USER_DATA_ROOT
from team.permissions import Role

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
DEFAULT_TEAM_DB_PATH: Path = USER_DATA_ROOT / "team" / "team.db"


class TeamStorageError(RuntimeError):
    """Raised when a team database operation fails."""


class TeamStorage:
    """Thread-safe SQLite store with schema versioning and migration hook."""

    def __init__(self, db_path: Path | str = DEFAULT_TEAM_DB_PATH) -> None:
        self._path = Path(db_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self._path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._configure_and_migrate()

    def _configure_and_migrate(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA foreign_keys=ON;")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    host_id TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    ended_at REAL,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS members (
                    member_id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    role TEXT NOT NULL,
                    color TEXT NOT NULL DEFAULT '',
                    last_seen REAL NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    msg_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    channel TEXT NOT NULL DEFAULT 'general',
                    sender_id TEXT NOT NULL,
                    recipient_id TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    msg_type TEXT NOT NULL DEFAULT 'text',
                    created_at REAL NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS file_transfers (
                    transfer_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    sender_id TEXT NOT NULL,
                    target_type TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    sha256 TEXT NOT NULL DEFAULT '',
                    total_bytes INTEGER NOT NULL DEFAULT 0,
                    transferred_bytes INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'pending',
                    updated_at REAL NOT NULL
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL DEFAULT '',
                    actor_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );
                """
            )
            cur.execute(
                """
                INSERT OR IGNORE INTO schema_meta (key, value)
                VALUES ('schema_version', ?);
                """,
                (str(SCHEMA_VERSION),),
            )
            self._conn.commit()

    def schema_version(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version';"
            ).fetchone()
            return int(row["value"]) if row else SCHEMA_VERSION

    # ── Sessions ─────────────────────────────────────────────────────────
    def save_session(
        self,
        session_id: str,
        name: str,
        host_id: str,
        metadata: Optional[dict[str, Any]] = None,
    ) -> None:
        now = time.time()
        meta_str = json.dumps(metadata or {}, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO sessions (session_id, name, host_id, created_at, metadata_json)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    name = excluded.name,
                    metadata_json = excluded.metadata_json;
                """,
                (session_id, name, host_id, now, meta_str),
            )
            self._conn.commit()

    def close_session(self, session_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE sessions SET ended_at = ? WHERE session_id = ?;",
                (time.time(), session_id),
            )
            self._conn.commit()

    # ── Members ──────────────────────────────────────────────────────────
    def upsert_member(
        self,
        member_id: str,
        display_name: str,
        role: Role | str = Role.VIEWER,
        color: str = "",
        metadata: Optional[dict[str, Any]] = None,
    ) -> None:
        role_val = role.value if isinstance(role, Role) else str(role)
        now = time.time()
        meta_str = json.dumps(metadata or {}, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO members (member_id, display_name, role, color, last_seen, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(member_id) DO UPDATE SET
                    display_name = excluded.display_name,
                    role = excluded.role,
                    color = CASE WHEN excluded.color != '' THEN excluded.color ELSE members.color END,
                    last_seen = excluded.last_seen,
                    metadata_json = excluded.metadata_json;
                """,
                (member_id, display_name, role_val, color, now, meta_str),
            )
            self._conn.commit()

    def get_member(self, member_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM members WHERE member_id = ?;", (member_id,)
            ).fetchone()
            return dict(row) if row else None

    def list_members(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM members ORDER BY display_name ASC;"
            ).fetchall()
            return [dict(r) for r in rows]

    # ── Messages ─────────────────────────────────────────────────────────
    def record_message(
        self,
        msg_id: str,
        session_id: str,
        sender_id: str,
        content: str,
        *,
        channel: str = "general",
        recipient_id: str = "",
        msg_type: str = "text",
        metadata: Optional[dict[str, Any]] = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO messages
                (msg_id, session_id, channel, sender_id, recipient_id, content, msg_type, created_at, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    msg_id,
                    session_id,
                    channel,
                    sender_id,
                    recipient_id,
                    content,
                    msg_type,
                    time.time(),
                    json.dumps(metadata or {}, ensure_ascii=False),
                ),
            )
            self._conn.commit()

    def list_messages(self, session_id: str, channel: str = "general", limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM messages
                WHERE session_id = ? AND channel = ?
                ORDER BY created_at ASC
                LIMIT ?;
                """,
                (session_id, channel, int(limit)),
            ).fetchall()
            return [dict(r) for r in rows]

    # ── File transfers ───────────────────────────────────────────────────
    def upsert_transfer(
        self,
        transfer_id: str,
        session_id: str,
        sender_id: str,
        target_type: str,
        filename: str,
        *,
        sha256: str = "",
        total_bytes: int = 0,
        transferred_bytes: int = 0,
        status: str = "pending",
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO file_transfers
                (transfer_id, session_id, sender_id, target_type, filename, sha256, total_bytes, transferred_bytes, status, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(transfer_id) DO UPDATE SET
                    sha256 = CASE WHEN excluded.sha256 != '' THEN excluded.sha256 ELSE file_transfers.sha256 END,
                    total_bytes = excluded.total_bytes,
                    transferred_bytes = excluded.transferred_bytes,
                    status = excluded.status,
                    updated_at = excluded.updated_at;
                """,
                (
                    transfer_id,
                    session_id,
                    sender_id,
                    target_type,
                    filename,
                    sha256,
                    int(total_bytes),
                    int(transferred_bytes),
                    status,
                    time.time(),
                ),
            )
            self._conn.commit()

    # ── Audit logs ───────────────────────────────────────────────────────
    def add_audit_log(
        self,
        actor_id: str,
        event_type: str,
        detail: str = "",
        session_id: str = "",
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO audit_logs (session_id, actor_id, event_type, detail, created_at)
                VALUES (?, ?, ?, ?, ?);
                """,
                (session_id, actor_id, event_type, detail, time.time()),
            )
            self._conn.commit()

    def list_audit_logs(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?;",
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                logger.exception("Error closing team database")
