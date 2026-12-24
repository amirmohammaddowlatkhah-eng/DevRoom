"""
Project model.
Represents a Python project with a lightweight index of its files.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from core.file_ops import iter_python_files

logger = logging.getLogger(__name__)

# Folders we ignore when scanning
IGNORED_DIRS = {
    "__pycache__", ".git", ".venv", "venv", "env", ".env",
    "node_modules", "dist", "build", ".idea", ".vscode", ".pytest_cache",
}


@dataclass
class ProjectFile:
    """A single file in the project index."""
    path: str
    name: str
    size: int
    is_python: bool


@dataclass
class Project:
    """Lightweight project model."""
    root: Path
    files: list[ProjectFile] = field(default_factory=list)

    @classmethod
    def scan(cls, root: str | Path) -> "Project":
        """Scan a directory and build a file index."""
        r = Path(root).resolve()
        proj = cls(root=r)
        try:
            for entry in sorted(r.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower())):
                if entry.is_dir():
                    if entry.name in IGNORED_DIRS or entry.name.startswith("."):
                        continue
                    for py in iter_python_files(entry):
                        proj._add_file(py, r)
                elif entry.is_file() and not entry.name.startswith("."):
                    proj._add_file(entry, r)
        except Exception:  # noqa: BLE001
            logger.exception("Project scan failed for %s", r)
        return proj

    def _add_file(self, path: Path, root: Path) -> None:
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        self.files.append(ProjectFile(
            path=str(path),
            name=str(path.relative_to(root)),
            size=size,
            is_python=path.suffix.lower() in {".py", ".pyw"},
        ))

    # ── helpers ──────────────────────────────────────────────────────────
    def python_files(self) -> list[ProjectFile]:
        return [f for f in self.files if f.is_python]

    def find(self, rel_name: str) -> Optional[ProjectFile]:
        for f in self.files:
            if f.name == rel_name:
                return f
        return None

    def summary(self) -> dict:
        return {
            "root": str(self.root),
            "total_files": len(self.files),
            "python_files": len(self.python_files()),
        }


class ProjectManager:
    """Holds the currently active Project."""

    def __init__(self) -> None:
        self._project: Optional[Project] = None

    @property
    def project(self) -> Optional[Project]:
        return self._project

    def load(self, root: str | Path) -> Project:
        self._project = Project.scan(root)
        logger.info("Project loaded: %s", self._project.summary())
        return self._project

    def clear(self) -> None:
        self._project = None


_project_manager: Optional[ProjectManager] = None


def get_project_manager() -> ProjectManager:
    global _project_manager
    if _project_manager is None:
        _project_manager = ProjectManager()
    return _project_manager