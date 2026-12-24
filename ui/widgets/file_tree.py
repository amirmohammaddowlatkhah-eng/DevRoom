"""
File tree widget (enhanced).

Two tabs:
- **Main project** — the host-shared project tree (synced to every team member
  when the host opens a project while hosting).
- **Local files** — the member's own workspace, with the usual "Open Folder"
  behaviour.

Features:
- Filters out noise directories (__pycache__, .git, venv, node_modules, ...) via QSortFilterProxyModel
- Uses core.file_ops so EventBus stays synchronized with open editor tabs
- Renders colored member presence dots next to open/editing files in Team Mode
  (filled circle ● = Editing, hollow circle ○ = Opened)
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QDir, QModelIndex, QRect, QSize, QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QAction, QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QFileDialog,
    QFileSystemModel,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QStackedLayout,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTabWidget,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from core.events import Event, get_bus
from core.file_ops import create_file, delete_file, move_path
from core.workspace import get_workspace
from team.presence.tracker import get_presence_tracker
from ui.common.file_icons import clear_cache, file_icon
from ui.common.icons import register_refresher, set_icon
from ui.theme_manager import active_touch_mode

logger = logging.getLogger(__name__)


def _tree_icon_px() -> int:
    return 22 if active_touch_mode() else 16


def _refresh_file_icons(widget: "FileTreeWidget") -> None:
    """Drop cached icons and repaint both trees after a theme / touch switch."""
    clear_cache()
    for pane in widget.panes():
        pane.tree.setIconSize(QSize(_tree_icon_px(), _tree_icon_px()))
        pane.tree.viewport().update()

IGNORED_DIR_NAMES = {
    "__pycache__", ".git", ".github", ".venv", "venv", "env", ".env",
    "node_modules", "dist", "build", ".idea", ".vscode", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", "site-packages",
}


class _ProjectFilterProxy(QSortFilterProxyModel):
    """Hides ignored directories such as __pycache__ and .git.

    It also supplies the per-file-type icons: ``QFileSystemModel`` would use the
    native Windows shell icons, which are generic (or a Python-launcher icon)
    and do not follow the app theme.  Resolving the icon here keeps the tree and
    the editor tabs visually consistent and lets a theme switch take effect on
    the next repaint.
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._expanded: set[str] = set()

    def mark_expanded(self, path: Path, expanded: bool) -> None:
        """Remember which folders are open so they get the open-folder icon."""
        key = str(path)
        if expanded:
            self._expanded.add(key)
        else:
            self._expanded.discard(key)
            prefix = key.rstrip("\\/") + "\\"
            prefix_fwd = key.rstrip("\\/") + "/"
            self._expanded = {
                p for p in self._expanded
                if not (p.startswith(prefix) or p.startswith(prefix_fwd))
            }

    def clear_expanded(self) -> None:
        self._expanded.clear()

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DecorationRole and index.isValid():
            source = self.sourceModel()
            if isinstance(source, QFileSystemModel):
                path = Path(source.filePath(self.mapToSource(index)))
                if path.name:
                    return file_icon(
                        path,
                        22 if active_touch_mode() else 16,
                        is_dir=path.is_dir(),
                        expanded=str(path) in self._expanded,
                    )
        return super().data(index, role)

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        model = self.sourceModel()
        if isinstance(model, QFileSystemModel):
            idx = model.index(source_row, 0, source_parent)
            name = model.fileName(idx)
            if name in IGNORED_DIR_NAMES:
                return False
        return super().filterAcceptsRow(source_row, source_parent)


