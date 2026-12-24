"""
Tab manager for the editor.
The MainWindow uses a QTabWidget directly; this module provides helpers
for consistent tab creation and lookup.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QTabBar, QTabWidget, QToolButton, QWidget

from ui.common.icons import make_icon, register_refresher
from ui.theme_manager import active_touch_mode
from ui.widgets.editor import EditorWidget


def find_tab_for_path(tabs: QTabWidget, path: Path) -> Optional[int]:
    """Return the index of an already-open tab for a file path, or None."""
    for i in range(tabs.count()):
        w = tabs.widget(i)
        if isinstance(w, EditorWidget) and w.file_path == path:
            return i
    return None


def open_or_focus(tabs: QTabWidget, path: Path) -> EditorWidget:
    """Open a file in a new tab, or focus if already open."""
    idx = find_tab_for_path(tabs, path)
    if idx is not None:
        tabs.setCurrentIndex(idx)
        return tabs.widget(idx)  # type: ignore[return-value]

    editor = EditorWidget(path)
    name = path.name
    new_idx = tabs.addTab(editor, name)
    tabs.setCurrentIndex(new_idx)
    return editor


class TabCloseButton(QToolButton):
    """Theme-aware X button placed on a tab to close it.

    Replaces Qt's native tab close glyph, which on Windows is drawn as a
    bright orange square that clashes with the dark UI and does not follow
    the active theme. The icon switches to the danger colour on hover.
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("tabCloseButton")
        self.setAutoRaise(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Close tab")
        self._apply_theme()
        register_refresher(self, lambda btn: btn._apply_theme())

    def _apply_theme(self) -> None:
        """Resize for Touch Mode and re-render the icon for the active theme."""
        touch = active_touch_mode()
        side = 28 if touch else 18
        self.setFixedSize(side, side)
        self.setIconSize(QSize(16 if touch else 12, 16 if touch else 12))
        self._apply_icon()

    def _apply_icon(self) -> None:
        color = "danger" if self.underMouse() else "muted"
        self.setIcon(make_icon("x", color, 16 if active_touch_mode() else 12))

    def enterEvent(self, event) -> None:  # noqa: N802
        super().enterEvent(event)
        self._apply_icon()

    def leaveEvent(self, event) -> None:  # noqa: N802
        super().leaveEvent(event)
        self._apply_icon()


def attach_tab_close_button(
    tabs: QTabWidget,
    index: int,
    on_close: Callable[[], None],
) -> TabCloseButton:
    """Install :class:`TabCloseButton` on the right side of tab ``index``."""
    button = TabCloseButton(tabs.tabBar())
    button.clicked.connect(on_close)
    tabs.tabBar().setTabButton(index, QTabBar.ButtonPosition.RightSide, button)
    return button


def tab_index_for_button(tab_bar: QTabBar, button: QWidget) -> Optional[int]:
    """Return the tab index whose right-side button is ``button`` (or None)."""
    for i in range(tab_bar.count()):
        if tab_bar.tabButton(i, QTabBar.ButtonPosition.RightSide) is button:
            return i
    return None