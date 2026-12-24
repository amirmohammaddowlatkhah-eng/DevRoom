"""Fast project-wide file & Python symbol index for the Command Palette.

Pure Python (no Qt imports) so the index can be built on a background thread
and tested headlessly.  Scanning is bounded (file count, symbol count and
per-file size) so even very large repositories stay responsive; the palette
shows commands instantly and files/symbols appear as soon as the background
scan finishes.

It also contains the fuzzy matcher used to rank palette results.
"""
from __future__ import annotations

import ast
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

# Directories that are never useful for quick-open / symbol search.
IGNORED_DIR_NAMES = frozenset(
    {
        "__pycache__",
        ".git",
        ".github",
        ".gitlab",
        ".venv",
        "venv",
        "env",
        ".env",
        "node_modules",
        "dist",
        "build",
        ".idea",
        ".vscode",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        "site-packages",
        ".next",
        ".nuxt",
        ".svelte-kit",
        ".turbo",
        ".parcel-cache",
        ".cache",
        ".eggs",
        "coverage",
        "htmlcov",
        "target",
        "__pypackages__",
    }
)

DEFAULT_MAX_FILES = 20_000
DEFAULT_MAX_SYMBOLS = 40_000
DEFAULT_MAX_SYMBOL_FILE_BYTES = 768 * 1024
_PY_SUFFIXES = frozenset({".py", ".pyw"})


@dataclass(frozen=True)
class FileEntry:
    """One workspace file (relative POSIX path + cached lower-case keys)."""

    rel_path: str
    name: str
    name_lower: str = field(init=False, repr=False, compare=False)
    path_lower: str = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "name_lower", self.name.lower())
        object.__setattr__(self, "path_lower", self.rel_path.lower())


@dataclass(frozen=True)
class SymbolEntry:
    """A Python class / function / method found by the indexer."""

    name: str
    kind: str  # "class" | "function" | "method"
    rel_path: str
    line: int
    col: int = 1
    qualname: str = ""
    name_lower: str = field(init=False, repr=False, compare=False)
    path_lower: str = field(init=False, repr=False, compare=False)
    qual_lower: str = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "name_lower", self.name.lower())
        object.__setattr__(self, "path_lower", self.rel_path.lower())
        object.__setattr__(self, "qual_lower", (self.qualname or self.name).lower())


@dataclass(frozen=True)
class MatchResult:
    """Result of :func:`fuzzy_match`: a ranking score + matched char indexes."""

    score: int
    positions: tuple[int, ...] = ()


# ── fuzzy matching ───────────────────────────────────────────────────────────
def fuzzy_match_lower(
    query_lower: str,
    text_lower: str,
    text_original: Optional[str] = None,
) -> Optional[MatchResult]:
    """Fuzzy-match an already lower-cased query against lower-cased text.

    Ranking prefers exact matches, contiguous substrings (especially at the
    start of a word / path segment) and compact subsequences.  ``positions``
    are indexes into ``text_original`` (used to highlight matched characters).
    """
    q = query_lower.strip()
    if not q:
        return MatchResult(0, ())
    tl = text_lower
    orig = text_original if text_original is not None else text_lower

    # 1) Contiguous substring (exact or prefix).
    idx = tl.find(q)
    if idx != -1:
        positions = tuple(range(idx, idx + len(q)))
        score = 900 - min(idx, 120)
        if idx == 0:
            score += 180
        elif idx > 0 and tl[idx - 1] in "/\\_-. ":
            score += 95
        if len(q) == len(tl):
            score += 220
        score -= min(len(tl), 240) // 4
        return MatchResult(score, positions)

    # 2) Subsequence match with boundary / consecutive bonuses.
    positions_list: list[int] = []
    qi = 0
    score = 260
    prev = -2
    n = len(tl)
    for i, ch in enumerate(tl):
        if ch != q[qi]:
            continue
        if i == prev + 1:
            score += 14
        boundary = i == 0 or tl[i - 1] in "/\\_-. "
        if boundary:
            score += 22
        elif i > 0 and i < len(orig) and orig[i].isupper() and orig[i - 1].islower():
            score += 14  # camelCase boundary
        positions_list.append(i)
        prev = i
        qi += 1
        if qi == len(q):
            break
    if qi < len(q):
        return None
    span = positions_list[-1] - positions_list[0] + 1
    gaps = span - len(q)
    score -= gaps * 2
    score -= min(len(tl), 360) // 6
    score += max(0, 24 - positions_list[0])
    if n == 0:
        return None
    return MatchResult(score, tuple(positions_list))