class _PresenceDotDelegate(QStyledItemDelegate):
    """Paints colored member presence dots (filled = editing, hollow = opened) on file rows."""

    def __init__(self, pane: "_TreePane") -> None:
        super().__init__(pane.tree)
        self._pane = pane

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        super().paint(painter, option, index)
        if not index.isValid():
            return
        try:
            path = self._pane.path_from_proxy_index(index)
        except RuntimeError:
            return
        if not path.is_file():
            return

        indicators = get_presence_tracker().indicators_for_file(path)
        if not indicators:
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        dot_size = 8
        spacing = 4
        x = option.rect.right() - 10 - dot_size
        cy = option.rect.center().y() - (dot_size // 2)

        for ind in reversed(indicators[:5]):
            color = QColor(ind.color or "#8aadf4")
            if ind.is_editing:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
            else:
                pen = QPen(color)
                pen.setWidth(2)
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QRect(x, cy, dot_size, dot_size))
            x -= (dot_size + spacing)

        painter.restore()


class _TreePane(QWidget):
    """One filesystem tree (a shared/main project or the local workspace)."""

    file_open_requested = Signal(str)

    def __init__(
        self,
        empty_title: str,
        empty_hint: str,
        *,
        show_empty_open: bool,
        on_open_folder=None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._root: Optional[Path] = None
        self._on_open_folder_cb = on_open_folder
        self._build_ui(empty_title, empty_hint, show_empty_open)

    def _build_ui(self, empty_title: str, empty_hint: str, show_empty_open: bool) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._stack = QStackedLayout()

        # Empty state widget
        empty = QWidget()
        empty_layout = QVBoxLayout(empty)
        empty_layout.addStretch()
        empty_msg = QLabel(empty_title)
        empty_msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_msg.setStyleSheet("color: #6c7086; font-size: 13px;")
        empty_layout.addWidget(empty_msg)
        hint_msg = QLabel(empty_hint)
        hint_msg.setWordWrap(True)
        hint_msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint_msg.setStyleSheet("color: #6c7086; font-size: 11px;")
        empty_layout.addWidget(hint_msg)
        if show_empty_open and self._on_open_folder_cb is not None:
            empty_btn = QPushButton("Open Folder")
            empty_btn.setObjectName("primary")
            set_icon(empty_btn, "folder-open", "on-accent", 15)
            empty_btn.clicked.connect(self._on_open_folder_cb)
            empty_layout.addWidget(empty_btn, alignment=Qt.AlignmentFlag.AlignCenter)
        empty_layout.addStretch()
        self._stack.addWidget(empty)

        # FileSystemModel + Proxy
        self.model = QFileSystemModel()
        self.model.setFilter(
            QDir.Filter.AllDirs
            | QDir.Filter.Files
            | QDir.Filter.Hidden
            | QDir.Filter.NoDotAndDotDot
        )
        self.model.setReadOnly(False)

        self.proxy = _ProjectFilterProxy(self)
        self.proxy.setSourceModel(self.model)

        self.tree = QTreeView()
        self.tree.setModel(self.proxy)
        self.tree.setHeaderHidden(True)
        self.tree.setAnimated(True)
        self.tree.setIndentation(14)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._on_context_menu)
        self.tree.doubleClicked.connect(self._on_double_clicked)
        self.tree.setItemDelegate(_PresenceDotDelegate(self))
        self.tree.setIconSize(QSize(_tree_icon_px(), _tree_icon_px()))
        self.tree.expanded.connect(self._on_dir_expanded)
        self.tree.collapsed.connect(self._on_dir_collapsed)

        for col in range(1, self.model.columnCount()):
            self.tree.hideColumn(col)

        self._stack.addWidget(self.tree)
        host = QWidget()
        host.setLayout(self._stack)
        outer.addWidget(host, stretch=1)

    # ── root / path helpers ──────────────────────────────────────────────
    @property
    def root(self) -> Optional[Path]:
        return self._root

    def set_root(self, path: str | Path, label: str = "") -> None:
        p = Path(path)
        if not p.exists() or not p.is_dir():
            logger.warning("set_root: not a directory: %s", p)
            return
        self._root = p
        self.proxy.clear_expanded()
        src_root = self.model.setRootPath(str(p))
        proxy_root = self.proxy.mapFromSource(src_root)
        self.tree.setRootIndex(proxy_root)
        self._stack.setCurrentIndex(1)
        self.setToolTip(label or str(p))
        logger.info("File tree root set to %s", p)

    def clear_root(self) -> None:
        self._root = None
        self._stack.setCurrentIndex(0)
        self.setToolTip("")

    def refresh(self) -> None:
        if self._root is not None and self._root.is_dir():
            root = str(self._root)
            self.model.setRootPath("")
            self.set_root(root)

    def path_from_proxy_index(self, proxy_index: QModelIndex) -> Path:
        src_idx = self.proxy.mapToSource(proxy_index)
        return Path(self.model.filePath(src_idx))

    def _on_dir_expanded(self, proxy_index: QModelIndex) -> None:
        if proxy_index.isValid():
            self.proxy.mark_expanded(self.path_from_proxy_index(proxy_index), True)
            self.tree.viewport().update()

    def _on_dir_collapsed(self, proxy_index: QModelIndex) -> None:
        if proxy_index.isValid():
            self.proxy.mark_expanded(self.path_from_proxy_index(proxy_index), False)
            self.tree.viewport().update()

    def _on_double_clicked(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        path = self.path_from_proxy_index(index)
        if path.is_file():
            self.file_open_requested.emit(str(path))

    def _on_context_menu(self, pos) -> None:
        index = self.tree.indexAt(pos)
        menu = QMenu(self)

        if index.isValid():
            path = self.path_from_proxy_index(index)
            is_dir = path.is_dir()

            if not is_dir:
                open_action = QAction("Open", self)
                set_icon(open_action, "file-code", "accent", 15)
                open_action.triggered.connect(lambda: self.file_open_requested.emit(str(path)))
                menu.addAction(open_action)

            new_file_action = QAction("New File Here…", self)
            set_icon(new_file_action, "file-plus", "success", 15)
            new_file_action.triggered.connect(
                lambda: self._create_in(path if is_dir else path.parent, is_dir=False)
            )
            menu.addAction(new_file_action)

            new_folder_action = QAction("New Folder Here…", self)
            set_icon(new_folder_action, "folder-plus", "accent", 15)
            new_folder_action.triggered.connect(
                lambda: self._create_in(path if is_dir else path.parent, is_dir=True)
            )
            menu.addAction(new_folder_action)

            menu.addSeparator()

            rename_action = QAction("Rename…", self)
            set_icon(rename_action, "edit", None, 15)
            rename_action.triggered.connect(lambda: self._rename(path))
            menu.addAction(rename_action)

            delete_action = QAction("Delete", self)
            set_icon(delete_action, "trash", "danger", 15)
            delete_action.triggered.connect(lambda: self._delete(path))
            menu.addAction(delete_action)
        elif self._root is not None and self._root.is_dir():
            root = self._root
            new_file_action = QAction("New File…", self)
            set_icon(new_file_action, "file-plus", "success", 15)
            new_file_action.triggered.connect(lambda: self._create_in(root, is_dir=False))
            menu.addAction(new_file_action)

            new_folder_action = QAction("New Folder…", self)
            set_icon(new_folder_action, "folder-plus", "accent", 15)
            new_folder_action.triggered.connect(lambda: self._create_in(root, is_dir=True))
            menu.addAction(new_folder_action)

        if not menu.isEmpty():
            menu.exec(self.tree.viewport().mapToGlobal(pos))

    def _create_in(self, folder: Path, *, is_dir: bool) -> None:
        label = "Folder" if is_dir else "File"
        name, ok = QInputDialog.getText(self, f"New {label}", f"{label} name:")
        if not ok or not name.strip():
            return
        target = folder / name.strip()
        try:
            if is_dir:
                target.mkdir(parents=True, exist_ok=False)
            else:
                create_file(target, "", overwrite=False)
                self.file_open_requested.emit(str(target))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Error", str(exc))

    def _rename(self, path: Path) -> None:
        new_name, ok = QInputDialog.getText(self, "Rename", "New name:", text=path.name)
        if not ok or not new_name.strip():
            return
        target = path.parent / new_name.strip()
        try:
            move_path(path, target)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Rename failed", str(exc))

    def _delete(self, path: Path) -> None:
        reply = QMessageBox.question(
            self, "Delete", f"Delete '{path.name}'? A backup will be kept.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            delete_file(path)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Delete failed", str(exc))


class FileTreeWidget(QWidget):
    """Project file explorer with "Main project" (team-shared) and "Local files" tabs."""

    file_open_requested = Signal(str)
    _presence_refresh_signal = Signal()
    _project_shared_signal = Signal(dict)
    _project_closed_signal = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._workspace = get_workspace()
        self._build_ui()
        register_refresher(self, _refresh_file_icons)

        self._presence_refresh_signal.connect(
            self._on_presence_refresh, Qt.ConnectionType.QueuedConnection
        )
        self._project_shared_signal.connect(
            self._on_project_shared, Qt.ConnectionType.QueuedConnection
        )
        self._project_closed_signal.connect(
            self._on_project_closed, Qt.ConnectionType.QueuedConnection
        )
        get_bus().subscribe("team.presence.updated", self._on_presence_updated)
        get_bus().subscribe("team.state_changed", self._on_presence_updated)
        get_bus().subscribe("team.project.shared", self._on_project_shared_event)
        get_bus().subscribe("team.project.closed", self._on_project_closed_event)

        if self._workspace.is_open and self._workspace.root:
            self.set_root(self._workspace.root)

    # ── bus handlers (may fire from network threads) ────────────────────
    def _on_presence_updated(self, _event: Event) -> None:
        try:
            self._presence_refresh_signal.emit()
        except RuntimeError:
            pass

    def _on_presence_refresh(self) -> None:
        for pane in self.panes():
            try:
                pane.tree.viewport().update()
            except RuntimeError:
                pass

    def _on_project_shared_event(self, event: Event) -> None:
        try:
            self._project_shared_signal.emit(dict(event.payload or {}))
        except RuntimeError:
            pass

    def _on_project_closed_event(self, _event: Event) -> None:
        try:
            self._project_closed_signal.emit()
        except RuntimeError:
            pass

    def _on_project_shared(self, payload: dict) -> None:
        root = str(payload.get("root") or "").strip()
        if not root:
            return
        name = str(payload.get("name") or Path(root).name)
        local = bool(payload.get("local", False))
        self.shared_pane.set_root(root, label=f"{name} (shared by host)")
        self.tabs.setTabText(0, f"Main project · {name}" if name else "Main project")
        self.tabs.setTabVisible(0, True)
        self.tabs.setCurrentIndex(0)
        self.project_label.setText(f"Main project: {name}")
        if local:
            # Host's Main project is the real folder on disk.
            self._local.set_root(root)

    def _on_project_closed(self) -> None:
        self.shared_pane.clear_root()
        self.tabs.setTabText(0, "Main project")
        self.project_label.setText(
            self._local.root.name if self._local.root is not None else "No project"
        )
        if self._local.root is not None:
            self.tabs.setCurrentIndex(1)

    # ── UI ───────────────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Toolbar
        toolbar = QWidget()
        tb_layout = QHBoxLayout(toolbar)
        tb_layout.setContentsMargins(4, 4, 4, 4)
        tb_layout.setSpacing(4)

        self.open_btn = QPushButton("")
        self.open_btn.setToolTip("Open Folder (Local files)")
        set_icon(self.open_btn, "folder-open", "accent", 16)
        self.open_btn.clicked.connect(self._on_open_folder)
        tb_layout.addWidget(self.open_btn)

        self.new_file_btn = QPushButton("")
        self.new_file_btn.setToolTip("New File")
        set_icon(self.new_file_btn, "file-plus", "success", 16)
        self.new_file_btn.clicked.connect(self._on_new_file)
        tb_layout.addWidget(self.new_file_btn)

        self.refresh_btn = QPushButton("")
        self.refresh_btn.setToolTip("Refresh")
        set_icon(self.refresh_btn, "refresh", None, 16)
        self.refresh_btn.clicked.connect(self._on_refresh)
        tb_layout.addWidget(self.refresh_btn)

        tb_layout.addStretch()

        self.project_label = QLabel("No project")
        self.project_label.setStyleSheet("color: #a6adc8; font-size: 11px;")
        tb_layout.addWidget(self.project_label)

        outer.addWidget(toolbar)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.shared_pane = _TreePane(
            "No shared project yet",
            "The host's project will appear here when the host opens a project during a team session.",
            show_empty_open=False,
        )
        self._local = _TreePane(
            "No folder open",
            "Open a project folder to start coding.",
            show_empty_open=True,
            on_open_folder=self._on_open_folder,
        )
        self.shared_pane.file_open_requested.connect(self.file_open_requested.emit)
        self._local.file_open_requested.connect(self.file_open_requested.emit)

        self.shared_tab = QWidget()
        st_layout = QVBoxLayout(self.shared_tab)
        st_layout.setContentsMargins(0, 0, 0, 0)
        st_layout.addWidget(self.shared_pane)
        self.tabs.addTab(self.shared_tab, "Main project")

        local_tab = QWidget()
        lt_layout = QVBoxLayout(local_tab)
        lt_layout.setContentsMargins(0, 0, 0, 0)
        lt_layout.addWidget(self._local)
        self.tabs.addTab(local_tab, "Local files")

        self.tabs.currentChanged.connect(self._on_tab_changed)
        outer.addWidget(self.tabs, stretch=1)

    def panes(self) -> list[_TreePane]:
        return [self.shared_pane, self._local]

    @property
    def tree(self) -> QTreeView:
        """Backwards-compatible alias for the local files tree."""
        return self._local.tree

    @property
    def active_pane(self) -> _TreePane:
        if self.tabs.currentIndex() == 0:
            return self.shared_pane
        return self._local

    def _on_tab_changed(self, _index: int) -> None:
        root = self.active_pane.root
        if root is not None:
            self.project_label.setText(root.name)
        elif self.tabs.currentIndex() == 0:
            self.project_label.setText("Main project · not shared")
        else:
            self.project_label.setText("No project")

    # ── public API ───────────────────────────────────────────────────────
    def set_root(self, path: str | Path) -> None:
        """Set the local workspace root (Local files tab)."""
        p = Path(path)
        if not p.exists() or not p.is_dir():
            logger.warning("set_root: not a directory: %s", p)
            return
        self._local.set_root(p)
        if self.tabs.currentIndex() == 1 or self.shared_pane.root is None:
            self.project_label.setText(p.name)

    def clear_root(self) -> None:
        self._local.clear_root()
        self.project_label.setText("No project")

    def set_shared_root(self, path: str | Path, name: str = "") -> None:
        p = Path(path)
        if not p.exists() or not p.is_dir():
            return
        self._on_project_shared({"root": str(p), "name": name or p.name, "local": False})

    def _on_open_folder(self) -> None:
        start = str(self._workspace.root) if self._workspace.root else str(Path.home())
        path = QFileDialog.getExistingDirectory(self, "Open Folder", start)
        if not path:
            return
        if self._workspace.open(path):
            from core.project import get_project_manager
            get_project_manager().load(path)
            self.set_root(path)
            self.tabs.setCurrentIndex(1)

    def _on_refresh(self) -> None:
        self.active_pane.refresh()

    def _on_new_file(self) -> None:
        pane = self.active_pane
        root = pane.root
        if root is None or not root.is_dir():
            QMessageBox.information(self, "No project", "Open a folder first.")
            return
        name, ok = QInputDialog.getText(self, "New File", "File name (e.g. script.py):")
        if not ok or not name.strip():
            return
        target = root / name.strip()
        if target.exists():
            QMessageBox.warning(self, "Exists", f"{target.name} already exists.")
            return
        try:
            create_file(target, "", overwrite=False)
            self.file_open_requested.emit(str(target))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Error", f"Could not create file:\n{exc}")

    # ── compatibility helpers used by older callers ─────────────────────
    def _path_from_proxy_index(self, proxy_index: QModelIndex) -> Path:
        return self._local.path_from_proxy_index(proxy_index)
