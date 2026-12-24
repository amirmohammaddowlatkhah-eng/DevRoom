"""
Host-shared project (Main project) sync for DevRoom Team.

When the host has an active team session and opens a project folder, the
project's text files are shared with every connected member:

* The host's own "Main project" tree shows the real project folder.
* Each client receives a read/write mirror of the host's project inside
  ``%APPDATA%/DevRoom/team_shared/<session>/<project>`` and shows it in the
  "Main project" tab of its file tree.  The client's local workspace (the
  "Local files" tab) is never touched.
* Edits made to shared files travel over the existing CRDT document channel
  (relative paths inside the shared root match the host's workspace paths).

Snapshots are split into batches so each LAN frame stays well below the
protocol payload limit; non-text and oversized files are skipped.
"""
from __future__ import annotations

import base64
import logging
import os
import re
import shutil
import threading
import uuid
from pathlib import Path, PurePosixPath
from typing import Any, Optional

from app.constants import USER_DATA_ROOT
from core.events import Event, get_bus
from core.workspace import get_workspace
from team.manager import TeamManager, get_team_manager
from team.protocol import MessageEnvelope, MessageType, create_message
from team.session import TeamConnectionMode

logger = logging.getLogger(__name__)

# Keep each PROJECT_SHARE envelope comfortably below DEFAULT_MAX_PAYLOAD_BYTES (1 MB).
SHARE_BATCH_BYTES = 384 * 1024
MAX_FILE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 8 * 1024 * 1024
MAX_FILES = 1200

_SHARE_IGNORED_DIRS = {
    "__pycache__", ".git", ".github", ".venv", "venv", "env", "node_modules",
    "dist", "build", "output", ".idea", ".vscode", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", "site-packages", ".tox", ".eggs",
    "resources", "assets",
}

_TEXT_EXTENSIONS = {
    ".py", ".pyw", ".pyi", ".pyx", ".pxd", ".txt", ".md", ".rst", ".json",
    ".jsonc", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".html",
    ".htm", ".css", ".scss", ".sass", ".less", ".js", ".mjs", ".cjs", ".jsx",
    ".ts", ".tsx", ".vue", ".svelte", ".c", ".h", ".cc", ".cpp", ".cxx",
    ".hpp", ".hh", ".cs", ".java", ".kt", ".kts", ".go", ".rs", ".rb", ".php",
    ".pl", ".lua", ".r", ".sql", ".sh", ".bash", ".zsh", ".bat", ".cmd",
    ".ps1", ".xml", ".csv", ".tsv", ".env", ".gitignore", ".gitattributes",
    ".editorconfig", ".dockerignore", ".properties", ".gradle", ".cmake",
    ".tex", ".graphql", ".gql", ".proto", ".tf", ".hcl", ".zig", ".nim",
    ".dart", ".swift", ".scala", ".clj", ".ex", ".exs", ".erl", ".hs",
}

_TEXT_NAMES = {
    "makefile", "dockerfile", "containerfile", "readme", "license", "licence",
    "requirements.txt", "procfile", "gemfile", "rakefile", "justfile",
    ".gitignore", ".gitattributes", ".editorconfig", ".dockerignore", ".env",
}


def _safe_rel_path(rel: str) -> Optional[Path]:
    """Turn a wire path into a safe relative path (no absolute or ``..`` parts)."""
    raw = str(rel or "").replace("\\", "/").strip()
    if not raw:
        return None
    pure = PurePosixPath(raw)
    if pure.is_absolute():
        return None
    parts = [p for p in pure.parts if p not in ("", ".", "..", "/")]
    if not parts or any(":" in p for p in parts):
        return None
    return Path(*parts)


def _is_shareable_file(path: Path) -> bool:
    name = path.name.lower()
    if name in _TEXT_NAMES:
        return True
    return path.suffix.lower() in _TEXT_EXTENSIONS


def _safe_project_dir_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._ -]+", "_", str(name or "")).strip(" .")
    return (cleaned or "project")[:64]


