"""Tests for the multi-theme look engine and the redesigned Settings → UI tab."""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

_BASE_LOOK = {
    "theme": "dark",
    "touch": False,
    "accent": "",
    "density": "comfortable",
    "radius": 6,
    "ui_font_size": 13,
}


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def _reset_look(qapp):
    """Every test starts and ends with the stock look."""
    from ui.theme_manager import apply_theme

    apply_theme(qapp, **_BASE_LOOK)
    yield
    apply_theme(qapp, **_BASE_LOOK)


def _temp_config(tmp_path, **overrides):
    from app.config import Config

    cfg = Config(tmp_path / "config.json")
    # Keep the Models tab hermetic/fast: never scan the real model library.
    values = {"models_dir": str(tmp_path / "models")}
    values.update(overrides)
    cfg.update(values, save=False)
    return cfg


# ── theme engine ────────────────────────────────────────────────────────
def test_theme_registry_complete_and_buildable():
    from ui.theme_manager import THEME_ORDER, THEMES, build_stylesheet

    assert len(THEMES) == 10
    assert set(THEME_ORDER) == set(THEMES)
    assert {THEMES[key].mode for key in THEME_ORDER} == {"dark", "light"}
    seen_names = set()
    for key in THEME_ORDER:
        theme = THEMES[key]
        assert theme.key == key
        assert theme.name and theme.name not in seen_names
        seen_names.add(theme.name)
        assert theme.tagline
        assert theme.mode in ("dark", "light")
        qss = build_stylesheet(key)
        # Every theme's core surfaces and accents make it into the QSS.
        for token in ("bg", "base", "surface", "border", "text", "accent", "muted"):
            assert getattr(theme, token) in qss, (key, token)
        assert "Section / note labels" in qss


def test_build_stylesheet_applies_look_overrides():
    from ui.theme_manager import ACCENT_COLORS, build_stylesheet

    qss = build_stylesheet(
        "dracula", accent="amber", density="compact", radius=11, ui_font_size=16
    )
    assert ACCENT_COLORS["amber"]["dark"] in qss
    assert "font-size: 16px;" in qss
    assert "Compact density" in qss
    assert "border-radius: 11px" in qss
    assert "border-radius: 14px" in qss  # r_lg = radius + 3
    assert "spacious" not in qss.lower()

    spacious = build_stylesheet("github", density="spacious")
    assert "Spacious density" in spacious
    # Unknown values fall back safely instead of raising.
    fallback = build_stylesheet("github", density="bogus", radius=999, ui_font_size=999)
    assert "font-size: 18px;" in fallback
    assert "border-radius: 16px" in fallback
    assert "Spacious density" not in fallback


def test_normalize_theme_resolution(monkeypatch):
    from ui import theme_manager as tm

    for key in tm.THEME_ORDER:
        assert tm.normalize_theme(key) == key
    assert tm.normalize_theme("does-not-exist") == "dark"
    assert tm.normalize_theme("") == "dark"
    monkeypatch.setattr(tm, "_system_prefers_light", lambda: True)
    assert tm.normalize_theme("auto") == "light"
    monkeypatch.setattr(tm, "_system_prefers_light", lambda: False)
    assert tm.normalize_theme("auto") == "dark"


def test_apply_theme_updates_look_clamps_and_preserves_on_none(qapp):
    from ui.theme_manager import (
        ACCENT_COLORS,
        active_look,
        active_theme,
        active_theme_choice,
        active_touch_mode,
        apply_theme,
        is_light_theme,
    )

    apply_theme(
        qapp,
        "nord",
        touch=True,
        accent="teal",
        density="spacious",
        radius=99,
        ui_font_size=999,
    )
    assert active_look() == {
        "theme": "nord",
        "touch": True,
        "accent": "teal",
        "density": "spacious",
        "radius": 16,
        "ui_font_size": 18,
    }
    assert active_theme() == "nord"
    assert active_theme_choice() == "nord"
    assert active_touch_mode() is True
    assert is_light_theme() is False
    qss = qapp.styleSheet()
    assert ACCENT_COLORS["teal"]["dark"] in qss
    assert "Touch mode: large" in qss
    assert "font-size: 18px;" in qss

    # Unspecified (None) options keep the current appearance choices.
    apply_theme(qapp, "rose")
    assert active_look() == {
        "theme": "rose",
        "touch": True,
        "accent": "teal",
        "density": "spacious",
        "radius": 16,
        "ui_font_size": 18,
    }
    assert is_light_theme() is True
    assert ACCENT_COLORS["teal"]["light"] in qapp.styleSheet()

    # Invalid values fall back / clamp safely.
    apply_theme(
        qapp, "bogus", touch=False, accent="bogus", density="bogus", radius=-5, ui_font_size=1
    )
    assert active_look() == {
        "theme": "dark",
        "touch": False,
        "accent": "",
        "density": "comfortable",
        "radius": 0,
        "ui_font_size": 11,
    }


