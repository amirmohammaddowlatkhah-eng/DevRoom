"""
VS Code-grade Python Code Editor for DevRoom.
Features:
- Word-level IntelliSense completion popup (Jedi + AST variables/functions/classes/keywords)
- AI Ghost-Text inline code continuation (Tab / Alt+Tab to accept, Esc to dismiss)
- Real-time background Python diagnostics (red squiggly underlines + hover tooltips)
- Interactive Line Bookmarks / Markers (click gutter or Ctrl+F2 to toggle, F2 to jump)
- Inline AI Trigger support (Ctrl+I on any selection or line)
- Live Team Presence: renders remote teammates' colored cursors, selection highlights,
  and name badges without interfering with local editing or AI features.
"""
from __future__ import annotations

import ast
import builtins
import keyword
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QResizeEvent,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor,
    QTextFormat,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QTextEdit,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from pygments import lex
from pygments.lexers import PythonLexer
from pygments.token import Token

from app.config import get_config
from app.constants import (
    EDITOR_FONT_FALLBACKS,
    EDITOR_FONT_FAMILY,
    EDITOR_FONT_SIZE,
    EDITOR_TAB_SIZE,
    EventTopic,
)
from core.events import Event, get_bus
from core.file_ops import read_file, write_file
from team.presence.tracker import MemberCursorState, get_presence_tracker
from ui.common.icons import register_refresher
from ui.theme_manager import active_colors, active_touch_mode

logger = logging.getLogger(__name__)

_WORD_PREFIX_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)$")


def _python_context_at(source: str, pos: int) -> str:
    """Return ``"code"``, ``"string"`` or ``"comment"`` at a text offset.

    A small tolerant scanner is used instead of :mod:`tokenize` / ``ast`` so
    it still works while the user is mid-typing an unterminated string (when
    the source is not valid Python yet).
    """
    pos = max(0, min(pos, len(source)))
    n = len(source)
    i = 0
    state = "code"
    delim = ""
    escaped = False
    while i < pos:
        ch = source[i]
        if state == "code":
            if ch == "#":
                state = "comment"
                i += 1
                continue
            if ch in ("'", '"'):
                if i + 2 < n and source[i + 1] == ch and source[i + 2] == ch:
                    delim = ch * 3
                    i += 3
                else:
                    delim = ch
                    i += 1
                state = "string"
                escaped = False
                continue
            i += 1
            continue
        if state == "comment":
            if ch == "\n":
                state = "code"
            i += 1
            continue
        # Inside a string literal
        if escaped:
            escaped = False
            i += 1
            continue
        if ch == "\\":
            escaped = True
            i += 1
            continue
        if source.startswith(delim, i):
            i += len(delim)
            state = "code"
            delim = ""
            continue
        if len(delim) == 1 and ch == "\n":
            # An unterminated single-line string ends at the newline.
            state = "code"
            delim = ""
        i += 1
    return state


def _syntax_error_suppressed_for_context(diag: "DiagnosticItem", context: str, cursor_line: int) -> bool:
    """True when a syntax diagnostic is just an artifact of typing a string/comment."""
    if context == "code":
        return False
    msg = diag.message
    if not msg.startswith("SyntaxError"):
        return False
    if diag.line == cursor_line:
        return True
    if context == "string" and "unterminated" in msg.lower() and diag.line <= cursor_line:
        return True
    return False


@dataclass
class DiagnosticItem:
    line: int          # 1-based
    col: int           # 0-based
    end_col: int       # 0-based
    message: str
    severity: str = "error"


def _pick_font_family() -> str:
    db = QFontDatabase()
    families = set(db.families())
    for name in [EDITOR_FONT_FAMILY] + EDITOR_FONT_FALLBACKS:
        if name in families:
            return name
    return "Courier New"


class PythonHighlighter(QSyntaxHighlighter):
    """Eye-comfort Python syntax highlighter using pygments."""

    def __init__(self, document) -> None:
        super().__init__(document)
        self._formats: dict = {}
        self._build_formats()

    def _build_formats(self) -> None:
        colors = active_colors()
        token_colors = {
            Token.Comment: colors["dim"],
            Token.Keyword: colors["purple"],
            Token.Name.Builtin: colors["accent"],
            Token.Name.Function: colors["teal"],
            Token.Name.Class: colors["warn"],
            Token.Name.Decorator: colors["pink"],
            Token.Name.Namespace: colors["accent"],
            Token.Name.Attribute: colors["teal"],
            Token.Literal.String: colors["success"],
            Token.Literal.Number: colors["orange"],
            Token.Operator: colors["teal"],
            Token.Punctuation: colors["text"],
        }
        self._formats = {}
        for token, color in token_colors.items():
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(color))
            self._formats[token] = fmt

        kw_fmt = QTextCharFormat(self._formats[Token.Keyword])
        kw_fmt.setFontWeight(QFont.Weight.Bold)
        self._formats[Token.Keyword] = kw_fmt

        cls_fmt = QTextCharFormat(self._formats[Token.Name.Class])
        cls_fmt.setFontWeight(QFont.Weight.Bold)
        self._formats[Token.Name.Class] = cls_fmt

        cmt_fmt = QTextCharFormat(self._formats[Token.Comment])
        cmt_fmt.setFontItalic(True)
        self._formats[Token.Comment] = cmt_fmt

    def apply_theme(self) -> None:
        """Rebuild syntax colours from the active UI theme and repaint."""
        self._build_formats()
        self.rehighlight()

    def highlightBlock(self, text: str) -> None:
        try:
            pos = 0
            for token, value in lex(text, PythonLexer()):
                length = len(value)
                if not length:
                    continue
                if pos >= len(text):
                    break
                if pos + length > len(text):
                    length = len(text) - pos

                fmt = self._get_format_for_token(token)
                if fmt:
                    self.setFormat(pos, length, fmt)
                pos += length
        except Exception:  # noqa: BLE001
            pass

    def _get_format_for_token(self, token):
        current = token
        while current is not None:
            if current in self._formats:
                return self._formats[current]
            current = current.parent
        return None