def fuzzy_match(query: str, text: str) -> Optional[MatchResult]:
    """Case-insensitive fuzzy match of ``query`` against ``text``."""
    return fuzzy_match_lower(query.strip().lower(), text.lower(), text)


# ── Python symbol extraction ─────────────────────────────────────────────────
def _collect_symbols(rel_path: str, source: str) -> list[SymbolEntry]:
    """Return classes/functions/methods found in ``source`` (tolerant of errors)."""
    try:
        tree = ast.parse(source, filename=rel_path)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return []

    out: list[SymbolEntry] = []

    def visit(node: ast.AST, prefix: str, scope_kind: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qual = f"{prefix}.{child.name}" if prefix else child.name
                kind = "method" if scope_kind == "class" else "function"
                out.append(
                    SymbolEntry(
                        name=child.name,
                        kind=kind,
                        rel_path=rel_path,
                        line=int(getattr(child, "lineno", 1)),
                        col=int(getattr(child, "col_offset", 0)) + 1,
                        qualname=qual,
                    )
                )
                visit(child, qual, "function")
            elif isinstance(child, ast.ClassDef):
                qual = f"{prefix}.{child.name}" if prefix else child.name
                out.append(
                    SymbolEntry(
                        name=child.name,
                        kind="class",
                        rel_path=rel_path,
                        line=int(getattr(child, "lineno", 1)),
                        col=int(getattr(child, "col_offset", 0)) + 1,
                        qualname=qual,
                    )
                )
                visit(child, qual, "class")
            else:
                visit(child, prefix, scope_kind)

    try:
        visit(tree, "", "module")
    except RecursionError:
        pass
    return out


# ── project index ────────────────────────────────────────────────────────────
class ProjectIndex:
    """Bounded snapshot of workspace files and Python symbols.

    The full scan runs in a background thread (see ``ProjectIndexWorker`` in
    ``ui.widgets.command_palette``); after it is applied, editor/file events
    update individual files incrementally on the main thread.
    """

    def __init__(self, root: Optional[Path] = None) -> None:
        self.root: Optional[Path] = Path(root).resolve() if root is not None else None
        self.files: list[FileEntry] = []
        self.symbols: list[SymbolEntry] = []
        self.scanned = False
        self.truncated_files = False
        self.truncated_symbols = False
        self.duration_ms = 0.0

    def clear(self) -> None:
        self.files = []
        self.symbols = []
        self.scanned = False
        self.truncated_files = False
        self.truncated_symbols = False

    # ── incremental updates (main thread) ────────────────────────────────
    def _rel_for(self, path: Path | str) -> Optional[str]:
        if self.root is None:
            return None
        try:
            p = Path(path)
            if not p.is_absolute():
                p = self.root / p
            rel = p.resolve().relative_to(self.root).as_posix()
        except (ValueError, OSError):
            return None
        if not rel or rel == ".":
            return None
        return rel

    def remove_file(self, path: Path | str) -> None:
        """Remove one file (or every file under a removed folder) from the index."""
        rel = self._rel_for(path)
        if rel is None:
            return
        prefix = rel + "/"
        self.files = [
            f for f in self.files
            if f.rel_path != rel and not f.rel_path.startswith(prefix)
        ]
        self.symbols = [
            s for s in self.symbols
            if s.rel_path != rel and not s.rel_path.startswith(prefix)
        ]

    def refresh_file(self, path: Path | str) -> None:
        """Add or re-index a single created/changed file (cheap single-file parse)."""
        if self.root is None:
            return
        rel = self._rel_for(path)
        if rel is None:
            return
        self.remove_file(path)
        full = self.root / rel
        try:
            if not full.is_file():
                return
            st = full.stat()
        except OSError:
            return
        parts = rel.split("/")
        if any(part.startswith(".") or part in IGNORED_DIR_NAMES for part in parts[:-1]):
            return
        self.files.append(FileEntry(rel, full.name))
        if (
            full.suffix.lower() in _PY_SUFFIXES
            and st.st_size <= DEFAULT_MAX_SYMBOL_FILE_BYTES
        ):
            try:
                text = full.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return
            syms = _collect_symbols(rel, text)
            if syms:
                self.symbols.extend(syms)

    # ── full scan (safe to call on a worker thread) ──────────────────────
    def scan(
        self,
        *,
        max_files: int = DEFAULT_MAX_FILES,
        max_symbols: int = DEFAULT_MAX_SYMBOLS,
        symbol_file_bytes: int = DEFAULT_MAX_SYMBOL_FILE_BYTES,
        parse_symbols: bool = True,
        cancel: Optional[Callable[[], bool]] = None,
    ) -> None:
        start = time.monotonic()
        root = self.root
        files: list[FileEntry] = []
        symbols: list[SymbolEntry] = []
        truncated_files = False
        truncated_symbols = False

        if root is not None and root.exists():
            try:
                for dirpath, dirnames, filenames in os.walk(root):
                    if cancel is not None and cancel():
                        break
                    dirnames[:] = sorted(
                        d for d in dirnames
                        if d not in IGNORED_DIR_NAMES and not d.startswith(".")
                    )
                    rel_dir = os.path.relpath(dirpath, root)
                    prefix = "" if rel_dir in (".", "") else Path(rel_dir).as_posix() + "/"
                    for fname in sorted(filenames):
                        if len(files) >= max_files:
                            truncated_files = True
                            break
                        rel = prefix + fname
                        files.append(FileEntry(rel, fname))
                        suffix = Path(fname).suffix.lower()
                        if not parse_symbols or suffix not in _PY_SUFFIXES:
                            continue
                        if len(symbols) >= max_symbols:
                            truncated_symbols = True
                            continue
                        try:
                            st = (Path(dirpath) / fname).stat()
                            if st.st_size > symbol_file_bytes:
                                continue
                            text = (Path(dirpath) / fname).read_text(
                                encoding="utf-8", errors="replace"
                            )
                        except OSError:
                            continue
                        found = _collect_symbols(rel, text)
                        if not found:
                            continue
                        if len(symbols) + len(found) > max_symbols:
                            found = found[: max_symbols - len(symbols)]
                            truncated_symbols = True
                        symbols.extend(found)
                    if truncated_files:
                        break
            except OSError:
                pass

        files.sort(key=lambda f: (f.name_lower, f.path_lower))
        symbols.sort(key=lambda s: (s.path_lower, s.line, s.name_lower))
        self.files = files
        self.symbols = symbols
        self.scanned = True
        self.truncated_files = truncated_files
        self.truncated_symbols = truncated_symbols
        self.duration_ms = (time.monotonic() - start) * 1000.0


def scan_project(
    root: Path | str,
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_symbols: int = DEFAULT_MAX_SYMBOLS,
    symbol_file_bytes: int = DEFAULT_MAX_SYMBOL_FILE_BYTES,
    parse_symbols: bool = True,
    cancel: Optional[Callable[[], bool]] = None,
) -> ProjectIndex:
    """Build a fresh :class:`ProjectIndex` for ``root`` (blocking; use a worker)."""
    index = ProjectIndex(root)
    index.scan(
        max_files=max_files,
        max_symbols=max_symbols,
        symbol_file_bytes=symbol_file_bytes,
        parse_symbols=parse_symbols,
        cancel=cancel,
    )
    return index

