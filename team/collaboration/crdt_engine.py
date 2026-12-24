"""
CRDT Document Engine for DevRoom Team text collaboration.
Uses `pycrdt` (Yrs/Yjs bindings, `Doc` / `Text`) when installed, and falls back
to a deterministic three-way text merge (base + snapshot) otherwise, so
concurrent edits converge in both modes.

Initial content is seeded through a deterministic client id derived from
(doc_id, initial_text): replicas that start from the same file content create
identical CRDT structs for that content, which Yjs deduplicates on merge.
Every later local edit uses this replica's own random client id, so concurrent
edits merge without id collisions.

Binary files must never be passed to this engine.
"""
from __future__ import annotations

import base64
import difflib
import hashlib
import logging
import threading
from dataclasses import dataclass
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

try:
    from pycrdt import Doc as _PyCrdtDoc  # type: ignore[import-not-found]
    from pycrdt import Text as _PyCrdtText  # type: ignore[import-not-found]

    _HAS_PYCRDT = True
except Exception:  # noqa: BLE001
    _PyCrdtDoc = None
    _PyCrdtText = None
    _HAS_PYCRDT = False


def _seed_client_id(doc_id: str, initial_text: str) -> int:
    """Deterministic Yjs client id used only for seeding the shared initial text."""
    digest = hashlib.blake2b(
        f"{doc_id}\0{initial_text}".encode("utf-8"), digest_size=4
    ).digest()
    return int.from_bytes(digest, "big") or 1


def _encode_pycrdt_update(doc: Any) -> bytes:
    """Return the full state of a pycrdt document.

    pycrdt >= 0.14 exposes ``get_update()``; older builds used ``encode_update()``.
    """
    for method_name in ("get_update", "encode_update"):
        method = getattr(doc, method_name, None)
        if callable(method):
            return bytes(method())
    raise AttributeError("pycrdt Doc exposes neither get_update() nor encode_update()")


# ── Fallback: deterministic three-way text merge ─────────────────────────
# A hunk is (start, end, replacement) in base-text coordinates; start == end
# means a pure insertion at `start`.
_Hunk = tuple[int, int, str]
_TaggedHunk = tuple[int, int, str, int]


def _text_hunks(base: str, other: str) -> list[_Hunk]:
    if base == other:
        return []
    matcher = difflib.SequenceMatcher(None, base, other, autojunk=False)
    return [
        (i1, i2, other[j1:j2])
        for tag, i1, i2, j1, j2 in matcher.get_opcodes()
        if tag != "equal"
    ]


def _hunks_conflict(a: _Hunk | _TaggedHunk, b: _Hunk | _TaggedHunk) -> bool:
    s1, e1 = a[0], a[1]
    s2, e2 = b[0], b[1]
    if s1 == e1 and s2 == e2:
        return s1 == s2
    if s1 == e1:
        return s2 < s1 < e2
    if s2 == e2:
        return s1 < s2 < e1
    return max(s1, s2) < min(e1, e2)


def _apply_hunks(base: str, span_start: int, span_end: int, hunks: list[_Hunk]) -> str:
    parts: list[str] = []
    cursor = span_start
    for start, end, text in sorted(hunks, key=lambda h: (h[0], h[1])):
        parts.append(base[cursor:start])
        parts.append(text)
        cursor = end
    parts.append(base[cursor:span_end])
    return "".join(parts)


def merge_text_concurrent(base: str, local: str, remote: str) -> str:
    """Merge two texts derived from the same `base` deterministically.

    The result is symmetric in (local, remote), so every replica converges to
    the same text regardless of update arrival order. Non-overlapping edits
    are combined; overlapping edits are resolved by a deterministic
    lexicographic tie-break instead of diverging.
    """
    if local == remote:
        return local
    if local == base:
        return remote
    if remote == base:
        return local

    tagged: list[_TaggedHunk] = [
        (s, e, t, 0) for s, e, t in _text_hunks(base, local)
    ] + [(s, e, t, 1) for s, e, t in _text_hunks(base, remote)]
    tagged.sort(key=lambda h: (h[0], h[1], h[3]))

    clusters: list[list[_TaggedHunk]] = []
    for hunk in tagged:
        if clusters:
            current = clusters[-1]
            if any(
                other[3] != hunk[3] and _hunks_conflict(hunk, other)
                for other in current
            ):
                current.append(hunk)
                continue
        clusters.append([hunk])

    out: list[str] = []
    cursor = 0
    for cluster in clusters:
        span_start = min(h[0] for h in cluster)
        span_end = max(h[1] for h in cluster)
        out.append(base[cursor:span_start])
        sides = sorted({h[3] for h in cluster})
        candidates = [
            _apply_hunks(
                base,
                span_start,
                span_end,
                [(h[0], h[1], h[2]) for h in cluster if h[3] == side],
            )
            for side in sides
        ]
        out.append(candidates[0] if len(candidates) == 1 else max(candidates))
        cursor = span_end
    out.append(base[cursor:])
    return "".join(out)


