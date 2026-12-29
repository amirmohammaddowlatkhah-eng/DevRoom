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
- Smart editing: attribute-aware completion, bracket matching/occurrence highlights,
  smart Enter/Home, pair skipping/deletion, block indent/outdent, comment toggle,
  duplicate/move/delete line and smart Home/End navigation.
- Parameter hints: Jedi-powered signature help with active-parameter highlighting,
  unfinished-call fallback and overload cycling (Ctrl+Shift+Space).
- Inline Find/Replace overlay (Ctrl+F / Ctrl+H) with match-case, whole-word,
  live match counts, match highlights and Replace/Replace All.
"""
from __future__ import annotations

import ast
import builtins
import html
import io
import keyword
import logging
import re
import tokenize
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, Signal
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
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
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
_ATTR_CONTEXT_RE = re.compile(
    r"(?:[A-Za-z_][A-Za-z0-9_]*|[\)\]\"'])\s*\.\s*([A-Za-z_][A-Za-z0-9_]*)?$"
)
_PAIRS = {"(": ")", "[": "]", "{": "}", '"': '"', "'": "'"}
_OPEN_BRACKETS = {"(": ")", "[": "]", "{": "}"}
_CLOSE_BRACKETS = {")": "(", "]": "[", "}": "{"}
_ALL_BRACKETS = set(_OPEN_BRACKETS) | set(_CLOSE_BRACKETS)
_C_LIKE_SUFFIXES = {
    ".c", ".cc", ".cpp", ".cs", ".css", ".go", ".h", ".hpp", ".java", ".js",
    ".jsx", ".kt", ".rs", ".scss", ".swift", ".ts", ".tsx",
}
_PYTHON_SUFFIXES = {".py", ".pyw", ".pyi"}


def _utf16_len(text: str) -> int:
    """Length of ``text`` in UTF-16 code units (the unit used by Qt cursors)."""
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2


def _py_to_qt_pos(text: str, index: int) -> int:
    """Convert a Python string index into a Qt text-cursor position."""
    index = max(0, min(int(index), len(text)))
    return _utf16_len(text[:index])


def _qt_to_py_pos(text: str, qt_pos: int) -> int:
    """Convert a Qt text-cursor position into a Python string index."""
    units = text.encode("utf-16-le", errors="surrogatepass")
    cut = min(len(units), max(0, int(qt_pos)) * 2)
    cut -= cut % 2
    if cut <= 0:
        return 0
    if cut >= len(units):
        return len(text)
    return len(units[:cut].decode("utf-16-le", errors="surrogatepass"))


def _py_spans_to_qt(text: str, spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Convert sorted, non-overlapping Python spans to Qt positions in one pass."""
    result: list[tuple[int, int]] = []
    last_py = 0
    last_qt = 0
    text_len = len(text)
    for start, end in spans:
        start = max(last_py, min(int(start), text_len))
        end = max(start, min(int(end), text_len))
        last_qt += _utf16_len(text[last_py:start])
        start_qt = last_qt
        last_qt += _utf16_len(text[start:end])
        last_py = end
        result.append((start_qt, last_qt))
    return result


def _utf8_byte_col_to_py_col(text: str, byte_col: int) -> int:
    """Convert an AST UTF-8 byte column into a Python character index."""
    if byte_col <= 0:
        return 0
    raw = text.encode("utf-8")
    if byte_col >= len(raw):
        return len(text)
    return len(raw[:byte_col].decode("utf-8", errors="ignore"))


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


def _unclosed_paren_depth(source: str) -> int:
    """Count unmatched ``(`` in partial Python code before the caret."""
    depth = 0
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type != tokenize.OP:
                continue
            if token.string == "(":
                depth += 1
            elif token.string == ")":
                depth = max(0, depth - 1)
    except (tokenize.TokenError, IndentationError):
        pass
    return depth


def _pick_font_family() -> str:
    families = set(QFontDatabase.families())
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
            item.setData(Qt.ItemDataRole.UserRole + 1, kind)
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


