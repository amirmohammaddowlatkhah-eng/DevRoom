"""Regression tests for the LAN file transfer engine."""
from __future__ import annotations

import hashlib
import threading
import time
from types import SimpleNamespace

from team.protocol import MessageType, create_message
from team.transfer import engine as transfer_engine
from team.transfer.engine import FileTransferEngine


class _FakeStorage:
    def __init__(self) -> None:
        self.audits: list[tuple] = []

    def upsert_transfer(self, *args, **kwargs) -> None:
        pass

    def add_audit_log(self, *args, **kwargs) -> None:
        self.audits.append((args, kwargs))


class _FakeSession:
    session_id = "session-1"
    host_id = "host-1"


class _FakeState:
    def __init__(self) -> None:
        self.is_active = True
        self.local_member_id = "local-1"
        self.session = _FakeSession()

    def get_member(self, member_id: str):
        return SimpleNamespace(display_name="Local User")


class _FakeManager:
    def __init__(self) -> None:
        self.state = _FakeState()
        self.storage = _FakeStorage()
        self._host_server = None
        self.sent: list = []
        self.on_send = None

    def can_local(self, action) -> bool:
        return True

    def add_message_listener(self, cb) -> None:
        pass

    def send_message(self, env) -> bool:
        self.sent.append(env)
        if self.on_send is not None:
            self.on_send(env)
        return True


def _make_engine(monkeypatch, tmp_path):
    monkeypatch.setattr(transfer_engine, "RECEIVED_COPIES_DIR", tmp_path)
    manager = _FakeManager()
    engine = FileTransferEngine.__new__(FileTransferEngine)
    engine._manager = manager
    engine._on_overwrite_prompt = None
    engine._lock = threading.RLock()
    engine._jobs = {}
    engine._pause_flags = {}
    engine._cancel_flags = {}
    engine._incoming_buffers = {}
    engine._incoming_writers = {}
    return engine, manager


