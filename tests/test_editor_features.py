# DevRoom — tests/test_editor_features.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Regression tests for smart editor shortcuts, read-only safety and find/replace."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent, QTextCursor  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2


def _qt_pos(text: str, py_index: int) -> int:
    return _utf16_len(text[:py_index])


def _set_cursor(ed, pos: int, anchor: int | None = None) -> None:
    cursor = QTextCursor(ed.document())
    if anchor is None:
        cursor.setPosition(pos)
    else:
        cursor.setPosition(anchor)
        cursor.setPosition(pos, QTextCursor.MoveMode.KeepAnchor)
    ed.setTextCursor(cursor)


def _press(ed, key, mods=Qt.KeyboardModifier.NoModifier, text: str = "") -> None:
    ed.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, key, mods, text))


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture()
def make_editor(qapp, tmp_path, monkeypatch):
    from app.config import Config
    from ui.widgets import editor as editor_mod

    cfg = Config(tmp_path / "config.json")
    cfg.update(
        {
            "editor_tab_size": 4,
            "editor_auto_indent": True,
            "editor_auto_close_pairs": True,
            "editor_diagnostics": False,
            "editor_trim_trailing_whitespace": False,
            "editor_auto_save": False,
        },
        save=False,
    )
    monkeypatch.setattr(editor_mod, "get_config", lambda: cfg)
    created = []
    counter = {"n": 0}

    def make(text: str = "", name: str | None = None):
        counter["n"] += 1
        path = tmp_path / (name or f"sample_{counter['n']}.py")
        path.write_text(text, encoding="utf-8")
        ed = editor_mod.EditorWidget(path)
        created.append(ed)
        return ed

    yield make
    for ed in created:
        ed.deleteLater()


def test_read_only_blocks_custom_edit_paths(make_editor):
    text = "if x:\n    foo()\n\na = 1\n"
    ed = make_editor(text)
    ed.setReadOnly(True)
    _set_cursor(ed, 20)

    _press(ed, Qt.Key.Key_D, Qt.KeyboardModifier.ControlModifier)
    _press(ed, Qt.Key.Key_Slash, Qt.KeyboardModifier.ControlModifier, "/")
    _press(
        ed,
        Qt.Key.Key_K,
        Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
    )
    _press(ed, Qt.Key.Key_Up, Qt.KeyboardModifier.AltModifier)
    _press(ed, Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier, "\t")
    _press(ed, Qt.Key.Key_ParenLeft, Qt.KeyboardModifier.NoModifier, "(")
    _press(ed, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier, "\r")
    assert ed.toPlainText() == text

    ed.show_ghost_text("suggested_line()")
    _press(ed, Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier, "\t")
    assert ed.toPlainText() == text
    assert ed._ghost_text == ""

    # Public helpers are also safe when called directly on a read-only editor.
    ed.toggle_comment()
    ed.duplicate_lines()
    ed.delete_lines()
    assert ed.move_lines(-1) is False
    assert ed.move_lines(1) is False
    assert ed.toPlainText() == text


def test_smart_home_toggles_between_zero_and_indent(make_editor):
    ed = make_editor("    abc\n")
    _set_cursor(ed, 2)
    _press(ed, Qt.Key.Key_Home)
    assert ed.textCursor().columnNumber() == 0
    _press(ed, Qt.Key.Key_Home)
    assert ed.textCursor().columnNumber() == 4

    _set_cursor(ed, 6)
    _press(ed, Qt.Key.Key_Home)
    assert ed.textCursor().columnNumber() == 4
    _press(ed, Qt.Key.Key_Home)
    assert ed.textCursor().columnNumber() == 0

    _set_cursor(ed, 6)
    _press(ed, Qt.Key.Key_Home, Qt.KeyboardModifier.ShiftModifier)
    cursor = ed.textCursor()
    assert (cursor.selectionStart(), cursor.selectionEnd()) == (4, 6)

    _set_cursor(ed, 2)
    _press(ed, Qt.Key.Key_Home, Qt.KeyboardModifier.ShiftModifier)
    cursor = ed.textCursor()
    assert (cursor.selectionStart(), cursor.selectionEnd()) == (0, 2)


def test_toggle_comment_keeps_cursor_at_logical_position(make_editor):
    ed = make_editor("a = 1\n")
    _set_cursor(ed, 5)
    ed.toggle_comment()
    assert ed.toPlainText() == "# a = 1\n"
    assert ed.textCursor().columnNumber() == 7
    ed.toggle_comment()
    assert ed.toPlainText() == "a = 1\n"
    assert ed.textCursor().columnNumber() == 5

    _set_cursor(ed, 2)
    ed.toggle_comment()
    assert ed.textCursor().columnNumber() == 4
    ed.toggle_comment()
    assert ed.textCursor().columnNumber() == 2