@dataclass(frozen=True)
class TextOp:
    """Represents a deterministic text edit operation: delete `delete_len` at `pos`, then insert `insert_text`."""

    op_id: str
    replica_id: str
    seq: int
    pos: int
    delete_len: int
    insert_text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "op_id": self.op_id,
            "replica_id": self.replica_id,
            "seq": self.seq,
            "pos": self.pos,
            "delete_len": self.delete_len,
            "insert_text": self.insert_text,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TextOp":
        return cls(
            op_id=str(data.get("op_id") or ""),
            replica_id=str(data.get("replica_id") or ""),
            seq=int(data.get("seq") or 0),
            pos=max(0, int(data.get("pos") or 0)),
            delete_len=max(0, int(data.get("delete_len") or 0)),
            insert_text=str(data.get("insert_text") or ""),
        )


def compute_minimal_text_op(
    old_text: str,
    new_text: str,
    *,
    replica_id: str,
    seq: int,
    op_id: str,
) -> Optional[TextOp]:
    """Compute a minimal single-span replacement operation between old_text and new_text."""
    if old_text == new_text:
        return None

    matcher = difflib.SequenceMatcher(None, old_text, new_text, autojunk=False)
    opcodes = [tag for tag in matcher.get_opcodes() if tag[0] != "equal"]
    if not opcodes:
        return None

    first_i1 = opcodes[0][1]
    last_i2 = opcodes[-1][2]
    first_j1 = opcodes[0][3]
    last_j2 = opcodes[-1][4]

    return TextOp(
        op_id=op_id,
        replica_id=replica_id,
        seq=seq,
        pos=first_i1,
        delete_len=max(0, last_i2 - first_i1),
        insert_text=new_text[first_j1:last_j2],
    )