class WordCompletionPopup(QFrame):
    """VS Code-style floating IntelliSense popup for word-level completions."""

    completion_selected = Signal(str)

    _KIND_BADGES = {
        "variable": "v",
        "param": "p",
        "function": "f",
        "class": "C",
        "module": "m",
        "keyword": "k",
        "builtin": "b",
    }

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(2)

        self.list_widget = QListWidget()
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.itemClicked.connect(self._on_item_clicked)
        layout.addWidget(self.list_widget)

        self.hint_lbl = QLabel("Tab/Enter: word · Alt+Tab: AI line · Esc: close")
        layout.addWidget(self.hint_lbl)
        self.apply_theme()

    def apply_theme(self, colors: dict[str, str] | None = None) -> None:
        colors = colors or active_colors()
        self.setStyleSheet(
            "WordCompletionPopup {"
            f"  background-color: {colors['bg']};"
            f"  border: 1px solid {colors['border']};"
            "  border-radius: 8px;"
            "}"
        )
        self.list_widget.setStyleSheet(
            "QListWidget {"
            "  background-color: transparent;"
            "  border: none;"
            f"  color: {colors['text']};"
            "  font-family: 'Cascadia Code', 'Consolas', monospace;"
            "  font-size: 12px;"
            "  outline: none;"
            "}"
            "QListWidget::item {"
            "  padding: 4px 8px;"
            "  border-radius: 5px;"
            "}"
            "QListWidget::item:selected {"
            f"  background-color: {colors['button']};"
            f"  color: {colors['selection_fg']};"
            "}"
        )
        self.hint_lbl.setStyleSheet(
            f"color: {colors['dim']}; font-size: 10px; padding: 2px 6px; "
            f"border-top: 1px solid {colors['border_soft']};"
        )

    def set_items(self, items: list[tuple[str, str, str]]) -> None:
        self.list_widget.clear()
        for word, kind, detail in items[:30]:
            badge = self._KIND_BADGES.get(kind, "•")
            label = f"[{badge}]  {word}"
            if detail:
                label += f"    — {detail}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, word)
            self.list_widget.addItem(item)

        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)
            row_h = max(24, self.list_widget.sizeHintForRow(0))
            visible_rows = min(8, self.list_widget.count())
            self.setFixedSize(350, visible_rows * row_h + 34)

    def move_selection(self, delta: int) -> None:
        count = self.list_widget.count()
        if count == 0:
            return
        row = (self.list_widget.currentRow() + delta) % count
        self.list_widget.setCurrentRow(row)

    def current_word(self) -> str:
        item = self.list_widget.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else ""

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        word = item.data(Qt.ItemDataRole.UserRole)
        if word:
            self.completion_selected.emit(word)
            self.hide()