def test_apply_look_roundtrip(qapp):
    from ui.theme_manager import active_look, apply_look, apply_theme

    apply_theme(
        qapp, "gruvbox", touch=False, accent="pink", density="compact", radius=3, ui_font_size=14
    )
    look = active_look()
    apply_theme(qapp, "dark")
    assert active_look() != look
    apply_look(qapp, look)
    assert active_look() == look


# ── editor follows the active theme ─────────────────────────────────────
def test_editor_colors_and_popup_follow_theme(qapp, tmp_path, monkeypatch):
    from PySide6.QtGui import QColor
    from pygments.token import Token

    from ui import theme_manager as tm
    from ui.widgets import editor as editor_mod
    from ui.widgets.editor import EditorWidget

    cfg = _temp_config(tmp_path)
    monkeypatch.setattr(editor_mod, "get_config", lambda: cfg)

    tm.apply_theme(qapp, "dracula")
    path = tmp_path / "sample.py"
    path.write_text("def greet(name):\n    return f'hi {name}'\n", encoding="utf-8")
    editor = EditorWidget(path)

    def assert_editor_colors():
        colors = tm.active_colors()
        assert editor._highlighter._formats[Token.Keyword].foreground().color() == QColor(
            colors["purple"]
        )
        assert editor.palette().color(editor.palette().ColorRole.Base) == QColor(colors["base"])
        assert colors["bg"] in editor._completer_popup.styleSheet()
        popup_list_qss = editor._completer_popup.list_widget.styleSheet()
        assert colors["button"] in popup_list_qss
        assert colors["selection_fg"] in popup_list_qss

    assert_editor_colors()
    old_keyword = editor._highlighter._formats[Token.Keyword].foreground().color()

    # Switching the global theme refreshes open editors via register_refresher.
    tm.apply_theme(qapp, "solarized")
    assert_editor_colors()
    assert editor._highlighter._formats[Token.Keyword].foreground().color() != old_keyword
    assert tm.is_light_theme() is True


class _FakeStore:
    """In-memory conversation store so AI-panel tests never touch user data."""

    def __init__(self) -> None:
        self.items: dict[str, dict] = {}

    def list_conversations(self) -> list[str]:
        return list(self.items)

    def load_conversation(self, conv_id: str):
        return self.items.get(conv_id)

    def save_conversation(self, conv_id: str, data: dict) -> None:
        self.items[conv_id] = dict(data)

    def delete_conversation(self, conv_id: str) -> None:
        self.items.pop(conv_id, None)

    def create_conversation(self, title: str = "New Chat") -> str:
        conv_id = f"conv-{len(self.items) + 1}"
        self.items[conv_id] = {"id": conv_id, "title": title, "messages": []}
        return conv_id


