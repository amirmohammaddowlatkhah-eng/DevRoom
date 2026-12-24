"""Create / edit dialogs for projects and tasks."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import QDate, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.project_management import (
    PRIORITY_LABELS,
    PROJECT_COLORS,
    STATUS_LABELS,
    TASK_PRIORITIES,
    TASK_STATUSES,
    Project,
    ProjectManagementStore,
    Task,
)
from ui.common.icons import set_icon
from ui.project_management.style import build_pm_qss

_COLOR_NAMES: dict[str, str] = {
    "#8aadf4": "Blue",
    "#8bd5ca": "Teal",
    "#c6a0f6": "Purple",
    "#f5bde6": "Pink",
    "#eed49f": "Yellow",
    "#a6e3a1": "Green",
    "#ed8796": "Red",
    "#f5a97f": "Peach",
}


def _swatch_icon(color: str, size: int = 14) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawEllipse(1, 1, size - 2, size - 2)
    painter.end()
    return QIcon(pm)


def _make_error_label() -> QLabel:
    label = QLabel("")
    label.setVisible(False)
    label.setWordWrap(True)
    label.setStyleSheet("color: #ed8796; background: transparent; font-size: 12px;")
    return label


class ProjectDialog(QDialog):
    """Create or edit a project (name, description, colour, workspace, deadline)."""

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        project: Optional[Project] = None,
        default_workspace: str = "",
    ) -> None:
        super().__init__(parent)
        self._project = project
        self._default_workspace = default_workspace or ""
        self.setObjectName("pmWindow")
        self.setWindowTitle("Edit Project" if project else "New Project")
        self.setMinimumWidth(520)
        self.setStyleSheet(build_pm_qss())
        self._build_ui()
        if project is not None:
            self._load(project)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(12)

        heading = QLabel("Edit Project" if self._project else "Create a new project")
        heading.setObjectName("pmTitle")
        root.addWidget(heading)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("e.g. DevRoom Website Redesign")
        self.name_edit.setMaxLength(120)
        form.addRow("Name *", self.name_edit)

        self.description_edit = QPlainTextEdit()
        self.description_edit.setPlaceholderText("What is this project about?")
        self.description_edit.setFixedHeight(82)
        form.addRow("Description", self.description_edit)

        self.color_combo = QComboBox()
        for color in PROJECT_COLORS:
            label = _COLOR_NAMES.get(color, color)
            self.color_combo.addItem(_swatch_icon(color), f"{label}", color)
        self.color_combo.setIconSize(QSize(16, 16))
        form.addRow("Colour", self.color_combo)

        ws_row = QHBoxLayout()
        ws_row.setSpacing(6)
        self.workspace_edit = QLineEdit()
        self.workspace_edit.setPlaceholderText("Optional folder linked to this project")
        ws_row.addWidget(self.workspace_edit, stretch=1)
        browse_ws = QPushButton("Browse…")
        set_icon(browse_ws, "folder-open", "accent", 14)
        browse_ws.clicked.connect(self._browse_workspace)
        ws_row.addWidget(browse_ws)
        form.addRow("Workspace", ws_row)

        deadline_row = QHBoxLayout()
        deadline_row.setSpacing(8)
        self.deadline_check = QCheckBox("Set deadline")
        self.deadline_check.toggled.connect(self._on_deadline_toggled)
        deadline_row.addWidget(self.deadline_check)
        self.deadline_edit = QDateEdit()
        self.deadline_edit.setCalendarPopup(True)
        self.deadline_edit.setDisplayFormat("yyyy-MM-dd")
        self.deadline_edit.setDate(QDate.currentDate().addDays(14))
        self.deadline_edit.setEnabled(False)
        deadline_row.addWidget(self.deadline_edit, stretch=1)
        form.addRow("Deadline", deadline_row)

        root.addLayout(form)

        self.error_label = _make_error_label()
        root.addWidget(self.error_label)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        set_icon(cancel_btn, "x", None, 14)
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(cancel_btn)
        save_btn = QPushButton("Save Project")
        save_btn.setObjectName("pmPrimary")
        save_btn.setDefault(True)
        set_icon(save_btn, "check", "on-accent", 14)
        save_btn.clicked.connect(self._on_accept)
        buttons.addWidget(save_btn)
        root.addLayout(buttons)

    def _load(self, project: Project) -> None:
        self.name_edit.setText(project.name)
        self.description_edit.setPlainText(project.description)
        idx = self.color_combo.findData(project.color)
        if idx < 0:
            self.color_combo.addItem(
                _swatch_icon(project.color), _COLOR_NAMES.get(project.color, project.color), project.color
            )
            idx = self.color_combo.count() - 1
        self.color_combo.setCurrentIndex(idx)
        self.workspace_edit.setText(project.workspace_path)
        if project.deadline:
            date = QDate.fromString(project.deadline, "yyyy-MM-dd")
            if date.isValid():
                self.deadline_check.setChecked(True)
                self.deadline_edit.setDate(date)

    # ── events ───────────────────────────────────────────────────────────
    def _on_deadline_toggled(self, checked: bool) -> None:
        self.deadline_edit.setEnabled(checked)

    def _browse_workspace(self) -> None:
        start = self.workspace_edit.text().strip() or self._default_workspace
        path = QFileDialog.getExistingDirectory(self, "Choose Workspace Folder", start)
        if path:
            self.workspace_edit.setText(path)

    def _on_accept(self) -> None:
        if not self.name_edit.text().strip():
            self.error_label.setText("Please enter a project name.")
            self.error_label.setVisible(True)
            self.name_edit.setFocus()
            return
        self.error_label.setVisible(False)
        self.accept()

    def values(self) -> dict[str, Any]:
        return {
            "name": self.name_edit.text().strip(),
            "description": self.description_edit.toPlainText().strip(),
            "color": self.color_combo.currentData() or PROJECT_COLORS[0],
            "workspace_path": self.workspace_edit.text().strip(),
            "deadline": (
                self.deadline_edit.date().toString("yyyy-MM-dd")
                if self.deadline_check.isChecked()
                else ""
            ),
        }


class TaskDialog(QDialog):
    """Create or edit a task with status, priority, assignee, due date and tags."""

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        store: Optional[ProjectManagementStore] = None,
        project_id: str = "",
        task: Optional[Task] = None,
        default_status: str = "todo",
        workspace_root: str = "",
    ) -> None:
        super().__init__(parent)
        self._store = store
        self._task = task
        self._project_id = project_id or (task.project_id if task else "")
        self._default_status = default_status if default_status in TASK_STATUSES else "todo"
        self._workspace_root = workspace_root or ""
        self.setObjectName("pmWindow")
        self.setWindowTitle("Edit Task" if task else "New Task")
        self.setMinimumWidth(580)
        self.setStyleSheet(build_pm_qss())
        self._build_ui()
        if task is not None:
            self._load(task)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(12)

        heading = QLabel("Edit Task" if self._task else "Create a new task")
        heading.setObjectName("pmTitle")
        root.addWidget(heading)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)

        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("Short, actionable title")
        self.title_edit.setMaxLength(200)
        form.addRow("Title *", self.title_edit)

        self.description_edit = QPlainTextEdit()
        self.description_edit.setPlaceholderText("Details, acceptance criteria, notes…")
        self.description_edit.setFixedHeight(92)
        form.addRow("Description", self.description_edit)

        self.project_combo = QComboBox()
        projects = self._store.all_projects() if self._store is not None else []
        if not projects and self._store is not None:
            projects = []
        for proj in projects:
            suffix = "  (archived)" if proj.is_archived else ""
            self.project_combo.addItem(_swatch_icon(proj.color, 12), f"{proj.name}{suffix}", proj.id)
        self.project_combo.setIconSize(QSize(14, 14))
        idx = self.project_combo.findData(self._project_id)
        if idx >= 0:
            self.project_combo.setCurrentIndex(idx)
        form.addRow("Project", self.project_combo)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.status_combo = QComboBox()
        for status in TASK_STATUSES:
            self.status_combo.addItem(STATUS_LABELS[status], status)
        sidx = self.status_combo.findData(
            self._task.status if self._task else self._default_status
        )
        if sidx < 0:
            sidx = self.status_combo.findData("todo")
        self.status_combo.setCurrentIndex(sidx)
        row.addWidget(self.status_combo, stretch=1)

        self.priority_combo = QComboBox()
        for priority in TASK_PRIORITIES:
            self.priority_combo.addItem(PRIORITY_LABELS[priority], priority)
        pidx = self.priority_combo.findData("medium")
        if pidx >= 0:
            self.priority_combo.setCurrentIndex(pidx)
        row.addWidget(self.priority_combo, stretch=1)
        form.addRow("Status / Priority", row)

        self.assignee_combo = QComboBox()
        self.assignee_combo.setEditable(True)
        self.assignee_combo.addItem("")
        if self._store is not None:
            for name in self._store.assignees():
                self.assignee_combo.addItem(name)
        if self.assignee_combo.lineEdit() is not None:
            self.assignee_combo.lineEdit().setPlaceholderText("Unassigned")
        form.addRow("Assignee", self.assignee_combo)

        due_row = QHBoxLayout()
        due_row.setSpacing(8)
        self.due_check = QCheckBox("Set due date")
        self.due_check.toggled.connect(self._on_due_toggled)
        due_row.addWidget(self.due_check)
        self.due_edit = QDateEdit()
        self.due_edit.setCalendarPopup(True)
        self.due_edit.setDisplayFormat("yyyy-MM-dd")
        self.due_edit.setDate(QDate.currentDate().addDays(3))
        self.due_edit.setEnabled(False)
        due_row.addWidget(self.due_edit, stretch=1)
        form.addRow("Due date", due_row)

        self.tags_edit = QLineEdit()
        self.tags_edit.setPlaceholderText("Comma-separated, e.g. ui, bug, backend")
        form.addRow("Tags", self.tags_edit)

        file_row = QHBoxLayout()
        file_row.setSpacing(6)
        self.file_edit = QLineEdit()
        self.file_edit.setPlaceholderText("Optional file related to this task")
        file_row.addWidget(self.file_edit, stretch=1)
        browse_file = QPushButton("Browse…")
        set_icon(browse_file, "file-search", "accent", 14)
        browse_file.clicked.connect(self._browse_file)
        file_row.addWidget(browse_file)
        form.addRow("Related file", file_row)

        root.addLayout(form)

        self.error_label = _make_error_label()
        root.addWidget(self.error_label)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        set_icon(cancel_btn, "x", None, 14)
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(cancel_btn)
        save_btn = QPushButton("Save Task")
        save_btn.setObjectName("pmPrimary")
        save_btn.setDefault(True)
        set_icon(save_btn, "check", "on-accent", 14)
        save_btn.clicked.connect(self._on_accept)
        buttons.addWidget(save_btn)
        root.addLayout(buttons)

    def _load(self, task: Task) -> None:
        self.title_edit.setText(task.title)
        self.description_edit.setPlainText(task.description)
        idx = self.project_combo.findData(task.project_id)
        if idx >= 0:
            self.project_combo.setCurrentIndex(idx)
        sidx = self.status_combo.findData(task.status)
        if sidx >= 0:
            self.status_combo.setCurrentIndex(sidx)
        pidx = self.priority_combo.findData(task.priority)
        if pidx >= 0:
            self.priority_combo.setCurrentIndex(pidx)
        self.assignee_combo.setCurrentText(task.assignee)
        if task.due_date:
            date = QDate.fromString(task.due_date, "yyyy-MM-dd")
            if date.isValid():
                self.due_check.setChecked(True)
                self.due_edit.setDate(date)
        self.tags_edit.setText(", ".join(task.tags))
        self.file_edit.setText(task.file_path)

    # ── events ───────────────────────────────────────────────────────────
    def _on_due_toggled(self, checked: bool) -> None:
        self.due_edit.setEnabled(checked)

    def _browse_file(self) -> None:
        start = self._workspace_root
        if not start and self._store is not None:
            project = self._store.get_project(self.project_combo.currentData() or "")
            if project is not None and project.workspace_path:
                start = project.workspace_path
        path, _ = QFileDialog.getOpenFileName(self, "Choose Related File", start, "All Files (*)")
        if path:
            root = Path(self._workspace_root) if self._workspace_root else None
            try:
                if root and root.exists():
                    path = str(Path(path).resolve().relative_to(root.resolve()))
            except Exception:  # noqa: BLE001
                pass
            self.file_edit.setText(path)

    def _on_accept(self) -> None:
        if not self.title_edit.text().strip():
            self.error_label.setText("Please enter a task title.")
            self.error_label.setVisible(True)
            self.title_edit.setFocus()
            return
        if self.project_combo.count() == 0 or not self.project_combo.currentData():
            self.error_label.setText("Please choose a project for this task.")
            self.error_label.setVisible(True)
            return
        self.error_label.setVisible(False)
        self.accept()

    def values(self) -> dict[str, Any]:
        return {
            "title": self.title_edit.text().strip(),
            "description": self.description_edit.toPlainText().strip(),
            "project_id": self.project_combo.currentData() or self._project_id,
            "status": self.status_combo.currentData() or "todo",
            "priority": self.priority_combo.currentData() or "medium",
            "assignee": self.assignee_combo.currentText().strip(),
            "due_date": (
                self.due_edit.date().toString("yyyy-MM-dd") if self.due_check.isChecked() else ""
            ),
            "tags": self.tags_edit.text().strip(),
            "file_path": self.file_edit.text().strip(),
        }


__all__ = ["ProjectDialog", "TaskDialog"]