class ProjectShareService:
    """Coordinates host -> clients project snapshots and the mirrored client copy."""

    def __init__(self, manager: Optional[TeamManager] = None) -> None:
        self._manager = manager or get_team_manager()
        self._lock = threading.RLock()
        self._share_id = ""
        self._project_name = ""
        self._host_root: Optional[Path] = None
        self._shared_root: Optional[Path] = None
        self._incoming: dict[str, dict[str, Any]] = {}
        self._manager.add_message_listener(self._on_network_message)
        bus = get_bus()
        bus.subscribe("team.state_changed", self._on_state_changed)
        bus.subscribe("project.opened", self._on_project_opened)

    # ── read API ─────────────────────────────────────────────────────────
    @property
    def shared_root(self) -> Optional[Path]:
        with self._lock:
            root = self._shared_root
        return root if root is not None and root.exists() else None

    @property
    def project_name(self) -> str:
        with self._lock:
            return self._project_name

    @property
    def is_sharing(self) -> bool:
        with self._lock:
            return self._shared_root is not None or self._host_root is not None

    # ── bus events ───────────────────────────────────────────────────────
    def _on_project_opened(self, event: Event) -> None:
        state = self._manager.state
        if state.mode != TeamConnectionMode.HOSTING or not state.is_active:
            return
        path = str((event.payload or {}).get("path") or "").strip()
        root = Path(path) if path else get_workspace().root
        if root is None:
            return
        try:
            self.share_workspace(Path(root))
        except Exception:  # noqa: BLE001
            logger.exception("Failed to share opened project with team")

    def _on_state_changed(self, event: Event) -> None:
        payload = event.payload or {}
        mode = str(payload.get("mode") or "")
        detail = str(payload.get("detail") or "")
        state = self._manager.state
        if mode == TeamConnectionMode.HOSTING.value:
            if detail == "Roster updated" or detail.startswith("Hosting on"):
                with self._lock:
                    host_root = self._host_root
                if host_root is not None and host_root.exists():
                    self._broadcast_snapshot(host_root)
                    return
                ws = get_workspace()
                if detail.startswith("Hosting on") and ws.is_open and ws.root:
                    try:
                        self.share_workspace(Path(ws.root))
                    except Exception:  # noqa: BLE001
                        logger.exception("Failed to share workspace after hosting started")
            return
        if mode in (TeamConnectionMode.OFFLINE.value,) or not state.is_active:
            # Session ended: drop the shared/mirrored project.
            had_share = self.is_sharing
            with self._lock:
                self._host_root = None
                self._shared_root = None
                self._share_id = ""
                self._project_name = ""
                self._incoming.clear()
            if had_share:
                get_bus().publish("team.project.closed", {}, source="team.project_sync")

    # ── host side ────────────────────────────────────────────────────────
    def share_workspace(self, root: Path) -> None:
        """Publish *root* as the team's Main project (host only)."""
        state = self._manager.state
        if state.mode != TeamConnectionMode.HOSTING or not state.is_active:
            return
        root = Path(root).resolve()
        if not root.exists() or not root.is_dir():
            return
        with self._lock:
            self._host_root = root
            self._project_name = root.name
            self._share_id = uuid.uuid4().hex[:12]
            self._shared_root = root
            share_id = self._share_id
            name = self._project_name
        self._broadcast_snapshot(root)
        get_bus().publish(
            "team.project.shared",
            {
                "root": str(root),
                "name": name,
                "host_id": state.local_member_id,
                "local": True,
                "share_id": share_id,
            },
            source="team.project_sync",
        )

    def _collect_files(self, root: Path) -> list[tuple[str, bytes]]:
        collected: list[tuple[str, bytes]] = []
        total = 0
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in _SHARE_IGNORED_DIRS
                and not d.startswith(".")
                and not (Path(dirpath) / d).is_symlink()
            )
            for fname in sorted(filenames):
                if len(collected) >= MAX_FILES:
                    return collected
                path = Path(dirpath) / fname
                try:
                    if path.is_symlink() or not path.is_file():
                        continue
                    if not _is_shareable_file(path):
                        continue
                    size = path.stat().st_size
                    if size > MAX_FILE_BYTES or total + size > MAX_TOTAL_BYTES:
                        continue
                    data = path.read_bytes()
                except OSError:
                    continue
                if b"\x00" in data[:4096]:
                    continue
                rel = path.relative_to(root).as_posix()
                collected.append((rel, data))
                total += size
        return collected

    @staticmethod
    def _build_chunks(files: list[tuple[str, bytes]]) -> list[list[dict[str, str]]]:
        chunks: list[list[dict[str, str]]] = []
        current: list[dict[str, str]] = []
        current_size = 0
        for rel, data in files:
            item = {"path": rel, "data_b64": base64.b64encode(data).decode("ascii")}
            item_size = len(item["data_b64"]) + len(rel) + 64
            if current and current_size + item_size > SHARE_BATCH_BYTES:
                chunks.append(current)
                current = []
                current_size = 0
            current.append(item)
            current_size += item_size
        if current or not chunks:
            chunks.append(current)
        return chunks

    def _broadcast_snapshot(self, root: Path) -> None:
        state = self._manager.state
        if state.mode != TeamConnectionMode.HOSTING or not state.is_active:
            return
        with self._lock:
            share_id = self._share_id or uuid.uuid4().hex[:12]
            self._share_id = share_id
            self._project_name = root.name
        try:
            files = self._collect_files(root)
            chunks = self._build_chunks(files)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to collect project files for sharing")
            return
        total = len(chunks)
        for index, chunk in enumerate(chunks):
            env = create_message(
                MessageType.PROJECT_SHARE,
                state.local_member_id,
                {
                    "action": "snapshot",
                    "share_id": share_id,
                    "project_name": root.name,
                    "chunk_index": index,
                    "chunk_count": total,
                    "files": chunk,
                },
                session_id=state.session.session_id if state.session else "",
            )
            try:
                self._manager.send_message(env)
            except Exception:  # noqa: BLE001
                logger.exception("Failed to broadcast project snapshot chunk %s", index)
                return

    # ── network messages ─────────────────────────────────────────────────
    def _on_network_message(self, env: MessageEnvelope) -> None:
        mt = env.msg_type
        state = self._manager.state
        if mt == MessageType.PROJECT_REQUEST.value:
            if state.mode != TeamConnectionMode.HOSTING or not state.is_active:
                return
            with self._lock:
                root = self._host_root
            if root is not None and root.exists():
                self._broadcast_snapshot(root)
            return
        if mt != MessageType.PROJECT_SHARE.value:
            return
        if state.mode != TeamConnectionMode.CLIENT or not state.is_active:
            return
        if env.sender_id == state.local_member_id:
            return
        payload = env.payload if isinstance(env.payload, dict) else {}
        action = str(payload.get("action") or "")
        if action == "close":
            self._clear_client_mirror()
            return
        if action != "snapshot":
            return
        share_id = str(payload.get("share_id") or "")
        if not share_id:
            return
        try:
            chunk_index = int(payload.get("chunk_index", 0))
            chunk_count = int(payload.get("chunk_count", 1))
        except (TypeError, ValueError):
            return
        if chunk_count <= 0 or chunk_index < 0 or chunk_index >= chunk_count:
            return
        project_name = str(payload.get("project_name") or "project")
        files = payload.get("files") or []
        if not isinstance(files, list):
            return
        with self._lock:
            entry = self._incoming.get(share_id)
            if entry is None:
                # A new share replaces any incomplete or previous snapshot.
                self._incoming = {
                    share_id: {
                        "project_name": project_name,
                        "chunk_count": chunk_count,
                        "chunks": {},
                    }
                }
                entry = self._incoming[share_id]
            entry["chunks"][chunk_index] = files
            if len(entry["chunks"]) < chunk_count:
                return
            ordered: list[dict[str, Any]] = []
            for idx in range(chunk_count):
                part = entry["chunks"].get(idx)
                if part is None:
                    return
                ordered.extend(part)
            self._incoming.pop(share_id, None)
            host_id = env.sender_id
        try:
            root = self._apply_mirror(share_id, project_name, ordered)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to materialize shared project mirror")
            return
        with self._lock:
            self._shared_root = root
            self._host_root = None
            self._share_id = share_id
            self._project_name = project_name
            self._incoming.clear()
        get_bus().publish(
            "team.project.shared",
            {
                "root": str(root),
                "name": project_name,
                "host_id": host_id,
                "local": False,
                "share_id": share_id,
                "file_count": len(ordered),
            },
            source="team.project_sync",
        )

    def _mirror_base(self, share_id: str) -> Path:
        state = self._manager.state
        session_id = state.session.session_id if state.session else "session"
        safe_session = re.sub(r"[^A-Za-z0-9._-]+", "_", session_id) or "session"
        return USER_DATA_ROOT / "team_shared" / safe_session

    def _apply_mirror(
        self, share_id: str, project_name: str, items: list[dict[str, Any]]
    ) -> Path:
        base = self._mirror_base(share_id)
        root = base / _safe_project_dir_name(project_name)
        tmp = base / (root.name + ".tmp-" + share_id[:6])
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True, exist_ok=True)
        for item in items:
            if not isinstance(item, dict):
                continue
            rel = _safe_rel_path(str(item.get("path") or ""))
            if rel is None:
                continue
            try:
                data = base64.b64decode(str(item.get("data_b64") or "").encode("ascii"))
            except Exception:  # noqa: BLE001
                continue
            target = tmp / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        try:
            if root.exists():
                shutil.rmtree(root, ignore_errors=True)
            tmp.rename(root)
        except OSError:
            # Fall back to copying if the old directory could not be replaced.
            shutil.copytree(tmp, root, dirs_exist_ok=True)
            shutil.rmtree(tmp, ignore_errors=True)
        return root

    def _clear_client_mirror(self) -> None:
        with self._lock:
            had_share = self._shared_root is not None or bool(self._incoming)
            self._shared_root = None
            self._project_name = ""
            self._share_id = ""
            self._incoming.clear()
        if had_share:
            get_bus().publish("team.project.closed", {}, source="team.project_sync")


_project_share_service: Optional[ProjectShareService] = None
_project_share_lock = threading.Lock()


def get_project_share_service() -> ProjectShareService:
    global _project_share_service
    if _project_share_service is None:
        with _project_share_lock:
            if _project_share_service is None:
                _project_share_service = ProjectShareService()
    return _project_share_service


def get_shared_project_root() -> Optional[Path]:
    """Return the active Main-project root for this process, if any."""
    svc = _project_share_service
    if svc is None:
        return None
    try:
        return svc.shared_root
    except Exception:  # noqa: BLE001
        return None
