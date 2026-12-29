"""
Chunk-based LAN File Transfer Engine for DevRoom Team.
- Never modifies sender's source file
- Never uses CRDT for binary files
- Supports Chunked transfer, SHA-256 hash verification, Pause / Resume / Retry, queue tracking
- Supports two independent modes:
  1. 'copy': independent copy transfer (does not auto-enter Workspace without user choice;
     warns on name collision)
  2. 'workspace': transfer into active shared Workspace (checks permission, confirms overwrite,
     records audit log)
"""
from __future__ import annotations

import base64
import hashlib
import logging
import os
import re
import shutil
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable, Optional

from app.constants import USER_DATA_ROOT
from core.events import Event, get_bus
from core.file_ops import backup_file
from core.workspace import get_workspace
from team.manager import TeamManager, get_team_manager
from team.permissions import Action
from team.protocol import MessageEnvelope, MessageType, create_message

logger = logging.getLogger(__name__)

CHUNK_SIZE = 64 * 1024  # 64 KB chunks for smooth progress & pause/resume
RECEIVED_COPIES_DIR: Path = USER_DATA_ROOT / "team" / "received_files"


class TransferMode(str, Enum):
    COPY = "copy"
    WORKSPACE = "workspace"


@dataclass
class TransferJob:
    transfer_id: str
    filename: str
    total_bytes: int
    sha256: str
    mode: TransferMode
    direction: str  # "outgoing" | "incoming"
    sender_id: str
    target_member_id: str = ""  # "" = broadcast / team / chat
    source_path: str = ""
    dest_path: str = ""
    transferred_bytes: int = 0
    status: str = "queued"  # "queued" | "transferring" | "paused" | "completed" | "failed" | "cancelled"
    error: str = ""
    updated_at: float = field(default_factory=time.time)

    @property
    def progress_percent(self) -> int:
        if self.total_bytes <= 0:
            return 100 if self.status == "completed" else 0
        return min(100, int((self.transferred_bytes / self.total_bytes) * 100))


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            block = f.read(CHUNK_SIZE)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