class LineNumberArea(QWidget):
    """Gutter widget showing bookmark markers, error icons, and line numbers."""

    def __init__(self, editor: "EditorWidget") -> None:
        super().__init__(editor)
        self._editor = editor
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Click to toggle line bookmark")

    def sizeHint(self) -> QSize:
        return QSize(self._editor.line_number_area_width(), 0)

    def paintEvent(self, event: QPaintEvent) -> None:
        self._editor.paint_line_number_area(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._editor.toggle_bookmark_at_y(int(event.position().y()))
            event.accept()
            return
        super().mousePressEvent(event)


def _analyze_python_diagnostics(source: str) -> list[DiagnosticItem]:
    """Fast static analysis: catches syntax errors and undefined names in real time."""
    diagnostics: list[DiagnosticItem] = []
    if not source.strip():
        return diagnostics

    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        line = exc.lineno or 1
        col = max(0, (exc.offset or 1) - 1)
        lines = source.splitlines()
        line_len = len(lines[line - 1]) if 1 <= line <= len(lines) else col + 1
        diagnostics.append(
            DiagnosticItem(
                line=line,
                col=col,
                end_col=max(col + 1, line_len),
                message=f"SyntaxError: {exc.msg}",
                severity="error",
            )
        )
        return diagnostics
    except (ValueError, RecursionError, MemoryError):
        # e.g. null bytes or pathological nesting: never crash the editor over analysis
        return diagnostics

    # Always use the real builtins module: __builtins__ may be a dict in imported
    # modules, and dir(dict) only yields dict methods (not print/str/len/...).
    defined: set[str] = set(dir(builtins))
    defined.update({
        "self", "cls", "__name__", "__file__", "__doc__", "__package__",
        "__all__", "__debug__", "__builtins__", "__annotations__",
        "True", "False", "None", "Ellipsis",
    })

    def _add_args(args: ast.arguments) -> None:
        for arg in (
            list(getattr(args, "posonlyargs", []))
            + list(args.args)
            + list(args.kwonlyargs)
        ):
            if arg.arg:
                defined.add(arg.arg)
        if args.vararg:
            defined.add(args.vararg.arg)
        if args.kwarg:
            defined.add(args.kwarg.arg)

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defined.add(node.name)
            _add_args(node.args)
        elif isinstance(node, ast.ClassDef):
            # ClassDef has no .args attribute
            defined.add(node.name)
        elif isinstance(node, ast.Lambda):
            _add_args(node.args)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                defined.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "*":
                    return diagnostics
                defined.add(alias.asname or alias.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Param)):
            defined.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            defined.add(node.name)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and getattr(node, "name", None):
            defined.add(node.name)
        elif isinstance(node, ast.MatchMapping) and getattr(node, "rest", None):
            defined.add(node.rest)

    seen_lines: set[tuple[int, str]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id not in defined:
                line = getattr(node, "lineno", 1)
                col = getattr(node, "col_offset", 0)
                end_col = getattr(node, "end_col_offset", col + len(node.id))
                key = (line, node.id)
                if key not in seen_lines:
                    seen_lines.add(key)
                    diagnostics.append(
                        DiagnosticItem(
                            line=line,
                            col=col,
                            end_col=end_col,
                            message=f"Undefined name '{node.id}'",
                            severity="error",
                        )
                    )

    return diagnostics


def _refresh_editor_theme(editor: "EditorWidget") -> None:
    """Theme-refresh callback (module level keeps the registry weak)."""
    editor.apply_theme()


class EditorWidget(QPlainTextEdit):
    """VS Code-grade Python code editor tab with live team presence rendering."""

    # Tells TouchModeController to wait for release before opening the keyboard:
    # a press may turn into a drag-to-scroll gesture instead of a tap.
    uses_touch_drag_scroll = True

    modified_changed = Signal(bool)
    inline_ai_requested = Signal()
    diagnostics_changed = Signal(int)
    _remote_presence_signal = Signal()

    def __init__(self, file_path: Path, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.file_path = file_path
        self._untitled = False
        self._highlighter: Optional[PythonHighlighter] = None
        self._ghost_text: str = ""
        self._is_editing_active = False

        # Touch Mode drag-to-scroll state
        self._touch_press_active = False
        self._touch_dragging = False
        self._touch_press_pos = QPoint()
        self._touch_last_y = 0.0
        self._touch_scroll_remainder = 0.0

        # Cached lexical context at the cursor ("code" / "string" / "comment")
        self._context_cache_rev = -1
        self._context_cache_pos = -1
        self._context_cache_value = "code"

        # Bookmarks (0-based block numbers)
        self._bookmarks: set[int] = set()

        # Real-time diagnostics
        self._diagnostics: list[DiagnosticItem] = []
        self._diag_timer = QTimer(self)
        self._diag_timer.setSingleShot(True)
        self._diag_timer.setInterval(350)
        self._diag_timer.timeout.connect(self._run_diagnostics)

        # IntelliSense word completion popup
        self._completer_popup = WordCompletionPopup(self)
        self._completer_popup.completion_selected.connect(self._insert_completion_word)
        self._complete_timer = QTimer(self)
        self._complete_timer.setSingleShot(True)
        self._complete_timer.setInterval(120)
        self._complete_timer.timeout.connect(self._trigger_word_completion)

        # Team presence idle timer (switches Editing -> Opened after 2.5s pause)
        self._editing_idle_timer = QTimer(self)
        self._editing_idle_timer.setSingleShot(True)
        self._editing_idle_timer.setInterval(2500)
        self._editing_idle_timer.timeout.connect(self._on_editing_idle)

        # AI Debug animation state
        self._scan_line: int = -1
        self._scan_timer = QTimer(self)
        self._scan_timer.setInterval(45)
        self._scan_timer.timeout.connect(self._advance_scan_line)
        self._pending_debug_code: Optional[str] = None
        self._on_debug_anim_done: Optional[Callable[[], None]] = None

        self._line_number_area = LineNumberArea(self)
        self._autosave_timer = QTimer(self)
        self._autosave_timer.timeout.connect(self._on_autosave_timeout)
        self._setup_editor()
        self.setMouseTracking(True)

        self.blockCountChanged.connect(self._update_line_number_area_width)
        self.updateRequest.connect(self._update_line_number_area)
        self.cursorPositionChanged.connect(self._on_cursor_moved)
        self.selectionChanged.connect(self._broadcast_presence_cursor)

        self._remote_presence_signal.connect(
            self._on_remote_presence_updated, Qt.ConnectionType.QueuedConnection
        )
        get_bus().subscribe("team.presence.updated", self._on_presence_bus_event)

        self._highlighter = PythonHighlighter(self.document())

        self._load_content()
        self._update_line_number_area_width()
        self._run_diagnostics()
        self._refresh_extra_selections()

        self._mod_timer = QTimer(self)
        self._mod_timer.setSingleShot(True)
        self._mod_timer.setInterval(300)
        self._mod_timer.timeout.connect(self._emit_modified)
        self.textChanged.connect(self._on_text_changed)
        self.apply_theme()
        register_refresher(self, _refresh_editor_theme)

    def _editor_tab_size(self) -> int:
        """Spaces-per-tab from Settings → Editor (clamped to 2..16)."""
        try:
            raw = get_config().get_int("editor_tab_size", EDITOR_TAB_SIZE)
            return max(2, min(16, int(raw or EDITOR_TAB_SIZE)))
        except Exception:  # noqa: BLE001
            return EDITOR_TAB_SIZE

    def _apply_appearance(self) -> None:
        cfg = get_config()
        font_family = cfg.get("font_family") or _pick_font_family()
        try:
            font_size = int(cfg.get_int("font_size", EDITOR_FONT_SIZE) or EDITOR_FONT_SIZE)
        except (TypeError, ValueError):
            font_size = EDITOR_FONT_SIZE
        font = QFont(str(font_family), max(6, min(72, font_size)))
        font.setFixedPitch(True)
        font.setStyleHint(QFont.StyleHint.Monospace)
        self.setFont(font)

        wrap = cfg.get_bool("editor_word_wrap", False)
        self.setLineWrapMode(
            QPlainTextEdit.LineWrapMode.WidgetWidth
            if wrap
            else QPlainTextEdit.LineWrapMode.NoWrap
        )
        self.setTabStopDistance(
            self.fontMetrics().horizontalAdvance(" ") * self._editor_tab_size()
        )

    def _configure_autosave(self) -> None:
        cfg = get_config()
        try:
            interval = int(cfg.get_int("editor_auto_save_interval", 30) or 30)
        except (TypeError, ValueError):
            interval = 30
        interval = max(5, min(3600, interval))
        self._autosave_timer.setInterval(interval * 1000)
        if cfg.get_bool("editor_auto_save", False):
            if not self._autosave_timer.isActive():
                self._autosave_timer.start()
        else:
            self._autosave_timer.stop()

    def _on_autosave_timeout(self) -> None:
        """Silently save existing, already-on-disk files when auto-save is enabled."""
        if self._untitled or not self.is_modified or not self.file_path.exists():
            return
        if self.save():
            self._emit_modified()

    def apply_settings(self) -> None:
        """Re-read editor settings from config and apply them to this open editor."""
        self._apply_appearance()
        self._configure_autosave()
        self._update_line_number_area_width()
        self._run_diagnostics()
        self.apply_theme()

    def _setup_editor(self) -> None:
        self._apply_appearance()
        self._configure_autosave()
        self.setCenterOnScroll(True)
        self.setCursorWidth(2)
        self.apply_theme()

    def apply_theme(self) -> None:
        """Re-colour editor chrome, syntax, popup and selections for the active theme."""
        colors = active_colors()
        palette = self.palette()
        palette.setColor(palette.ColorRole.Base, QColor(colors["base"]))
        palette.setColor(palette.ColorRole.Text, QColor(colors["text"]))
        palette.setColor(palette.ColorRole.Highlight, QColor(colors["button"]))
        palette.setColor(palette.ColorRole.HighlightedText, QColor(colors["selection_fg"]))
        self.setPalette(palette)
        try:
            self._completer_popup.apply_theme(colors)
        except Exception:  # noqa: BLE001
            pass
        if self._highlighter is not None:
            self._highlighter.apply_theme()
        self._refresh_extra_selections()
        self._line_number_area.update()
        self.viewport().update()

    @property
    def is_modified(self) -> bool:
        return self.document().isModified()

    # ── Team Presence Helpers ────────────────────────────────────────────
    def _on_presence_bus_event(self, _event: Event) -> None:
        self._remote_presence_signal.emit()

    def _on_remote_presence_updated(self) -> None:
        self._refresh_extra_selections()
        self.viewport().update()

    def _broadcast_presence_cursor(self) -> None:
        c = self.textCursor()
        get_presence_tracker().notify_cursor_and_activity(
            self.file_path,
            line=c.blockNumber() + 1,
            col=c.columnNumber() + 1,
            sel_start=c.selectionStart(),
            sel_end=c.selectionEnd(),
            is_editing=self._is_editing_active,
        )

    def _on_editing_idle(self) -> None:
        self._is_editing_active = False
        self._broadcast_presence_cursor()

    def jump_to_line_col(self, line: int, col: int = 1) -> None:
        block = self.document().findBlockByNumber(max(0, line - 1))
        if not block.isValid():
            return
        cursor = QTextCursor(block)
        target_col = min(max(0, col - 1), len(block.text()))
        cursor.movePosition(QTextCursor.MoveOperation.Right, QTextCursor.MoveMode.MoveAnchor, target_col)
        self.setTextCursor(cursor)
        self.centerCursor()

    # ── AI Ghost Text (Inline Line/Block Suggestion) ─────────────────────
    def show_ghost_text(self, suggestion: str) -> None:
        self._ghost_text = suggestion or ""
        # Hide diagnostics on the ghost line so squiggles don't appear under ghost text.
        self._refresh_extra_selections()
        self._line_number_area.update()
        self.viewport().update()

    def clear_ghost_text(self) -> None:
        if self._ghost_text:
            self._ghost_text = ""
            self._refresh_extra_selections()
            self._line_number_area.update()
            self.viewport().update()

    def _accept_ghost_text(self) -> None:
        if not self._ghost_text:
            return
        suggestion = self._ghost_text
        self.clear_ghost_text()
        self._completer_popup.hide()
        cursor = self.textCursor()
        cursor.insertText(suggestion)
        self.setTextCursor(cursor)

    # ── Bookmarks / Line Markers ─────────────────────────────────────────
    def toggle_bookmark(self, block_number: Optional[int] = None) -> None:
        line_idx = self.textCursor().blockNumber() if block_number is None else block_number
        if line_idx in self._bookmarks:
            self._bookmarks.remove(line_idx)
        else:
            self._bookmarks.add(line_idx)
        self._line_number_area.update()
        self._refresh_extra_selections()

    def toggle_bookmark_at_y(self, y: int) -> None:
        block = self.firstVisibleBlock()
        top = self.blockBoundingGeometry(block).translated(self.contentOffset()).top()
        bottom = top + self.blockBoundingRect(block).height()
        while block.isValid():
            if top <= y <= bottom:
                self.toggle_bookmark(block.blockNumber())
                return
            block = block.next()
            top = bottom
            bottom = top + self.blockBoundingRect(block).height()

    def next_bookmark(self) -> None:
        if not self._bookmarks:
            return
        cur = self.textCursor().blockNumber()
        ordered = sorted(self._bookmarks)
        target = next((b for b in ordered if b > cur), ordered[0])
        block = self.document().findBlockByNumber(target)
        if block.isValid():
            cursor = QTextCursor(block)
            self.setTextCursor(cursor)
            self.centerCursor()

    # ── Real-time Diagnostics (Red Squiggles) ────────────────────────────
    def _cursor_context(self) -> str:
        """Lexical context at the caret: ``code``, ``string`` or ``comment``."""
        try:
            pos = self.textCursor().position()
            rev = self.document().revision()
            if rev == self._context_cache_rev and pos == self._context_cache_pos:
                return self._context_cache_value
            value = _python_context_at(self.toPlainText(), pos)
        except Exception:  # noqa: BLE001
            return "code"
        self._context_cache_rev = rev
        self._context_cache_pos = pos
        self._context_cache_value = value
        return value

    def _visible_diagnostics(self) -> list[DiagnosticItem]:
        """Diagnostics to render.

        While the caret is inside a string literal or comment, syntax errors
        caused by the incomplete string/comment the user is still typing are
        suppressed so the editor doesn't mark it wrong.  Diagnostics on the
        cursor line are also suppressed while ghost text is showing.
        """
        diagnostics = self._diagnostics
        if not diagnostics:
            return diagnostics
        cur_line = self.textCursor().blockNumber() + 1
        context = self._cursor_context()
        if context != "code":
            diagnostics = [
                d for d in diagnostics
                if not _syntax_error_suppressed_for_context(d, context, cur_line)
            ]
        if self._ghost_text:
            diagnostics = [
                d for d in diagnostics if d.line != cur_line or d.severity != "error"
            ]
        return diagnostics

    def _run_diagnostics(self) -> None:
        if not get_config().get_bool("editor_diagnostics", True):
            self._diagnostics = []
            self.diagnostics_changed.emit(0)
            self._line_number_area.update()
            self._refresh_extra_selections()
            return
        if self.file_path.suffix.lower() not in {".py", ".pyw", ""}:
            self._diagnostics = []
            self.diagnostics_changed.emit(0)
            return

        try:
            self._diagnostics = _analyze_python_diagnostics(self.toPlainText())
        except Exception:  # noqa: BLE001
            # Diagnostics must never break opening or editing a file.
            logger.exception("Diagnostics failed for %s", self.file_path)
            self._diagnostics = []
        self.diagnostics_changed.emit(len(self._visible_diagnostics()))
        self._line_number_area.update()
        self._refresh_extra_selections()

    # ── Touch Mode drag-to-scroll ────────────────────────────────────────
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and active_touch_mode():
            # Pressing/dragging on code scrolls instead of selecting text.
            self._touch_press_active = True
            self._touch_dragging = False
            self._touch_press_pos = event.position().toPoint()
            self._touch_last_y = event.position().y()
            self._completer_popup.hide()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and active_touch_mode():
            # Don't let a quick double-tap select a word in Touch Mode.
            self.mousePressEvent(event)
            return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._touch_press_active and (event.buttons() & Qt.MouseButton.LeftButton):
            pos = event.position()
            if not self._touch_dragging:
                dx = abs(pos.x() - self._touch_press_pos.x())
                dy = abs(pos.y() - self._touch_press_pos.y())
                if max(dx, dy) < 8:
                    event.accept()
                    return
                self._touch_dragging = True
                self._touch_last_y = float(self._touch_press_pos.y())
                self._touch_scroll_remainder = 0.0
                self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
                QToolTip.hideText()
            delta_y = pos.y() - self._touch_last_y
            self._touch_last_y = pos.y()
            if delta_y:
                # QPlainTextEdit's scrollbar is in blocks (lines), so translate
                # finger travel in pixels into whole-line steps and carry the
                # remainder to the next move for a smooth drag.
                line_h = max(1.0, float(self.fontMetrics().lineSpacing()))
                self._touch_scroll_remainder += delta_y
                steps = int(self._touch_scroll_remainder / line_h)
                if steps:
                    self._touch_scroll_remainder -= steps * line_h
                    bar = self.verticalScrollBar()
                    bar.setValue(bar.value() - steps)
            event.accept()
            return
        super().mouseMoveEvent(event)
        if active_touch_mode():
            return
        visible = self._visible_diagnostics()
        if not visible:
            return
        cursor = self.cursorForPosition(event.position().toPoint())
        line = cursor.blockNumber() + 1
        col = cursor.columnNumber()
        for diag in visible:
            if diag.line == line and diag.col <= col <= max(diag.end_col, diag.col + 1):
                QToolTip.showText(
                    event.globalPosition().toPoint(),
                    f"🔴 {diag.message} (Ln {diag.line}, Col {diag.col + 1})",
                    self,
                )
                return

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._touch_press_active:
            was_dragging = self._touch_dragging
            self._touch_press_active = False
            self._touch_dragging = False
            self.viewport().setCursor(Qt.CursorShape.IBeamCursor)
            if not was_dragging:
                # A simple tap still places the caret like a normal click.
                cursor = self.cursorForPosition(event.position().toPoint())
                self.setTextCursor(cursor)
                self.setFocus(Qt.FocusReason.MouseFocusReason)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    # ── Word-level IntelliSense Popup (VS Code style) ────────────────────
    def _current_word_prefix(self) -> str:
        cursor = self.textCursor()
        line_text = cursor.block().text()[:cursor.columnNumber()]
        m = _WORD_PREFIX_RE.search(line_text)
        return m.group(1) if m else ""

    def _collect_local_symbols(self) -> list[tuple[str, str, str]]:
        source = self.toPlainText()
        found: dict[str, tuple[str, str]] = {}

        try:
            import jedi
            cursor = self.textCursor()
            script = jedi.Script(code=source, path=str(self.file_path))
            completions = script.complete(cursor.blockNumber() + 1, cursor.columnNumber())
            for c in completions[:25]:
                if not c.name.startswith("__"):
                    kind = c.type if c.type in ("function", "class", "module", "param", "keyword") else "variable"
                    found[c.name] = (kind, c.description or kind)
        except Exception:  # noqa: BLE001
            pass

        try:
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    found.setdefault(node.name, ("function", "def"))
                elif isinstance(node, ast.ClassDef):
                    found.setdefault(node.name, ("class", "class"))
                elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                    found.setdefault(node.id, ("variable", "local var"))
        except SyntaxError:
            for word in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{1,}\b", source):
                if not keyword.iskeyword(word):
                    found.setdefault(word, ("variable", "symbol"))

        for kw in keyword.kwlist:
            found.setdefault(kw, ("keyword", "keyword"))

        return [(name, meta[0], meta[1]) for name, meta in found.items()]

    def _trigger_word_completion(self, force: bool = False) -> None:
        if (
            self.isReadOnly()
            or self.textCursor().hasSelection()
            or self._cursor_context() != "code"
        ):
            # Never suggest code words while typing a string literal or comment.
            self._completer_popup.hide()
            return

        prefix = self._current_word_prefix()
        if not force and len(prefix) < 1:
            self._completer_popup.hide()
            return

        low = prefix.lower()
        symbols = self._collect_local_symbols()

        priority = {"variable": 0, "param": 1, "function": 2, "class": 3, "module": 4, "builtin": 5, "keyword": 6}
        matches = [
            (word, kind, detail)
            for word, kind, detail in symbols
            if word != prefix and word.lower().startswith(low)
        ]
        matches.sort(key=lambda item: (priority.get(item[1], 9), len(item[0]), item[0]))

        if not matches:
            self._completer_popup.hide()
            return

        self._completer_popup.set_items(matches)
        crect = self.cursorRect()
        popup_h = self._completer_popup.height()
        above_y = crect.top() - popup_h - 4
        if above_y >= 0:
            local_pos = QPoint(crect.left(), above_y)
        else:
            local_pos = QPoint(crect.left(), crect.bottom() + 4)

        self._completer_popup.move(self.viewport().mapToGlobal(local_pos))
        self._completer_popup.show()

    def _insert_completion_word(self, word: str) -> None:
        prefix = self._current_word_prefix()
        cursor = self.textCursor()
        if prefix:
            cursor.movePosition(
                QTextCursor.MoveOperation.Left,
                QTextCursor.MoveMode.KeepAnchor,
                len(prefix),
            )
        cursor.insertText(word)
        self.setTextCursor(cursor)
        self._completer_popup.hide()
        self.clear_ghost_text()

    # ── AI Debug Line-by-Line Animation ──────────────────────────────────
    def start_debug_scan_animation(self) -> None:
        self._completer_popup.hide()
        self.clear_ghost_text()
        self.setReadOnly(True)
        self._scan_line = 0
        self._pending_debug_code = None
        self._scan_timer.start()

    def finish_debug_scan_animation(
        self,
        fixed_code: Optional[str],
        on_complete: Optional[Callable[[], None]] = None,
    ) -> None:
        self._pending_debug_code = fixed_code
        self._on_debug_anim_done = on_complete
        if not self._scan_timer.isActive():
            self._apply_debug_result()

    def _advance_scan_line(self) -> None:
        total = max(1, self.blockCount())
        self._scan_line += 1
        if self._scan_line >= total:
            if self._pending_debug_code is not None:
                self._scan_timer.stop()
                self._apply_debug_result()
                return
            self._scan_line = 0
        self._refresh_extra_selections()
        self._line_number_area.update()

    def _apply_debug_result(self) -> None:
        self._scan_line = -1
        self.setReadOnly(False)
        if self._pending_debug_code is not None and self._pending_debug_code.strip():
            cursor = self.textCursor()
            cursor.beginEditBlock()
            cursor.select(QTextCursor.SelectionType.Document)
            cursor.insertText(self._pending_debug_code)
            cursor.endEditBlock()
        self._pending_debug_code = None
        self._run_diagnostics()
        self._refresh_extra_selections()
        self._line_number_area.update()
        if self._on_debug_anim_done:
            cb = self._on_debug_anim_done
            self._on_debug_anim_done = None
            cb()

    # ── Line Numbers & Gutter ────────────────────────────────────────────
    def line_number_area_width(self) -> int:
        digits = max(3, len(str(max(1, self.blockCount()))))
        return 22 + self.fontMetrics().horizontalAdvance("9") * digits

    def _update_line_number_area_width(self) -> None:
        self.setViewportMargins(self.line_number_area_width(), 0, 0, 0)

    def _update_line_number_area(self, rect: QRect, dy: int) -> None:
        if dy:
            self._line_number_area.scroll(0, dy)
        else:
            self._line_number_area.update(
                0, rect.y(), self._line_number_area.width(), rect.height()
            )
        if rect.contains(self.viewport().rect()):
            self._update_line_number_area_width()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        cr = self.contentsRect()
        self._line_number_area.setGeometry(
            QRect(cr.left(), cr.top(), self.line_number_area_width(), cr.height())
        )

    def paint_line_number_area(self, event: QPaintEvent) -> None:
        colors = active_colors()
        painter = QPainter(self._line_number_area)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(event.rect(), QColor(colors["bg"]))

        error_lines = {d.line - 1 for d in self._visible_diagnostics()}
        block = self.firstVisibleBlock()
        block_number = block.blockNumber()
        top = self.blockBoundingGeometry(block).translated(self.contentOffset()).top()
        bottom = top + self.blockBoundingRect(block).height()
        current_line = self.textCursor().blockNumber()
        line_h = self.fontMetrics().height()

        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                if block_number in self._bookmarks:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(colors["accent"]))
                    painter.drawRoundedRect(4, int(top + line_h * 0.22), 5, int(line_h * 0.56), 2, 2)

                if block_number in error_lines:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(colors["danger"]))
                    painter.drawEllipse(11, int(top + line_h * 0.35), 6, 6)

                font = painter.font()
                if block_number == self._scan_line:
                    color = QColor(colors["success"])
                    font.setBold(True)
                elif block_number == current_line:
                    color = QColor(colors["text"])
                    font.setBold(True)
                else:
                    color = QColor(colors["dim"])
                    font.setBold(False)

                painter.setFont(font)
                painter.setPen(color)
                painter.drawText(
                    0, int(top),
                    self._line_number_area.width() - 6,
                    line_h,
                    Qt.AlignmentFlag.AlignRight,
                    str(block_number + 1),
                )

            block = block.next()
            top = bottom
            bottom = top + self.blockBoundingRect(block).height()
            block_number += 1

    # ── Indentation Guides, AI Ghost Text & Remote Team Cursors ──────────
    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        painter = QPainter(self.viewport())
        colors = active_colors()

        # 1. Subtle indentation guides
        space_w = self.fontMetrics().horizontalAdvance(" ")
        tab_size = self._editor_tab_size()
        tab_w = space_w * tab_size
        if tab_w > 0:
            guide_pen = QPen(QColor(colors["border_soft"]))
            guide_pen.setWidth(1)
            painter.setPen(guide_pen)
            block = self.firstVisibleBlock()
            top = self.blockBoundingGeometry(block).translated(self.contentOffset()).top()
            bottom = top + self.blockBoundingRect(block).height()
            offset_x = self.contentOffset().x()
            while block.isValid() and top <= event.rect().bottom():
                if block.isVisible() and bottom >= event.rect().top():
                    txt = block.text()
                    leading = len(txt) - len(txt.lstrip(" "))
                    for col in range(tab_size, leading + 1, tab_size):
                        x = int(offset_x + col * space_w)
                        painter.drawLine(x, int(top), x, int(bottom))
                block = block.next()
                top = bottom
                bottom = top + self.blockBoundingRect(block).height()

        # 2. Remote Team Cursors & Colored Name Tags
        remote_cursors: list[MemberCursorState] = get_presence_tracker().remote_cursors_for_file(
            self.file_path
        )
        if remote_cursors:
            tag_font = QFont(self.font())
            tag_font.setPointSize(max(8, self.font().pointSize() - 2))
            tag_font.setBold(True)
            painter.setFont(tag_font)
            fm = painter.fontMetrics()

            for rcur in remote_cursors:
                block = self.document().findBlockByNumber(max(0, rcur.line - 1))
                if not block.isValid() or not block.isVisible():
                    continue
                c = QTextCursor(block)
                target_col = min(max(0, rcur.col - 1), len(block.text()))
                c.movePosition(QTextCursor.MoveOperation.Right, QTextCursor.MoveMode.MoveAnchor, target_col)
                crect = self.cursorRect(c)
                if not self.viewport().rect().intersects(crect.adjusted(-4, -20, 120, 4)):
                    continue

                member_color = QColor(rcur.color or colors["accent"])
                pen = QPen(member_color)
                pen.setWidth(2)
                painter.setPen(pen)
                painter.drawLine(crect.left(), crect.top(), crect.left(), crect.bottom())

                # Draw floating name badge above cursor
                label = rcur.display_name
                tw = fm.horizontalAdvance(label) + 8
                th = fm.height() + 2
                badge_y = max(2, crect.top() - th)
                badge_rect = QRect(crect.left(), badge_y, tw, th)
                painter.fillRect(badge_rect, member_color)
                painter.setPen(QColor(colors["bg"]))
                painter.drawText(
                    badge_rect.adjusted(4, 0, -2, 0),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    label,
                )

        # 3. AI Ghost Text inline continuation
        if not self._ghost_text:
            return

        font = QFont(self.font())
        font.setItalic(True)
        painter.setFont(font)
        painter.setPen(QColor(colors["dim"]))

        cursor_rect = self.cursorRect()
        lines = self._ghost_text.splitlines()
        line_height = self.fontMetrics().height()

        if lines:
            painter.drawText(
                cursor_rect.right() + 2,
                cursor_rect.top() + self.fontMetrics().ascent(),
                lines[0],
            )
            for i, extra_line in enumerate(lines[1:], start=1):
                y = cursor_rect.top() + (i * line_height) + self.fontMetrics().ascent()
                painter.drawText(
                    int(self.contentOffset().x()) + 4,
                    y,
                    extra_line,
                )

    # ── Extra Selections (Current line, Bookmarks, Red Squiggles, Remote Selections) ──
    def _on_cursor_moved(self) -> None:
        self.clear_ghost_text()
        if self._completer_popup.isVisible() and self._cursor_context() != "code":
            self._completer_popup.hide()
        self._refresh_extra_selections()
        self._line_number_area.update()
        self._broadcast_presence_cursor()

    def _refresh_extra_selections(self) -> None:
        extra_selections: list[QTextEdit.ExtraSelection] = []
        colors = active_colors()

        for b_num in self._bookmarks:
            block = self.document().findBlockByNumber(b_num)
            if block.isValid():
                bm_sel = QTextEdit.ExtraSelection()
                bm_sel.format.setBackground(QColor(colors["bookmark_bg"]))
                bm_sel.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
                bm_sel.cursor = QTextCursor(block)
                bm_sel.cursor.clearSelection()
                extra_selections.append(bm_sel)

        if self._scan_line >= 0:
            block = self.document().findBlockByNumber(self._scan_line)
            if block.isValid():
                scan_sel = QTextEdit.ExtraSelection()
                scan_sel.format.setBackground(QColor(colors["scan_bg"]))
                scan_sel.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
                scan_sel.cursor = QTextCursor(block)
                scan_sel.cursor.clearSelection()
                extra_selections.append(scan_sel)
        elif not self.isReadOnly():
            selection = QTextEdit.ExtraSelection()
            selection.format.setBackground(QColor(colors["line_highlight"]))
            selection.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
            selection.cursor = self.textCursor()
            selection.cursor.clearSelection()
            extra_selections.append(selection)

        # Remote teammates' selection ranges
        doc_len = max(0, self.document().characterCount() - 1)
        for rcur in get_presence_tracker().remote_cursors_for_file(self.file_path):
            if rcur.sel_end > rcur.sel_start and rcur.sel_start < doc_len:
                s_start = min(rcur.sel_start, doc_len)
                s_end = min(rcur.sel_end, doc_len)
                tint = QColor(rcur.color or colors["accent"])
                tint.setAlpha(60)
                rsel = QTextEdit.ExtraSelection()
                rsel.format.setBackground(tint)
                rsel.format.setToolTip(f"{rcur.display_name} selection")
                rc = QTextCursor(self.document())
                rc.setPosition(s_start)
                rc.setPosition(s_end, QTextCursor.MoveMode.KeepAnchor)
                rsel.cursor = rc
                extra_selections.append(rsel)

        for diag in self._visible_diagnostics():
            block = self.document().findBlockByNumber(diag.line - 1)
            if not block.isValid():
                continue
            line_len = len(block.text())
            start_col = min(diag.col, max(0, line_len - 1)) if line_len > 0 else 0
            end_col = min(max(diag.end_col, start_col + 1), line_len) if line_len > 0 else 0

            err_sel = QTextEdit.ExtraSelection()
            err_sel.format.setUnderlineStyle(QTextCharFormat.UnderlineStyle.WaveUnderline)
            err_sel.format.setUnderlineColor(QColor(colors["danger"]))
            err_sel.format.setToolTip(diag.message)

            c = QTextCursor(block)
            c.movePosition(QTextCursor.MoveOperation.Right, QTextCursor.MoveMode.MoveAnchor, start_col)
            if end_col > start_col:
                c.movePosition(
                    QTextCursor.MoveOperation.Right,
                    QTextCursor.MoveMode.KeepAnchor,
                    end_col - start_col,
                )
            else:
                c.select(QTextCursor.SelectionType.LineUnderCursor)
            err_sel.cursor = c
            extra_selections.append(err_sel)

        self.setExtraSelections(extra_selections)

    # ── Content & Persistence ────────────────────────────────────────────
    def _load_content(self) -> None:
        if self.file_path.exists():
            try:
                content = read_file(self.file_path)
                self.setPlainText(content)
                self.document().setModified(False)
            except Exception:  # noqa: BLE001
                logger.exception("Failed to load %s", self.file_path)
                self.setPlainText(f"# Failed to load {self.file_path}\n")

    def set_untitled(self, untitled: bool) -> None:
        self._untitled = untitled

    def _replace_text_preserving_cursor(self, text: str) -> None:
        """Replace the document text without triggering change handlers, keeping the cursor."""
        cursor = self.textCursor()
        anchor = min(cursor.anchor(), len(text))
        pos = min(cursor.position(), len(text))
        self.blockSignals(True)
        try:
            self.setPlainText(text)
            restored = self.textCursor()
            restored.setPosition(max(0, anchor))
            restored.setPosition(max(0, pos), QTextCursor.MoveMode.KeepAnchor)
            self.setTextCursor(restored)
        finally:
            self.blockSignals(False)

    def save(self) -> bool:
        try:
            content = self.toPlainText()
            if get_config().get_bool("editor_trim_trailing_whitespace", False):
                trimmed = "\n".join(line.rstrip(" \t") for line in content.split("\n"))
                if trimmed != content:
                    content = trimmed
                    self._replace_text_preserving_cursor(trimmed)
            if self._untitled and not self.file_path.exists():
                self.file_path.parent.mkdir(parents=True, exist_ok=True)
            write_file(self.file_path, content)
            self.document().setModified(False)
            self._untitled = False
            self._run_diagnostics()
            self._refresh_extra_selections()
            return True
        except Exception:  # noqa: BLE001
            logger.exception("Failed to save %s", self.file_path)
            return False

    def save_as(self, new_path: Path) -> bool:
        self.file_path = new_path
        return self.save()

    def _on_text_changed(self) -> None:
        self._mod_timer.start()
        self._diag_timer.start()
        self._is_editing_active = True
        self._editing_idle_timer.start()
        self._broadcast_presence_cursor()

    def _emit_modified(self) -> None:
        self.modified_changed.emit(self.document().isModified())
        get_bus().publish(
            EventTopic.EDITOR_CONTENT_CHANGED,
            {"path": str(self.file_path), "modified": self.document().isModified()},
            source="editor",
        )

    def current_line(self) -> int:
        return self.textCursor().blockNumber() + 1

    def current_column(self) -> int:
        return self.textCursor().columnNumber() + 1

    def selected_text(self) -> str:
        return self.textCursor().selectedText().replace("\u2029", "\n")

    # ── Key Handling ─────────────────────────────────────────────────────
    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        mods = event.modifiers()
        tab_size = self._editor_tab_size()

        # Inline AI Prompt shortcut (Ctrl+I)
        if key == Qt.Key.Key_I and (mods & Qt.KeyboardModifier.ControlModifier):
            self._completer_popup.hide()
            self.clear_ghost_text()
            self.inline_ai_requested.emit()
            return

        # Bookmark shortcuts: Ctrl+F2 toggle, F2 jump next
        if key == Qt.Key.Key_F2:
            if mods & Qt.KeyboardModifier.ControlModifier:
                self.toggle_bookmark()
            else:
                self.next_bookmark()
            return

        # Manual IntelliSense trigger (Ctrl+Space)
        if key == Qt.Key.Key_Space and (mods & Qt.KeyboardModifier.ControlModifier):
            self._trigger_word_completion(force=True)
            return

        # Alt+Tab always accepts AI Ghost Text even if word popup is open
        if key == Qt.Key.Key_Tab and (mods & Qt.KeyboardModifier.AltModifier) and self._ghost_text:
            self._accept_ghost_text()
            return

        # Handle active IntelliSense popup navigation & acceptance
        if self._completer_popup.isVisible():
            if key == Qt.Key.Key_Down:
                self._completer_popup.move_selection(1)
                return
            if key == Qt.Key.Key_Up:
                self._completer_popup.move_selection(-1)
                return
            if key in (Qt.Key.Key_Tab, Qt.Key.Key_Return, Qt.Key.Key_Enter) and not mods:
                word = self._completer_popup.current_word()
                if word:
                    self._insert_completion_word(word)
                    return
            if key == Qt.Key.Key_Escape:
                self._completer_popup.hide()
                return

        # Tab accepts AI Ghost Text when word popup is not visible
        if key == Qt.Key.Key_Tab and not mods and self._ghost_text:
            self._accept_ghost_text()
            return

        # Esc dismisses AI Ghost Text
        if key == Qt.Key.Key_Escape and self._ghost_text:
            self.clear_ghost_text()
            return

        if key == Qt.Key.Key_Backspace and not mods:
            cursor = self.textCursor()
            if not cursor.hasSelection():
                col = cursor.columnNumber()
                line_before = cursor.block().text()[:col]
                if col > 0 and line_before.strip() == "" and col % tab_size == 0:
                    cursor.movePosition(
                        QTextCursor.MoveOperation.Left,
                        QTextCursor.MoveMode.KeepAnchor,
                        tab_size,
                    )
                    cursor.removeSelectedText()
                    return

        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not mods:
            self._completer_popup.hide()
            self.clear_ghost_text()
            if not get_config().get_bool("editor_auto_indent", True):
                super().keyPressEvent(event)
                return
            cursor = self.textCursor()
            block_text = cursor.block().text()
            indent = len(block_text) - len(block_text.lstrip())
            if block_text.rstrip().endswith(":"):
                indent += tab_size

            super().keyPressEvent(event)
            self.textCursor().insertText(" " * indent)
            return

        pairs = {
            Qt.Key.Key_ParenLeft: ("(", ")"),
            Qt.Key.Key_BracketLeft: ("[", "]"),
            Qt.Key.Key_BraceLeft: ("{", "}"),
            Qt.Key.Key_QuoteDbl: ('"', '"'),
            Qt.Key.Key_Apostrophe: ("'", "'"),
        }
        if (
            key in pairs
            and not (mods & Qt.KeyboardModifier.ControlModifier)
            and get_config().get_bool("editor_auto_close_pairs", True)
        ):
            self._completer_popup.hide()
            open_ch, close_ch = pairs[key]
            cursor = self.textCursor()
            if cursor.hasSelection():
                selected = cursor.selectedText()
                cursor.insertText(open_ch + selected + close_ch)
            else:
                cursor.insertText(open_ch + close_ch)
                cursor.movePosition(QTextCursor.MoveOperation.Left)
                self.setTextCursor(cursor)
            return

        if key == Qt.Key.Key_Tab and not mods:
            self.textCursor().insertText(" " * tab_size)
            return

        super().keyPressEvent(event)

        txt = event.text()
        if txt and (txt.isalnum() or txt == "_") and self._cursor_context() == "code":
            self._complete_timer.start()
        elif key == Qt.Key.Key_Backspace and self._cursor_context() == "code":
            if self._current_word_prefix():
                self._complete_timer.start()
            else:
                self._completer_popup.hide()
        else:
            self._complete_timer.stop()
            self._completer_popup.hide()

    def focusOutEvent(self, event) -> None:
        self._completer_popup.hide()
        self._touch_press_active = False
        self._touch_dragging = False
        self.viewport().setCursor(Qt.CursorShape.IBeamCursor)
        super().focusOutEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self._completer_popup.hide()
            delta = event.angleDelta().y()
            font = self.font()
            size = font.pointSize()
            if delta > 0:
                size += 1
            elif delta < 0:
                size -= 1
            size = max(6, min(size, 48))
            font.setPointSize(size)
            self.setFont(font)
            self._update_line_number_area_width()
            event.accept()
            return
        super().wheelEvent(event)