class CrdtDocument:
    """Collaborative text document backed by pycrdt, or a deterministic text merge fallback."""

    def __init__(self, doc_id: str, replica_id: str, initial_text: str = "") -> None:
        self.doc_id = doc_id
        self.replica_id = replica_id
        self._lock = threading.RLock()
        self._seq = 0
        self._seen_ops: set[str] = set()
        self._text = initial_text
        # Fallback merge state: a seed text plus every operation seen so far.
        # The visible text is a pure function of (seed, sorted op set), so all
        # replicas replay the same log in the same (Lamport, replica, op_id)
        # order and converge regardless of network arrival order.
        self._clock = 0
        self._fallback_seed = initial_text
        self._fallback_ops: dict[str, dict[str, Any]] = {}
        self._use_pycrdt = bool(
            _HAS_PYCRDT and _PyCrdtDoc is not None and _PyCrdtText is not None
        )
        self._py_doc: Any = None
        self._py_text: Any = None
        if self._use_pycrdt:
            self._init_pycrdt(initial_text)

    def _disable_pycrdt(self, reason: str, *, exc_info: bool = False) -> None:
        if self._use_pycrdt:
            logger.warning(
                "pycrdt disabled for %s (%s); using text merge fallback",
                self.doc_id,
                reason,
                exc_info=exc_info,
            )
            self._fallback_seed = self._text
            self._fallback_ops.clear()
        self._use_pycrdt = False
        self._py_doc = None
        self._py_text = None

    def _init_pycrdt(self, text: str) -> None:
        """Create pycrdt state whose shared seed is deterministic for (doc_id, text).

        The seed is written by a throw-away document with a fixed client id, then
        applied to a fresh document that keeps its own random client id for all
        later local edits.
        """
        try:
            seed_doc = _PyCrdtDoc(client_id=_seed_client_id(self.doc_id, text))
            seed_doc["content"] = _PyCrdtText(text)
            doc = _PyCrdtDoc()
            doc.apply_update(_encode_pycrdt_update(seed_doc))
            root = doc.get("content", type=_PyCrdtText)
            if root is None:
                raise RuntimeError("pycrdt document root was not created")
            self._py_doc = doc
            self._py_text = root
            self._use_pycrdt = True
        except Exception:  # noqa: BLE001
            self._disable_pycrdt("failed to initialise document", exc_info=True)

    def _replace_pycrdt_text(self, new_text: str, old_len: int) -> None:
        """Rewrite the whole pycrdt text as a local edit so peers receive it as CRDT ops."""
        if not (self._use_pycrdt and self._py_text is not None):
            self._text = new_text
            return
        try:
            if old_len > 0:
                del self._py_text[0:old_len]
            if new_text:
                self._py_text.insert(0, new_text)
            self._text = str(self._py_text)
        except Exception:  # noqa: BLE001
            self._disable_pycrdt("text replacement failed", exc_info=True)
            self._text = new_text

    @property
    def backend_name(self) -> str:
        return "pycrdt" if self._use_pycrdt else "fallback_crdt"

    def get_text(self) -> str:
        with self._lock:
            if self._use_pycrdt and self._py_text is not None:
                return str(self._py_text)
            return self._text

    def reset_text(self, text: str) -> None:
        with self._lock:
            self._text = text
            self._fallback_seed = text
            self._fallback_ops.clear()
            if self._use_pycrdt:
                self._init_pycrdt(text)

    def _replay_fallback(self) -> str:
        """Recompute fallback text from the seed and the sorted operation log."""
        text = self._fallback_seed
        ordered = sorted(
            self._fallback_ops.values(),
            key=lambda item: (item["clock"], item["replica_id"], item["op_id"]),
        )
        for item in ordered:
            text = merge_text_concurrent(item["base"], text, item["snapshot"])
        return text

    def _record_fallback_op(
        self,
        op_id: str,
        replica_id: str,
        clock: int,
        base: str,
        snapshot: str,
    ) -> None:
        key = op_id or f"__anon_{len(self._fallback_ops)}"
        self._fallback_ops[key] = {
            "op_id": key,
            "replica_id": replica_id,
            "clock": max(0, int(clock)),
            "base": base,
            "snapshot": snapshot,
        }

    def apply_local_change(
        self,
        pos: int,
        delete_len: int,
        insert_text: str,
        op_id: str,
    ) -> dict[str, Any]:
        """Apply a local edit and return a serializable CRDT update payload."""
        with self._lock:
            self._seq += 1
            seq = self._seq
            self._seen_ops.add(op_id)

            base_text = self.get_text()
            safe_pos = max(0, min(int(pos), len(base_text)))
            safe_del = max(0, min(int(delete_len), len(base_text) - safe_pos))
            insert_text = str(insert_text)
            self._clock += 1

            new_text: Optional[str] = None
            if self._use_pycrdt and self._py_text is not None:
                try:
                    if safe_del > 0:
                        del self._py_text[safe_pos : safe_pos + safe_del]
                    if insert_text:
                        self._py_text.insert(safe_pos, insert_text)
                    self._text = str(self._py_text)
                    new_text = self._text
                except Exception:  # noqa: BLE001
                    self._disable_pycrdt("local edit failed", exc_info=True)

            if new_text is None:
                new_text = (
                    base_text[:safe_pos]
                    + insert_text
                    + base_text[safe_pos + safe_del :]
                )
                self._text = new_text
                if not self._use_pycrdt:
                    self._record_fallback_op(
                        op_id, self.replica_id, self._clock, base_text, new_text
                    )

            op = TextOp(
                op_id=op_id,
                replica_id=self.replica_id,
                seq=seq,
                pos=safe_pos,
                delete_len=safe_del,
                insert_text=insert_text,
            )
            payload: dict[str, Any] = {
                "doc_id": self.doc_id,
                "engine": self.backend_name,
                "op": op.to_dict(),
                "clock": self._clock,
                "base": base_text,
                "snapshot": self._text,
            }
            if self._use_pycrdt and self._py_doc is not None:
                try:
                    update_bytes = _encode_pycrdt_update(self._py_doc)
                    payload["crdt_update_b64"] = base64.b64encode(update_bytes).decode("ascii")
                except Exception:  # noqa: BLE001
                    self._disable_pycrdt("update encoding failed", exc_info=True)
                    payload["engine"] = "fallback_crdt"
                    self._record_fallback_op(
                        op_id, self.replica_id, self._clock, base_text, self._text
                    )
            return payload

    def apply_remote_update(self, payload: dict[str, Any]) -> tuple[bool, str]:
        """
        Apply a remote update payload.
        Returns (applied, resulting_text). Deduplicates already-seen operations to prevent loops.
        """
        with self._lock:
            op_raw = payload.get("op")
            if isinstance(op_raw, dict):
                op = TextOp.from_dict(op_raw)
                if op.op_id and op.op_id in self._seen_ops:
                    return False, self.get_text()
                if op.op_id:
                    self._seen_ops.add(op.op_id)

                b64_update = payload.get("crdt_update_b64")
                if (
                    self._use_pycrdt
                    and self._py_doc is not None
                    and isinstance(b64_update, str)
                    and b64_update
                ):
                    try:
                        raw_upd = base64.b64decode(b64_update.encode("ascii"))
                        self._py_doc.apply_update(raw_upd)
                        if self._py_text is not None:
                            self._text = str(self._py_text)
                            return True, self._text
                    except Exception:  # noqa: BLE001
                        logger.warning(
                            "Could not apply CRDT update for %s; using text merge",
                            self.doc_id,
                            exc_info=True,
                        )

                local_text = self.get_text()
                base = payload.get("base")
                snapshot = payload.get("snapshot")
                remote_clock = max(0, int(payload.get("clock") or 0))
                self._clock = max(self._clock, remote_clock)

                if isinstance(base, str) and isinstance(snapshot, str):
                    if self._use_pycrdt:
                        merged = merge_text_concurrent(base, local_text, snapshot)
                        if merged != local_text:
                            self._replace_pycrdt_text(merged, len(local_text))
                    else:
                        self._record_fallback_op(
                            op.op_id, op.replica_id, remote_clock, base, snapshot
                        )
                        self._text = self._replay_fallback()
                else:
                    # Legacy peer without a base snapshot: best-effort positional apply.
                    adj_pos = min(op.pos, len(local_text))
                    adj_del = min(op.delete_len, max(0, len(local_text) - adj_pos))
                    merged = (
                        local_text[:adj_pos]
                        + op.insert_text
                        + local_text[adj_pos + adj_del :]
                    )
                    if merged != local_text:
                        if self._use_pycrdt:
                            self._replace_pycrdt_text(merged, len(local_text))
                        else:
                            self._clock += 1
                            self._record_fallback_op(
                                op.op_id,
                                op.replica_id or self.replica_id,
                                self._clock,
                                local_text,
                                merged,
                            )
                            self._text = self._replay_fallback()
                return True, self.get_text()

            snap = payload.get("snapshot")
            if isinstance(snap, str) and snap != self.get_text():
                old_len = len(self.get_text())
                if self._use_pycrdt:
                    self._replace_pycrdt_text(snap, old_len)
                else:
                    self._text = snap
                    self._fallback_seed = snap
                    self._fallback_ops.clear()
                return True, self.get_text()

            return False, self.get_text()


