"""
Project-root resolution and sandbox helpers for every agent tool.

The AI agent may only work inside one active project root.  Sources are
evaluated in this exact priority order:

1. **Main project** — the team-shared Main project tree
   (``team.project_sync.get_shared_project_root``).
2. **Project selected in Project Management** — the selected project's
   ``workspace_path`` (persisted as ``pm_selected_project`` in the config and
   linked to the store at runtime).
3. **Local file tree** — the folder currently open in the workspace / Local
   files tree (``core.workspace.get_workspace().root``).

A source is only accepted while it still points to an existing directory; an
invalid or missing higher-priority path falls through to the next source.
When no source is available every AI tool call returns a clear
``no_project`` error instead of falling back to the process cwd or the whole
filesystem.
"""
from __future__ import annotations

import contextvars
import fnmatch
import logging
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

logger = logging.getLogger(__name__)

NO_PROJECT_CODE = "no_project"
OUTSIDE_PROJECT_CODE = "outside_project"
NOT_FOUND_CODE = "not_found"
INVALID_PATH_CODE = "invalid_path"

NO_PROJECT_MESSAGE = (
    "No project path is available. Open a main project, select a project "
    "with a workspace folder in Project Management, or open a folder in the "
    "Local files tree before using any agent tool."
)

# Folder names skipped by project-wide searching tools.
IGNORED_DIRS: frozenset[str] = frozenset({
    "__pycache__", ".git", ".hg", ".svn", ".venv", "venv", "env", ".env",
    "node_modules", "dist", "build", ".idea", ".vscode", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", ".tox", ".eggs", "site-packages",
    ".next", ".nuxt", ".cache",
})


class ProjectScopeError(Exception):
    """Raised when a tool cannot resolve a project root or safe path."""

    def __init__(self, message: str, code: str = INVALID_PATH_CODE) -> None:
        super().__init__(message)
        self.code = code


# ── active-root override (used while a tool is executing & in tests) ─────
_active_root: contextvars.ContextVar[Optional[Path]] = contextvars.ContextVar(
    "devroom_active_project_root", default=None
)


@contextmanager
def project_root_scope(root: str | Path) -> Iterator[Path]:
    """Temporarily pin the active project root (sandbox context)."""
    path = Path(root).expanduser().resolve()
    token = _active_root.set(path)
    try:
        yield path
    finally:
        _active_root.reset(token)


# ── source resolvers ─────────────────────────────────────────────────────
def _valid_dir(value) -> Optional[Path]:
    if value is None:
        return None
    try:
        raw = str(value).strip()
        if not raw:
            return None
        p = Path(raw).expanduser()
        if not p.is_absolute():
            return None
        p = p.resolve()
        if p.exists() and p.is_dir():
            return p
    except (OSError, ValueError, RuntimeError):
        return None
    return None


def _main_project_root() -> Optional[Path]:
    """Priority 1: team-shared Main project (host workspace / client mirror)."""
    try:
        from team.project_sync import get_shared_project_root

        return _valid_dir(get_shared_project_root())
    except Exception:  # noqa: BLE001
        logger.debug("Could not resolve main project root", exc_info=True)
        return None


def _pm_selected_project_root() -> Optional[Path]:
    """Priority 2: project currently selected in Project Management."""
    pid = ""
    try:
        from app.config import get_config

        pid = str(get_config().get("pm_selected_project", "") or "").strip()
    except Exception:  # noqa: BLE001
        logger.debug("Could not read pm_selected_project", exc_info=True)
    if not pid:
        return None
    try:
        from core.project_management import get_project_store

        project = get_project_store().get_project(pid)
    except Exception:  # noqa: BLE001
        logger.debug("Could not resolve selected project from store", exc_info=True)
        return None
    if project is None:
        return None
    return _valid_dir(getattr(project, "workspace_path", ""))


def _local_file_tree_root() -> Optional[Path]:
    """Priority 3: folder opened in the local workspace / Local files tree."""
    try:
        from core.workspace import get_workspace

        ws = get_workspace()
        if getattr(ws, "is_open", False):
            return _valid_dir(getattr(ws, "root", None))
    except Exception:  # noqa: BLE001
        logger.debug("Could not resolve local workspace root", exc_info=True)
    return None


def _sources():
    return (
        ("main_project", _main_project_root),
        ("project_management", _pm_selected_project_root),
        ("local_file_tree", _local_file_tree_root),
    )


def get_project_root_info() -> dict:
    """Return ``{root, path, source}`` for the active project root (if any)."""
    active = _active_root.get()
    if active is not None:
        return {"root": str(active), "path": str(active), "source": "active_scope"}
    candidates: dict[str, str] = {}
    chosen = ""
    source = ""
    for name, getter in _sources():
        root = getter()
        candidates[name] = str(root) if root is not None else ""
        if chosen == "" and root is not None:
            chosen = str(root)
            source = name
    return {"root": chosen, "path": chosen, "source": source, "candidates": candidates}