# ── AI panel follows the active theme ───────────────────────────────────
def test_ai_panel_follows_theme_switches(qapp, tmp_path, monkeypatch):
    from ui import theme_manager as tm
    from ui.widgets import ai_panel as ap

    cfg = _temp_config(tmp_path)
    monkeypatch.setattr(ap, "get_config", lambda: cfg)
    monkeypatch.setattr(ap, "get_json_store", lambda: _FakeStore())

    tm.apply_theme(qapp, "dark")
    panel = ap.AIPanel()
    try:
        panel._add_bubble("user", "Question")
        panel._add_bubble("assistant", "Hi\n```python\nprint('x')\n```")
        panel._add_bubble("system", "Error: boom")
        panel._on_tool_event(
            {
                "id": "tool-1",
                "name": "run_command",
                "phase": "end",
                "ok": True,
                "args": {"command": "echo hi"},
                "result": {"stdout": "hi\n", "exit_code": 0},
            }
        )
        qapp.processEvents()

        def bubble_styles() -> list[str]:
            return [
                frame.styleSheet()
                for frame in panel.findChildren(ap.QFrame)
                if frame.objectName() == "bubble"
            ]

        dark = tm.active_colors()
        dark_bubbles = bubble_styles()
        assert len(dark_bubbles) == 3
        assert dark["bg"] in panel.styleSheet()
        assert dark["surface"] in panel.composer.styleSheet()
        assert dark["text"] in panel.input_box.styleSheet()

        # Switching to a light theme must re-colour chrome AND existing bubbles.
        tm.apply_theme(qapp, "light")
        qapp.processEvents()
        light = tm.active_colors()
        assert light["bg"] in panel.styleSheet()
        assert light["surface"] in panel.composer.styleSheet()
        assert light["text"] in panel.input_box.styleSheet()
        assert dark["surface"] not in panel.composer.styleSheet()
        light_bubbles = bubble_styles()
        assert len(light_bubbles) == 3
        # User + system bubbles are re-coloured; the assistant bubble is transparent.
        assert sum(old != new for old, new in zip(dark_bubbles, light_bubbles)) == 2
        assert all("#2b3048" not in qss and "#3a2630" not in qss for qss in light_bubbles)

        # No widget keeps an unresolved template token after the refresh.
        for widget in [panel, *panel.findChildren(ap.QWidget)]:
            qss = widget.styleSheet()
            assert "{bg}" not in qss and "{accent}" not in qss and "{text}" not in qss, qss

        # A custom accent override applies to controls and conditional badges.
        tm.apply_theme(qapp, "dracula", accent="pink")
        qapp.processEvents()
        drac = tm.active_colors()
        assert drac["accent"] in panel.send_btn.styleSheet()
        panel.set_model_source_text("Host model", active=True, using_host=True)
        assert drac["accent"] in panel.model_label.styleSheet()

        # Later theme switches update the already-styled model badge too.
        tm.apply_theme(qapp, "gruvbox")
        qapp.processEvents()
        gruv = tm.active_colors()
        assert gruv["accent"] in panel.send_btn.styleSheet()
        assert gruv["accent"] in panel.model_label.styleSheet()

        # Command-status and compacting indicators are themed as well.
        panel._on_cmd_status(True, "echo hi")
        panel._show_compacting(True)
        qapp.processEvents()
        assert gruv["bg"] in panel.cmd_status_bar.styleSheet()
        assert gruv["success"] in panel.cmd_status_label.styleSheet()
        assert panel._compacting_row is not None
        assert gruv["accent"] in panel._compacting_row.styleSheet()
        tm.apply_theme(qapp, "light")
        qapp.processEvents()
        light = tm.active_colors()
        assert light["bg"] in panel.cmd_status_bar.styleSheet()
        assert light["accent"] in panel._compacting_row.styleSheet()
    finally:
        panel.deleteLater()


# ── Settings → UI tab ───────────────────────────────────────────────────
def test_ui_tab_gallery_live_preview_and_cancel(qapp, tmp_path, monkeypatch):
    from ui import theme_manager as tm
    from ui.widgets import settings_dialog as sd

    cfg = _temp_config(tmp_path)
    monkeypatch.setattr(sd, "get_config", lambda: cfg)

    dlg = sd.SettingsDialog()
    try:
        assert set(dlg.theme_cards) == {"auto", *tm.THEME_ORDER}
        assert dlg._selected_theme_key() == "dark"
        assert [dlg.ui_accent.itemData(i) for i in range(dlg.ui_accent.count())] == [
            name for name, _ in tm.ACCENT_CHOICES
        ]
        assert [dlg.ui_density.itemData(i) for i in range(dlg.ui_density.count())] == [
            key for key, _ in tm.DENSITY_CHOICES
        ]

        # Clicking a theme card previews it immediately, without saving.
        dlg.theme_cards["nord"].click()
        assert dlg._selected_theme_key() == "nord"
        assert tm.active_look()["theme"] == "nord"
        assert cfg.get("theme") == "dark"

        # Accent / density / radius / font size preview live too.
        dlg.ui_accent.setCurrentIndex(dlg.ui_accent.findData("purple"))
        dlg.ui_density.setCurrentIndex(dlg.ui_density.findData("compact"))
        dlg.ui_radius.setValue(11)
        assert dlg.ui_radius_value.text() == "11 px"
        dlg.ui_font_size.setValue(15)
        assert tm.active_look() == {
            "theme": "nord",
            "touch": False,
            "accent": "purple",
            "density": "compact",
            "radius": 11,
            "ui_font_size": 15,
        }
        qss = qapp.styleSheet()
        assert "font-size: 15px;" in qss
        assert "Compact density" in qss
        assert tm.ACCENT_COLORS["purple"]["dark"] in qss
        assert cfg.get("ui_density") == "comfortable"
        assert cfg.get("ui_font_size") == 13
        assert cfg.get("ui_radius") == 6
        assert cfg.get("ui_accent") == ""

        # Cancel rolls the preview back to the look that was active on open.
        dlg.reject()
        assert dlg.result() != sd.QDialog.DialogCode.Accepted
        assert tm.active_look() == _BASE_LOOK
        assert cfg.get("theme") == "dark"
    finally:
        dlg.deleteLater()