def _wait_for(predicate, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_incoming_transfer_sanitizes_wire_paths(monkeypatch, tmp_path):
    engine, _ = _make_engine(monkeypatch, tmp_path)
    payload = b"hello"
    tid = r"..\..\escape"
    digest = hashlib.sha256(payload).hexdigest()
    meta = {"transfer_id": tid, "filename": r"..\..\notes.txt", "total_bytes": len(payload), "sha256": digest}
    engine._handle_incoming_meta(SimpleNamespace(sender_id="remote-1"), meta)

    part_path = engine._incoming_buffers[tid]
    assert part_path.parent == tmp_path
    assert ".." not in part_path.name
    assert engine.get_job(tid).filename == "notes.txt"

    engine._handle_incoming_chunk({"transfer_id": tid, "data_b64": "aGVsbG8="})
    engine._handle_incoming_complete(SimpleNamespace(sender_id="remote-1"), {"transfer_id": tid})

    job = engine.get_job(tid)
    assert job.status == "completed"
    dest = tmp_path / "notes.txt"
    assert dest.read_bytes() == payload
    assert not list(tmp_path.glob("*.part"))
    assert not (tmp_path.parent / "notes.txt").exists()


def test_hash_mismatch_removes_partial_file(monkeypatch, tmp_path):
    engine, _ = _make_engine(monkeypatch, tmp_path)
    payload = b"hello"
    tid = "tid-mismatch"
    meta = {"transfer_id": tid, "filename": "bad.txt", "total_bytes": len(payload), "sha256": "0" * 64}
    engine._handle_incoming_meta(SimpleNamespace(sender_id="remote-1"), meta)
    engine._handle_incoming_chunk({"transfer_id": tid, "data_b64": "aGVsbG8="})
    engine._handle_incoming_complete(SimpleNamespace(sender_id="remote-1"), {"transfer_id": tid})

    job = engine.get_job(tid)
    assert job.status == "failed"
    assert "mismatch" in job.error.lower()
    assert not list(tmp_path.glob("*.part"))
    assert not (tmp_path / "bad.txt").exists()
    assert tid not in engine._incoming_writers


def test_complete_without_hash_uses_meta_hash(monkeypatch, tmp_path):
    engine, _ = _make_engine(monkeypatch, tmp_path)
    tid = "tid-meta-hash"
    meta = {
        "transfer_id": tid,
        "filename": "meta.txt",
        "total_bytes": 5,
        "sha256": hashlib.sha256(b"other").hexdigest(),
    }
    engine._handle_incoming_meta(SimpleNamespace(sender_id="remote-1"), meta)
    engine._handle_incoming_chunk({"transfer_id": tid, "data_b64": "aGVsbG8="})
    engine._handle_incoming_complete(SimpleNamespace(sender_id="remote-1"), {"transfer_id": tid})

    assert engine.get_job(tid).status == "failed"
    assert not (tmp_path / "meta.txt").exists()


def test_oversized_chunk_is_rejected_and_cleaned_up(monkeypatch, tmp_path):
    engine, _ = _make_engine(monkeypatch, tmp_path)
    tid = "tid-too-big"
    meta = {"transfer_id": tid, "filename": "big.txt", "total_bytes": 3, "sha256": ""}
    engine._handle_incoming_meta(SimpleNamespace(sender_id="remote-1"), meta)
    engine._handle_incoming_chunk({"transfer_id": tid, "data_b64": "aGVsbG8="})  # 5 bytes

    job = engine.get_job(tid)
    assert job.status == "failed"
    assert tid not in engine._incoming_writers
    assert not list(tmp_path.glob("*.part"))


def test_received_copy_never_overwrites_existing_file(monkeypatch, tmp_path):
    engine, _ = _make_engine(monkeypatch, tmp_path)
    (tmp_path / "report.txt").write_bytes(b"original")
    payload = b"incoming"
    digest = hashlib.sha256(payload).hexdigest()
    for tid, data_b64 in (("t1", "aW5jb21pbmc="),):
        meta = {"transfer_id": tid, "filename": "report.txt", "total_bytes": len(payload), "sha256": digest}
        engine._handle_incoming_meta(SimpleNamespace(sender_id="remote-1"), meta)
        engine._handle_incoming_chunk({"transfer_id": tid, "data_b64": data_b64})
        engine._handle_incoming_complete(SimpleNamespace(sender_id="remote-1"), {"transfer_id": tid})
        job = engine.get_job(tid)
        assert job.status == "completed"
        assert job.dest_path != str(tmp_path / "report.txt")

    assert (tmp_path / "report.txt").read_bytes() == b"original"
    assert (tmp_path / "report_1.txt").read_bytes() == payload


def test_directory_transfer_is_zipped_and_bundle_is_cleaned(monkeypatch, tmp_path):
    engine, manager = _make_engine(monkeypatch, tmp_path)
    src_dir = tmp_path / "src" / "folder"
    src_dir.mkdir(parents=True)
    (src_dir / "a.txt").write_text("alpha", encoding="utf-8")

    job = engine.enqueue_file(src_dir)
    assert job is not None
    assert job.filename == "folder.zip"
    assert job.total_bytes > 0

    assert _wait_for(lambda: job.status in ("completed", "failed"))
    assert job.status == "completed"
    assert not list(tmp_path.glob("bundle_*.zip"))
    types = [env.msg_type for env in manager.sent]
    assert MessageType.FILE_TRANSFER_COMPLETE.value in types


def test_cancel_during_last_chunk_does_not_complete(monkeypatch, tmp_path):
    engine, manager = _make_engine(monkeypatch, tmp_path)
    src = tmp_path / "single.bin"
    src.write_bytes(b"x" * 10)

    job = engine.enqueue_file(src)
    assert job is not None

    def _cancel_on_chunk(env) -> None:
        if env.msg_type == MessageType.FILE_TRANSFER_CHUNK.value:
            engine.cancel(job.transfer_id)

    manager.on_send = _cancel_on_chunk

    assert _wait_for(lambda: job.status in ("cancelled", "completed", "failed"))
    assert job.status == "cancelled"
    assert not any(
        env.msg_type == MessageType.FILE_TRANSFER_COMPLETE.value for env in manager.sent
    )