def get_project_root() -> Optional[Path]:
    """Return the highest-priority valid project root, or ``None``."""
    active = _active_root.get()
    if active is not None:
        return active
    for _name, getter in _sources():
        root = getter()
        if root is not None:
            return root
    return None


def require_project_root() -> Path:
    root = get_project_root()
    if root is None:
        raise ProjectScopeError(NO_PROJECT_MESSAGE, NO_PROJECT_CODE)
    return root


def no_project_error() -> dict:
    return {"ok": False, "error": NO_PROJECT_MESSAGE, "code": NO_PROJECT_CODE}


# ── path sandbox ─────────────────────────────────────────────────────────
def _norm(value: str) -> str:
    return os.path.normcase(os.path.normpath(value))


def is_path_within(path: str | Path, root: str | Path) -> bool:
    """True when *path* resolves inside *root* (path traversal safe)."""
    try:
        candidate = Path(path).expanduser().resolve()
        base = Path(root).expanduser().resolve()
        return _is_within(candidate, base)
    except (OSError, ValueError, RuntimeError):
        return False


def _is_within(path: Path, root: Path) -> bool:
    try:
        return os.path.commonpath([_norm(str(path)), _norm(str(root))]) == _norm(str(root))
    except (ValueError, OSError):
        return False


def resolve_project_path(
    path: str | Path = "",
    *,
    must_exist: bool = False,
    root: Optional[Path] = None,
) -> Path:
    """Resolve *path* inside the active project root, rejecting escapes.

    Relative paths are resolved against the project root (never against the
    process cwd).  ``..`` traversal, absolute paths outside the root and
    symlinks pointing outside the root are rejected with ``outside_project``.
    """
    base = Path(root).expanduser().resolve() if root is not None else require_project_root()
    raw = str(path).strip() if path is not None else ""
    try:
        if raw in ("", "."):
            candidate = base
        else:
            expanded = Path(os.path.expandvars(os.path.expanduser(raw)))
            if not expanded.is_absolute():
                expanded = base / expanded
            candidate = expanded.resolve()
    except (OSError, ValueError, RuntimeError) as exc:
        raise ProjectScopeError(f"Invalid path: {path!r} ({exc})", INVALID_PATH_CODE) from exc
    if not _is_within(candidate, base):
        raise ProjectScopeError(
            f"Access denied: '{path}' is outside the active project root '{base}'. "
            "Agent tools may only access files inside the project root.",
            OUTSIDE_PROJECT_CODE,
        )
    if must_exist and not candidate.exists():
        raise ProjectScopeError(f"Path not found inside the project root: {candidate}", NOT_FOUND_CODE)
    return candidate


def relative_project_path(path: str | Path, *, root: Optional[Path] = None) -> str:
    """Return a POSIX-style path relative to the project root."""
    base = Path(root).expanduser().resolve() if root is not None else require_project_root()
    p = resolve_project_path(path, root=base)
    try:
        rel = p.relative_to(base).as_posix()
    except ValueError as exc:
        raise ProjectScopeError(
            f"Access denied: '{path}' is outside the active project root '{base}'.",
            OUTSIDE_PROJECT_CODE,
        ) from exc
    return "" if rel == "." else rel


# ── project file walking ─────────────────────────────────────────────────
def _matches(rel: str, pattern: str) -> bool:
    pat = (pattern or "*").replace("\\", "/").strip() or "*"
    if pat in ("*", "**", "**/*"):
        return True
    if "/" not in pat:
        return fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(rel.rsplit("/", 1)[-1], pat)
    if fnmatch.fnmatch(rel, pat):
        return True
    if pat.startswith("**/") and fnmatch.fnmatch(rel, pat[3:]):
        return True
    return False


def iter_project_files(
    pattern: str = "*",
    *,
    include_hidden: bool = False,
    max_files: int = 5000,
    root: Optional[Path] = None,
) -> Iterator[Path]:
    """Yield files inside the project root matching a glob-ish *pattern*.

    Ignored folders (``.git``, ``__pycache__``, ``node_modules``, virtualenvs,
    build outputs, ...) are skipped, as are symlinks and paths that resolve
    outside the root.
    """
    base = Path(root).resolve() if root is not None else require_project_root()
    emitted = 0
    max_files = max(1, int(max_files)) if max_files else 0
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        current = Path(dirpath)
        kept: list[str] = []
        for d in sorted(dirnames):
            if d in IGNORED_DIRS:
                continue
            if not include_hidden and d.startswith("."):
                continue
            child = current / d
            try:
                if child.is_symlink():
                    continue
            except OSError:
                continue
            kept.append(d)
        dirnames[:] = kept
        for fname in sorted(filenames):
            if not include_hidden and fname.startswith("."):
                continue
            p = current / fname
            try:
                if p.is_symlink():
                    continue
                resolved = p.resolve()
                if not _is_within(resolved, base):
                    continue
                rel = resolved.relative_to(base).as_posix()
            except (OSError, ValueError, RuntimeError):
                continue
            if not _matches(rel, pattern):
                continue
            yield resolved
            emitted += 1
            if max_files and emitted >= max_files:
                return