class SignatureHelpPopup(QFrame):
    """VS Code-style parameter hints shown while typing a function call."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setObjectName("signatureHelpPopup")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 7, 10, 6)
        layout.setSpacing(2)

        self.signature_lbl = QLabel()
        self.signature_lbl.setTextFormat(Qt.TextFormat.RichText)
        self.signature_lbl.setWordWrap(True)
        self.signature_lbl.setMaximumWidth(640)
        layout.addWidget(self.signature_lbl)

        self.hint_lbl = QLabel()
        self.hint_lbl.setWordWrap(True)
        self.hint_lbl.setMaximumWidth(640)
        layout.addWidget(self.hint_lbl)
        self.apply_theme()

    def apply_theme(self, colors: dict[str, str] | None = None) -> None:
        colors = colors or active_colors()
        self.setStyleSheet(
            "QFrame#signatureHelpPopup {"
            f"  background-color: {colors['bg']};"
            f"  border: 1px solid {colors['border']};"
            "  border-radius: 8px;"
            "}"
        )
        self.signature_lbl.setStyleSheet(
            "QLabel {"
            "  background: transparent;"
            f"  color: {colors['text']};"
            "  font-family: 'Cascadia Code', 'Consolas', monospace;"
            "  font-size: 12px;"
            "}"
        )
        self.hint_lbl.setStyleSheet(
            "QLabel {"
            "  background: transparent;"
            f"  color: {colors['dim']};"
            "  font-size: 10px;"
            "}"
        )

    def show_signature(self, signature_html: str, hint: str) -> None:
        self.signature_lbl.setText(signature_html)
        self.hint_lbl.setText(hint)
        self.hint_lbl.setVisible(bool(hint))
        self.show()
        self.raise_()


class FindReplaceBar(QFrame):
    """Compact floating Find/Replace overlay anchored inside the editor."""

    changed = Signal()
    next_requested = Signal()
    prev_requested = Signal()
    replace_requested = Signal()
    replace_all_requested = Signal()
    closed = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("editorFindBar")
        self.setFrameShape(QFrame.Shape.NoFrame)
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(5)

        find_row = QHBoxLayout()
        find_row.setSpacing(4)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Find in file…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(lambda _text: self.changed.emit())
        self.search_edit.installEventFilter(self)
        find_row.addWidget(self.search_edit, 1)

        self.match_label = QLabel("0/0")
        self.match_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.match_label.setMinimumWidth(52)
        find_row.addWidget(self.match_label)

        self.prev_btn = QPushButton("↑")
        self.prev_btn.setToolTip("Previous match (Shift+F3)")
        self.prev_btn.setFixedWidth(28)
        self.prev_btn.clicked.connect(self.prev_requested.emit)
        find_row.addWidget(self.prev_btn)

        self.next_btn = QPushButton("↓")
        self.next_btn.setToolTip("Next match (F3)")
        self.next_btn.setFixedWidth(28)
        self.next_btn.clicked.connect(self.next_requested.emit)
        find_row.addWidget(self.next_btn)

        self.case_cb = QCheckBox("Aa")
        self.case_cb.setToolTip("Match case")
        self.case_cb.toggled.connect(lambda _checked: self.changed.emit())
        find_row.addWidget(self.case_cb)

        self.word_cb = QCheckBox("W")
        self.word_cb.setToolTip("Whole word")
        self.word_cb.toggled.connect(lambda _checked: self.changed.emit())
        find_row.addWidget(self.word_cb)

        self.close_btn = QPushButton("✕")
        self.close_btn.setToolTip("Close (Esc)")
        self.close_btn.setFixedWidth(28)
        self.close_btn.clicked.connect(self.closed.emit)
        find_row.addWidget(self.close_btn)
        root.addLayout(find_row)

        self.replace_row_widget = QWidget()
        replace_row = QHBoxLayout(self.replace_row_widget)
        replace_row.setContentsMargins(0, 0, 0, 0)
        replace_row.setSpacing(4)
        self.replace_edit = QLineEdit()
        self.replace_edit.setPlaceholderText("Replace with…")
        self.replace_edit.installEventFilter(self)
        replace_row.addWidget(self.replace_edit, 1)
        self.replace_btn = QPushButton("Replace")
        self.replace_btn.setToolTip("Replace current match (Enter)")
        self.replace_btn.clicked.connect(self.replace_requested.emit)
        replace_row.addWidget(self.replace_btn)
        self.replace_all_btn = QPushButton("All")
        self.replace_all_btn.setToolTip("Replace all matches")
        self.replace_all_btn.clicked.connect(self.replace_all_requested.emit)
        replace_row.addWidget(self.replace_all_btn)
        self.replace_row_widget.setVisible(False)
        root.addWidget(self.replace_row_widget)
        self.hide()

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.KeyPress:
            key = event.key()
            mods = event.modifiers()
            if key == Qt.Key.Key_Escape:
                self.closed.emit()
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if watched is self.search_edit:
                    if mods & Qt.KeyboardModifier.ShiftModifier:
                        self.prev_requested.emit()
                    else:
                        self.next_requested.emit()
                elif watched is self.replace_edit:
                    self.replace_requested.emit()
                return True
        return super().eventFilter(watched, event)

    def open(self, mode: str = "find", seed: str = "") -> None:
        self.replace_row_widget.setVisible(mode == "replace")
        if seed:
            self.search_edit.blockSignals(True)
            self.search_edit.setText(seed)
            self.search_edit.blockSignals(False)
        self.show()
        self.raise_()
        self.adjustSize()
        self.search_edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search_edit.selectAll()

    def query(self) -> str:
        return self.search_edit.text()

    def replacement(self) -> str:
        return self.replace_edit.text()

    def match_case(self) -> bool:
        return self.case_cb.isChecked()

    def whole_word(self) -> bool:
        return self.word_cb.isChecked()

    def set_counts(self, current: int, total: int) -> None:
        self.match_label.setText("0/0" if total <= 0 else f"{current}/{total}")

    def apply_theme(self, colors: dict[str, str] | None = None) -> None:
        colors = colors or active_colors()
        self.setStyleSheet(
            "QFrame#editorFindBar {"
            f"  background-color: {colors['bg']};"
            f"  border: 1px solid {colors['border']};"
            "  border-radius: 8px;"
            "}"
            "QLineEdit {"
            f"  background-color: {colors['base']};"
            f"  color: {colors['text']};"
            f"  border: 1px solid {colors['border']};"
            "  border-radius: 5px;"
            "  padding: 4px 6px;"
            "  selection-background-color: " + colors["button"] + ";"
            "  selection-color: " + colors["selection_fg"] + ";"
            "}"
            "QLineEdit:focus {"
            f"  border: 1px solid {colors['accent']};"
            "}"
            "QPushButton {"
            f"  background-color: {colors['button']};"
            f"  color: {colors['text']};"
            f"  border: 1px solid {colors['border']};"
            "  border-radius: 5px;"
            "  padding: 3px 7px;"
            "}"
            "QPushButton:hover {"
            f"  border: 1px solid {colors['accent']};"
            "}"
            "QCheckBox, QLabel {"
            f"  color: {colors['dim']};"
            "  font-size: 11px;"
            "}"
        )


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
    lines = source.splitlines()

    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        line = exc.lineno or 1
        line_text = lines[line - 1] if 1 <= line <= len(lines) else ""
        col = _py_to_qt_pos(line_text, max(0, (exc.offset or 1) - 1))
        line_len = _utf16_len(line_text)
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
                col_bytes = getattr(node, "col_offset", 0)
                end_bytes = getattr(node, "end_col_offset", col_bytes + len(node.id))
                line_text = lines[line - 1] if 1 <= line <= len(lines) else ""
                col = _py_to_qt_pos(
                    line_text, _utf8_byte_col_to_py_col(line_text, col_bytes)
                )
                end_col = _py_to_qt_pos(
                    line_text, _utf8_byte_col_to_py_col(line_text, end_bytes)
                )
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

        # Parameter hints (signature help) popup
        self._signature_overloads: list[tuple[str, int, int]] = []
        self._signature_cycle = 0
        self._signature_popup = SignatureHelpPopup(self)
        self._signature_timer = QTimer(self)
        self._signature_timer.setSingleShot(True)
        self._signature_timer.setInterval(160)
        self._signature_timer.timeout.connect(self._update_signature_help)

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

        # Inline find/replace overlay
        self._find_matches: list[tuple[int, int]] = []
        self._find_index = -1
        self._suspend_find_refresh = False
        self._find_bar = FindReplaceBar(self)
        self._find_bar.changed.connect(self._on_find_options_changed)
        self._find_bar.next_requested.connect(lambda: self._find_step(1))
        self._find_bar.prev_requested.connect(lambda: self._find_step(-1))
        self._find_bar.replace_requested.connect(self._replace_current_match)
        self._find_bar.replace_all_requested.connect(self._replace_all_matches)
        self._find_bar.closed.connect(self._close_find_bar)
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
        try:
            self._find_bar.apply_theme(colors)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._signature_popup.apply_theme(colors)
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
        target_col = min(max(0, col - 1), _utf16_len(block.text()))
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
        if self.isReadOnly():
            self.clear_ghost_text()
            return
        if not self._ghost_text:
            return
        suggestion = self._ghost_text
        self.clear_ghost_text()
        self._completer_popup.hide()
        self._hide_signature_help()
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
            source = self.toPlainText()
            value = _python_context_at(source, _qt_to_py_pos(source, pos))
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

    def contextMenuEvent(self, event) -> None:
        self._completer_popup.hide()
        self._hide_signature_help()
        menu = self.createStandardContextMenu(event.pos())
        menu.addSeparator()
        menu.addAction("Find…\tCtrl+F", lambda: self._open_find_bar("find"))
        menu.addAction("Replace…\tCtrl+H", lambda: self._open_find_bar("replace"))
        menu.addSeparator()
        menu.addAction("Toggle Comment\tCtrl+/", self.toggle_comment)
        menu.addAction("Duplicate Line\tCtrl+D", self.duplicate_lines)
        menu.addAction("Move Line Up\tAlt+Up", lambda: self.move_lines(-1))
        menu.addAction("Move Line Down\tAlt+Down", lambda: self.move_lines(1))
        menu.addAction("Delete Line\tCtrl+Shift+K", self.delete_lines)
        menu.exec(event.globalPos())

    # ── Word-level IntelliSense Popup (VS Code style) ────────────────────
    def _current_word_prefix(self) -> str:
        cursor = self.textCursor()
        block_text = cursor.block().text()
        line_text = block_text[:_qt_to_py_pos(block_text, cursor.columnNumber())]
        m = _WORD_PREFIX_RE.search(line_text)
        return m.group(1) if m else ""

    def _collect_local_symbols(self) -> list[tuple[str, str, str]]:
        source = self.toPlainText()
        found: dict[str, tuple[str, str]] = {}

        try:
            import jedi
            cursor = self.textCursor()
            block_text = cursor.block().text()
            column = _qt_to_py_pos(block_text, cursor.columnNumber())
            script = jedi.Script(code=source, path=str(self.file_path))
            completions = script.complete(cursor.blockNumber() + 1, column)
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

        attr_partial = self._attribute_partial()
        if attr_partial is not None:
            if not self._show_attribute_completions(attr_partial, force):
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

        self._hide_signature_help()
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
        if self.isReadOnly():
            self._completer_popup.hide()
            return
        self._hide_signature_help()
        prefix = self._current_word_prefix()
        cursor = self.textCursor()
        if prefix:
            cursor.movePosition(
                QTextCursor.MoveOperation.Left,
                QTextCursor.MoveMode.KeepAnchor,
                len(prefix),
            )
        cursor.insertText(word)
        item = self._completer_popup.list_widget.currentItem()
        kind = (
            str(item.data(Qt.ItemDataRole.UserRole + 1) or "")
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == word
            else ""
        )
        schedule_hints = False
        if (
            kind == "function"
            and get_config().get_bool("editor_auto_close_pairs", True)
            and self.document().characterAt(cursor.position()) != "("
        ):
            cursor.insertText("()")
            cursor.movePosition(QTextCursor.MoveOperation.Left)
            schedule_hints = True
        elif kind == "function" and self.document().characterAt(cursor.position()) == "(":
            schedule_hints = True
        self.setTextCursor(cursor)
        self._completer_popup.hide()
        self.clear_ghost_text()
        if schedule_hints:
            self._schedule_signature_help()

    # ── Parameter Hints (Signature Help) ─────────────────────────────────
    def _supports_signature_help(self) -> bool:
        suffix = self.file_path.suffix.lower()
        return not suffix or suffix in _PYTHON_SUFFIXES

    def _signature_html(self, signature: Any, colors: dict[str, str]) -> tuple[str, int, int]:
        try:
            full = str(signature.to_string())
        except Exception:  # noqa: BLE001
            full = str(getattr(signature, "name", ""))
        params = list(getattr(signature, "params", ()) or ())
        try:
            active_index = int(getattr(signature, "index", 0) or 0)
        except (TypeError, ValueError):
            active_index = 0
        active_span: Optional[tuple[int, int]] = None
        if params and 0 <= active_index < len(params):
            search_from = full.find("(") + 1
            if search_from > 0:
                for i, param in enumerate(params):
                    param_text = str(param.to_string())
                    pos = full.find(param_text, search_from)
                    if pos < 0:
                        continue
                    end = pos + len(param_text)
                    search_from = end
                    if i == active_index:
                        active_span = (pos, end)
                        break
        if active_span is not None:
            start, end = active_span
            accent = html.escape(colors["accent"], quote=True)
            rendered = (
                html.escape(full[:start])
                + f'<span style="color: {accent}; font-weight: 700;">'
                + html.escape(full[start:end])
                + "</span>"
                + html.escape(full[end:])
            )
            return rendered, active_index, len(params)
        return html.escape(full), active_index, len(params)

    def _jedi_signatures(self) -> list[Any]:
        """Return Jedi signatures, tolerating an unfinished call at the caret."""
        if not self._supports_signature_help():
            return []
        try:
            import jedi
        except Exception:  # noqa: BLE001
            return []
        cursor = self.textCursor()
        line = cursor.blockNumber() + 1
        col = _qt_to_py_pos(cursor.block().text(), cursor.columnNumber())
        text = self.toPlainText()
        path = str(self.file_path)
        try:
            script = jedi.Script(code=text, path=path)
            signatures = list(script.get_signatures(line, col))
            if signatures:
                return signatures
            pos = _qt_to_py_pos(text, cursor.position())
            if _unclosed_paren_depth(text[:pos]) > 0:
                # Temporarily balance an unfinished call so Jedi can resolve it.
                probe = text[:pos] + ")" + text[pos:]
                script = jedi.Script(code=probe, path=path)
                return list(script.get_signatures(line, col))
        except Exception:  # noqa: BLE001
            return []
        return []

    def _update_signature_help(self) -> None:
        cursor = self.textCursor()
        if (
            self.isReadOnly()
            or cursor.hasSelection()
            or self._cursor_context() != "code"
        ):
            self._hide_signature_help()
            return
        signatures = self._jedi_signatures()
        if not signatures:
            self._hide_signature_help()
            return
        colors = active_colors()
        entries = [self._signature_html(sig, colors) for sig in signatures[:6]]
        self._signature_overloads = [entry for entry in entries if entry[0]]
        if not self._signature_overloads:
            self._hide_signature_help()
            return
        self._signature_cycle = 0
        self._render_signature_popup()

    def _render_signature_popup(self) -> None:
        if not self._signature_overloads:
            self._hide_signature_help()
            return
        sig_html, active_index, param_count = self._signature_overloads[self._signature_cycle]
        hints: list[str] = []
        if param_count > 0:
            hints.append(f"param {min(active_index + 1, param_count)}/{param_count}")
        if len(self._signature_overloads) > 1:
            hints.append(
                f"overload {self._signature_cycle + 1}/{len(self._signature_overloads)}"
                " · Ctrl+Shift+Space: next"
            )
        hints.append("Esc: hide")
        self._signature_popup.show_signature(sig_html, " · ".join(hints))
        self._position_signature_popup()

    def _position_signature_popup(self) -> None:
        popup = self._signature_popup
        if popup.isHidden():
            return
        viewport = self.viewport().geometry()
        content_max = max(120, min(640, viewport.width() - 40))
        popup.signature_lbl.setMaximumWidth(content_max)
        popup.hint_lbl.setMaximumWidth(content_max)
        popup_layout = popup.layout()
        if popup_layout is not None:
            popup_layout.activate()
        popup.adjustSize()
        width = min(popup.width(), viewport.width() - 8)
        crect = self.cursorRect()
        x = max(4, min(crect.left(), viewport.width() - width - 6))
        above_y = crect.top() - popup.height() - 6
        if above_y >= 4:
            y = above_y
        else:
            y = crect.bottom() + 6
            if y + popup.height() > viewport.height() - 4:
                y = max(4, viewport.height() - popup.height() - 4)
        popup.move(self.viewport().mapToGlobal(QPoint(x, y)))

    def _schedule_signature_help(self, delay: int = 160) -> None:
        self._signature_timer.start(max(0, delay))

    def _hide_signature_help(self) -> None:
        self._signature_timer.stop()
        if self._signature_popup.isVisibleTo(self):
            self._signature_popup.hide()
        self._signature_overloads = []
        self._signature_cycle = 0

    def _cycle_signature_help(self) -> None:
        if self._signature_popup.isVisibleTo(self) and self._signature_overloads:
            self._signature_cycle = (self._signature_cycle + 1) % len(self._signature_overloads)
            self._render_signature_popup()
            return
        self._update_signature_help()

    # ── Inline Find & Replace ────────────────────────────────────────────
    def _position_find_bar(self) -> None:
        bar = getattr(self, "_find_bar", None)
        if bar is None or bar.isHidden():
            return
        bar.adjustSize()
        viewport = self.viewport().geometry()
        available = max(240, viewport.width() - 24)
        width = min(max(bar.sizeHint().width(), 360), available)
        bar.resize(width, bar.sizeHint().height())
        x = max(viewport.left() + 8, viewport.right() - width - 10)
        bar.move(x, viewport.top() + 8)
        bar.raise_()

    def _on_find_options_changed(self) -> None:
        if self._find_bar.isVisibleTo(self):
            self._update_find_matches(select=True)

    def _find_pattern(self) -> Optional[re.Pattern[str]]:
        query = self._find_bar.query()
        if not query:
            return None
        escaped = re.escape(query)
        if self._find_bar.whole_word():
            escaped = rf"(?<![A-Za-z0-9_]){escaped}(?![A-Za-z0-9_])"
        flags = 0 if self._find_bar.match_case() else re.IGNORECASE
        try:
            return re.compile(escaped, flags)
        except re.error:
            return None

    def _update_find_matches(self, select: bool = True) -> None:
        if not self._find_bar.isVisibleTo(self):
            return
        pattern = self._find_pattern()
        matches: list[tuple[int, int]] = []
        if pattern is not None:
            text = self.toPlainText()
            spans = [
                (match.start(), match.end())
                for match in pattern.finditer(text)
                if match.end() > match.start()
            ]
            matches = _py_spans_to_qt(text, spans)
        self._find_matches = matches
        if not matches:
            self._find_index = -1
            self._find_bar.set_counts(0, 0)
            self._refresh_extra_selections()
            return
        if select:
            cursor = self.textCursor()
            anchor = cursor.selectionStart() if cursor.hasSelection() else cursor.position()
            index = next(
                (i for i, (start, _end) in enumerate(matches) if start >= anchor), 0
            )
            self._select_find_match(index)
        else:
            if self._find_index >= len(matches):
                self._find_index = -1
            current = self._find_index + 1 if self._find_index >= 0 else 0
            self._find_bar.set_counts(current, len(matches))
            self._refresh_extra_selections()

    def _select_find_match(self, index: int) -> None:
        if not self._find_matches:
            return
        index %= len(self._find_matches)
        self._find_index = index
        start, end = self._find_matches[index]
        cursor = QTextCursor(self.document())
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        self.setTextCursor(cursor)
        self.ensureCursorVisible()
        self._find_bar.set_counts(index + 1, len(self._find_matches))
        self._refresh_extra_selections()

    def _find_step(self, delta: int) -> None:
        if not self._find_bar.isVisibleTo(self):
            self._open_find_bar("find")
            return
        if not self._find_matches:
            self._update_find_matches(select=False)
            if not self._find_matches:
                self._find_bar.set_counts(0, 0)
                return
            self._select_find_match(0 if delta > 0 else len(self._find_matches) - 1)
            return
        if self._find_index < 0:
            self._select_find_match(0 if delta > 0 else len(self._find_matches) - 1)
        else:
            self._select_find_match(self._find_index + delta)

    def _open_find_bar(self, mode: str = "find", seed: Optional[str] = None) -> None:
        self._completer_popup.hide()
        self._hide_signature_help()
        self.clear_ghost_text()
        if seed is None:
            selected = self.textCursor().selectedText().replace("\u2029", "\n")
            if selected and "\n" not in selected:
                seed = selected
        self._find_bar.open(mode, seed or "")
        self._position_find_bar()
        self._update_find_matches(select=True)

    def _close_find_bar(self) -> None:
        if not self._find_bar.isVisibleTo(self):
            return
        self._find_bar.hide()
        self._find_matches = []
        self._find_index = -1
        self._refresh_extra_selections()
        self.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _replace_current_match(self) -> None:
        if not self._find_bar.isVisibleTo(self) or self.isReadOnly():
            return
        if not self._find_matches:
            self._update_find_matches(select=True)
            if not self._find_matches:
                return
        if self._find_index < 0 or self._find_index >= len(self._find_matches):
            self._select_find_match(0)
        start, end = self._find_matches[self._find_index]
        replacement = self._find_bar.replacement()
        self._suspend_find_refresh = True
        try:
            cursor = QTextCursor(self.document())
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            cursor.beginEditBlock()
            cursor.insertText(replacement)
            cursor.endEditBlock()
        finally:
            self._suspend_find_refresh = False
        anchor = start + _utf16_len(replacement)
        self._find_index = -1
        self._find_matches = []
        self._update_find_matches(select=False)
        if self._find_matches:
            index = next(
                (i for i, (match_start, _match_end) in enumerate(self._find_matches)
                 if match_start >= anchor),
                0,
            )
            self._select_find_match(index)
        else:
            self._refresh_extra_selections()

    def _replace_all_matches(self) -> None:
        if not self._find_bar.isVisibleTo(self) or self.isReadOnly():
            return
        pattern = self._find_pattern()
        if pattern is None:
            return
        replacement = self._find_bar.replacement()
        text = self.toPlainText()
        new_text, count = pattern.subn(lambda _match: replacement, text)
        if count <= 0 or new_text == text:
            return
        scroll_value = self.verticalScrollBar().value()
        self._suspend_find_refresh = True
        try:
            cursor = QTextCursor(self.document())
            cursor.beginEditBlock()
            cursor.select(QTextCursor.SelectionType.Document)
            cursor.insertText(new_text)
            cursor.endEditBlock()
        finally:
            self._suspend_find_refresh = False
        self._find_index = -1
        self._update_find_matches(select=True)
        self.verticalScrollBar().setValue(scroll_value)
        self._find_bar.match_label.setToolTip(f"Replaced {count} occurrence(s)")

    # ── Smart Editing Helpers ────────────────────────────────────────────
    def _attribute_partial(self) -> Optional[str]:
        """Return the partial attribute after ``expr.`` or ``None`` outside one."""
        cursor = self.textCursor()
        block_text = cursor.block().text()
        line_before = block_text[:_qt_to_py_pos(block_text, cursor.columnNumber())]
        stripped = line_before.lstrip()
        if stripped.startswith("from ") and len(stripped.split()) >= 2:
            if stripped.split()[1].startswith("."):
                return None
        match = _ATTR_CONTEXT_RE.search(line_before)
        return (match.group(1) or "") if match else None

    def _show_attribute_completions(self, partial: str, force: bool = False) -> bool:
        """Show Jedi attribute/member completions for ``object.<partial>``."""
        items: list[tuple[str, str, str]] = []
        seen: set[str] = set()
        low = partial.lower()
        try:
            import jedi

            cursor = self.textCursor()
            column = _qt_to_py_pos(cursor.block().text(), cursor.columnNumber())
            script = jedi.Script(code=self.toPlainText(), path=str(self.file_path))
            for completion in script.complete(cursor.blockNumber() + 1, column):
                name = completion.name
                if name.startswith("__") or name in seen:
                    continue
                if low and not name.lower().startswith(low):
                    continue
                kind = completion.type if completion.type in (
                    "function", "class", "module", "param", "keyword",
                ) else "variable"
                seen.add(name)
                items.append((name, kind, completion.description or kind))
                if len(items) >= 30:
                    break
        except Exception:  # noqa: BLE001
            pass
        if not items and partial:
            for word, kind, detail in self._collect_local_symbols():
                if word.lower().startswith(low) and word != partial and word not in seen:
                    seen.add(word)
                    items.append((word, kind, detail))
                if len(items) >= 30:
                    break
        if not items:
            return False
        self._hide_signature_help()
        self._completer_popup.set_items(items)
        crect = self.cursorRect()
        above_y = crect.top() - self._completer_popup.height() - 4
        local_pos = (
            QPoint(crect.left(), above_y)
            if above_y >= 0
            else QPoint(crect.left(), crect.bottom() + 4)
        )
        self._completer_popup.move(self.viewport().mapToGlobal(local_pos))
        self._completer_popup.show()
        return True

    def _selected_block_range(self) -> tuple[int, int]:
        """First and last document block touched by the current selection."""
        cursor = self.textCursor()
        start_block = self.document().findBlock(cursor.selectionStart())
        start = start_block.blockNumber() if start_block.isValid() else cursor.blockNumber()
        if not cursor.hasSelection():
            return start, start
        end_cursor = QTextCursor(self.document())
        end_cursor.setPosition(cursor.selectionEnd())
        end_block = end_cursor.block()
        if end_cursor.columnNumber() == 0 and end_block.blockNumber() > start:
            end_block = end_block.previous()
        return start, end_block.blockNumber() if end_block.isValid() else start

    def _select_block_range(self, start: int, end: int) -> None:
        doc = self.document()
        first = doc.findBlockByNumber(start)
        last = doc.findBlockByNumber(end)
        if not first.isValid() or not last.isValid():
            return
        cursor = QTextCursor(first)
        cursor.setPosition(
            last.position() + _utf16_len(last.text()), QTextCursor.MoveMode.KeepAnchor
        )
        self.setTextCursor(cursor)

    def _line_comment_token(self) -> str:
        return "//" if self.file_path.suffix.lower() in _C_LIKE_SUFFIXES else "#"

    def toggle_comment(self) -> None:
        """Comment or uncomment the current line / selected lines."""
        if self.isReadOnly():
            return
        doc = self.document()
        cursor = self.textCursor()
        had_selection = cursor.hasSelection()
        saved_col = cursor.columnNumber()
        start, end = self._selected_block_range()
        blocks = [
            block for block in (doc.findBlockByNumber(i) for i in range(start, end + 1))
            if block.isValid()
        ]
        if not blocks:
            return
        token = self._line_comment_token()
        non_empty = [block for block in blocks if block.text().strip()]
        targets = non_empty or blocks
        all_commented = all(
            block.text().lstrip().startswith(token) for block in targets
        )
        edit = QTextCursor(doc)
        new_col = saved_col
        edit.beginEditBlock()
        for block in targets:
            text = block.text()
            indent = len(text) - len(text.lstrip(" \t"))
            c = QTextCursor(block)
            if all_commented:
                idx = text.find(token, indent)
                if idx == -1:
                    continue
                remove = len(token)
                if idx + remove < len(text) and text[idx + remove] == " ":
                    remove += 1
                c.setPosition(block.position() + idx)
                c.setPosition(block.position() + idx + remove, QTextCursor.MoveMode.KeepAnchor)
                c.removeSelectedText()
                if not had_selection and block.blockNumber() == start and saved_col > idx:
                    new_col = max(idx, saved_col - remove)
            else:
                c.setPosition(block.position() + indent)
                c.insertText(token + " ")
                if not had_selection and block.blockNumber() == start and saved_col >= indent:
                    new_col = saved_col + len(token) + 1
        edit.endEditBlock()
        if had_selection:
            self._select_block_range(start, end)
        else:
            block = doc.findBlockByNumber(start)
            if block.isValid():
                c = QTextCursor(block)
                c.setPosition(
                    block.position() + min(new_col, _utf16_len(block.text()))
                )
                self.setTextCursor(c)

    def _indent_selected_lines(self) -> bool:
        if self.isReadOnly() or not self.textCursor().hasSelection():
            return False
        start, end = self._selected_block_range()
        pad = " " * self._editor_tab_size()
        doc = self.document()
        edit = QTextCursor(doc)
        edit.beginEditBlock()
        for index in range(start, end + 1):
            block = doc.findBlockByNumber(index)
            if block.isValid():
                QTextCursor(block).insertText(pad)
        edit.endEditBlock()
        self._select_block_range(start, end)
        return True

    def _outdent_selected_lines(self) -> bool:
        if self.isReadOnly():
            return False
        cursor = self.textCursor()
        had_selection = cursor.hasSelection()
        start, end = self._selected_block_range()
        tab_size = self._editor_tab_size()
        doc = self.document()
        removed: dict[int, int] = {}
        edit = QTextCursor(doc)
        edit.beginEditBlock()
        for index in range(start, end + 1):
            block = doc.findBlockByNumber(index)
            if not block.isValid():
                continue
            text = block.text()
            count = 0
            while count < tab_size and count < len(text) and text[count] == " ":
                count += 1
            if count == 0 and text.startswith("\t"):
                count = 1
            if count:
                c = QTextCursor(block)
                c.setPosition(block.position())
                c.setPosition(block.position() + count, QTextCursor.MoveMode.KeepAnchor)
                c.removeSelectedText()
                removed[index] = count
        edit.endEditBlock()
        if had_selection:
            self._select_block_range(start, end)
        else:
            block = doc.findBlockByNumber(start)
            if block.isValid():
                col = max(0, cursor.columnNumber() - removed.get(start, 0))
                c = QTextCursor(block)
                c.setPosition(block.position() + min(col, _utf16_len(block.text())))
                self.setTextCursor(c)
        return bool(removed)

    def duplicate_lines(self) -> None:
        """Duplicate the current line or selected lines directly below."""
        if self.isReadOnly():
            return
        cursor = self.textCursor()
        had_selection = cursor.hasSelection()
        saved_col = cursor.columnNumber()
        start, end = self._selected_block_range()
        doc = self.document()
        first = doc.findBlockByNumber(start)
        last = doc.findBlockByNumber(end)
        if not first.isValid() or not last.isValid():
            return
        selection = QTextCursor(doc)
        selection.setPosition(first.position())
        selection.setPosition(
            last.position() + _utf16_len(last.text()), QTextCursor.MoveMode.KeepAnchor
        )
        text = selection.selectedText().replace("\u2029", "\n")
        edit = QTextCursor(doc)
        edit.setPosition(last.position() + _utf16_len(last.text()))
        edit.beginEditBlock()
        edit.insertText("\n" + text)
        edit.endEditBlock()
        new_start = end + 1
        new_end = end + (end - start + 1)
        if had_selection:
            self._select_block_range(new_start, new_end)
        else:
            block = doc.findBlockByNumber(new_start)
            if block.isValid():
                c = QTextCursor(block)
                c.setPosition(block.position() + min(saved_col, _utf16_len(block.text())))
                self.setTextCursor(c)

    def delete_lines(self) -> None:
        """Delete the current line or every selected line."""
        if self.isReadOnly():
            return
        start, end = self._selected_block_range()
        doc = self.document()
        first = doc.findBlockByNumber(start)
        last = doc.findBlockByNumber(end)
        if not first.isValid() or not last.isValid():
            return
        edit = QTextCursor(doc)
        if last.next().isValid():
            edit.setPosition(first.position())
            edit.setPosition(last.next().position(), QTextCursor.MoveMode.KeepAnchor)
        elif first.previous().isValid():
            edit.setPosition(first.previous().position() + _utf16_len(first.previous().text()))
            edit.setPosition(last.position() + _utf16_len(last.text()), QTextCursor.MoveMode.KeepAnchor)
        else:
            edit.setPosition(first.position())
            edit.setPosition(last.position() + _utf16_len(last.text()), QTextCursor.MoveMode.KeepAnchor)
        edit.beginEditBlock()
        edit.removeSelectedText()
        edit.endEditBlock()
        block = doc.findBlockByNumber(min(start, max(0, doc.blockCount() - 1)))
        if block.isValid():
            c = QTextCursor(block)
            c.setPosition(block.position() + len(block.text()) - len(block.text().lstrip(" \t")))
            self.setTextCursor(c)

    def move_lines(self, direction: int) -> bool:
        """Move the current line or selected lines up (``-1``) or down (``+1``)."""
        if self.isReadOnly():
            return False
        start, end = self._selected_block_range()
        doc = self.document()
        if direction < 0 and start == 0:
            return False
        if direction > 0 and end >= doc.blockCount() - 1:
            return False
        cursor = self.textCursor()
        had_selection = cursor.hasSelection()
        first = doc.findBlockByNumber(start)
        last = doc.findBlockByNumber(end)
        if not first.isValid() or not last.isValid():
            return False
        start_col = max(0, cursor.selectionStart() - first.position())
        end_col = min(
            cursor.selectionEnd() - last.position(), _utf16_len(last.text())
        )
        selection = QTextCursor(doc)
        selection.setPosition(first.position())
        selection.setPosition(
            last.position() + _utf16_len(last.text()), QTextCursor.MoveMode.KeepAnchor
        )
        text = selection.selectedText().replace("\u2029", "\n")
        if direction < 0:
            other = first.previous()
            region_first, region_last = other, last
            replacement = text + "\n" + other.text()
            new_start, new_end = start - 1, end - 1
        else:
            other = last.next()
            region_first, region_last = first, other
            replacement = other.text() + "\n" + text
            new_start, new_end = start + 1, end + 1
        edit = QTextCursor(doc)
        edit.setPosition(region_first.position())
        edit.setPosition(
            region_last.position() + _utf16_len(region_last.text()),
            QTextCursor.MoveMode.KeepAnchor,
        )
        edit.beginEditBlock()
        edit.insertText(replacement)
        edit.endEditBlock()
        new_first = doc.findBlockByNumber(new_start)
        new_last = doc.findBlockByNumber(new_end)
        if not new_first.isValid() or not new_last.isValid():
            return True
        c = QTextCursor(new_first)
        if had_selection:
            c.setPosition(
                new_first.position() + min(start_col, _utf16_len(new_first.text()))
            )
            c.setPosition(
                new_last.position() + min(end_col, _utf16_len(new_last.text())),
                QTextCursor.MoveMode.KeepAnchor,
            )
        else:
            c.setPosition(
                new_first.position() + min(start_col, _utf16_len(new_first.text()))
            )
        self.setTextCursor(c)
        return True

    def _handle_enter_inside_pair(self, tab_size: int) -> bool:
        """Split ``(|)`` / ``[|]`` / ``{|}`` into an indented block on Enter."""
        if self.isReadOnly():
            return False
        cursor = self.textCursor()
        if cursor.hasSelection() or self._cursor_context() != "code":
            return False
        block_text = cursor.block().text()
        col = _qt_to_py_pos(block_text, cursor.columnNumber())
        if col <= 0 or col >= len(block_text):
            return False
        if _OPEN_BRACKETS.get(block_text[col - 1]) != block_text[col]:
            return False
        indent = len(block_text) - len(block_text.lstrip(" \t"))
        inner = " " * (indent + tab_size)
        outer = " " * indent
        cursor.beginEditBlock()
        cursor.insertText("\n" + inner + "\n" + outer)
        cursor.movePosition(QTextCursor.MoveOperation.Up)
        cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock)
        cursor.endEditBlock()
        self.setTextCursor(cursor)
        return True

    def _handle_smart_home(self, extend: bool) -> None:
        """Home toggles between column 0 and the first non-whitespace character."""
        cursor = self.textCursor()
        block = cursor.block()
        text = block.text()
        indent = len(text) - len(text.lstrip(" \t"))
        column = cursor.columnNumber()
        if column == 0 or column > indent:
            target = indent
        else:
            target = 0
        if target == column:
            return
        pos = block.position() + target
        if extend:
            cursor.setPosition(pos, QTextCursor.MoveMode.KeepAnchor)
        else:
            cursor.setPosition(pos)
        self.setTextCursor(cursor)

    def _dedent_for_closing_bracket(self, char: str) -> bool:
        """Dedent a whitespace-only line to match its opening bracket's line."""
        if self.isReadOnly():
            return False
        cursor = self.textCursor()
        if cursor.hasSelection() or char not in _CLOSE_BRACKETS:
            return False
        block = cursor.block()
        block_text = block.text()
        if block_text.strip():
            # Never touch a line that already contains code, even when the
            # caret sits before its first non-whitespace character.
            return False
        text = self.toPlainText()
        py_pos = _qt_to_py_pos(text, cursor.position())
        opener = _CLOSE_BRACKETS[char]
        depth = 1
        match_pos = -1
        lower = max(0, py_pos - 200000)
        for index in range(py_pos - 1, lower - 1, -1):
            current = text[index]
            if current == char:
                depth += 1
            elif current == opener:
                depth -= 1
                if depth == 0:
                    match_pos = index
                    break
        if match_pos < 0:
            return False
        opener_block = self.document().findBlock(_py_to_qt_pos(text, match_pos))
        if not opener_block.isValid():
            return False
        opener_text = opener_block.text()
        target_indent = opener_text[:len(opener_text) - len(opener_text.lstrip(" \t"))]
        if (
            target_indent == block_text
            and cursor.columnNumber() == len(target_indent)
        ):
            return False
        edit = QTextCursor(block)
        edit.setPosition(block.position())
        edit.setPosition(
            block.position() + _utf16_len(block_text), QTextCursor.MoveMode.KeepAnchor
        )
        edit.insertText(target_indent)
        new_cursor = QTextCursor(self.document())
        new_cursor.setPosition(block.position() + len(target_indent))
        self.setTextCursor(new_cursor)
        return True

    def _skip_closing_char(self, char: str) -> bool:
        """Type over an auto-inserted closing bracket/quote instead of duplicating it."""
        cursor = self.textCursor()
        if cursor.hasSelection():
            return False
        pos = cursor.position()
        if self.document().characterAt(pos) != char:
            return False
        cursor.movePosition(QTextCursor.MoveOperation.Right)
        self.setTextCursor(cursor)
        return True

    def _delete_empty_pair(self) -> bool:
        """Backspace a freshly auto-inserted pair such as ``()`` or ``""``."""
        cursor = self.textCursor()
        if cursor.hasSelection():
            return False
        pos = cursor.position()
        if pos <= 0 or pos >= self.document().characterCount() - 1:
            return False
        before = self.document().characterAt(pos - 1)
        after = self.document().characterAt(pos)
        if _PAIRS.get(before) != after:
            return False
        cursor.setPosition(pos - 1)
        cursor.setPosition(pos + 1, QTextCursor.MoveMode.KeepAnchor)
        cursor.removeSelectedText()
        self.setTextCursor(cursor)
        return True

    def _matching_bracket_positions(self) -> list[int]:
        """Positions of a bracket pair next to the caret, if both exist."""
        cursor = self.textCursor()
        if cursor.hasSelection():
            return []
        text = self.toPlainText()
        pos = _qt_to_py_pos(text, cursor.position())
        candidates: list[tuple[int, str]] = []
        if pos < len(text) and text[pos] in _ALL_BRACKETS:
            candidates.append((pos, text[pos]))
        if pos > 0 and text[pos - 1] in _ALL_BRACKETS:
            candidates.append((pos - 1, text[pos - 1]))
        for index, char in candidates:
            if char in _CLOSE_BRACKETS:
                opener = _CLOSE_BRACKETS[char]
                depth = 1
                lower = max(0, index - 200000)
                for i in range(index - 1, lower - 1, -1):
                    if text[i] == char:
                        depth += 1
                    elif text[i] == opener:
                        depth -= 1
                        if depth == 0:
                            return [_py_to_qt_pos(text, i), _py_to_qt_pos(text, index)]
            else:
                closer = _OPEN_BRACKETS[char]
                depth = 1
                upper = min(len(text), index + 200000)
                for i in range(index + 1, upper):
                    if text[i] == char:
                        depth += 1
                    elif text[i] == closer:
                        depth -= 1
                        if depth == 0:
                            return [_py_to_qt_pos(text, index), _py_to_qt_pos(text, i)]
        return []

    def _word_under_cursor(self) -> tuple[str, int, int]:
        """Return the identifier under the caret and its UTF-16 column span."""
        cursor = self.textCursor()
        if cursor.hasSelection():
            return "", -1, -1
        block_text = cursor.block().text()
        col = _qt_to_py_pos(block_text, cursor.columnNumber())
        if not block_text:
            return "", -1, -1

        def is_word_char(ch: str) -> bool:
            return ch.isalnum() or ch == "_"

        start = col
        end = col
        if start > 0 and is_word_char(block_text[start - 1]):
            end = start
        elif not (start < len(block_text) and is_word_char(block_text[start])):
            return "", -1, -1
        while start > 0 and is_word_char(block_text[start - 1]):
            start -= 1
        while end < len(block_text) and is_word_char(block_text[end]):
            end += 1
        word = block_text[start:end]
        if len(word) < 2:
            return "", -1, -1
        return (
            word,
            _py_to_qt_pos(block_text, start),
            _py_to_qt_pos(block_text, end),
        )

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
        # A failed debug (fixed_code is None) must end the scan immediately;
        # otherwise the timer would loop forever and leave the editor read-only.
        if fixed_code is None or not self._scan_timer.isActive():
            self._scan_timer.stop()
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
        self._position_find_bar()
        self._position_signature_popup()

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
        if self._signature_popup.isVisibleTo(self):
            self._signature_timer.start(90)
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
            line_len = _utf16_len(block.text())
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

        # Matching bracket highlight around the caret
        bracket_matches = self._matching_bracket_positions()
        if len(bracket_matches) == 2:
            bracket_tint = QColor(colors["accent"])
            bracket_tint.setAlpha(90)
            for pos in bracket_matches:
                bm = QTextEdit.ExtraSelection()
                bm.format.setBackground(bracket_tint)
                bm.format.setFontWeight(QFont.Weight.Bold)
                bc = QTextCursor(self.document())
                bc.setPosition(pos)
                bc.setPosition(pos + 1, QTextCursor.MoveMode.KeepAnchor)
                bm.cursor = bc
                extra_selections.append(bm)

        # Subtle highlight for other occurrences of the identifier under the caret
        word, word_start, _word_end = self._word_under_cursor()
        if word:
            document_text = self.toPlainText()
            if len(document_text) <= 400_000:
                current_abs = self.textCursor().block().position() + word_start
                occurrence_tint = QColor(colors["accent"])
                occurrence_tint.setAlpha(42)
                pattern = re.compile(
                    rf"(?<![A-Za-z0-9_]){re.escape(word)}(?![A-Za-z0-9_])"
                )
                spans = [
                    (match.start(), match.end())
                    for match in pattern.finditer(document_text)
                ]
                # One linear pass keeps highlighting fast in large files.
                # Convert one extra span so skipping the word at the caret
                # still leaves up to 400 highlighted occurrences.
                occurrences = 0
                for match_start, match_end in _py_spans_to_qt(document_text, spans[:401]):
                    if match_start == current_abs:
                        continue
                    occ = QTextEdit.ExtraSelection()
                    occ.format.setBackground(QColor(occurrence_tint))
                    oc = QTextCursor(self.document())
                    oc.setPosition(match_start)
                    oc.setPosition(match_end, QTextCursor.MoveMode.KeepAnchor)
                    occ.cursor = oc
                    extra_selections.append(occ)
                    occurrences += 1
                    if occurrences >= 400:
                        break

        # Find/Replace matches (all matches subtle, current match stronger)
        if self._find_bar.isVisibleTo(self) and self._find_matches:
            search_tint = QColor(colors["warn"])
            search_tint.setAlpha(90)
            current_tint = QColor(colors["warn"])
            current_tint.setAlpha(170)
            for index, (start, end) in enumerate(self._find_matches[:1000]):
                search_sel = QTextEdit.ExtraSelection()
                search_sel.format.setBackground(
                    QColor(current_tint if index == self._find_index else search_tint)
                )
                if index == self._find_index:
                    search_sel.format.setFontWeight(QFont.Weight.Bold)
                sc = QTextCursor(self.document())
                sc.setPosition(start)
                sc.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
                search_sel.cursor = sc
                extra_selections.append(search_sel)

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
        text_len = _utf16_len(text)
        anchor = min(cursor.anchor(), text_len)
        pos = min(cursor.position(), text_len)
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
        old_path = self.file_path
        was_untitled = self._untitled
        self.file_path = new_path
        if self.save():
            return True
        self.file_path = old_path
        self._untitled = was_untitled
        return False

    def _on_text_changed(self) -> None:
        self._mod_timer.start()
        self._diag_timer.start()
        self._is_editing_active = True
        self._editing_idle_timer.start()
        self._broadcast_presence_cursor()
        if not self._suspend_find_refresh and self._find_bar.isVisibleTo(self):
            self._update_find_matches(select=False)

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
        read_only = self.isReadOnly()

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

        # Parameter hints (Ctrl+Shift+Space cycles overloads / shows hints)
        if (
            key == Qt.Key.Key_Space
            and (mods & Qt.KeyboardModifier.ControlModifier)
            and (mods & Qt.KeyboardModifier.ShiftModifier)
        ):
            self._completer_popup.hide()
            self._cycle_signature_help()
            return

        # Manual IntelliSense trigger (Ctrl+Space)
        if key == Qt.Key.Key_Space and (mods & Qt.KeyboardModifier.ControlModifier):
            self._trigger_word_completion(force=True)
            return

        # Inline Find & Replace shortcuts
        if key == Qt.Key.Key_F and (mods & Qt.KeyboardModifier.ControlModifier):
            self._open_find_bar("find")
            return
        if key == Qt.Key.Key_H and (mods & Qt.KeyboardModifier.ControlModifier):
            self._open_find_bar("replace")
            return
        if key == Qt.Key.Key_F3:
            self._find_step(-1 if (mods & Qt.KeyboardModifier.ShiftModifier) else 1)
            return

        # Line editing shortcuts (VS Code / Sublime style)
        if key == Qt.Key.Key_Slash and (mods & Qt.KeyboardModifier.ControlModifier):
            self._completer_popup.hide()
            self._hide_signature_help()
            self.toggle_comment()
            return
        if key == Qt.Key.Key_D and (mods & Qt.KeyboardModifier.ControlModifier):
            self._completer_popup.hide()
            self._hide_signature_help()
            self.duplicate_lines()
            return
        if (
            key == Qt.Key.Key_K
            and (mods & Qt.KeyboardModifier.ControlModifier)
            and (mods & Qt.KeyboardModifier.ShiftModifier)
        ):
            self._completer_popup.hide()
            self._hide_signature_help()
            self.delete_lines()
            return
        if (
            key in (Qt.Key.Key_Up, Qt.Key.Key_Down)
            and (mods & Qt.KeyboardModifier.AltModifier)
            and not (mods & Qt.KeyboardModifier.ControlModifier)
        ):
            self._completer_popup.hide()
            self._hide_signature_help()
            self.move_lines(-1 if key == Qt.Key.Key_Up else 1)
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

        # Esc closes the inline Find/Replace bar
        if key == Qt.Key.Key_Escape and self._find_bar.isVisibleTo(self):
            self._close_find_bar()
            return

        # Esc hides parameter hints
        if key == Qt.Key.Key_Escape and self._signature_popup.isVisibleTo(self):
            self._hide_signature_help()
            return

        # Smart Home toggles to first non-whitespace / column 0
        if key == Qt.Key.Key_Home and not (mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)):
            self._completer_popup.hide()
            self._handle_smart_home(bool(mods & Qt.KeyboardModifier.ShiftModifier))
            return

        if key == Qt.Key.Key_Backspace and not mods and not read_only:
            cursor = self.textCursor()
            if not cursor.hasSelection():
                col = cursor.columnNumber()
                block_text = cursor.block().text()
                line_before = block_text[:_qt_to_py_pos(block_text, col)]
                if col > 0 and line_before.strip() == "" and col % tab_size == 0:
                    cursor.movePosition(
                        QTextCursor.MoveOperation.Left,
                        QTextCursor.MoveMode.KeepAnchor,
                        tab_size,
                    )
                    cursor.removeSelectedText()
                    return
            if (
                get_config().get_bool("editor_auto_close_pairs", True)
                and self._delete_empty_pair()
            ):
                return

        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not mods and not read_only:
            self._completer_popup.hide()
            self._hide_signature_help()
            self.clear_ghost_text()
            if not get_config().get_bool("editor_auto_indent", True):
                super().keyPressEvent(event)
                return
            if self._handle_enter_inside_pair(tab_size):
                return
            cursor = self.textCursor()
            block_text = cursor.block().text()
            indent = len(block_text) - len(block_text.lstrip())
            stripped = block_text.rstrip()
            if (stripped.endswith(":") and self._cursor_context() == "code") or stripped.endswith(
                ("(", "[", "{")
            ):
                indent += tab_size

            super().keyPressEvent(event)
            self.textCursor().insertText(" " * indent)
            return

        if (
            key in (Qt.Key.Key_ParenRight, Qt.Key.Key_BracketRight, Qt.Key.Key_BraceRight)
            and not (mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier))
            and get_config().get_bool("editor_auto_indent", True)
            and not read_only
        ):
            closing_char = {
                Qt.Key.Key_ParenRight: ")",
                Qt.Key.Key_BracketRight: "]",
                Qt.Key.Key_BraceRight: "}",
            }[Qt.Key(key)]
            self._dedent_for_closing_bracket(closing_char)

        closing_keys = {
            Qt.Key.Key_ParenRight: ")",
            Qt.Key.Key_BracketRight: "]",
            Qt.Key.Key_BraceRight: "}",
            Qt.Key.Key_QuoteDbl: '"',
            Qt.Key.Key_Apostrophe: "'",
        }
        if (
            key in closing_keys
            and not (mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier))
            and get_config().get_bool("editor_auto_close_pairs", True)
            and not read_only
            and self._skip_closing_char(closing_keys[Qt.Key(key)])
        ):
            self._completer_popup.hide()
            self._hide_signature_help()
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
            and not read_only
        ):
            self._completer_popup.hide()
            open_ch, close_ch = pairs[Qt.Key(key)]
            cursor = self.textCursor()
            if cursor.hasSelection():
                selected = cursor.selectedText()
                cursor.insertText(open_ch + selected + close_ch)
            else:
                cursor.insertText(open_ch + close_ch)
                cursor.movePosition(QTextCursor.MoveOperation.Left)
                self.setTextCursor(cursor)
                if open_ch == "(":
                    self._schedule_signature_help()
            return

        if key == Qt.Key.Key_Tab and mods == Qt.KeyboardModifier.ShiftModifier and not read_only:
            self._outdent_selected_lines()
            return

        if (
            key == Qt.Key.Key_Tab
            and not mods
            and self.textCursor().hasSelection()
            and not read_only
        ):
            self._indent_selected_lines()
            return

        if key == Qt.Key.Key_Tab and not mods and not read_only:
            self.textCursor().insertText(" " * tab_size)
            return

        super().keyPressEvent(event)
        if read_only:
            return

        txt = event.text()
        if txt in ("(", ",") and self._cursor_context() == "code":
            self._schedule_signature_help()
        elif self._signature_popup.isVisibleTo(self):
            self._schedule_signature_help()
        if txt and (txt.isalnum() or txt in ("_", ".")) and self._cursor_context() == "code":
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
        self._hide_signature_help()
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