def test_ui_tab_save_and_reopen_persists_look(qapp, tmp_path, monkeypatch):
    from app.config import Config
    from ui import theme_manager as tm
    from ui.widgets import settings_dialog as sd

    cfg = _temp_config(tmp_path)
    monkeypatch.setattr(sd, "get_config", lambda: cfg)

    dlg = sd.SettingsDialog()
    try:
        dlg.theme_cards["github"].click()
        dlg.ui_accent.setCurrentIndex(dlg.ui_accent.findData("pink"))
        dlg.ui_density.setCurrentIndex(dlg.ui_density.findData("spacious"))
        dlg.ui_radius.setValue(9)
        dlg.ui_font_size.setValue(14)
        dlg._on_save()
        assert dlg.result() == sd.QDialog.DialogCode.Accepted
    finally:
        dlg.deleteLater()

    expected_cfg = {
        "theme": "github",
        "ui_accent": "pink",
        "ui_density": "spacious",
        "ui_radius": 9,
        "ui_font_size": 14,
    }
    expected_look = {
        "theme": "github",
        "touch": False,
        "accent": "pink",
        "density": "spacious",
        "radius": 9,
        "ui_font_size": 14,
    }
    for key, value in expected_cfg.items():
        assert cfg.get(key) == value, key
    disk = Config(cfg._path)
    for key, value in expected_cfg.items():
        assert disk.get(key) == value, ("disk", key)
    assert tm.active_look() == expected_look
    assert tm.is_light_theme() is True

    # Reopening shows the saved state; changing nothing and cancelling is a no-op.
    reopened = sd.SettingsDialog()
    try:
        assert reopened._selected_theme_key() == "github"
        assert reopened.ui_accent.currentData() == "pink"
        assert reopened.ui_density.currentData() == "spacious"
        assert reopened.ui_radius.value() == 9
        assert reopened.ui_radius_value.text() == "9 px"
        assert reopened.ui_font_size.value() == 14
    finally:
        reopened.reject()
        reopened.deleteLater()
    assert tm.active_look() == expected_look


def test_ui_tab_restore_defaults_previews_and_cancel_restores(qapp, tmp_path, monkeypatch):
    from ui import theme_manager as tm
    from ui.widgets import settings_dialog as sd

    saved = {
        "theme": "rose",
        "ui_accent": "cyan",
        "ui_density": "spacious",
        "ui_radius": 10,
        "ui_font_size": 16,
    }
    cfg = _temp_config(tmp_path, **saved)
    monkeypatch.setattr(sd, "get_config", lambda: cfg)
    saved_look = {
        "theme": "rose",
        "touch": False,
        "accent": "cyan",
        "density": "spacious",
        "radius": 10,
        "ui_font_size": 16,
    }
    tm.apply_look(qapp, saved_look)

    monkeypatch.setattr(
        sd.QMessageBox, "question", staticmethod(lambda *a, **k: sd.QMessageBox.StandardButton.Yes)
    )
    dlg = sd.SettingsDialog()
    try:
        dlg._on_restore_defaults()
        assert dlg._selected_theme_key() == "dark"
        assert dlg.ui_accent.currentData() == ""
        assert dlg.ui_density.currentData() == "comfortable"
        assert dlg.ui_radius.value() == 6
        assert dlg.ui_font_size.value() == 13
        assert tm.active_look() == _BASE_LOOK  # defaults are previewed immediately
        assert cfg.get("theme") == "rose"  # ...but nothing has been saved yet
        dlg.reject()
    finally:
        dlg.deleteLater()
    assert tm.active_look() == saved_look
