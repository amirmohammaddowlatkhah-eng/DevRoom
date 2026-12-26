"""Tests for the new Settings wiring (search, agent loop, editor, terminal, inline AI)."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from agent import loop as loop_mod  # noqa: E402
from agent.tools import registry as registry_mod  # noqa: E402
from agent.tools import search_tools  # noqa: E402


class _FakeConfig:
    def __init__(self, **values):
        self._values = values

    def get(self, key, default=None):
        return self._values.get(key, default)

    def get_int(self, key, default=0):
        try:
            return int(self._values.get(key, default))
        except (TypeError, ValueError):
            return default

    def get_bool(self, key, default=False):
        val = self._values.get(key, default)
        if isinstance(val, str):
            return val.lower() == "true"
        return bool(val)


# ── Web & Search ────────────────────────────────────────────────────────
def test_ordered_providers_follow_preferred_engine(monkeypatch):
    providers = (
        ("duckduckgo-html", lambda q, n: []),
        ("bing", lambda q, n: []),
        ("wikipedia", lambda q, n: []),
    )
    monkeypatch.setattr(search_tools, "_PROVIDERS", providers)
    for engine, expected in (
        ("duckduckgo", ["duckduckgo-html", "bing", "wikipedia"]),
        ("bing", ["bing", "duckduckgo-html", "wikipedia"]),
        ("wikipedia", ["wikipedia", "duckduckgo-html", "bing"]),
        ("unknown-engine", ["duckduckgo-html", "bing", "wikipedia"]),
    ):
        monkeypatch.setattr(
            search_tools, "get_config", lambda e=engine: _FakeConfig(search_engine=e)
        )
        ordered = [name for name, _ in search_tools._ordered_providers()]
        assert ordered == expected, (engine, ordered)


def test_web_search_default_limit_and_override_from_config(monkeypatch):
    seen: list[int] = []

    def provider(_query, limit):
        seen.append(limit)
        return [
            {"title": f"R{i}", "href": f"https://r{i}.example", "body": "b"}
            for i in range(limit + 2)
        ]

    monkeypatch.setattr(search_tools, "_PROVIDERS", (("fake", provider),))
    monkeypatch.setattr(
        search_tools, "get_config", lambda: _FakeConfig(web_search_max_results=2)
    )

    res = search_tools._tool_web_search("q")
    assert res["ok"] is True
    assert seen == [2]
    assert len(res["results"]) == 2

    res2 = search_tools._tool_web_search("q", max_results=6)
    assert seen[-1] == 6
    assert len(res2["results"]) == 6

    # Clamped to the hard 1..10 range.
    res3 = search_tools._tool_web_search("q", max_results=999)
    assert seen[-1] == search_tools.MAX_SEARCH_RESULTS
    assert len(res3["results"]) == search_tools.MAX_SEARCH_RESULTS


def test_web_timeout_and_fetch_limit_from_config(monkeypatch):
    captured: dict = {}

    class _Resp:
        url = "https://example.com/page"
        text = (
            "<html><head><title>Example</title></head><body><p>"
            + ("word " * 2000)
            + "</p></body></html>"
        )

        def raise_for_status(self):
            return None

    def fake_get(url, timeout=None, headers=None):
        captured["url"] = url
        captured["timeout"] = timeout
        return _Resp()

    monkeypatch.setattr(search_tools.requests, "get", fake_get)
    monkeypatch.setattr(
        search_tools,
        "get_config",
        lambda: _FakeConfig(web_request_timeout=27, web_fetch_max_chars=600),
    )

    res = search_tools._tool_web_fetch("https://example.com/page")
    assert res["ok"] is True
    assert captured["timeout"] == 27
    assert captured["url"] == "https://example.com/page"
    assert len(res["text"]) <= 600
    assert res["truncated"] is True
    assert res["title"] == "Example"

    res_explicit = search_tools._tool_web_fetch("https://example.com/page", max_chars=1500)
    assert len(res_explicit["text"]) <= 1500


# ── Agent loop web-access gating ────────────────────────────────────────
@pytest.mark.parametrize("allow", [False, True])
def test_agent_loop_gates_web_tools(monkeypatch, tmp_path, allow):
    cfg = _FakeConfig(allow_web_search=allow)
    monkeypatch.setattr(loop_mod, "get_config", lambda: cfg)
    monkeypatch.setattr(loop_mod, "get_project_root", lambda: tmp_path)
    agent = loop_mod.AgentLoop(None)

    names = [
        (s.get("function") or {}).get("name")
        for s in agent._get_tools_for_mode("auto")
    ]
    assert "remember" in names and "recall" in names
    assert ("web_search" in names) is allow
    assert ("web_fetch" in names) is allow

    if not allow:
        for name in ("web_search", "web_fetch"):
            res = agent._execute_tool(name, {"query": "x", "url": "https://example.com"})
            assert res["ok"] is False
            assert "disabled" in res["error"].lower()
    else:
        registry = registry_mod.get_tool_registry()
        tool = registry.get("web_search")
        assert tool is not None
        monkeypatch.setattr(tool, "run", lambda query, max_results=None: {"ok": True, "query": query})
        res = agent._execute_tool("web_search", {"query": "hello"})
        assert res == {"ok": True, "query": "hello"}


# ── Qt widgets (Editor, Terminal, InlineAssistant) ──────────────────────
@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _temp_config(tmp_path, **overrides):
    from app.config import Config

    cfg = Config(tmp_path / "config.json")
    cfg.update(overrides, save=False)
    return cfg


def test_editor_settings_applied(qapp, tmp_path, monkeypatch):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent, QTextCursor
    from PySide6.QtWidgets import QPlainTextEdit

    from ui.widgets import editor as editor_mod
    from ui.widgets.editor import EditorWidget

    path = tmp_path / "sample.py"
    path.write_text("x = 1\n", encoding="utf-8")

    cfg = _temp_config(
        tmp_path,
        editor_tab_size=2,
        editor_word_wrap=True,
        editor_auto_indent=True,
        editor_auto_close_pairs=True,
        editor_trim_trailing_whitespace=True,
        editor_auto_save=True,
        editor_auto_save_interval=12,
        editor_diagnostics=False,
        font_family="Consolas",
        font_size=15,
    )
    monkeypatch.setattr(editor_mod, "get_config", lambda: cfg)

    editor = EditorWidget(path)
    assert editor._editor_tab_size() == 2
    assert editor.lineWrapMode() == QPlainTextEdit.LineWrapMode.WidgetWidth
    assert editor.font().family() == "Consolas"
    assert editor.font().pointSize() == 15
    assert editor._autosave_timer.isActive()
    assert editor._autosave_timer.interval() == 12000
    assert editor._diagnostics == []

    # Tab inserts configured number of spaces.
    editor.setPlainText("")
    editor.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier, "\t"))
    assert editor.toPlainText() == "  "

    # Auto-close pairs on by default.
    editor.setPlainText("")
    editor.keyPressEvent(
        QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_ParenLeft, Qt.KeyboardModifier.NoModifier, "(")
    )
    assert editor.toPlainText() == "()"
    assert editor.textCursor().position() == 1

    # Auto-indent uses the configured tab size after a block opener.
    editor.setPlainText("if True:")
    cursor = editor.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.End)
    editor.setTextCursor(cursor)
    editor.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier, "\r"))
    assert editor.toPlainText() == "if True:\n  "

    # Disabling options is honoured live after apply_settings().
    cfg.update(
        {
            "editor_tab_size": 4,
            "editor_word_wrap": False,
            "editor_auto_indent": False,
            "editor_auto_close_pairs": False,
            "editor_diagnostics": True,
            "editor_auto_save": False,
            "font_size": 13,
        },
        save=False,
    )
    editor.apply_settings()
    assert editor.lineWrapMode() == QPlainTextEdit.LineWrapMode.NoWrap
    assert not editor._autosave_timer.isActive()
    assert editor.font().pointSize() == 13

    editor.setPlainText("if True:")
    cursor = editor.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.End)
    editor.setTextCursor(cursor)
    editor.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier, "\r"))
    assert editor.toPlainText() == "if True:\n"

    editor.setPlainText("")
    editor.keyPressEvent(
        QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_ParenLeft, Qt.KeyboardModifier.NoModifier, "(")
    )
    assert editor.toPlainText() == "("

    # Trailing whitespace trimmed on save, cursor preserved.
    cfg.set("editor_trim_trailing_whitespace", True, save=False)
    editor.setPlainText("a = 1   \nb = 2\t\n\n")
    cursor = editor.textCursor()
    cursor.setPosition(3)
    editor.setTextCursor(cursor)
    assert editor.save() is True
    assert path.read_text(encoding="utf-8") == "a = 1\nb = 2\n\n"
    assert editor.textCursor().position() == 3

    # Auto-save only touches already-existing files and saves modifications silently.
    cfg.set("editor_auto_save", True, save=False)
    editor.apply_settings()
    editor.setPlainText("changed = True   \n")
    editor.document().setModified(True)
    editor._on_autosave_timeout()
    assert path.read_text(encoding="utf-8") == "changed = True\n"
    assert editor.document().isModified() is False


def test_editor_auto_save_skips_untitled_or_missing(qapp, tmp_path, monkeypatch):
    from ui.widgets import editor as editor_mod
    from ui.widgets.editor import EditorWidget

    missing = tmp_path / "never_saved.py"
    cfg = _temp_config(
        tmp_path,
        editor_auto_save=True,
        editor_auto_save_interval=5,
        editor_trim_trailing_whitespace=True,
    )
    monkeypatch.setattr(editor_mod, "get_config", lambda: cfg)

    editor = EditorWidget(missing)
    editor.setPlainText("print('hi')   ")
    editor.document().setModified(True)
    editor._on_autosave_timeout()
    assert not missing.exists()

    # Existing file but modified flag cleared -> nothing rewritten.
    existing = tmp_path / "existing.py"
    existing.write_text("original", encoding="utf-8")
    ed2 = EditorWidget(existing)
    ed2.setPlainText("new text")
    ed2.document().setModified(False)
    ed2._on_autosave_timeout()
    assert existing.read_text(encoding="utf-8") == "original"


def test_terminal_settings_applied(qapp, tmp_path, monkeypatch):
    from ui.widgets import terminal as term_mod
    from ui.widgets.terminal import TerminalWidget

    cfg = _temp_config(
        tmp_path,
        terminal_font_family="Consolas",
        terminal_font_size=14,
        terminal_scrollback=12000,
        terminal_shell="pwsh.exe",
        terminal_follow_workspace=True,
    )
    monkeypatch.setattr(term_mod, "get_config", lambda: cfg)

    term = TerminalWidget()
    assert term.output.font().family() == "Consolas"
    assert term.output.font().pointSize() == 14
    assert term.output.document().maximumBlockCount() == 12000
    assert term._configured_shell() == "pwsh.exe"

    cfg.set("terminal_shell", "", save=False)
    expected = "cmd.exe" if os.name == "nt" else "/bin/sh"
    assert term._configured_shell() == expected

    # Live update: font, scrollback, and follow-workspace flag.
    cfg.update(
        {
            "terminal_font_family": "Courier New",
            "terminal_font_size": 9,
            "terminal_scrollback": 250,
            "terminal_follow_workspace": False,
        },
        save=False,
    )
    term.apply_settings()
    assert term.output.font().family() == "Courier New"
    assert term.output.font().pointSize() == 9
    assert term.output.document().maximumBlockCount() == 250

    original_cwd = term._cwd
    folder = tmp_path / "proj"
    folder.mkdir()
    event = SimpleNamespace(payload={"path": str(folder)})
    term._on_project_opened(event)
    assert term._cwd == original_cwd

    cfg.set("terminal_follow_workspace", True, save=False)
    term._on_project_opened(event)
    assert term._cwd == folder

    # Closing the widget stops any process cleanly and leaves no running worker.
    term.shutdown()


def test_inline_assistant_delay_and_toggle(qapp, tmp_path, monkeypatch):
    from ui.widgets import editor as editor_mod
    from ui.widgets import inline_assist as inline_mod
    from ui.widgets.editor import EditorWidget
    from ui.widgets.inline_assist import InlineAssistant

    cfg = _temp_config(
        tmp_path,
        inline_suggestions=True,
        inline_ghost_delay_ms=900,
    )
    monkeypatch.setattr(editor_mod, "get_config", lambda: cfg)
    monkeypatch.setattr(inline_mod, "get_config", lambda: cfg)

    editor = EditorWidget(tmp_path / "inline.py")
    assist = InlineAssistant(editor, None)
    assert assist._ghost_timer.interval() == 900

    cfg.set("inline_ghost_delay_ms", 50, save=False)  # clamps to 150 ms minimum
    assist.apply_settings()
    assert assist._ghost_timer.interval() == 150

    cfg.set("inline_ghost_delay_ms", 99999, save=False)  # clamps to 5000 ms maximum
    assist.apply_settings()
    assert assist._ghost_timer.interval() == 5000

    cfg.set("inline_ghost_delay_ms", 1200, save=False)
    cfg.set("inline_suggestions", False, save=False)
    assist._ghost_timer.start()
    editor.show_ghost_text("completed()")
    assist.apply_settings()
    assert not assist._ghost_timer.isActive()
    assert editor._ghost_text == ""
    assert assist._ghost_pending is False
