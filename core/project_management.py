"""Project management domain model for DevRoom.

A small, dependency-free, JSON-backed task/project tracker that powers the
built-in Project Manager (kanban board + task list).  Nothing in this module
imports Qt so it can be unit-tested and reused by the agent tools.

Data is stored in ``%APPDATA%/DevRoom/projects/pm_data.json`` by default and
written atomically after every mutation.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from app.constants import PM_DATA_FILE

logger = logging.getLogger(__name__)

# ── constants ────────────────────────────────────────────────────────────────
TASK_STATUSES: tuple[str, ...] = ("backlog", "todo", "in_progress", "review", "done")
STATUS_LABELS: dict[str, str] = {
    "backlog": "Backlog",
    "todo": "To Do",
    "in_progress": "In Progress",
    "review": "Review",
    "done": "Done",
}

TASK_PRIORITIES: tuple[str, ...] = ("low", "medium", "high", "urgent")
PRIORITY_LABELS: dict[str, str] = {
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "urgent": "Urgent",
}

PROJECT_STATUSES: tuple[str, ...] = ("active", "archived")

# Accent colours used for new projects (works on both dark & light themes).
PROJECT_COLORS: tuple[str, ...] = (
    "#8aadf4",  # blue
    "#8bd5ca",  # teal
    "#c6a0f6",  # purple
    "#f5bde6",  # pink
    "#eed49f",  # yellow
    "#a6e3a1",  # green
    "#ed8796",  # red
    "#f5a97f",  # peach
)

_DATA_VERSION = 1


# ── helpers ──────────────────────────────────────────────────────────────────
def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def _text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value).strip()


def normalize_due_date(value: Any) -> str:
    """Return ``YYYY-MM-DD`` or ``""``. Raises ``ValueError`` for bad input."""
    if value is None or value == "":
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    raw = str(value).strip()
    if not raw:
        return ""
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date().isoformat()
    except ValueError as exc:
        raise ValueError(f"Invalid date '{raw}' (expected YYYY-MM-DD)") from exc


def parse_due_date(value: Any) -> Optional[date]:
    """Best-effort parse used by views; returns ``None`` for empty/invalid."""
    try:
        raw = normalize_due_date(value)
    except ValueError:
        return None
    return date.fromisoformat(raw) if raw else None


def normalize_tags(value: Any) -> list[str]:
    """Accept a comma-separated string or an iterable and return clean tags."""
    if value is None:
        return []
    if isinstance(value, str):
        parts = value.replace(";", ",").split(",")
    elif isinstance(value, Iterable):
        parts = [str(v) for v in value if v is not None]
    else:
        parts = [str(value)]
    seen: set[str] = set()
    tags: list[str] = []
    for part in parts:
        tag = part.strip().lstrip("#").strip()
        if not tag:
            continue
        key = tag.lower()
        if key in seen:
            continue
        seen.add(key)
        tags.append(tag)
    return tags


def normalize_workspace_path(value: Any) -> str:
    raw = _text(value)
    if not raw:
        return ""
    try:
        return str(Path(raw).expanduser().resolve())
    except Exception:  # noqa: BLE001
        return raw


def _path_key(value: Any) -> str:
    norm = normalize_workspace_path(value)
    if not norm:
        return ""
    return os.path.normcase(os.path.normpath(norm))


def is_overdue(task: "Task", today: Optional[date] = None) -> bool:
    """True when the task has a due date in the past and is not done."""
    if task.status == "done" or not task.due_date:
        return False
    due = parse_due_date(task.due_date)
    if due is None:
        return False
    return due < (today or date.today())


# ── entities ─────────────────────────────────────────────────────────────────
@dataclass
class Project:
    """A project (workspace) that groups tasks."""

    id: str
    name: str
    description: str = ""
    color: str = PROJECT_COLORS[0]
    status: str = "active"  # "active" | "archived"
    workspace_path: str = ""
    deadline: str = ""  # YYYY-MM-DD (optional)
    order: int = 0
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)

    @property
    def is_archived(self) -> bool:
        return self.status == "archived"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Project":
        if not isinstance(data, dict):
            raise ValueError("Project entry is not an object")
        pid = _text(data.get("id")) or _new_id()
        name = _text(data.get("name"))
        if not name:
            raise ValueError("Project name is required")
        status = _text(data.get("status"), "active")
        if status not in PROJECT_STATUSES:
            status = "active"
        try:
            deadline = normalize_due_date(data.get("deadline"))
        except ValueError:
            deadline = ""
        return cls(
            id=pid,
            name=name,
            description=_text(data.get("description")),
            color=_text(data.get("color")) or PROJECT_COLORS[0],
            status=status,
            workspace_path=normalize_workspace_path(data.get("workspace_path")),
            deadline=deadline,
            order=int(data.get("order") or 0),
            created_at=_text(data.get("created_at")) or _now_iso(),
            updated_at=_text(data.get("updated_at")) or _now_iso(),
        )


@dataclass
class Task:
    """A single unit of work inside a project."""

    id: str
    project_id: str
    title: str
    description: str = ""
    status: str = "todo"
    priority: str = "medium"
    assignee: str = ""
    tags: list[str] = field(default_factory=list)
    due_date: str = ""
    file_path: str = ""
    order: int = 0
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)
    completed_at: str = ""

    @property
    def is_done(self) -> bool:
        return self.status == "done"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Task":
        if not isinstance(data, dict):
            raise ValueError("Task entry is not an object")
        tid = _text(data.get("id")) or _new_id()
        project_id = _text(data.get("project_id"))
        title = _text(data.get("title"))
        if not project_id or not title:
            raise ValueError("Task requires project_id and title")
        status = _text(data.get("status"), "todo")
        if status not in TASK_STATUSES:
            status = "todo"
        priority = _text(data.get("priority"), "medium").lower()
        if priority not in TASK_PRIORITIES:
            priority = "medium"
        try:
            due_date = normalize_due_date(data.get("due_date"))
        except ValueError:
            due_date = ""
        return cls(
            id=tid,
            project_id=project_id,
            title=title,
            description=_text(data.get("description")),
            status=status,
            priority=priority,
            assignee=_text(data.get("assignee")),
            tags=normalize_tags(data.get("tags")),
            due_date=due_date,
            file_path=_text(data.get("file_path")),
            order=int(data.get("order") or 0),
            created_at=_text(data.get("created_at")) or _now_iso(),
            updated_at=_text(data.get("updated_at")) or _now_iso(),
            completed_at=_text(data.get("completed_at")),
        )


@dataclass
class ProjectStats:
    """Aggregated numbers shown in the project sidebar and header."""

    total: int = 0
    done: int = 0
    in_progress: int = 0
    overdue: int = 0
    by_status: dict[str, int] = field(default_factory=dict)
    by_priority: dict[str, int] = field(default_factory=dict)

    @property
    def open(self) -> int:
        return max(0, self.total - self.done)

    @property
    def completion_percent(self) -> int:
        if self.total <= 0:
            return 0
        return int(round(100.0 * self.done / self.total))


# ── store ────────────────────────────────────────────────────────────────────
class ProjectManagementStore:
    """JSON-backed store for projects and tasks with change notifications."""

    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path) if path is not None else PM_DATA_FILE
        self._lock = threading.RLock()
        self._projects: dict[str, Project] = {}
        self._tasks: dict[str, Task] = {}
        self._listeners: list[Callable[[], None]] = []
        self.last_save_ok = True
        self.load()

    # ── properties ───────────────────────────────────────────────────────
    @property
    def path(self) -> Path:
        return self._path

    def __len__(self) -> int:
        with self._lock:
            return len(self._projects)

    # ── persistence ──────────────────────────────────────────────────────
    def load(self) -> None:
        """Load data from disk, tolerating missing or corrupt files."""
        with self._lock:
            self._projects.clear()
            self._tasks.clear()
            if not self._path.exists():
                return
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                logger.exception("Could not read project management data: %s", self._path)
                self._backup_corrupt_file()
                return
            if not isinstance(raw, dict):
                logger.warning("Invalid project management data (expected object)")
                self._backup_corrupt_file()
                return
            for item in raw.get("projects") or []:
                try:
                    proj = Project.from_dict(item)
                except Exception:  # noqa: BLE001
                    logger.warning("Skipping invalid project entry", exc_info=True)
                    continue
                self._projects[proj.id] = proj
            for item in raw.get("tasks") or []:
                try:
                    task = Task.from_dict(item)
                except Exception:  # noqa: BLE001
                    logger.warning("Skipping invalid task entry", exc_info=True)
                    continue
                if task.id in self._tasks or task.project_id not in self._projects:
                    continue
                self._tasks[task.id] = task
            self._normalize_orders()

    def _backup_corrupt_file(self) -> None:
        try:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            target = self._path.with_name(f"{self._path.stem}.corrupt-{stamp}{self._path.suffix}")
            counter = 1
            while target.exists():
                target = self._path.with_name(
                    f"{self._path.stem}.corrupt-{stamp}-{counter}{self._path.suffix}"
                )
                counter += 1
            os.replace(self._path, target)
            logger.warning("Moved unreadable project data to %s", target)
        except Exception:  # noqa: BLE001
            logger.debug("Could not back up corrupt project data", exc_info=True)

    def reload(self) -> None:
        self.load()
        self._notify()

    def save(self) -> bool:
        """Write the store atomically. Returns True on success."""
        with self._lock:
            payload = {
                "version": _DATA_VERSION,
                "saved_at": _now_iso(),
                "projects": [p.to_dict() for p in self._sorted_projects()],
                "tasks": [
                    t.to_dict()
                    for t in sorted(
                        self._tasks.values(),
                        key=lambda t: (t.project_id, self._status_rank(t.status), t.order),
                    )
                ],
            }
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self._path.with_name(self._path.name + ".tmp")
                tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, self._path)
                self.last_save_ok = True
                return True
            except Exception:  # noqa: BLE001
                self.last_save_ok = False
                logger.exception("Failed to save project management data to %s", self._path)
                return False

    # ── change notifications ─────────────────────────────────────────────
    def subscribe(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Register a callback fired after each mutation; returns unsubscribe."""
        with self._lock:
            self._listeners.append(callback)

        def _unsubscribe() -> None:
            with self._lock:
                try:
                    self._listeners.remove(callback)
                except ValueError:
                    pass

        return _unsubscribe

    def _notify(self) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for callback in listeners:
            try:
                callback()
            except Exception:  # noqa: BLE001
                logger.exception("Project management listener failed")

    def _commit(self) -> None:
        self.save()
        self._notify()

    # ── ordering helpers ─────────────────────────────────────────────────
    @staticmethod
    def _status_rank(status: str) -> int:
        try:
            return TASK_STATUSES.index(status)
        except ValueError:
            return len(TASK_STATUSES)

    def _sorted_projects(self) -> list[Project]:
        return sorted(
            self._projects.values(),
            key=lambda p: (p.order, p.created_at, p.name.lower()),
        )

    def _column_tasks(self, project_id: str, status: str, exclude: str = "") -> list[Task]:
        tasks = [
            t
            for t in self._tasks.values()
            if t.project_id == project_id and t.status == status and t.id != exclude
        ]
        tasks.sort(key=lambda t: (t.order, t.created_at, t.id))
        return tasks

    def _reindex_column(self, project_id: str, status: str) -> None:
        for idx, task in enumerate(self._column_tasks(project_id, status)):
            task.order = idx

    def _normalize_orders(self) -> None:
        for idx, proj in enumerate(self._sorted_projects()):
            proj.order = idx
        for proj in self._projects.values():
            for status in TASK_STATUSES:
                self._reindex_column(proj.id, status)

    # ── projects ─────────────────────────────────────────────────────────
    def projects(self, include_archived: bool = False) -> list[Project]:
        with self._lock:
            items = self._sorted_projects()
            if not include_archived:
                items = [p for p in items if not p.is_archived]
            return items

    def all_projects(self) -> list[Project]:
        """Every project, active and archived."""
        return self.projects(include_archived=True)

    def get_project(self, project_id: str) -> Optional[Project]:
        with self._lock:
            return self._projects.get(project_id)

    def find_project_by_workspace(self, workspace_path: str | Path) -> Optional[Project]:
        key = _path_key(workspace_path)
        if not key:
            return None
        with self._lock:
            for proj in self._sorted_projects():
                if proj.workspace_path and _path_key(proj.workspace_path) == key:
                    return proj
        return None

    def ensure_project_for_workspace(
        self,
        name: str,
        workspace_path: str | Path,
        description: str = "",
    ) -> Project:
        """Return the project linked to *workspace_path*, creating it if needed."""
        existing = self.find_project_by_workspace(workspace_path)
        if existing is not None:
            return existing
        return self.create_project(
            name=name,
            description=description,
            workspace_path=str(workspace_path),
        )

    def create_project(
        self,
        name: str,
        description: str = "",
        color: Optional[str] = None,
        workspace_path: str = "",
        deadline: str = "",
        status: str = "active",
    ) -> Project:
        clean_name = _text(name)
        if not clean_name:
            raise ValueError("Project name is required")
        if status not in PROJECT_STATUSES:
            raise ValueError(f"Invalid project status: {status}")
        deadline_norm = normalize_due_date(deadline)
        with self._lock:
            pid = self._unique_id(self._projects)
            chosen_color = _text(color) or PROJECT_COLORS[len(self._projects) % len(PROJECT_COLORS)]
            order = max((p.order for p in self._projects.values()), default=-1) + 1
            now = _now_iso()
            project = Project(
                id=pid,
                name=clean_name,
                description=_text(description),
                color=chosen_color,
                status=status,
                workspace_path=normalize_workspace_path(workspace_path),
                deadline=deadline_norm,
                order=order,
                created_at=now,
                updated_at=now,
            )
            self._projects[pid] = project
            self._commit()
            return project

    def update_project(self, project_id: str, **fields: Any) -> Project:
        allowed = {"name", "description", "color", "status", "workspace_path", "deadline", "order"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"Unknown project field(s): {', '.join(sorted(unknown))}")
        with self._lock:
            project = self._projects.get(project_id)
            if project is None:
                raise KeyError(project_id)
            # Validate everything first so a bad field never leaves partial edits.
            new_name = project.name
            new_status = project.status
            new_deadline = project.deadline
            new_order = project.order
            new_description = project.description
            new_color = project.color
            new_workspace = project.workspace_path

            if "name" in fields:
                new_name = _text(fields["name"])
                if not new_name:
                    raise ValueError("Project name is required")
            if "description" in fields:
                new_description = _text(fields["description"])
            if "color" in fields:
                new_color = _text(fields["color"]) or project.color
            if "status" in fields:
                new_status = _text(fields["status"])
                if new_status not in PROJECT_STATUSES:
                    raise ValueError(f"Invalid project status: {new_status}")
            if "workspace_path" in fields:
                new_workspace = normalize_workspace_path(fields["workspace_path"])
            if "deadline" in fields:
                new_deadline = normalize_due_date(fields["deadline"])
            if "order" in fields:
                try:
                    new_order = int(fields["order"])
                except (TypeError, ValueError):
                    new_order = project.order

            project.name = new_name
            project.description = new_description
            project.color = new_color
            project.status = new_status
            project.workspace_path = new_workspace
            project.deadline = new_deadline
            project.order = new_order
            project.updated_at = _now_iso()
            self._commit()
            return project

    def delete_project(self, project_id: str) -> bool:
        with self._lock:
            if project_id not in self._projects:
                return False
            del self._projects[project_id]
            for tid in [t.id for t in self._tasks.values() if t.project_id == project_id]:
                del self._tasks[tid]
            self._normalize_orders()
            self._commit()
            return True

    def archive_project(self, project_id: str, archived: bool = True) -> Project:
        return self.update_project(project_id, status="archived" if archived else "active")

    def project_stats(self, project_id: str, today: Optional[date] = None) -> ProjectStats:
        with self._lock:
            tasks = [t for t in self._tasks.values() if t.project_id == project_id]
            by_status = {status: 0 for status in TASK_STATUSES}
            by_priority = {priority: 0 for priority in TASK_PRIORITIES}
            overdue = 0
            for task in tasks:
                by_status[task.status] = by_status.get(task.status, 0) + 1
                by_priority[task.priority] = by_priority.get(task.priority, 0) + 1
                if is_overdue(task, today):
                    overdue += 1
            return ProjectStats(
                total=len(tasks),
                done=by_status.get("done", 0),
                in_progress=by_status.get("in_progress", 0),
                overdue=overdue,
                by_status=by_status,
                by_priority=by_priority,
            )

    # ── tasks ────────────────────────────────────────────────────────────
    def get_task(self, task_id: str) -> Optional[Task]:
        with self._lock:
            return self._tasks.get(task_id)

    def tasks(
        self,
        project_id: Optional[str] = None,
        *,
        status: Optional[str] = None,
        priority: Optional[str] = None,
        assignee: Optional[str] = None,
        search: str = "",
        include_done: bool = True,
        only_overdue: bool = False,
        today: Optional[date] = None,
    ) -> list[Task]:
        """Return tasks matching the filters, ordered by column then position."""
        with self._lock:
            items = list(self._tasks.values())
        if project_id is not None:
            items = [t for t in items if t.project_id == project_id]
        if status is not None:
            items = [t for t in items if t.status == status]
        if priority is not None:
            items = [t for t in items if t.priority == priority]
        if assignee is not None:
            wanted = assignee.strip().lower()
            items = [t for t in items if t.assignee.strip().lower() == wanted]
        if not include_done:
            items = [t for t in items if t.status != "done"]
        if only_overdue:
            items = [t for t in items if is_overdue(t, today)]
        query = (search or "").strip().lower()
        if query:
            tokens = query.split()
            filtered: list[Task] = []
            for task in items:
                haystack = " ".join(
                    [
                        task.title,
                        task.description,
                        task.assignee,
                        " ".join(task.tags),
                        task.file_path,
                    ]
                ).lower()
                if all(tok in haystack for tok in tokens):
                    filtered.append(task)
            items = filtered
        items.sort(
            key=lambda t: (
                t.project_id,
                self._status_rank(t.status),
                t.order,
                t.created_at,
                t.id,
            )
        )
        return items

    def tasks_for_status(
        self,
        project_id: str,
        status: str,
        *,
        priority: Optional[str] = None,
        assignee: Optional[str] = None,
        search: str = "",
    ) -> list[Task]:
        items = self.tasks(
            project_id,
            status=status,
            priority=priority,
            assignee=assignee,
            search=search,
        )
        items.sort(key=lambda t: (t.order, t.created_at, t.id))
        return items

    def create_task(
        self,
        project_id: str,
        title: str,
        description: str = "",
        status: str = "todo",
        priority: str = "medium",
        assignee: str = "",
        tags: Any = None,
        due_date: Any = "",
        file_path: str = "",
    ) -> Task:
        clean_title = _text(title)
        if not clean_title:
            raise ValueError("Task title is required")
        if status not in TASK_STATUSES:
            raise ValueError(f"Invalid task status: {status}")
        priority_norm = _text(priority, "medium").lower()
        if priority_norm not in TASK_PRIORITIES:
            raise ValueError(f"Invalid task priority: {priority}")
        due_norm = normalize_due_date(due_date)
        with self._lock:
            if project_id not in self._projects:
                raise KeyError(project_id)
            tid = self._unique_id(self._tasks)
            now = _now_iso()
            next_order = max(
                (t.order for t in self._column_tasks(project_id, status)), default=-1
            ) + 1
            task = Task(
                id=tid,
                project_id=project_id,
                title=clean_title,
                description=_text(description),
                status=status,
                priority=priority_norm,
                assignee=_text(assignee),
                tags=normalize_tags(tags),
                due_date=due_norm,
                file_path=_text(file_path),
                order=next_order,
                created_at=now,
                updated_at=now,
                completed_at=now if status == "done" else "",
            )
            self._tasks[tid] = task
            self._commit()
            return task

    def update_task(self, task_id: str, **fields: Any) -> Task:
        allowed = {
            "project_id",
            "title",
            "description",
            "status",
            "priority",
            "assignee",
            "tags",
            "due_date",
            "file_path",
            "order",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"Unknown task field(s): {', '.join(sorted(unknown))}")
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                raise KeyError(task_id)
            old_project = task.project_id
            old_status = task.status
            new_project = old_project
            new_status = old_status

            # Validate every field up front so a bad field never leaves partial edits.
            new_title = task.title
            new_description = task.description
            new_priority = task.priority
            new_assignee = task.assignee
            new_tags = list(task.tags)
            new_due_date = task.due_date
            new_file_path = task.file_path

            if "project_id" in fields:
                new_project = _text(fields["project_id"])
                if new_project not in self._projects:
                    raise KeyError(new_project)
            if "status" in fields:
                new_status = _text(fields["status"])
                if new_status not in TASK_STATUSES:
                    raise ValueError(f"Invalid task status: {new_status}")
            if "title" in fields:
                new_title = _text(fields["title"])
                if not new_title:
                    raise ValueError("Task title is required")
            if "description" in fields:
                new_description = _text(fields["description"])
            if "priority" in fields:
                new_priority = _text(fields["priority"], "medium").lower()
                if new_priority not in TASK_PRIORITIES:
                    raise ValueError(f"Invalid task priority: {new_priority}")
            if "assignee" in fields:
                new_assignee = _text(fields["assignee"])
            if "tags" in fields:
                new_tags = normalize_tags(fields["tags"])
            if "due_date" in fields:
                new_due_date = normalize_due_date(fields["due_date"])
            if "file_path" in fields:
                new_file_path = _text(fields["file_path"])

            task.title = new_title
            task.description = new_description
            task.priority = new_priority
            task.assignee = new_assignee
            task.tags = new_tags
            task.due_date = new_due_date
            task.file_path = new_file_path

            moved_column = new_project != old_project or new_status != old_status
            explicit_order = "order" in fields
            if moved_column:
                task.project_id = new_project
                task.status = new_status
                if explicit_order:
                    try:
                        task.order = int(fields["order"])
                    except (TypeError, ValueError):
                        explicit_order = False
                if not explicit_order:
                    task.order = max(
                        (t.order for t in self._column_tasks(new_project, new_status, exclude=task.id)),
                        default=-1,
                    ) + 1
            elif explicit_order:
                try:
                    task.order = int(fields["order"])
                except (TypeError, ValueError):
                    pass

            if new_status == "done" and old_status != "done":
                task.completed_at = _now_iso()
            elif new_status != "done":
                task.completed_at = ""
            task.updated_at = _now_iso()

            if old_project != new_project or old_status != new_status:
                self._reindex_column(old_project, old_status)
                self._reindex_column(new_project, new_status)
            self._commit()
            return task

    def delete_task(self, task_id: str) -> bool:
        with self._lock:
            task = self._tasks.pop(task_id, None)
            if task is None:
                return False
            self._reindex_column(task.project_id, task.status)
            self._commit()
            return True

    def move_task(self, task_id: str, status: str, index: Optional[int] = None) -> Task:
        """Move a task to *status* at *index* (position among the other cards)."""
        if status not in TASK_STATUSES:
            raise ValueError(f"Invalid task status: {status}")
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                raise KeyError(task_id)
            old_project, old_status = task.project_id, task.status
            target = self._column_tasks(task.project_id, status, exclude=task.id)
            if index is None:
                pos = len(target)
            else:
                try:
                    pos = int(index)
                except (TypeError, ValueError):
                    pos = len(target)
                pos = max(0, min(pos, len(target)))
            target.insert(pos, task)
            task.status = status
            for order, item in enumerate(target):
                item.order = order
            if status != old_status:
                if status == "done":
                    task.completed_at = _now_iso()
                else:
                    task.completed_at = ""
                task.updated_at = _now_iso()
                if old_status != status:
                    self._reindex_column(old_project, old_status)
            self._commit()
            return task

    def clear_completed(self, project_id: str) -> int:
        with self._lock:
            done_ids = [
                t.id
                for t in self._tasks.values()
                if t.project_id == project_id and t.status == "done"
            ]
            if not done_ids:
                return 0
            for tid in done_ids:
                del self._tasks[tid]
            self._reindex_column(project_id, "done")
            self._commit()
            return len(done_ids)

    # ── aggregate helpers ────────────────────────────────────────────────
    def assignees(self, project_id: Optional[str] = None) -> list[str]:
        with self._lock:
            names: dict[str, str] = {}
            for task in self._tasks.values():
                if project_id is not None and task.project_id != project_id:
                    continue
                name = task.assignee.strip()
                if name:
                    names.setdefault(name.lower(), name)
        return sorted(names.values(), key=str.lower)

    def all_tags(self, project_id: Optional[str] = None) -> list[str]:
        with self._lock:
            tags: dict[str, str] = {}
            for task in self._tasks.values():
                if project_id is not None and task.project_id != project_id:
                    continue
                for tag in task.tags:
                    tags.setdefault(tag.lower(), tag)
        return sorted(tags.values(), key=str.lower)

    def overdue_tasks(
        self, project_id: Optional[str] = None, today: Optional[date] = None
    ) -> list[Task]:
        return self.tasks(project_id, only_overdue=True, today=today)

    def open_task_count(self, project_id: Optional[str] = None) -> int:
        return len(self.tasks(project_id, include_done=False))

    # ── misc ─────────────────────────────────────────────────────────────
    @staticmethod
    def _unique_id(existing: dict[str, Any]) -> str:
        while True:
            candidate = _new_id()
            if candidate not in existing:
                return candidate


# ── singleton accessor ───────────────────────────────────────────────────────
_store: Optional[ProjectManagementStore] = None
_store_lock = threading.Lock()


def get_project_store() -> ProjectManagementStore:
    global _store
    with _store_lock:
        if _store is None:
            _store = ProjectManagementStore()
        return _store


def reset_project_store() -> None:
    """Drop the singleton (used by tests)."""
    global _store
    with _store_lock:
        _store = None
