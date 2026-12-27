"""Incremental local project retrieval index (lexical RAG, no network needed).

The index stores text chunks per file keyed by the relative path and validated
by ``(mtime_ns, size)`` so only changed files are re-read on refresh.  Search
uses a compact BM25-style scorer over Python identifier-aware tokens.  Data is
written under ``%APPDATA%/DevRoom/rag/<project-hash>.json`` (never inside the
user's project).
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

from app.constants import USER_DATA_ROOT

logger = logging.getLogger(__name__)

IGNORED_DIRS = frozenset({
    "__pycache__", ".git", ".hg", ".svn", ".venv", "venv", "env", "node_modules",
    "dist", "build", ".idea", ".vscode", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    "site-packages", ".tox", ".next", ".cache", "backups",
})
TEXT_EXTENSIONS = frozenset({
    ".py", ".pyw", ".pyi", ".md", ".txt", ".rst", ".json", ".toml", ".yaml", ".yml",
    ".ini", ".cfg", ".html", ".css", ".js", ".ts", ".tsx", ".jsx", ".sql", ".sh",
    ".bat", ".ps1", ".c", ".h", ".cpp", ".hpp", ".java", ".go", ".rs", ".xml",
})
MAX_FILE_BYTES = 512 * 1024
MAX_FILES = 4000
MAX_CHUNK_CHARS = 1400
CHUNK_OVERLAP = 180
_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[\u0600-\u06FF]+|\d+")


def rag_root() -> Path:
    return USER_DATA_ROOT / "rag"


def _project_key(root: Path) -> str:
    return hashlib.sha1(str(root.resolve()).lower().encode("utf-8")).hexdigest()[:16]


def tokenize(text: str) -> list[str]:
    """Lowercase identifier-aware tokens (also splits snake_case parts)."""
    tokens: list[str] = []
    for raw in _TOKEN_RE.findall(text or ""):
        low = raw.lower()
        tokens.append(low)
        if "_" in low:
            tokens.extend(part for part in low.split("_") if part)
    return tokens


def chunk_text(text: str, max_chars: int = MAX_CHUNK_CHARS, overlap: int = CHUNK_OVERLAP) -> list[str]:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return []
    if len(text) <= max_chars:
        return [text]
    chunks: list[str] = []
    start = 0
    length = len(text)
    while start < length:
        end = min(length, start + max_chars)
        if end < length:
            nl = text.rfind("\n", start + max_chars // 2, end)
            if nl > start:
                end = nl
        piece = text[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= length:
            break
        start = max(start + 1, end - overlap)
    return chunks


@dataclass
class SearchHit:
    path: str
    score: float
    text: str
    start_line: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "score": round(self.score, 3),
            "start_line": self.start_line,
            "snippet": self.text[:800],
        }


class LocalProjectIndex:
    """Incrementally maintained chunk index for one project root."""

    def __init__(self, root: Path | str, index_dir: Optional[Path | str] = None) -> None:
        self.root = Path(root).resolve()
        base = Path(index_dir) if index_dir else rag_root()
        base.mkdir(parents=True, exist_ok=True)
        self.index_file = base / f"{_project_key(self.root)}.json"
        self._files: dict[str, dict[str, Any]] = {}
        self._loaded = self._load()

    # ── persistence ──────────────────────────────────────────────────────
    def _load(self) -> bool:
        try:
            data = json.loads(self.index_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(data, dict) or data.get("root") != str(self.root):
            return False
        files = data.get("files")
        if isinstance(files, dict):
            self._files = {str(k): v for k, v in files.items() if isinstance(v, dict)}
            return True
        return False

    def save(self) -> None:
        try:
            data = {"version": 1, "root": str(self.root), "files": self._files}
            tmp = self.index_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.index_file)
        except OSError:
            logger.debug("Could not save RAG index", exc_info=True)

    # ── indexing ─────────────────────────────────────────────────────────
    def _iter_files(self) -> Iterable[tuple[str, Path]]:
        count = 0
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [
                d for d in dirnames
                if d not in IGNORED_DIRS and not d.startswith(".")
            ]
            for name in filenames:
                path = Path(dirpath) / name
                if path.suffix.lower() not in TEXT_EXTENSIONS:
                    continue
                try:
                    if path.is_symlink() or not path.is_file():
                        continue
                    if path.stat().st_size > MAX_FILE_BYTES:
                        continue
                    rel = path.relative_to(self.root).as_posix()
                except (OSError, ValueError):
                    continue
                yield rel, path
                count += 1
                if count >= MAX_FILES:
                    return

    def refresh(self) -> dict[str, int]:
        """Re-index only new/changed files and drop removed ones."""
        added = updated = removed = unchanged = 0
        seen: set[str] = set()
        for rel, path in self._iter_files():
            seen.add(rel)
            try:
                st = path.stat()
            except OSError:
                continue
            stamp = {"mtime_ns": int(st.st_mtime_ns), "size": int(st.st_size)}
            existing = self._files.get(rel)
            if existing and existing.get("mtime_ns") == stamp["mtime_ns"] and existing.get("size") == stamp["size"]:
                unchanged += 1
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            chunks = chunk_text(text)
            self._files[rel] = {
                **stamp,
                "chunks": chunks,
            }
            if existing:
                updated += 1
            else:
                added += 1
        for rel in list(self._files):
            if rel not in seen:
                del self._files[rel]
                removed += 1
        self.save()
        return {"added": added, "updated": updated, "removed": removed, "unchanged": unchanged}

    def ensure_fresh(self) -> None:
        if not self._loaded:
            self.refresh()
            self._loaded = True

    # ── search ───────────────────────────────────────────────────────────
    def stats(self) -> dict[str, int]:
        chunks = sum(len(v.get("chunks") or []) for v in self._files.values())
        return {"files": len(self._files), "chunks": chunks}

    def search(self, query: str, top_k: int = 5, *, max_per_file: int = 2) -> list[SearchHit]:
        query_tokens = [t for t in tokenize(query) if len(t) > 1 or not t.isascii()]
        if not query_tokens:
            return []
        query_set = set(query_tokens)
        docs: list[tuple[str, int, str, Counter[str], int]] = []
        df: Counter[str] = Counter()
        for rel, entry in self._files.items():
            for idx, chunk in enumerate(entry.get("chunks") or []):
                tokens = tokenize(chunk)
                if not tokens:
                    continue
                counts = Counter(tokens)
                docs.append((rel, idx, chunk, counts, len(tokens)))
                for term in query_set:
                    if term in counts:
                        df[term] += 1
        if not docs:
            return []
        n_docs = len(docs)
        avgdl = sum(d[4] for d in docs) / max(1, n_docs)
        k1, b = 1.4, 0.72
        scored: list[SearchHit] = []
        for rel, idx, chunk, counts, dl in docs:
            score = 0.0
            for term in query_set:
                tf = counts.get(term, 0)
                if not tf:
                    continue
                idf = math.log(1.0 + (n_docs - df[term] + 0.5) / (df[term] + 0.5))
                denom = tf + k1 * (1.0 - b + b * dl / max(1.0, avgdl))
                score += idf * (tf * (k1 + 1.0)) / max(1e-9, denom)
            if score <= 0:
                continue
            if query.strip().lower() in chunk.lower():
                score += 1.5
            start_line = 1 + chunk_text_line_offset(chunk, idx)
            scored.append(SearchHit(rel, score, chunk, start_line))
        scored.sort(key=lambda h: (-h.score, h.path))
        results: list[SearchHit] = []
        per_file: Counter[str] = Counter()
        for hit in scored:
            if per_file[hit.path] >= max_per_file:
                continue
            if hit.path in {r.path for r in results} and per_file[hit.path] >= max_per_file:
                continue
            results.append(hit)
            per_file[hit.path] += 1
            if len(results) >= max(1, int(top_k)):
                break
        return results


def chunk_text_line_offset(_chunk: str, idx: int) -> int:
    # Chunks overlap arbitrarily; report an approximate order-based line hint.
    return idx


def format_snippets(hits: list[SearchHit], max_chars: int = 2400) -> str:
    parts: list[str] = []
    used = 0
    for hit in hits:
        block = f"--- {hit.path} (relevance {hit.score:.2f}) ---\n{hit.text[:900]}"
        if used + len(block) > max_chars and parts:
            break
        parts.append(block)
        used += len(block)
    return "\n\n".join(parts)


def build_rag_context(root: Optional[Path | str], query: str, *, top_k: int = 4, max_chars: int = 2400) -> str:
    """Refresh the index and return a prompt-ready context block ('' on failure)."""
    if not root or not str(query or "").strip():
        return ""
    try:
        index = LocalProjectIndex(root)
        index.ensure_fresh()
        hits = index.search(query, top_k=top_k)
        return format_snippets(hits, max_chars=max_chars)
    except Exception:  # noqa: BLE001 — retrieval is best-effort
        logger.debug("RAG context failed", exc_info=True)
        return ""