class CrdtEngine:
    """Manages per-file CRDT documents and routes LAN `collab.doc_sync` frames."""

    def __init__(self, replica_id: str = "local") -> None:
        self._replica_id = replica_id
        self._lock = threading.RLock()
        self._docs: dict[str, CrdtDocument] = {}
        self._remote_callbacks: list[Callable[[str, dict[str, Any]], None]] = []

    def set_replica_id(self, replica_id: str) -> None:
        if replica_id:
            self._replica_id = replica_id

    def get_or_create_doc(self, doc_id: str, initial_text: str = "") -> CrdtDocument:
        with self._lock:
            doc = self._docs.get(doc_id)
            if doc is None:
                doc = CrdtDocument(doc_id=doc_id, replica_id=self._replica_id, initial_text=initial_text)
                self._docs[doc_id] = doc
            return doc

    def register_remote_listener(self, cb: Callable[[str, dict[str, Any]], None]) -> None:
        with self._lock:
            if cb not in self._remote_callbacks:
                self._remote_callbacks.append(cb)

    def unregister_remote_listener(self, cb: Callable[[str, dict[str, Any]], None]) -> None:
        with self._lock:
            if cb in self._remote_callbacks:
                self._remote_callbacks.remove(cb)

    def handle_remote_sync(self, payload: dict[str, Any]) -> None:
        doc_id = str(payload.get("doc_id") or "")
        if not doc_id:
            return
        doc = self.get_or_create_doc(doc_id)
        applied, _text = doc.apply_remote_update(payload)
        if not applied:
            return
        with self._lock:
            listeners = list(self._remote_callbacks)
        for cb in listeners:
            try:
                cb(doc_id, payload)
            except Exception:  # noqa: BLE001
                logger.warning("CRDT remote listener failed for %s", doc_id, exc_info=True)


_crdt_engine: Optional[CrdtEngine] = None


def get_crdt_engine() -> CrdtEngine:
    global _crdt_engine
    if _crdt_engine is None:
        _crdt_engine = CrdtEngine()
    return _crdt_engine