def test_closing_bracket_dedents_whitespace_line(make_editor):
    ed = make_editor("foo(\n    \n")
    _set_cursor(ed, 9)
    _press(ed, Qt.Key.Key_ParenRight, Qt.KeyboardModifier.NoModifier, ")")
    assert ed.toPlainText() == "foo(\n)\n"
    assert ed.textCursor().blockNumber() == 1
    assert ed.textCursor().columnNumber() == 1

    # Caret in the middle of the indentation must still re-indent the whole line.
    ed = make_editor("foo(\n    \n", "middle.py")
    _set_cursor(ed, 8)
    _press(ed, Qt.Key.Key_ParenRight, Qt.KeyboardModifier.NoModifier, ")")
    assert ed.toPlainText() == "foo(\n)\n"
    assert ed.textCursor().blockNumber() == 1
    assert ed.textCursor().columnNumber() == 1

    # A line that already has code is never dedented, even with the caret
    # before its first non-whitespace character.
    ed = make_editor("foo(\n    bar()\n", "code_line.py")
    _set_cursor(ed, 5)
    _press(ed, Qt.Key.Key_ParenRight, Qt.KeyboardModifier.NoModifier, ")")
    assert ed.toPlainText() == "foo(\n)    bar()\n"

    # A whitespace-only line nested under an indented opener keeps that indent.
    ed = make_editor("def f():\n    foo()\n    \n", "nested.py")
    _set_cursor(ed, len(ed.toPlainText()) - 1)
    _press(ed, Qt.Key.Key_ParenRight, Qt.KeyboardModifier.NoModifier, ")")
    assert ed.toPlainText() == "def f():\n    foo()\n    )\n"

    # The opener search must use Qt cursor units even when astral emoji
    # precede the bracket on an earlier line.
    text = "x = '😀'\n    foo(\n        \n"
    ed = make_editor(text)
    _set_cursor(ed, _utf16_len(text) - 1)
    _press(ed, Qt.Key.Key_ParenRight, Qt.KeyboardModifier.NoModifier, ")")
    assert ed.toPlainText() == "x = '😀'\n    foo(\n    )\n"


def test_find_replace_and_helpers_use_qt_positions_with_emoji(make_editor):
    text = "x = '😀'\nfoo = 1\nfoo = 2\n"
    ed = make_editor(text, "emoji.py")
    ed._open_find_bar("replace")
    ed._find_bar.search_edit.setText("foo")
    assert ed._find_matches == [(9, 12), (17, 20)]
    assert ed.textCursor().selectedText() == "foo"
    assert ed.textCursor().selectionStart() == 9

    ed._find_bar.replace_edit.setText("bar")
    ed._replace_current_match()
    assert ed.toPlainText() == "x = '😀'\nbar = 1\nfoo = 2\n"
    assert ed.textCursor().selectedText() == "foo"
    assert ed.textCursor().selectionStart() == 17
    ed._replace_all_matches()
    assert ed.toPlainText() == "x = '😀'\nbar = 1\nbar = 2\n"

    # Duplicating a line with emoji keeps the caret at the same logical column.
    line = 'a = "😀"  # x'
    ed = make_editor(line + "\n", "duplicate.py")
    col = _utf16_len(line)
    _set_cursor(ed, col)
    ed.duplicate_lines()
    assert ed.toPlainText() == line + "\n" + line + "\n"
    assert ed.textCursor().blockNumber() == 1
    assert ed.textCursor().columnNumber() == col


def test_matching_bracket_word_and_diagnostics_use_qt_positions(make_editor):
    text = "x = '😀'; (a) + value + value\n"
    ed = make_editor(text, "positions.py")
    opener = text.index("(")
    closer = text.index(")")
    _set_cursor(ed, _qt_pos(text, opener + 1))
    assert ed._matching_bracket_positions() == [
        _qt_pos(text, opener),
        _qt_pos(text, closer),
    ]

    word_start = text.index("value")
    _set_cursor(ed, _qt_pos(text, word_start + 2))
    word, start, end = ed._word_under_cursor()
    assert word == "value"
    assert (start, end) == (_qt_pos(text, word_start), _qt_pos(text, word_start + 5))

    from ui.widgets.editor import _analyze_python_diagnostics

    diag_source = "x = '😀'; missing_name\n"
    diagnostics = [
        d for d in _analyze_python_diagnostics(diag_source) if "missing_name" in d.message
    ]
    assert len(diagnostics) == 1
    start_py = diag_source.index("missing_name")
    assert diagnostics[0].col == _qt_pos(diag_source, start_py)
    assert diagnostics[0].end_col == _qt_pos(diag_source, start_py + len("missing_name"))
