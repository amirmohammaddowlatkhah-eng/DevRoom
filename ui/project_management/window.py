"""Project Manager window: project sidebar, kanban board and task table."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import QByteArray, QPoint, QSize, Qt, Signal
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config import get_config
from core.project_management import (
    PRIORITY_LABELS,
    STATUS_LABELS,
    TASK_PRIORITIES,
    TASK_STATUSES,
    Project,
    ProjectManagementStore,
    ProjectStats,
    Task,
)
from ui.common.icons import (
    make_icon,
    register_refresher,
    set_icon,
    set_label_icon,
)
from ui.project_management.board import KanbanBoard
from ui.project_management.dialogs import ProjectDialog, TaskDialog
from ui.project_management.style import (
    build_pm_qss,
    due_text,
    pm_colors,
    priority_color,
    project_deadline_text,
    repolish,
    status_color,
)

logger = logging.getLogger(__name__)

_TABLE_HEADERS = ["Task", "Status", "Priority", "Assignee", "Due", "Tags", "File"]


class _SortableItem(QTableWidgetItem):
    """Table item that sorts by a dedicated key instead of display text."""

    def __lt__(self, other: QTableWidgetItem) -> bool:  # type: ignore[override]
        try:
            a = self.data(Qt.ItemDataRole.UserRole + 1)
            b = other.data(Qt.ItemDataRole.UserRole + 1)
            if a is None:
                a = ""
            if b is None:
                b = ""
            return a < b
        except TypeError:
            return str(self.data(Qt.ItemDataRole.UserRole + 1)) < str(
                other.data(Qt.ItemDataRole.UserRole + 1)
            )


def _sortable_item(text: str, sort_key: Any, task_id: str = "") -> _SortableItem:
    item = _SortableItem(text)
    item.setData(Qt.ItemDataRole.UserRole + 1, sort_key)
    if task_id:
        item.setData(Qt.ItemDataRole.UserRole, task_id)
    return item


class ProjectTile(QFrame):
    """Clickable project summary card shown in the left sidebar."""

    clicked = Signal(str)
    edit_requested = Signal(str)
    archive_requested = Signal(str)
    delete_requested = Signal(str)

    def __init__(
        self,
        project: Project,
        stats: ProjectStats,
        active: bool = False,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.project = project
        self.setObjectName("pmTile")
        self.setProperty("active", bool(active))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        tooltip = project.name
        if project.description:
            tooltip += f"\n{project.description}"
        tooltip += f"\n{stats.done} of {stats.total} tasks done"
        self.setToolTip(tooltip)
        self._build_ui(project, stats)

    def _build_ui(self, project: Project, stats: ProjectStats) -> None:
        palette = pm_colors()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(9, 7, 9, 7)
        layout.setSpacing(5)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(7)
        dot = QLabel()
        dot.setFixedSize(10, 10)
        dot.setStyleSheet(
            f"background-color: {project.color}; border-radius: 5px; border: none;"
        )
        top.addWidget(dot)
        name = QLabel(project.name)
        name.setTextFormat(Qt.TextFormat.PlainText)
        name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        name.setMinimumWidth(0)
        name.setStyleSheet(
            f"color: {palette['text_strong']}; font-weight: 600; font-size: 13px;"
            " background: transparent;"
        )
        top.addWidget(name, stretch=1)
        if project.is_archived:
            chip = QLabel("ARCHIVED")
            chip.setStyleSheet(
                f"color: {palette['muted']}; background-color: {palette['surface']};"
                f" border: 1px solid {palette['border']}; border-radius: 7px;"
                " padding: 1px 5px; font-size: 9px; font-weight: 700;"
            )
            top.addWidget(chip)
        layout.addLayout(top)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(7)
        bar = QProgressBar()
        bar.setObjectName("pmProgress")
        bar.setRange(0, 100)
        bar.setValue(stats.completion_percent)
        bar.setTextVisible(False)
        bar.setFixedHeight(6)
        bar.setMaximumHeight(6)
        bar.setStyleSheet(
            f"QProgressBar#pmProgress {{ background-color: {palette['surface']};"
            f" border: 1px solid {palette['border']}; border-radius: 3px; max-height: 6px; }}"
            f"QProgressBar#pmProgress::chunk {{ background-color: {project.color};"
            " border-radius: 2px; }"
        )
        row.addWidget(bar, stretch=1)
        count = QLabel(f"{stats.done}/{stats.total}")
        count.setStyleSheet(f"color: {palette['muted']}; font-size: 11px; background: transparent;")
        count.setToolTip(f"{stats.open} open task(s)")
        row.addWidget(count)
        layout.addLayout(row)

    def set_active(self, active: bool) -> None:
        if bool(self.property("active")) == bool(active):
            return
        self.setProperty("active", bool(active))
        repolish(self)

    # ── events ───────────────────────────────────────────────────────────
    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit(self.project.id)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        menu = QMenu(self)
        edit_action = menu.addAction("Edit Project…")
        set_icon(edit_action, "pencil", "accent", 14)
        edit_action.triggered.connect(lambda: self.edit_requested.emit(self.project.id))

        archive_label = "Restore Project" if self.project.is_archived else "Archive Project"
        archive_action = menu.addAction(archive_label)
        set_icon(archive_action, "archive", "warn", 14)
        archive_action.triggered.connect(lambda: self.archive_requested.emit(self.project.id))

        menu.addSeparator()
        delete_action = menu.addAction("Delete Project")
        set_icon(delete_action, "trash", "danger", 14)
        delete_action.triggered.connect(lambda: self.delete_requested.emit(self.project.id))
        menu.exec(event.globalPos())
        event.accept()


class ProjectManagerWindow(QDialog):
    """Non-modal Project Manager: projects, kanban board and task list."""

    data_changed = Signal()
    open_file_requested = Signal(str)
    open_workspace_requested = Signal(str)

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        store: Optional[ProjectManagementStore] = None,
        persist: bool = True,
    ) -> None:
        super().__init__(parent)
        self._store = store
        self._persist = persist
        self._config = get_config() if persist else None
        self._workspace_root: Optional[Path] = None
        self._current_project_id: str = ""
        self._view_mode = "board"
        self._show_archived = False
        self._updating_filters = False
        self._refreshing = False
        self._tiles: dict[str, ProjectTile] = {}
        self._table_sort_col = 1
        self._table_sort_order = Qt.SortOrder.AscendingOrder
        self._restored_geometry = False
        self._centered_once = False

        if store is None:
            from core.project_management import get_project_store

            self._store = get_project_store()

        self.setObjectName("pmWindow")
        self.setWindowTitle("Project Manager — DevRoom")
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setMinimumSize(1040, 660)
        self.resize(1280, 820)
        self.setSizeGripEnabled(True)

        self._build_ui()
        self._build_shortcuts()
        self._restore_state()
        self._apply_theme()

        self._unsubscribe = self._store.subscribe(self._on_store_changed)
        register_refresher(self, lambda win: win._apply_theme())
        self._refresh_all()

    # ── properties ───────────────────────────────────────────────────────
    @property
    def store(self) -> ProjectManagementStore:
        return self._store

    @property
    def current_project_id(self) -> str:
        return self._current_project_id

    # ── construction ─────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self._build_sidebar())

        self.content = QWidget()
        self.content.setObjectName("pmRoot")
        self.content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        content_layout = QVBoxLayout(self.content)
        content_layout.setContentsMargins(18, 14, 18, 12)
        content_layout.setSpacing(10)

        # Content top bar
        top = QHBoxLayout()
        top.setSpacing(9)
        top_icon = QLabel()
        set_label_icon(top_icon, "kanban", "pink", 24)
        top.addWidget(top_icon)
        title = QLabel("Project Manager")
        title.setObjectName("pmTitle")
        top.addWidget(title)
        top.addStretch(1)
        self.workspace_badge = QLabel("No workspace open")
        self.workspace_badge.setObjectName("pmSubtitle")
        top.addWidget(self.workspace_badge)
        content_layout.addLayout(top)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_empty_page())
        self.stack.addWidget(self._build_project_page())
        content_layout.addWidget(self.stack, stretch=1)

        body.addWidget(self.content, stretch=1)
        outer.addLayout(body)

    def _build_sidebar(self) -> QWidget:
        sidebar = QFrame()
        sidebar.setObjectName("pmSidebar")
        sidebar.setFixedWidth(258)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(13, 14, 13, 12)
        layout.setSpacing(9)

        head = QHBoxLayout()
        head.setSpacing(8)
        icon = QLabel()
        set_label_icon(icon, "kanban", "accent", 20)
        head.addWidget(icon)
        heading = QLabel("Projects")
        heading.setObjectName("pmTitle")
        head.addWidget(heading)
        head.addStretch(1)
        self.sidebar_count_badge = QLabel("0")
        self.sidebar_count_badge.setObjectName("pmCountBadge")
        self.sidebar_count_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        head.addWidget(self.sidebar_count_badge)
        layout.addLayout(head)

        self.new_project_btn = QPushButton("New Project")
        self.new_project_btn.setObjectName("pmPrimary")
        self.new_project_btn.setIconSize(QSize(15, 15))
        self.new_project_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_project_btn.setToolTip("Create a new project (Ctrl+Shift+N)")
        set_icon(self.new_project_btn, "plus", "on-accent", 15)
        self.new_project_btn.clicked.connect(self._on_new_project)
        layout.addWidget(self.new_project_btn)

        divider = QFrame()
        divider.setObjectName("pmDivider")
        layout.addWidget(divider)

        self.tiles_scroll = QScrollArea()
        self.tiles_scroll.setWidgetResizable(True)
        self.tiles_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.tiles_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tiles_container = QWidget()
        self.tiles_container.setObjectName("pmTilesContainer")
        self.tiles_container.setStyleSheet("QWidget#pmTilesContainer { background: transparent; }")
        self.tiles_layout = QVBoxLayout(self.tiles_container)
        self.tiles_layout.setContentsMargins(0, 0, 2, 0)
        self.tiles_layout.setSpacing(5)
        self.tiles_layout.addStretch(1)
        self.tiles_scroll.setWidget(self.tiles_container)
        layout.addWidget(self.tiles_scroll, stretch=1)

        self.show_archived_check = QCheckBox("Show archived")
        self.show_archived_check.setToolTip("Include archived projects in this list")
        self.show_archived_check.toggled.connect(self._on_show_archived_toggled)
        self.show_archived_check.hide()
        layout.addWidget(self.show_archived_check)

        divider2 = QFrame()
        divider2.setObjectName("pmDivider")
        layout.addWidget(divider2)

        self.sidebar_stats = QLabel("No projects yet")
        self.sidebar_stats.setObjectName("pmSubtitle")
        self.sidebar_stats.setWordWrap(True)
        layout.addWidget(self.sidebar_stats)
        return sidebar

    def _build_empty_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.addStretch(1)

        icon = QLabel()
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        set_label_icon(icon, "kanban", "accent", 54)
        layout.addWidget(icon)

        self.empty_title = QLabel("No projects yet")
        self.empty_title.setObjectName("pmEmptyTitle")
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty_title)

        self.empty_subtitle = QLabel(
            "Plan your work with projects, tasks and a drag-and-drop kanban board.\n"
            "Create a project to get started."
        )
        self.empty_subtitle.setObjectName("pmSubtitle")
        self.empty_subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_subtitle.setWordWrap(True)
        layout.addWidget(self.empty_subtitle)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)
        create_btn = QPushButton("Create your first project")
        create_btn.setObjectName("pmPrimary")
        create_btn.setIconSize(QSize(15, 15))
        set_icon(create_btn, "plus", "on-accent", 15)
        create_btn.clicked.connect(self._on_new_project)
        btn_row.addWidget(create_btn)

        self.use_workspace_btn = QPushButton("Use current workspace")
        self.use_workspace_btn.setIconSize(QSize(15, 15))
        set_icon(self.use_workspace_btn, "folder-open", "accent", 15)
        self.use_workspace_btn.clicked.connect(self._on_import_workspace)
        self.use_workspace_btn.hide()
        btn_row.addWidget(self.use_workspace_btn)
        btn_row.addStretch(1)
        layout.addSpacing(6)
        layout.addLayout(btn_row)
        layout.addStretch(2)
        return page

    def _build_project_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        layout.addWidget(self._build_project_header())
        layout.addWidget(self._build_toolbar())

        self.view_stack = QStackedWidget()
        self.board = KanbanBoard(self._store)
        self.board.task_dropped.connect(self._on_task_dropped)
        self.board.add_task_requested.connect(self._on_new_task)
        self.board.edit_requested.connect(self._on_edit_task)
        self.board.delete_requested.connect(self._on_delete_task)
        self.board.move_requested.connect(self._on_move_task)
        self.board.open_file_requested.connect(self._on_open_related_file)
        self.view_stack.addWidget(self.board)

        self.table = self._build_table()
        self.view_stack.addWidget(self.table)
        layout.addWidget(self.view_stack, stretch=1)

        hint = QLabel(
            "Drag cards between columns to update status · Double-click a card or row to edit · Right-click for more actions"
        )
        hint.setObjectName("pmSubtitle")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        return page

    def _build_project_header(self) -> QWidget:
        card = QFrame()
        card.setObjectName("pmProjectHeader")
        row = QHBoxLayout(card)
        row.setContentsMargins(12, 10, 12, 10)
        row.setSpacing(12)

        self.header_color_bar = QFrame()
        self.header_color_bar.setFixedWidth(5)
        self.header_color_bar.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.header_color_bar.setStyleSheet(
            "background-color: #8aadf4; border-radius: 3px; border: none;"
        )
        row.addWidget(self.header_color_bar)

        info = QVBoxLayout()
        info.setContentsMargins(0, 0, 0, 0)
        info.setSpacing(4)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        self.header_title = QLabel("")
        self.header_title.setObjectName("pmProjectTitle")
        self.header_title.setTextFormat(Qt.TextFormat.PlainText)
        title_row.addWidget(self.header_title)
        self.header_deadline = QLabel("")
        self.header_deadline.setObjectName("pmSubtitle")
        title_row.addWidget(self.header_deadline)
        title_row.addStretch(1)
        info.addLayout(title_row)

        self.header_description = QLabel("")
        self.header_description.setObjectName("pmSubtitle")
        self.header_description.setTextFormat(Qt.TextFormat.PlainText)
        self.header_description.setWordWrap(True)
        info.addWidget(self.header_description)

        ws_row = QHBoxLayout()
        ws_row.setContentsMargins(0, 0, 0, 0)
        ws_row.setSpacing(6)
        ws_icon = QLabel()
        set_label_icon(ws_icon, "folder", "muted", 13)
        ws_row.addWidget(ws_icon)
        self.header_workspace = QLabel("")
        self.header_workspace.setObjectName("pmSubtitle")
        self.header_workspace.setTextFormat(Qt.TextFormat.PlainText)
        self.header_workspace.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        ws_row.addWidget(self.header_workspace, stretch=1)
        self.open_workspace_btn = QPushButton("Open Folder")
        self.open_workspace_btn.setObjectName("pmGhost")
        self.open_workspace_btn.setIconSize(QSize(13, 13))
        self.open_workspace_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_icon(self.open_workspace_btn, "external-link", "accent", 13)
        self.open_workspace_btn.clicked.connect(self._on_open_project_workspace)
        ws_row.addWidget(self.open_workspace_btn)
        self.link_workspace_btn = QPushButton("Link Current Workspace")
        self.link_workspace_btn.setObjectName("pmGhost")
        self.link_workspace_btn.setIconSize(QSize(13, 13))
        self.link_workspace_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_icon(self.link_workspace_btn, "link", "accent", 13)
        self.link_workspace_btn.clicked.connect(self._on_link_workspace)
        ws_row.addWidget(self.link_workspace_btn)
        info.addLayout(ws_row)
        row.addLayout(info, stretch=1)

        actions = QVBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(4)
        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(6)
        self.edit_project_btn = QPushButton("Edit")
        self.edit_project_btn.setIconSize(QSize(14, 14))
        self.edit_project_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.edit_project_btn.setToolTip("Edit project details")
        set_icon(self.edit_project_btn, "pencil", "accent", 14)
        self.edit_project_btn.clicked.connect(lambda: self._on_edit_project())
        btn_row.addWidget(self.edit_project_btn)

        self.archive_project_btn = QPushButton("Archive")
        self.archive_project_btn.setIconSize(QSize(14, 14))
        self.archive_project_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.archive_project_btn.setToolTip("Archive or restore this project")
        set_icon(self.archive_project_btn, "archive", "warn", 14)
        self.archive_project_btn.clicked.connect(lambda: self._on_archive_project())
        btn_row.addWidget(self.archive_project_btn)

        self.delete_project_btn = QPushButton("Delete")
        self.delete_project_btn.setObjectName("pmDanger")
        self.delete_project_btn.setIconSize(QSize(14, 14))
        self.delete_project_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.delete_project_btn.setToolTip("Delete this project and all of its tasks")
        set_icon(self.delete_project_btn, "trash", "danger", 14)
        self.delete_project_btn.clicked.connect(lambda: self._on_delete_project())
        btn_row.addWidget(self.delete_project_btn)
        actions.addLayout(btn_row)
        actions.addStretch(1)
        row.addLayout(actions)
        return card

    def _build_toolbar(self) -> QWidget:
        card = QFrame()
        card.setObjectName("pmToolbarCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(8)

        # Row 1: view switch + filters
        row1 = QHBoxLayout()
        row1.setContentsMargins(0, 0, 0, 0)
        row1.setSpacing(8)

        seg_frame = QFrame()
        seg_frame.setObjectName("pmSegmentBar")
        seg_layout = QHBoxLayout(seg_frame)
        seg_layout.setContentsMargins(3, 3, 3, 3)
        seg_layout.setSpacing(2)
        self.view_group = QButtonGroup(self)
        self.view_group.setExclusive(True)
        self.board_btn = QPushButton("Board")
        self.board_btn.setObjectName("pmSegment")
        self.board_btn.setCheckable(True)
        self.board_btn.setIconSize(QSize(14, 14))
        self.board_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.board_btn.setToolTip("Kanban board view")
        set_icon(self.board_btn, "kanban", "accent", 14)
        self.board_btn.clicked.connect(lambda: self._set_view_mode("board"))
        seg_layout.addWidget(self.board_btn)
        self.list_btn = QPushButton("List")
        self.list_btn.setObjectName("pmSegment")
        self.list_btn.setCheckable(True)
        self.list_btn.setIconSize(QSize(14, 14))
        self.list_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.list_btn.setToolTip("Table list view")
        set_icon(self.list_btn, "list", "accent", 14)
        self.list_btn.clicked.connect(lambda: self._set_view_mode("list"))
        seg_layout.addWidget(self.list_btn)
        self.view_group.addButton(self.board_btn)
        self.view_group.addButton(self.list_btn)
        self.board_btn.setChecked(True)
        row1.addWidget(seg_frame)

        row1.addStretch(1)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search tasks…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setFixedWidth(170)
        self.search_edit.setToolTip("Search by title, description, tag, assignee or file (Ctrl+F)")
        self.search_edit.textChanged.connect(self._on_filter_changed)
        row1.addWidget(self.search_edit)

        self.priority_filter = QComboBox()
        self.priority_filter.setMinimumWidth(120)
        self.priority_filter.addItem("All priorities", "")
        for priority in TASK_PRIORITIES:
            self.priority_filter.addItem(PRIORITY_LABELS[priority], priority)
        self.priority_filter.currentIndexChanged.connect(self._on_filter_changed)
        row1.addWidget(self.priority_filter)

        self.assignee_filter = QComboBox()
        self.assignee_filter.setMinimumWidth(128)
        self.assignee_filter.addItem("All assignees", "")
        self.assignee_filter.currentIndexChanged.connect(self._on_filter_changed)
        row1.addWidget(self.assignee_filter)

        self.hide_done_check = QCheckBox("Hide done")
        self.hide_done_check.setToolTip("Hide completed tasks from the board and list")
        self.hide_done_check.toggled.connect(self._on_filter_changed)
        row1.addWidget(self.hide_done_check)
        layout.addLayout(row1)

        # Row 2: progress + actions
        row2 = QHBoxLayout()
        row2.setContentsMargins(0, 0, 0, 0)
        row2.setSpacing(8)
        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("pmProgress")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedWidth(180)
        row2.addWidget(self.progress_bar)

        self.summary_label = QLabel("No tasks yet")
        self.summary_label.setObjectName("pmSubtitle")
        row2.addWidget(self.summary_label)
        row2.addStretch(1)

        self.clear_done_btn = QPushButton("Clear Done")
        self.clear_done_btn.setObjectName("pmGhost")
        self.clear_done_btn.setIconSize(QSize(14, 14))
        self.clear_done_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_done_btn.setToolTip("Delete all completed tasks in this project")
        set_icon(self.clear_done_btn, "trash", "danger", 14)
        self.clear_done_btn.clicked.connect(self._on_clear_done)
        row2.addWidget(self.clear_done_btn)

        self.new_task_btn = QPushButton("New Task")
        self.new_task_btn.setObjectName("pmPrimary")
        self.new_task_btn.setIconSize(QSize(14, 14))
        self.new_task_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_task_btn.setToolTip("Create a new task in this project (Ctrl+N)")
        set_icon(self.new_task_btn, "plus", "on-accent", 14)
        self.new_task_btn.clicked.connect(lambda: self._on_new_task())
        row2.addWidget(self.new_task_btn)
        layout.addLayout(row2)
        return card

    def _build_table(self) -> QTableWidget:
        table = QTableWidget(0, len(_TABLE_HEADERS))
        table.setObjectName("pmTable")
        table.setHorizontalHeaderLabels(_TABLE_HEADERS)
        table.verticalHeader().setVisible(False)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        table.setSortingEnabled(True)
        table.setWordWrap(False)
        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.customContextMenuRequested.connect(self._on_table_context_menu)
        table.cellDoubleClicked.connect(self._on_table_double_clicked)
        header = table.horizontalHeader()
        header.setHighlightSections(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 5):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Interactive)
        table.setColumnWidth(5, 120)
        table.setColumnWidth(6, 140)
        header.sortIndicatorChanged.connect(self._on_table_sort_changed)
        table.verticalHeader().setDefaultSectionSize(34)
        return table

    def _build_shortcuts(self) -> None:
        self._shortcuts: list[QShortcut] = []
        for seq, slot in (
            ("Ctrl+N", lambda: self._on_new_task()),
            ("Ctrl+Shift+N", self._on_new_project),
            ("Ctrl+F", self._focus_search),
        ):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.ShortcutContext.WindowShortcut)
            sc.activated.connect(slot)
            self._shortcuts.append(sc)

    # ── theme / state ────────────────────────────────────────────────────
    def _apply_theme(self) -> None:
        self.setStyleSheet(build_pm_qss())
        self._refresh_all()

    def _restore_state(self) -> None:
        if not self._persist or self._config is None:
            return
        try:
            geom = self._config.get("pm_window_geometry")
            if geom:
                self.restoreGeometry(QByteArray.fromBase64(str(geom).encode()))
                self._restored_geometry = True
            view = str(self._config.get("pm_view_mode") or "board")
            if view in ("board", "list"):
                self._view_mode = view
            selected = str(self._config.get("pm_selected_project") or "")
            if selected:
                self._current_project_id = selected
            self._show_archived = self._config.get_bool("pm_show_archived")
        except Exception:  # noqa: BLE001
            logger.debug("Could not restore project manager state", exc_info=True)

    def _save_state(self) -> None:
        if not self._persist or self._config is None:
            return
        try:
            geom = bytes(self.saveGeometry().toBase64()).decode()
            self._config.update(
                {
                    "pm_window_geometry": geom,
                    "pm_view_mode": self._view_mode,
                    "pm_selected_project": self._current_project_id,
                    "pm_show_archived": bool(self._show_archived),
                }
            )
        except Exception:  # noqa: BLE001
            logger.debug("Could not save project manager state", exc_info=True)

    # ── public API (used by MainWindow) ──────────────────────────────────
    def present(self, workspace_root: str | Path | None = None) -> None:
        """Show and focus the window, syncing it with the active workspace."""
        self.set_workspace(workspace_root, select_linked=True)
        if not self._restored_geometry and not self._centered_once:
            self._center_on_parent()
            self._centered_once = True
        self.show()
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def set_workspace(self, workspace_root: str | Path | None, select_linked: bool = True) -> None:
        root: Optional[Path] = None
        if workspace_root:
            try:
                candidate = Path(workspace_root).expanduser().resolve()
                if candidate.exists() and candidate.is_dir():
                    root = candidate
            except Exception:  # noqa: BLE001
                root = None
        self._workspace_root = root
        if root is not None and select_linked:
            linked = self._store.find_project_by_workspace(root)
            if linked is not None:
                self._current_project_id = linked.id
                if linked.is_archived and not self._show_archived:
                    self._show_archived = True
                    self.show_archived_check.blockSignals(True)
                    self.show_archived_check.setChecked(True)
                    self.show_archived_check.blockSignals(False)
        self._refresh_all()

    def show_board(self) -> None:
        self._set_view_mode("board")

    def show_list(self) -> None:
        self._set_view_mode("list")

    def select_project(self, project_id: str) -> None:
        self._select_project(project_id)

    def new_task(self, status: str = "todo", project_id: str = "") -> None:
        self._on_new_task(status=status, project_id=project_id or None)

    def new_project(self) -> None:
        self._on_new_project()

    # ── state helpers ────────────────────────────────────────────────────
    def _center_on_parent(self) -> None:
        parent = self.parentWidget()
        screen = None
        try:
            screen = self.screen() or (parent.screen() if parent is not None else None)
        except Exception:  # noqa: BLE001
            screen = None
        if parent is not None:
            geo = parent.frameGeometry()
            self.move(geo.center() - self.rect().center())
        elif screen is not None:
            geo = screen.availableGeometry()
            self.move(geo.center() - self.rect().center())

    def _on_store_changed(self) -> None:
        self._refresh_all()
        self.data_changed.emit()

    def _brush_projects(self) -> list[Project]:
        return self._store.projects(include_archived=self._show_archived)

    def _current_project(self) -> Optional[Project]:
        if not self._current_project_id:
            return None
        return self._store.get_project(self._current_project_id)

    def _ensure_selection(self) -> None:
        visible = self._brush_projects()
        ids = {p.id for p in visible}
        if self._current_project_id in ids:
            return
        linked = (
            self._store.find_project_by_workspace(self._workspace_root)
            if self._workspace_root is not None
            else None
        )
        if linked is not None and linked.id in ids:
            self._current_project_id = linked.id
            return
        if visible:
            self._current_project_id = visible[0].id
        else:
            self._current_project_id = ""

    def _select_project(self, project_id: str) -> None:
        if project_id == self._current_project_id and self._current_project() is not None:
            self._refresh_all()
            return
        if self._store.get_project(project_id) is None:
            return
        self._current_project_id = project_id
        self._refresh_all()
        self._save_state()

    def _refresh_all(self) -> None:
        if self._refreshing:
            return
        self._refreshing = True
        try:
            self._refresh_workspace_badge()
            self._ensure_selection()
            # Keep the live selection reachable by the agent scope resolver even
            # before the next window-state save.
            if self._config is not None:
                try:
                    if self._config.get("pm_selected_project") != self._current_project_id:
                        self._config.set("pm_selected_project", self._current_project_id, save=False)
                except Exception:  # noqa: BLE001
                    logger.debug("Could not sync pm_selected_project", exc_info=True)
            self._refresh_sidebar()
            project = self._current_project()
            if project is None:
                self.stack.setCurrentIndex(0)
                self._refresh_empty_state()
                return
            self.stack.setCurrentIndex(1)
            self._refresh_project_header(project)
            self._refresh_filter_options(project)
            self._refresh_project_view(project)
        finally:
            self._refreshing = False

    def _refresh_workspace_badge(self) -> None:
        if self._workspace_root is not None:
            self.workspace_badge.setText(f"Workspace: {self._workspace_root.name}")
            self.workspace_badge.setToolTip(str(self._workspace_root))
        else:
            self.workspace_badge.setText("No workspace open")
            self.workspace_badge.setToolTip("")
        self.use_workspace_btn.setVisible(self._workspace_root is not None)

    def _refresh_empty_state(self) -> None:
        all_projects = self._store.all_projects()
        if all_projects and not self._show_archived:
            self.empty_title.setText("No active projects")
            self.empty_subtitle.setText(
                "All of your projects are archived. Tick “Show archived” in the sidebar "
                "to view them, or create a new project."
            )
        else:
            self.empty_title.setText("No projects yet")
            self.empty_subtitle.setText(
                "Plan your work with projects, tasks and a drag-and-drop kanban board.\n"
                "Create a project to get started."
            )

    def _refresh_sidebar(self) -> None:
        # Clear existing tiles
        while self.tiles_layout.count():
            item = self.tiles_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._tiles = {}

        projects = self._brush_projects()
        all_projects = self._store.all_projects()
        archived_exists = any(p.is_archived for p in all_projects)
        self.show_archived_check.blockSignals(True)
        self.show_archived_check.setChecked(self._show_archived)
        self.show_archived_check.setVisible(archived_exists)
        self.show_archived_check.blockSignals(False)

        if not projects:
            empty = QLabel(
                "No active projects.\nUse “New Project” to create one."
                if all_projects and not self._show_archived
                else "No projects yet.\nUse “New Project” to create one."
            )
            empty.setObjectName("pmMuted")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setWordWrap(True)
            empty.setContentsMargins(6, 20, 6, 20)
            self.tiles_layout.addWidget(empty)
        else:
            for project in projects:
                stats = self._store.project_stats(project.id)
                tile = ProjectTile(project, stats, active=project.id == self._current_project_id)
                tile.clicked.connect(self._select_project)
                tile.edit_requested.connect(self._on_edit_project)
                tile.archive_requested.connect(self._on_archive_project)
                tile.delete_requested.connect(self._on_delete_project)
                self._tiles[project.id] = tile
                self.tiles_layout.addWidget(tile)
        self.tiles_layout.addStretch(1)

        self.sidebar_count_badge.setText(str(len(projects)))
        open_tasks = sum(self._store.project_stats(p.id).open for p in projects)
        label = "project" if len(projects) == 1 else "projects"
        self.sidebar_stats.setText(f"{len(projects)} {label} · {open_tasks} open task(s)")

    def _refresh_project_header(self, project: Project) -> None:
        palette = pm_colors()
        self.header_color_bar.setStyleSheet(
            f"background-color: {project.color}; border-radius: 3px; border: none;"
        )
        self.header_title.setText(project.name)
        deadline_text, deadline_key = project_deadline_text(project.deadline)
        self.header_deadline.setText(deadline_text)
        self.header_deadline.setStyleSheet(
            f"color: {palette.get(deadline_key, palette['muted'])}; background: transparent;"
        )
        self.header_deadline.setVisible(bool(deadline_text))

        self.header_description.setText(project.description)
        self.header_description.setVisible(bool(project.description))

        has_ws = bool(project.workspace_path)
        self.header_workspace.setText(project.workspace_path if has_ws else "No workspace folder linked")
        self.header_workspace.setToolTip(project.workspace_path if has_ws else "")
        self.open_workspace_btn.setVisible(has_ws)

        can_link = self._workspace_root is not None and (
            not has_ws
            or self._workspace_root.resolve() != Path(project.workspace_path).resolve()
        )
        self.link_workspace_btn.setVisible(bool(can_link))
        if can_link:
            self.link_workspace_btn.setToolTip(
                f"Link this project to the current workspace: {self._workspace_root}"
            )

        self.edit_project_btn.setEnabled(True)
        if project.is_archived:
            self.archive_project_btn.setText("Restore")
            set_icon(self.archive_project_btn, "rotate-ccw", "success", 14)
        else:
            self.archive_project_btn.setText("Archive")
            set_icon(self.archive_project_btn, "archive", "warn", 14)

    def _refresh_filter_options(self, project: Project) -> None:
        self._updating_filters = True
        try:
            combo = self.assignee_filter
            previous = combo.currentData()
            combo.clear()
            combo.addItem("All assignees", "")
            for name in self._store.assignees(project.id):
                combo.addItem(make_icon("user", "muted", 13), name, name)
            if previous:
                idx = combo.findData(previous)
                combo.setCurrentIndex(idx if idx >= 0 else 0)
            else:
                combo.setCurrentIndex(0)
        finally:
            self._updating_filters = False

    def _current_filters(self) -> dict[str, Any]:
        return {
            "priority": self.priority_filter.currentData() or None,
            "assignee": self.assignee_filter.currentData() or None,
            "search": self.search_edit.text().strip(),
            "hide_done": self.hide_done_check.isChecked(),
        }

    def _refresh_project_view(self, project: Optional[Project] = None) -> None:
        project = project or self._current_project()
        if project is None:
            return
        filters = self._current_filters()
        self.board.refresh(
            project.id,
            priority=filters["priority"],
            assignee=filters["assignee"],
            search=filters["search"],
            hide_done=filters["hide_done"],
            accent_color=project.color,
        )
        self._refresh_table(project, filters)
        self.view_stack.setCurrentIndex(1 if self._view_mode == "list" else 0)
        self.board_btn.setChecked(self._view_mode == "board")
        self.list_btn.setChecked(self._view_mode == "list")

        stats = self._store.project_stats(project.id)
        self._update_stats_widgets(stats)

    def _update_stats_widgets(self, stats: ProjectStats) -> None:
        palette = pm_colors()
        self.progress_bar.setValue(stats.completion_percent)
        if stats.total == 0:
            self.summary_label.setText("No tasks yet — create your first task")
            color = palette["muted"]
        else:
            parts = [
                f"{stats.done} of {stats.total} tasks done",
                f"{stats.completion_percent}%",
            ]
            if stats.overdue:
                parts.append(f"{stats.overdue} overdue")
            self.summary_label.setText("  ·  ".join(parts))
            color = palette["danger"] if stats.overdue else palette["muted"]
        self.summary_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.clear_done_btn.setEnabled(stats.done > 0)

    # ── table view ───────────────────────────────────────────────────────
    def _on_table_sort_changed(self, column: int, order: Qt.SortOrder) -> None:
        if column >= 0:
            self._table_sort_col = column
            self._table_sort_order = order

    def _refresh_table(self, project: Project, filters: dict[str, Any]) -> None:
        palette = pm_colors()
        tasks = self._store.tasks(
            project.id,
            priority=filters["priority"],
            assignee=filters["assignee"],
            search=filters["search"],
            include_done=not filters["hide_done"],
        )
        table = self.table
        sort_col, sort_order = self._table_sort_col, self._table_sort_order
        table.setSortingEnabled(False)
        table.clearContents()
        table.setRowCount(len(tasks))
        for row, task in enumerate(tasks):
            status_rank = TASK_STATUSES.index(task.status) if task.status in TASK_STATUSES else 99
            priority_rank = (
                TASK_PRIORITIES.index(task.priority) if task.priority in TASK_PRIORITIES else 99
            )

            title_item = _sortable_item(task.title, task.title.lower(), task.id)
            if task.is_done:
                title_item.setIcon(make_icon("check-circle", "success", 15))
                title_item.setForeground(QColor(palette["muted"]))
            else:
                title_item.setIcon(make_icon("circle", "muted", 15))
            if task.description:
                title_item.setToolTip(task.description)
            table.setItem(row, 0, title_item)

            status_item = _sortable_item(
                STATUS_LABELS.get(task.status, task.status), status_rank, task.id
            )
            status_item.setForeground(QColor(status_color(task.status)))
            table.setItem(row, 1, status_item)

            priority_item = _sortable_item(
                PRIORITY_LABELS.get(task.priority, task.priority), priority_rank, task.id
            )
            priority_item.setForeground(QColor(priority_color(task.priority)))
            table.setItem(row, 2, priority_item)

            assignee_item = _sortable_item(task.assignee or "—", task.assignee.lower(), task.id)
            if not task.assignee:
                assignee_item.setForeground(QColor(palette["muted"]))
            table.setItem(row, 3, assignee_item)

            due_label, due_key = due_text(task)
            due_item = _sortable_item(
                due_label or "—", task.due_date or "9999-12-31", task.id
            )
            due_item.setForeground(QColor(palette.get(due_key, palette["muted"])))
            table.setItem(row, 4, due_item)

            tags_text = ", ".join(task.tags)
            tags_item = _sortable_item(tags_text or "—", tags_text.lower(), task.id)
            if not tags_text:
                tags_item.setForeground(QColor(palette["muted"]))
            tags_item.setToolTip(tags_text)
            table.setItem(row, 5, tags_item)

            file_text = task.file_path or "—"
            file_item = _sortable_item(file_text, task.file_path.lower(), task.id)
            if not task.file_path:
                file_item.setForeground(QColor(palette["muted"]))
            file_item.setToolTip(task.file_path)
            table.setItem(row, 6, file_item)

        table.setSortingEnabled(True)
        self._table_sort_col, self._table_sort_order = sort_col, sort_order
        table.sortItems(sort_col, sort_order)

    def _task_id_for_row(self, row: int) -> str:
        item = self.table.item(row, 0)
        if item is None:
            return ""
        return str(item.data(Qt.ItemDataRole.UserRole) or "")

    def _on_table_double_clicked(self, row: int, _column: int) -> None:
        task_id = self._task_id_for_row(row)
        if task_id:
            self._on_edit_task(task_id)

    def _on_table_context_menu(self, pos: QPoint) -> None:
        row = self.table.rowAt(pos.y())
        if row < 0:
            return
        task_id = self._task_id_for_row(row)
        if not task_id:
            return
        self._show_task_menu(task_id, self.table.viewport().mapToGlobal(pos))

    def _show_task_menu(self, task_id: str, global_pos: QPoint) -> None:
        task = self._store.get_task(task_id)
        if task is None:
            return
        menu = QMenu(self)
        edit_action = menu.addAction("Edit Task…")
        set_icon(edit_action, "pencil", "accent", 14)
        edit_action.triggered.connect(lambda: self._on_edit_task(task_id))

        move_menu = menu.addMenu("Move to")
        set_icon(move_menu, "move", "muted", 14)
        for status in TASK_STATUSES:
            if status == task.status:
                continue
            act = move_menu.addAction(STATUS_LABELS[status])
            act.triggered.connect(lambda _checked=False, st=status: self._on_move_task(task_id, st))

        if task.file_path:
            open_action = menu.addAction("Open Related File")
            set_icon(open_action, "file-code", "teal", 14)
            open_action.triggered.connect(lambda: self._on_open_related_file(task.file_path))

        menu.addSeparator()
        delete_action = menu.addAction("Delete Task")
        set_icon(delete_action, "trash", "danger", 14)
        delete_action.triggered.connect(lambda: self._on_delete_task(task_id))
        menu.exec(global_pos)

    # ── events / filters ─────────────────────────────────────────────────
    def _on_filter_changed(self, *_args) -> None:
        if self._updating_filters or self._refreshing:
            return
        project = self._current_project()
        if project is None:
            return
        self._refresh_project_view(project)

    def _on_show_archived_toggled(self, checked: bool) -> None:
        self._show_archived = bool(checked)
        self._refresh_all()
        self._save_state()

    def _set_view_mode(self, mode: str) -> None:
        if mode not in ("board", "list"):
            return
        self._view_mode = mode
        if hasattr(self, "view_stack"):
            self.view_stack.setCurrentIndex(1 if mode == "list" else 0)
            self.board_btn.setChecked(mode == "board")
            self.list_btn.setChecked(mode == "list")
        self._save_state()

    def _focus_search(self) -> None:
        self.search_edit.setFocus()
        self.search_edit.selectAll()

    # ── project CRUD ─────────────────────────────────────────────────────
    def _on_new_project(self) -> None:
        default_ws = str(self._workspace_root) if self._workspace_root is not None else ""
        dialog = ProjectDialog(self, default_workspace=default_ws)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        try:
            project = self._store.create_project(**values)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "New Project", str(exc))
            return
        self._current_project_id = project.id
        self._refresh_all()
        self._save_state()

    def _on_edit_project(self, project_id: Optional[str] = None) -> None:
        project = self._store.get_project(project_id) if project_id else self._current_project()
        if project is None:
            return
        dialog = ProjectDialog(
            self,
            project=project,
            default_workspace=str(self._workspace_root) if self._workspace_root else "",
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self._store.update_project(project.id, **dialog.values())
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Edit Project", str(exc))

    def _on_delete_project(self, project_id: Optional[str] = None) -> None:
        project = self._store.get_project(project_id) if project_id else self._current_project()
        if project is None:
            return
        count = self._store.project_stats(project.id).total
        tasks_note = f" and its {count} task(s)" if count else ""
        answer = QMessageBox.question(
            self,
            "Delete Project",
            f"Delete project “{project.name}”{tasks_note}?\n\nThis cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._store.delete_project(project.id)

    def _on_archive_project(self, project_id: Optional[str] = None) -> None:
        project = self._store.get_project(project_id) if project_id else self._current_project()
        if project is None:
            return
        try:
            self._store.archive_project(project.id, archived=not project.is_archived)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Archive Project", str(exc))

    def _on_import_workspace(self) -> None:
        if self._workspace_root is None:
            QMessageBox.information(
                self, "Use Current Workspace", "Open a folder in DevRoom first."
            )
            return
        try:
            project = self._store.ensure_project_for_workspace(
                name=self._workspace_root.name,
                workspace_path=str(self._workspace_root),
                description=f"Project for workspace {self._workspace_root}",
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Use Current Workspace", str(exc))
            return
        self._current_project_id = project.id
        self._refresh_all()
        self._save_state()

    def _on_link_workspace(self) -> None:
        project = self._current_project()
        if project is None:
            return
        if self._workspace_root is None:
            QMessageBox.information(
                self, "Link Workspace", "Open a folder in DevRoom first, then link it here."
            )
            return
        other = self._store.find_project_by_workspace(self._workspace_root)
        old_other_path = ""
        if other is not None and other.id != project.id:
            answer = QMessageBox.question(
                self,
                "Link Workspace",
                f"This workspace is already linked to “{other.name}”.\n"
                f"Re-link it to “{project.name}”?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            old_other_path = other.workspace_path
        old_project_path = project.workspace_path
        # Link the new project first so a failure never erases the old link.
        try:
            self._store.update_project(project.id, workspace_path=str(self._workspace_root))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Link Workspace", str(exc))
            return
        if old_other_path and other is not None:
            try:
                self._store.update_project(other.id, workspace_path="")
            except Exception:  # noqa: BLE001
                logger.exception("Could not unlink previous workspace project")
                # Roll back the new link to avoid two projects claiming it.
                try:
                    self._store.update_project(project.id, workspace_path=old_project_path)
                except Exception:  # noqa: BLE001
                    logger.exception("Could not roll back workspace link")
                QMessageBox.warning(
                    self,
                    "Link Workspace",
                    "Could not unlink the previous project; the workspace link was left unchanged.",
                )

    def _on_open_project_workspace(self) -> None:
        project = self._current_project()
        if project is None or not project.workspace_path:
            return
        path = Path(project.workspace_path)
        if not path.exists() or not path.is_dir():
            QMessageBox.information(
                self, "Open Folder", f"The linked folder no longer exists:\n{path}"
            )
            return
        self.open_workspace_requested.emit(str(path))

    # ── task CRUD ────────────────────────────────────────────────────────
    def _on_new_task(self, status: str = "todo", project_id: Optional[str] = None) -> None:
        if isinstance(status, bool):  # clicked signal passes checked
            status = "todo"
        pid = project_id or self._current_project_id
        project = self._store.get_project(pid) if pid else None
        if project is None:
            QMessageBox.information(
                self, "New Task", "Create or select a project before adding tasks."
            )
            return
        ws_root = (
            str(self._workspace_root)
            if self._workspace_root is not None
            else project.workspace_path
        )
        dialog = TaskDialog(
            self,
            store=self._store,
            project_id=project.id,
            default_status=status if status in TASK_STATUSES else "todo",
            workspace_root=ws_root,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        target_pid = values.pop("project_id")
        try:
            self._store.create_task(target_pid, **values)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "New Task", str(exc))
            return
        if target_pid != self._current_project_id:
            self._current_project_id = target_pid
            self._refresh_all()
            self._save_state()

    def _on_edit_task(self, task_id: str) -> None:
        task = self._store.get_task(task_id)
        if task is None:
            return
        project = self._store.get_project(task.project_id)
        ws_root = (
            str(self._workspace_root)
            if self._workspace_root is not None
            else (project.workspace_path if project else "")
        )
        dialog = TaskDialog(
            self,
            store=self._store,
            project_id=task.project_id,
            task=task,
            workspace_root=ws_root,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        target_pid = values.get("project_id")
        try:
            self._store.update_task(task_id, **values)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Edit Task", str(exc))
            return
        if target_pid and target_pid != self._current_project_id:
            self._current_project_id = target_pid
            self._refresh_all()
            self._save_state()
        elif self._workspace_root is not None:
            self._save_state()

    def _on_delete_task(self, task_id: str) -> None:
        task = self._store.get_task(task_id)
        if task is None:
            return
        answer = QMessageBox.question(
            self,
            "Delete Task",
            f"Delete task “{task.title}”?\n\nThis cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._store.delete_task(task_id)

    def _on_move_task(self, task_id: str, status: str) -> None:
        try:
            self._store.move_task(task_id, status)
        except Exception:  # noqa: BLE001
            logger.exception("Could not move task %s to %s", task_id, status)

    def _on_task_dropped(self, task_id: str, status: str, index: int) -> None:
        try:
            self._store.move_task(task_id, status, index)
        except Exception:  # noqa: BLE001
            logger.exception("Could not move dropped task %s", task_id)

    def _on_clear_done(self) -> None:
        project = self._current_project()
        if project is None:
            return
        done = self._store.project_stats(project.id).done
        if done <= 0:
            return
        answer = QMessageBox.question(
            self,
            "Clear Completed Tasks",
            f"Delete {done} completed task(s) from “{project.name}”?\n\nThis cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._store.clear_completed(project.id)

    def _on_open_related_file(self, file_path: str) -> None:
        raw = (file_path or "").strip()
        if not raw:
            return
        candidate = Path(raw)
        if not candidate.is_absolute():
            base: Optional[Path] = None
            project = self._current_project()
            if self._workspace_root is not None:
                base = self._workspace_root
            elif project is not None and project.workspace_path:
                base = Path(project.workspace_path)
            if base is not None:
                candidate = base / candidate
        try:
            resolved = candidate.resolve()
        except Exception:  # noqa: BLE001
            resolved = candidate
        if not resolved.exists() or not resolved.is_file():
            QMessageBox.information(
                self, "Open Related File", f"File not found:\n{resolved}"
            )
            return
        self.open_file_requested.emit(str(resolved))

    # ── Qt events ────────────────────────────────────────────────────────
    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._refresh_all()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._save_state()
        super().closeEvent(event)


__all__ = ["ProjectManagerWindow", "ProjectTile"]
