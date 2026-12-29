"""Kanban board widgets with drag-and-drop for the Project Manager."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QMimeData, QPoint, QPointF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QDrag, QDragEnterEvent, QDragLeaveEvent, QDragMoveEvent, QDropEvent
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.project_management import (
    STATUS_LABELS,
    TASK_STATUSES,
    ProjectManagementStore,
    Task,
)
from ui.common.icons import set_icon, set_label_icon
from ui.project_management.style import (
    due_text,
    pm_colors,
    priority_color,
    priority_soft_color,
    repolish,
    status_color,
)

logger = logging.getLogger(__name__)

TASK_MIME = "application/x-devroom-task-id"
COLUMN_WIDTH = 296
CARD_SPACING = 8


def _pill_style(fg: str, bg: str) -> str:
    return (
        f"color: {fg}; background-color: {bg}; border: 1px solid {fg};"
        " border-radius: 8px; padding: 1px 7px; font-size: 10px; font-weight: 700;"
        " letter-spacing: 0.3px;"
    )


def _task_id_from_mime(mime: QMimeData) -> str:
    if mime is None or not mime.hasFormat(TASK_MIME):
        return ""
    try:
        return bytes(mime.data(TASK_MIME)).decode("utf-8", errors="ignore").strip()
    except Exception:  # noqa: BLE001
        return ""


class TaskCard(QFrame):
    """One draggable task card shown in a Kanban column."""

    edit_requested = Signal(str)
    delete_requested = Signal(str)
    move_requested = Signal(str, str)
    open_file_requested = Signal(str)

    def __init__(
        self,
        task: Task,
        accent_color: Optional[str] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.task = task
        self._drag_start: Optional[QPoint] = None
        self._drag_active = False
        self.setObjectName("pmCard")
        self.setProperty("taskId", task.id)
        self.setProperty("dragging", False)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        if accent_color:
            self.setStyleSheet(
                f"QFrame#pmCard {{ border-left: 3px solid {accent_color}; }}"
            )
        self.setToolTip("Double-click to edit · drag to move between columns")
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._build_ui()
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.DefaultContextMenu)

    # ── construction ─────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        palette = pm_colors()
        task = self.task
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 8, 9)
        layout.setSpacing(6)

        # Top row: priority pill + overflow menu
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        pill = QLabel(task.priority.upper())
        pill.setStyleSheet(
            _pill_style(priority_color(task.priority), priority_soft_color(task.priority))
        )
        pill.setToolTip(f"Priority: {task.priority.capitalize()}")
        top.addWidget(pill, 0, Qt.AlignmentFlag.AlignLeft)

        if task.is_done:
            done_chip = QLabel("DONE")
            done_chip.setStyleSheet(_pill_style(palette["success"], palette["success_soft"]))
            top.addWidget(done_chip, 0, Qt.AlignmentFlag.AlignLeft)

        top.addStretch(1)
        menu_btn = QPushButton()
        menu_btn.setObjectName("pmIconButton")
        menu_btn.setFixedSize(26, 24)
        menu_btn.setIconSize(QSize(15, 15))
        menu_btn.setToolTip("Task actions")
        menu_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        menu_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        set_icon(menu_btn, "more", "muted", 15)
        menu_btn.clicked.connect(self._show_menu)
        top.addWidget(menu_btn)
        layout.addLayout(top)

        # Title
        title = QLabel(task.title)
        title.setObjectName("pmCardTitle")
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setWordWrap(True)
        if task.is_done:
            font = title.font()
            font.setStrikeOut(True)
            title.setFont(font)
            title.setStyleSheet(f"color: {palette['muted']};")
        layout.addWidget(title)

        # Description preview (single compact line)
        if task.description:
            preview = " ".join(task.description.split())
            if len(preview) > 110:
                preview = preview[:107].rstrip() + "…"
            desc = QLabel(preview)
            desc.setObjectName("pmCardMeta")
            desc.setTextFormat(Qt.TextFormat.PlainText)
            desc.setWordWrap(True)
            layout.addWidget(desc)

        # Meta rows: due date / assignee / related file
        meta_added = False
        if task.due_date:
            text, key = due_text(task)
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(5)
            icon = QLabel()
            set_label_icon(icon, "calendar", key, 12)
            row.addWidget(icon)
            lbl = QLabel(text)
            lbl.setObjectName("pmCardMeta")
            lbl.setStyleSheet(f"color: {palette.get(key, palette['muted'])};")
            row.addWidget(lbl, stretch=1)
            layout.addLayout(row)
            meta_added = True

        if task.assignee:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(5)
            icon = QLabel()
            set_label_icon(icon, "user", "muted", 12)
            row.addWidget(icon)
            lbl = QLabel(task.assignee)
            lbl.setObjectName("pmCardMeta")
            lbl.setTextFormat(Qt.TextFormat.PlainText)
            row.addWidget(lbl, stretch=1)
            layout.addLayout(row)
            meta_added = True

        if task.file_path:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(5)
            icon = QLabel()
            set_label_icon(icon, "file-code", "teal", 12)
            row.addWidget(icon)
            lbl = QLabel(Path(task.file_path).name or task.file_path)
            lbl.setObjectName("pmCardMeta")
            lbl.setTextFormat(Qt.TextFormat.PlainText)
            lbl.setToolTip(task.file_path)
            row.addWidget(lbl, stretch=1)
            layout.addLayout(row)
            meta_added = True

        # Tag chips (max 3 + "+N")
        if task.tags:
            tags_row = QHBoxLayout()
            tags_row.setContentsMargins(0, 0, 0, 0)
            tags_row.setSpacing(4)
            for tag in task.tags[:3]:
                chip = QLabel(tag if len(tag) <= 14 else tag[:13] + "…")
                chip.setObjectName("pmTag")
                chip.setToolTip(f"Tag: {tag}")
                tags_row.addWidget(chip)
            if len(task.tags) > 3:
                more = QLabel(f"+{len(task.tags) - 3}")
                more.setObjectName("pmTag")
                more.setToolTip(", ".join(task.tags[3:]))
                tags_row.addWidget(more)
            tags_row.addStretch(1)
            layout.addLayout(tags_row)
            meta_added = True

        if meta_added:
            layout.setSpacing(6)

    # ── actions ──────────────────────────────────────────────────────────
    def _show_menu(self, *_args) -> None:
        btn = self.sender()
        if isinstance(btn, QWidget):
            pos = btn.mapToGlobal(btn.rect().bottomLeft())
        else:
            pos = self.mapToGlobal(self.rect().center())
        self._open_menu(pos)

    def _open_menu(self, global_pos: QPoint) -> None:
        menu = QMenu(self)
        edit_action = menu.addAction("Edit Task…")
        set_icon(edit_action, "pencil", "accent", 14)
        edit_action.triggered.connect(lambda: self.edit_requested.emit(self.task.id))

        move_menu = menu.addMenu("Move to")
        set_icon(move_menu, "move", "muted", 14)
        for status in TASK_STATUSES:
            if status == self.task.status:
                continue
            act = move_menu.addAction(STATUS_LABELS[status])
            act.triggered.connect(
                lambda _checked=False, st=status: self.move_requested.emit(self.task.id, st)
            )

        if self.task.file_path:
            open_action = menu.addAction("Open Related File")
            set_icon(open_action, "file-code", "teal", 14)
            open_action.triggered.connect(
                lambda: self.open_file_requested.emit(self.task.file_path)
            )

        menu.addSeparator()
        delete_action = menu.addAction("Delete Task")
        set_icon(delete_action, "trash", "danger", 14)
        delete_action.triggered.connect(lambda: self.delete_requested.emit(self.task.id))
        menu.exec(global_pos)

    # ── mouse / drag & drop ──────────────────────────────────────────────
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if not (event.buttons() & Qt.MouseButton.LeftButton) or self._drag_start is None:
            return super().mouseMoveEvent(event)
        distance = (event.position().toPoint() - self._drag_start).manhattanLength()
        if distance < QApplication.startDragDistance():
            return super().mouseMoveEvent(event)
        self._start_drag()
        self._drag_start = None

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_start = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.edit_requested.emit(self.task.id)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        self._open_menu(event.globalPos())
        event.accept()

    def _start_drag(self) -> None:
        mime = QMimeData()
        mime.setData(TASK_MIME, self.task.id.encode("utf-8"))
        mime.setText(self.task.title)
        drag = QDrag(self)
        drag.setMimeData(mime)
        pixmap = self.grab()
        if pixmap.width() > 340:
            pixmap = pixmap.scaledToWidth(340, Qt.TransformationMode.SmoothTransformation)
        drag.setPixmap(pixmap)
        drag.setHotSpot(QPoint(min(30, pixmap.width() // 2), min(20, pixmap.height() // 2)))
        self._drag_active = True
        self.setProperty("dragging", True)
        repolish(self)
        try:
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            self._drag_active = False
            try:
                self.setProperty("dragging", False)
                repolish(self)
            except RuntimeError:
                pass


class _ColumnScroll(QScrollArea):
    """Transparent scroll area that forwards drops to its column."""

    def __init__(self, column: "TaskColumn") -> None:
        super().__init__(column)
        self._column = column
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setAcceptDrops(True)

    def _container_pos(self, event) -> QPoint:
        return self._column._container.mapFrom(
            self.viewport(), event.position().toPoint()
        )

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        self._column.handle_drag_enter(event, self._container_pos(event))

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:  # noqa: N802
        self._column.handle_drag_move(event, self._container_pos(event))

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:  # noqa: N802
        self._column.handle_drag_leave(event)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        self._column.handle_drop(event, self._container_pos(event))


class TaskColumn(QFrame):
    """A single Kanban status column with a scrollable card list."""

    task_dropped = Signal(str, str, int)  # task_id, status, index
    add_task_requested = Signal(str)
    edit_requested = Signal(str)
    delete_requested = Signal(str)
    move_requested = Signal(str, str)
    open_file_requested = Signal(str)

    def __init__(self, status: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.status = status
        self._cards: list[TaskCard] = []
        self._drop_index = 0
        self._indicator_visible = False
        self.setObjectName("pmColumn")
        self.setProperty("dropActive", False)
        self.setAcceptDrops(True)
        self.setFixedWidth(COLUMN_WIDTH)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self._build_ui()

    # ── construction ─────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        palette = pm_colors()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        header = QHBoxLayout()
        header.setContentsMargins(2, 2, 0, 2)
        header.setSpacing(7)
        dot = QLabel()
        dot.setFixedSize(10, 10)
        dot.setStyleSheet(
            f"background-color: {status_color(self.status)}; border-radius: 5px; border: none;"
        )
        header.addWidget(dot)
        title = QLabel(STATUS_LABELS[self.status])
        title.setObjectName("pmColumnTitle")
        header.addWidget(title)
        self.count_badge = QLabel("0")
        self.count_badge.setObjectName("pmCountBadge")
        self.count_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(self.count_badge)
        header.addStretch(1)
        add_btn = QPushButton()
        add_btn.setObjectName("pmIconButton")
        add_btn.setFixedSize(26, 26)
        add_btn.setIconSize(QSize(15, 15))
        add_btn.setToolTip(f"Add task to {STATUS_LABELS[self.status]}")
        add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        set_icon(add_btn, "plus", "accent", 15)
        add_btn.clicked.connect(lambda: self.add_task_requested.emit(self.status))
        header.addWidget(add_btn)
        layout.addLayout(header)

        self._scroll = _ColumnScroll(self)
        self._container = QWidget()
        self._container.setObjectName("pmColumnBody")
        self._container.setStyleSheet("QWidget#pmColumnBody { background: transparent; }")
        self._cards_layout = QVBoxLayout(self._container)
        self._cards_layout.setContentsMargins(0, 0, 2, 2)
        self._cards_layout.setSpacing(CARD_SPACING)
        self._cards_layout.addStretch(1)
        self._scroll.setWidget(self._container)
        layout.addWidget(self._scroll, stretch=1)

        # Insertion indicator overlay (positioned manually while dragging)
        self._indicator = QFrame(self._container)
        self._indicator.setObjectName("pmDropIndicator")
        self._indicator.setFixedHeight(4)
        self._indicator.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._indicator.hide()

        footer = QPushButton("Add task")
        footer.setObjectName("pmAddTask")
        footer.setIconSize(QSize(13, 13))
        footer.setCursor(Qt.CursorShape.PointingHandCursor)
        set_icon(footer, "plus", "muted", 13)
        footer.clicked.connect(lambda: self.add_task_requested.emit(self.status))
        layout.addWidget(footer)

        # Suppress unused warning for palette fetched for future styling tweaks.
        _ = palette

    # ── content ──────────────────────────────────────────────────────────
    def _clear_cards(self) -> None:
        self._indicator.hide()
        self._indicator_visible = False
        self._cards = []
        while self._cards_layout.count():
            item = self._cards_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def set_tasks(self, tasks: list[Task], accent_color: Optional[str] = None) -> None:
        self._clear_cards()
        if not tasks:
            empty = QLabel("No tasks here yet")
            empty.setObjectName("pmMuted")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setContentsMargins(0, 18, 0, 18)
            self._cards_layout.addWidget(empty)
        for task in tasks:
            card = TaskCard(task, accent_color=accent_color)
            card.edit_requested.connect(self.edit_requested)
            card.delete_requested.connect(self.delete_requested)
            card.move_requested.connect(self.move_requested)
            card.open_file_requested.connect(self.open_file_requested)
            self._cards.append(card)
            self._cards_layout.addWidget(card)
        self._cards_layout.addStretch(1)
        self.count_badge.setText(str(len(tasks)))

    def card_ids(self) -> list[str]:
        return [card.task.id for card in self._cards]

    def cards(self) -> list[TaskCard]:
        return list(self._cards)

    # ── drag & drop helpers ──────────────────────────────────────────────
    def _container_pos_from(self, source: QWidget, pos: QPointF) -> QPoint:
        return self._container.mapFrom(source, pos.toPoint())

    def _drop_index_at(self, pos: QPoint, dragged_id: str = "") -> int:
        others = [c for c in self._cards if c.task.id != dragged_id]
        idx = 0
        for card in others:
            center_y = card.geometry().center().y()
            if pos.y() > center_y:
                idx += 1
            else:
                break
        return idx

    def _show_indicator_at(self, index: int) -> None:
        self._drop_index = index
        self._indicator_visible = True
        others = [c for c in self._cards if not getattr(c, "_drag_active", False)]
        # Cards being dragged from this column stay visible until the drop, so
        # exclude the active drag source when computing the gap.
        active = [c for c in self._cards if getattr(c, "_drag_active", False)]
        if active:
            others = [c for c in self._cards if c not in active]
        width = max(20, self._container.width() - 6)
        if not others:
            y = 6
        elif index <= 0:
            y = others[0].y() - 5
        elif index >= len(others):
            last = others[-1]
            y = last.y() + last.height() + 3
        else:
            prev_card, next_card = others[index - 1], others[index]
            y = (prev_card.y() + prev_card.height() + next_card.y()) // 2 - 2
        y = max(0, y)
        self._indicator.setGeometry(3, y, width, 4)
        self._indicator.raise_()
        self._indicator.show()

    def _set_drop_active(self, active: bool) -> None:
        if bool(self.property("dropActive")) == active:
            return
        self.setProperty("dropActive", active)
        repolish(self)

    def _clear_drop_visuals(self) -> None:
        self._indicator.hide()
        self._indicator_visible = False
        self._set_drop_active(False)

    def handle_drag_enter(self, event, container_pos: QPoint) -> None:
        task_id = _task_id_from_mime(event.mimeData())
        if not task_id:
            event.ignore()
            return
        event.acceptProposedAction()
        self._set_drop_active(True)
        self._show_indicator_at(self._drop_index_at(container_pos, task_id))

    def handle_drag_move(self, event, container_pos: QPoint) -> None:
        task_id = _task_id_from_mime(event.mimeData())
        if not task_id:
            event.ignore()
            return
        event.acceptProposedAction()
        self._set_drop_active(True)
        self._show_indicator_at(self._drop_index_at(container_pos, task_id))

    def handle_drag_leave(self, event) -> None:
        self._clear_drop_visuals()
        event.accept()

    def handle_drop(self, event, container_pos: QPoint) -> None:
        task_id = _task_id_from_mime(event.mimeData())
        if not task_id:
            event.ignore()
            return
        index = self._drop_index_at(container_pos, task_id)
        self._clear_drop_visuals()
        event.acceptProposedAction()
        status = self.status
        # Defer the signal so the drop finishes before the board rebuilds and
        # replaces the drag source card.
        QTimer.singleShot(
            0, lambda tid=task_id, st=status, idx=index: self.task_dropped.emit(tid, st, idx)
        )

    # Column-level DnD (header, footer, padding)
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        self.handle_drag_enter(event, self._container_pos_from(self, event.position()))

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:  # noqa: N802
        self.handle_drag_move(event, self._container_pos_from(self, event.position()))

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:  # noqa: N802
        self.handle_drag_leave(event)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        self.handle_drop(event, self._container_pos_from(self, event.position()))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._indicator_visible:
            self._show_indicator_at(self._drop_index)


class KanbanBoard(QWidget):
    """Horizontal board of five status columns backed by the project store."""

    task_dropped = Signal(str, str, int)
    add_task_requested = Signal(str)
    edit_requested = Signal(str)
    delete_requested = Signal(str)
    move_requested = Signal(str, str)
    open_file_requested = Signal(str)

    def __init__(self, store: ProjectManagementStore, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._store = store
        self._project_id = ""
        self.columns: dict[str, TaskColumn] = {}
        self._visible_ids: dict[str, list[str]] = {}
        self._full_ids: dict[str, list[str]] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        self.canvas = QWidget()
        self.canvas.setObjectName("pmBoardCanvas")
        self.canvas.setStyleSheet("QWidget#pmBoardCanvas { background: transparent; }")
        self.canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout = QHBoxLayout(self.canvas)
        layout.setContentsMargins(0, 0, 4, 2)
        layout.setSpacing(12)
        for status in TASK_STATUSES:
            column = TaskColumn(status)
            column.task_dropped.connect(self._on_column_task_dropped)
            column.add_task_requested.connect(self.add_task_requested)
            column.edit_requested.connect(self.edit_requested)
            column.delete_requested.connect(self.delete_requested)
            column.move_requested.connect(self.move_requested)
            column.open_file_requested.connect(self.open_file_requested)
            self.columns[status] = column
            layout.addWidget(column)
        layout.addStretch(0)
        board_width = len(TASK_STATUSES) * COLUMN_WIDTH + (len(TASK_STATUSES) - 1) * 12 + 8
        self.canvas.setMinimumWidth(board_width)
        self.scroll.setWidget(self.canvas)
        outer.addWidget(self.scroll)

    def refresh(
        self,
        project_id: str,
        *,
        priority: Optional[str] = None,
        assignee: Optional[str] = None,
        search: str = "",
        hide_done: bool = False,
        accent_color: Optional[str] = None,
    ) -> None:
        self._project_id = project_id or ""
        for status in TASK_STATUSES:
            column = self.columns[status]
            full_tasks: list[Task] = []
            if not self._project_id or (hide_done and status == "done"):
                tasks: list[Task] = []
            else:
                full_tasks = self._store.tasks_for_status(self._project_id, status)
                tasks = self._store.tasks_for_status(
                    self._project_id,
                    status,
                    priority=priority,
                    assignee=assignee,
                    search=search,
                )
            self._full_ids[status] = [t.id for t in full_tasks]
            self._visible_ids[status] = [t.id for t in tasks]
            column.set_tasks(tasks, accent_color=accent_color)

    def _on_column_task_dropped(self, task_id: str, status: str, visible_index: int) -> None:
        """Translate a drop index among filtered cards to the full column order."""
        full = [tid for tid in self._full_ids.get(status, []) if tid != task_id]
        visible = [tid for tid in self._visible_ids.get(status, []) if tid != task_id]
        if visible_index <= 0:
            index = 0
        elif visible_index >= len(visible):
            index = len(full)
        else:
            anchor = visible[visible_index]
            try:
                index = full.index(anchor)
            except ValueError:
                index = len(full)
        self.task_dropped.emit(task_id, status, index)

    def column(self, status: str) -> TaskColumn:
        return self.columns[status]


__all__ = ["COLUMN_WIDTH", "KanbanBoard", "TASK_MIME", "TaskCard", "TaskColumn"]