class FileTransferEngine:
    """Manages outgoing and incoming chunked file transfers over LAN."""

    def __init__(
        self,
        manager: Optional[TeamManager] = None,
        on_overwrite_prompt: Optional[Callable[[Path, TransferMode], bool]] = None,
    ) -> None:
        self._manager = manager or get_team_manager()
        self._on_overwrite_prompt = on_overwrite_prompt
        self._lock = threading.RLock()
        self._jobs: dict[str, TransferJob] = {}
        self._pause_flags: dict[str, threading.Event] = {}
        self._cancel_flags: dict[str, threading.Event] = {}
        self._incoming_buffers: dict[str, Path] = {}
        self._incoming_writers: dict[str, object] = {}

        RECEIVED_COPIES_DIR.mkdir(parents=True, exist_ok=True)
        self._manager.add_message_listener(self._on_network_message)
        get_bus().subscribe("team.state_changed", self._on_session_changed)

    def set_overwrite_handler(self, fn: Optional[Callable[[Path, TransferMode], bool]]) -> None:
        self._on_overwrite_prompt = fn

    def _on_session_changed(self, _event: Event) -> None:
        if not self._manager.state.is_active:
            for ev in self._pause_flags.values():
                ev.set()
            for ev in self._cancel_flags.values():
                ev.set()

    def jobs(self) -> list[TransferJob]:
        with self._lock:
            return list(self._jobs.values())

    def get_job(self, transfer_id: str) -> Optional[TransferJob]:
        with self._lock:
            return self._jobs.get(transfer_id)

    def enqueue_file(
        self,
        file_path: str | Path,
        *,
        mode: TransferMode = TransferMode.COPY,
        target_member_id: str = "",
        rel_subpath: str = "",
    ) -> Optional[TransferJob]:
        if not self._manager.state.is_active:
            return None

        req_action = Action.MANAGE_WORKSPACE if mode == TransferMode.WORKSPACE else Action.SEND_FILE
        if not self._manager.can_local(req_action):
            logger.warning("Permission denied for transfer mode %s", mode.value)
            return None

        src = Path(file_path)
        if not src.exists():
            return None
        if not src.is_file() and not src.is_dir():
            return None

        # If directory was passed, package into a temporary zip in AppData without touching source
        actual_src = src
        display_name = src.name
        bundle_tmp: Optional[Path] = None
        if src.is_dir():
            RECEIVED_COPIES_DIR.mkdir(parents=True, exist_ok=True)
            zip_tmp = RECEIVED_COPIES_DIR / f"bundle_{uuid.uuid4().hex[:12]}.zip"
            try:
                with zipfile.ZipFile(zip_tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    for p in src.rglob("*"):
                        if p.is_file():
                            zf.write(p, arcname=str(p.relative_to(src)))
            except Exception:
                zip_tmp.unlink(missing_ok=True)
                raise
            actual_src = zip_tmp
            bundle_tmp = zip_tmp
            display_name = f"{src.name}.zip"

        total_bytes = actual_src.stat().st_size
        file_hash = compute_file_sha256(actual_src)
        tid = str(uuid.uuid4())
        sender_id = self._manager.state.local_member_id
        prof = self._manager.state.get_member(sender_id)

        job = TransferJob(
            transfer_id=tid,
            filename=display_name,
            total_bytes=total_bytes,
            sha256=file_hash,
            mode=mode,
            direction="outgoing",
            sender_id=sender_id,
            target_member_id=target_member_id,
            source_path=str(actual_src),
            status="queued",
        )

        pause_ev = threading.Event()
        pause_ev.set()  # set = running (not paused)
        cancel_ev = threading.Event()

        with self._lock:
            self._jobs[tid] = job
            self._pause_flags[tid] = pause_ev
            self._cancel_flags[tid] = cancel_ev

        try:
            sess = self._manager.state.session
            self._manager.storage.upsert_transfer(
                tid,
                sess.session_id if sess else "lan",
                sender_id,
                mode.value,
                display_name,
                sha256=file_hash,
                total_bytes=total_bytes,
                transferred_bytes=0,
                status="queued",
            )
        except Exception:  # noqa: BLE001
            pass

        t = threading.Thread(
            target=self._send_worker,
            args=(job, actual_src, rel_subpath, prof.display_name if prof else sender_id, bundle_tmp),
            name=f"DevRoom-Transfer-{tid[:8]}",
            daemon=True,
        )
        t.start()
        self._notify_updated(tid)
        return job

    def pause(self, transfer_id: str) -> None:
        with self._lock:
            ev = self._pause_flags.get(transfer_id)
            job = self._jobs.get(transfer_id)
            if ev and job and job.status == "transferring":
                ev.clear()
                job.status = "paused"
                job.updated_at = time.time()
        self._notify_updated(transfer_id)

    def resume(self, transfer_id: str) -> None:
        with self._lock:
            ev = self._pause_flags.get(transfer_id)
            job = self._jobs.get(transfer_id)
            if ev and job and job.status == "paused":
                job.status = "transferring"
                job.updated_at = time.time()
                ev.set()
        self._notify_updated(transfer_id)

    def cancel(self, transfer_id: str) -> None:
        with self._lock:
            cev = self._cancel_flags.get(transfer_id)
            pev = self._pause_flags.get(transfer_id)
            job = self._jobs.get(transfer_id)
            if cev:
                cev.set()
            if pev:
                pev.set()
            if job and job.status not in ("completed", "failed"):
                job.status = "cancelled"
                job.updated_at = time.time()
        self._notify_updated(transfer_id)

    def _send_worker(
        self,
        job: TransferJob,
        src_path: Path,
        rel_subpath: str,
        sender_name: str,
        bundle_tmp: Optional[Path] = None,
    ) -> None:
        tid = job.transfer_id
        pause_ev = self._pause_flags[tid]
        cancel_ev = self._cancel_flags[tid]
        sess = self._manager.state.session
        sid = sess.session_id if sess else ""
        try:
            self._run_send(job, src_path, rel_subpath, sender_name, tid, pause_ev, cancel_ev, sid)
        finally:
            if bundle_tmp is not None:
                try:
                    bundle_tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    def _run_send(
        self,
        job: TransferJob,
        src_path: Path,
        rel_subpath: str,
        sender_name: str,
        tid: str,
        pause_ev: threading.Event,
        cancel_ev: threading.Event,
        sid: str,
    ) -> None:
        if cancel_ev.is_set():
            with self._lock:
                job.status = "cancelled"
                job.updated_at = time.time()
            self._notify_updated(tid)
            return

        meta_env = create_message(
            MessageType.FILE_TRANSFER_META,
            job.sender_id,
            {
                "transfer_id": tid,
                "filename": job.filename,
                "rel_subpath": rel_subpath,
                "total_bytes": job.total_bytes,
                "sha256": job.sha256,
                "mode": job.mode.value,
                "target_member_id": job.target_member_id,
                "sender_name": sender_name,
            },
            session_id=sid,
        )
        self._dispatch_envelope(meta_env, job.target_member_id)

        with self._lock:
            cancelled = job.status == "cancelled" or cancel_ev.is_set()
            if cancelled:
                job.status = "cancelled"
                job.updated_at = time.time()
            else:
                job.status = "transferring"
                job.updated_at = time.time()
        self._notify_updated(tid)
        if cancelled:
            return

        try:
            with src_path.open("rb") as f:
                seq = 0
                sent_total = 0
                while True:
                    if cancel_ev.is_set():
                        with self._lock:
                            job.status = "cancelled"
                        self._notify_updated(tid)
                        return

                    pause_ev.wait()
                    if cancel_ev.is_set():
                        with self._lock:
                            job.status = "cancelled"
                        self._notify_updated(tid)
                        return

                    chunk = f.read(CHUNK_SIZE)
                    if not chunk:
                        break

                    encoded_chunk = base64.b64encode(chunk).decode("ascii")
                    sent_total += len(chunk)
                    seq += 1

                    chunk_env = create_message(
                        MessageType.FILE_TRANSFER_CHUNK,
                        job.sender_id,
                        {
                            "transfer_id": tid,
                            "seq": seq,
                            "data_b64": encoded_chunk,
                            "transferred_bytes": sent_total,
                            "target_member_id": job.target_member_id,
                        },
                        session_id=sid,
                    )
                    self._dispatch_envelope(chunk_env, job.target_member_id)

                    with self._lock:
                        job.transferred_bytes = sent_total
                        job.updated_at = time.time()
                    self._notify_updated(tid)

            if cancel_ev.is_set():
                with self._lock:
                    job.status = "cancelled"
                    job.updated_at = time.time()
                self._notify_updated(tid)
                return

            done_env = create_message(
                MessageType.FILE_TRANSFER_COMPLETE,
                job.sender_id,
                {
                    "transfer_id": tid,
                    "filename": job.filename,
                    "sha256": job.sha256,
                    "mode": job.mode.value,
                    "target_member_id": job.target_member_id,
                },
                session_id=sid,
            )
            self._dispatch_envelope(done_env, job.target_member_id)

            with self._lock:
                job.transferred_bytes = job.total_bytes
                job.status = "completed"
                job.updated_at = time.time()
            self._notify_updated(tid)

        except Exception as exc:  # noqa: BLE001
            with self._lock:
                job.status = "failed"
                job.error = str(exc)
                job.updated_at = time.time()
            self._notify_updated(tid)

    def _dispatch_envelope(self, env: MessageEnvelope, target_member_id: str) -> None:
        if target_member_id and self._manager._host_server:
            self._manager._host_server.send_to(target_member_id, env)
            return
        self._manager.send_message(env)

    def _on_network_message(self, env: MessageEnvelope) -> None:
        if env.sender_id == self._manager.state.local_member_id:
            return

        p = env.payload or {}
        target_mid = str(p.get("target_member_id") or "")
        local_id = self._manager.state.local_member_id
        if target_mid and target_mid != local_id:
            return

        if env.msg_type == MessageType.FILE_TRANSFER_META.value:
            self._handle_incoming_meta(env, p)
        elif env.msg_type == MessageType.FILE_TRANSFER_CHUNK.value:
            self._handle_incoming_chunk(p)
        elif env.msg_type == MessageType.FILE_TRANSFER_COMPLETE.value:
            self._handle_incoming_complete(env, p)

    @staticmethod
    def _safe_token(value: str, *, fallback: str = "transfer") -> str:
        """Reduce a wire-supplied identifier to a safe single filename component."""
        cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "")).strip("._")
        return cleaned[:80] or fallback

    @classmethod
    def _safe_filename(cls, value: object) -> str:
        raw = str(value or "").replace("\\", "/").rsplit("/", 1)[-1]
        cleaned = cls._safe_token(raw, fallback="")
        if not cleaned:
            return "received.bin"
        return cleaned[:180]

    def _handle_incoming_meta(self, env: MessageEnvelope, p: dict) -> None:
        tid = str(p.get("transfer_id") or "")
        if not tid:
            return
        filename = self._safe_filename(p.get("filename"))
        try:
            total_bytes = max(0, int(p.get("total_bytes") or 0))
        except (TypeError, ValueError):
            total_bytes = 0
        sha256 = str(p.get("sha256") or "")
        raw_mode = str(p.get("mode") or TransferMode.COPY.value)
        mode = TransferMode.WORKSPACE if raw_mode == TransferMode.WORKSPACE.value else TransferMode.COPY

        if not self._manager.can_local(Action.RECEIVE_FILE):
            return

        RECEIVED_COPIES_DIR.mkdir(parents=True, exist_ok=True)
        part_path = RECEIVED_COPIES_DIR / f"{self._safe_token(tid)}_{filename}.part"
        with self._lock:
            old_writer = self._incoming_writers.pop(tid, None)
            if old_writer is not None:
                try:
                    old_writer.close()  # type: ignore[attr-defined]
                except Exception:  # noqa: BLE001
                    pass
            self._incoming_buffers[tid] = part_path
            self._incoming_writers[tid] = part_path.open("wb")
            self._jobs[tid] = TransferJob(
                transfer_id=tid,
                filename=filename,
                total_bytes=total_bytes,
                sha256=sha256,
                mode=mode,
                direction="incoming",
                sender_id=env.sender_id,
                dest_path=str(part_path),
                status="transferring",
            )
        self._notify_updated(tid)

    def _handle_incoming_chunk(self, p: dict) -> None:
        tid = str(p.get("transfer_id") or "")
        b64_data = str(p.get("data_b64") or "")
        if not tid or not b64_data:
            return

        try:
            raw_bytes = base64.b64decode(b64_data.encode("ascii"))
        except Exception:  # noqa: BLE001
            return

        failed = False
        part_path: Optional[Path] = None
        with self._lock:
            writer = self._incoming_writers.get(tid)
            job = self._jobs.get(tid)
            if not writer or not job or job.status != "transferring":
                return
            if job.total_bytes > 0 and job.transferred_bytes + len(raw_bytes) > job.total_bytes:
                # Never let a peer push more bytes than it announced for this transfer.
                self._incoming_writers.pop(tid, None)
                part_path = self._incoming_buffers.pop(tid, None)
                job.status = "failed"
                job.error = "Transfer exceeded its announced size."
                job.updated_at = time.time()
                failed = True
            else:
                writer.write(raw_bytes)
                job.transferred_bytes += len(raw_bytes)
                job.updated_at = time.time()
        if failed:
            try:
                writer.close()  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
            if part_path is not None:
                try:
                    part_path.unlink(missing_ok=True)
                except OSError:
                    pass
        self._notify_updated(tid)

    def _handle_incoming_complete(self, env: MessageEnvelope, p: dict) -> None:
        tid = str(p.get("transfer_id") or "")
        expected_hash = str(p.get("sha256") or "")

        with self._lock:
            writer = self._incoming_writers.pop(tid, None)
            part_path = self._incoming_buffers.pop(tid, None)
            job = self._jobs.get(tid)

        if writer:
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

        if not job or not part_path or not part_path.exists():
            return

        expected_hash = expected_hash or job.sha256
        actual_hash = compute_file_sha256(part_path)
        if expected_hash and actual_hash.lower() != expected_hash.strip().lower():
            try:
                part_path.unlink(missing_ok=True)
            except OSError:
                pass
            with self._lock:
                job.status = "failed"
                job.error = "SHA-256 hash mismatch after transfer."
                job.updated_at = time.time()
            self._notify_updated(tid)
            return

        try:
            final_dest = self._finalize_destination(job, part_path)
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                job.status = "failed"
                job.error = str(exc)
                job.updated_at = time.time()
            self._notify_updated(tid)
            return
        with self._lock:
            job.dest_path = str(final_dest)
            job.status = "completed"
            job.transferred_bytes = job.total_bytes
            job.updated_at = time.time()

        try:
            sess = self._manager.state.session
            self._manager.storage.add_audit_log(
                env.sender_id,
                f"transfer.{job.mode.value}.completed",
                detail=f"{job.filename} -> {final_dest}",
                session_id=sess.session_id if sess else "",
            )
        except Exception:  # noqa: BLE001
            pass

        self._notify_updated(tid)
        get_bus().publish(
            "team.transfer.completed",
            {
                "transfer_id": tid,
                "filename": job.filename,
                "path": str(final_dest),
                "mode": job.mode.value,
                "sender_id": env.sender_id,
            },
            source="transfer",
        )

    def _finalize_destination(self, job: TransferJob, part_path: Path) -> Path:
        """
        Copy mode: places an independent copy in RECEIVED_COPIES_DIR (never auto-mutates workspace).
        Workspace mode: places into active workspace root if permitted and confirmed on overwrite.
        """
        ws = get_workspace()
        if job.mode == TransferMode.WORKSPACE and ws.is_open and ws.root and self._manager.can_local(Action.MANAGE_WORKSPACE):
            target = (ws.root / job.filename).resolve()
            if ws.root.resolve() in target.parents or target.parent == ws.root.resolve():
                if target.exists():
                    allow_overwrite = True
                    if self._on_overwrite_prompt:
                        allow_overwrite = bool(self._on_overwrite_prompt(target, TransferMode.WORKSPACE))
                    if not allow_overwrite:
                        target = self._unique_target(ws.root, f"team_{job.filename}")
                    else:
                        backup_file(target)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(part_path), str(target))
                return target

        # Default safe Copy mode destination (never overwrite an existing received file)
        RECEIVED_COPIES_DIR.mkdir(parents=True, exist_ok=True)
        copy_target = self._unique_target(RECEIVED_COPIES_DIR, job.filename)
        shutil.move(str(part_path), str(copy_target))
        return copy_target

    @staticmethod
    def _unique_target(directory: Path, filename: str) -> Path:
        """Return a non-existing path inside *directory* derived from *filename*."""
        candidate = directory / filename
        if not candidate.exists():
            return candidate
        stem = candidate.stem
        suffix = candidate.suffix
        index = 1
        while True:
            alternative = directory / f"{stem}_{index}{suffix}"
            if not alternative.exists():
                return alternative
            index += 1

    def save_copy_to(self, transfer_id: str, dest_file: str | Path) -> bool:
        job = self.get_job(transfer_id)
        if not job or not job.dest_path:
            return False
        src = Path(job.dest_path)
        if not src.exists():
            return False
        dst = Path(dest_file)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return True

    def import_copy_into_workspace(self, transfer_id: str, allow_overwrite: bool = False) -> Optional[Path]:
        ws = get_workspace()
        if not ws.is_open or not ws.root:
            return None
        job = self.get_job(transfer_id)
        if not job or not job.dest_path:
            return None
        src = Path(job.dest_path)
        if not src.exists():
            return None
        dst = ws.root / job.filename
        if dst.exists() and not allow_overwrite:
            return None
        if dst.exists():
            backup_file(dst)
        shutil.copy2(src, dst)
        return dst

    def _notify_updated(self, transfer_id: str) -> None:
        get_bus().publish(
            "team.transfer.updated",
            {"transfer_id": transfer_id},
            source="transfer",
        )


_transfer_engine: Optional[FileTransferEngine] = None


def get_transfer_engine() -> FileTransferEngine:
    global _transfer_engine
    if _transfer_engine is None:
        _transfer_engine = FileTransferEngine()
    return _transfer_engine
