"""Touch Mode: custom on-screen programming keyboard + focus controller.

The keyboard is a fully custom Qt widget (not the OS virtual keyboard) designed
for coding on a touch screen:

* two direct-access code-symbol rows (brackets, operators, quotes, ...),
* a number row with shifted symbols, a QWERTY layout and sticky Shift/Ctrl/Alt,
* Tab, Enter, Space, Backspace and arrow keys (with press-and-hold repeat),
* quick Undo / Redo / Copy / Paste / Cut actions and a Hide button.

In Touch Mode the controller opens the keyboard whenever a text input is
clicked or receives focus.  In the main window the keyboard docks into the
window's bottom layout (so it never hides the editor); in dialogs that are too
small to embed it, it floats above the bottom edge of the screen.

Keys are sent to the focused text widget as real ``QKeyEvent``s, which keeps
existing editor behaviour intact (auto-indent, bracket auto-pairing,
IntelliSense popup, Ctrl shortcuts such as Ctrl+S / Ctrl+Enter, ...).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QKeyEvent
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QBoxLayout,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ui.common.icons import register_refresher, set_icon
from ui.theme_manager import active_touch_mode, is_light_theme

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Key layout definition
# ─────────────────────────────────────────────────────────────────────────────
_SYMBOL_KEYS: dict[str, int] = {
    "(": Qt.Key.Key_ParenLeft,
    ")": Qt.Key.Key_ParenRight,
    "[": Qt.Key.Key_BracketLeft,
    "]": Qt.Key.Key_BracketRight,
    "{": Qt.Key.Key_BraceLeft,
    "}": Qt.Key.Key_BraceRight,
    "<": Qt.Key.Key_Less,
    ">": Qt.Key.Key_Greater,
    ";": Qt.Key.Key_Semicolon,
    ":": Qt.Key.Key_Colon,
    "=": Qt.Key.Key_Equal,
    "+": Qt.Key.Key_Plus,
    "-": Qt.Key.Key_Minus,
    "*": Qt.Key.Key_Asterisk,
    "/": Qt.Key.Key_Slash,
    "\\": Qt.Key.Key_Backslash,
    "_": Qt.Key.Key_Underscore,
    "#": Qt.Key.Key_NumberSign,
    "@": Qt.Key.Key_At,
    "$": Qt.Key.Key_Dollar,
    "!": Qt.Key.Key_Exclam,
    "?": Qt.Key.Key_Question,
    "&": Qt.Key.Key_Ampersand,
    "|": Qt.Key.Key_Bar,
    "^": Qt.Key.Key_AsciiCircum,
    "%": Qt.Key.Key_Percent,
    "~": Qt.Key.Key_AsciiTilde,
    '"': Qt.Key.Key_QuoteDbl,
    "'": Qt.Key.Key_Apostrophe,
    "`": Qt.Key.Key_QuoteLeft,
    ",": Qt.Key.Key_Comma,
    ".": Qt.Key.Key_Period,
    " ": Qt.Key.Key_Space,
}

_CODE_ROW_1 = ["(", ")", "[", "]", "{", "}", "<", ">", ";", ":", "=", "+", "-", "*", "/", "\\"]
_CODE_ROW_2 = ["_", "#", "@", "$", "!", "?", "&", "|", "^", "%", "~", '"', "'", "`", ",", "."]

_NUMBER_SHIFT = {
    "1": "!", "2": "@", "3": "#", "4": "$", "5": "%",
    "6": "^", "7": "&", "8": "*", "9": "(", "0": ")",
}
_NUMBER_KEYS = {
    "1": Qt.Key.Key_1, "2": Qt.Key.Key_2, "3": Qt.Key.Key_3, "4": Qt.Key.Key_4,
    "5": Qt.Key.Key_5, "6": Qt.Key.Key_6, "7": Qt.Key.Key_7, "8": Qt.Key.Key_8,
    "9": Qt.Key.Key_9, "0": Qt.Key.Key_0,
}


@dataclass(frozen=True)
class _KeySpec:
    text: str
    kind: str = "char"          # char | code | num | mod | special | accent | space
    key: int = 0
    value: str = ""             # text sent in the key event
    shift_text: str = ""        # alternate label shown while Shift is active
    shift_value: str = ""       # alternate text emitted while Shift is active
    shift_key: int = 0
    action: str = "char"        # char | modifier | backspace | enter | tab | left | right | up | down
    repeat: bool = False        # press-and-hold auto-repeat (Backspace, arrows)
    modifier: str = ""          # shift | ctrl | alt (when action == "modifier")
    tooltip: str = ""


def _letter_spec(ch: str) -> _KeySpec:
    up = ch.upper()
    return _KeySpec(
        text=ch, kind="char", key=ord(up), value=ch,
        shift_text=up, shift_value=up, shift_key=ord(up),
    )


def _number_spec(digit: str) -> _KeySpec:
    shifted = _NUMBER_SHIFT[digit]
    return _KeySpec(
        text=digit, kind="num", key=_NUMBER_KEYS[digit], value=digit,
        shift_text=shifted, shift_value=shifted,
        shift_key=_SYMBOL_KEYS.get(shifted, _NUMBER_KEYS[digit]),
    )


def _code_spec(symbol: str) -> _KeySpec:
    return _KeySpec(
        text=symbol, kind="code", key=_SYMBOL_KEYS.get(symbol, 0), value=symbol,
        tooltip=f"Insert {symbol}",
    )


# ─────────────────────────────────────────────────────────────────────────────
# On-screen keyboard widget
# ─────────────────────────────────────────────────────────────────────────────
class ProgrammingKeyboard(QWidget):
    """Sleek, theme-aware on-screen programming keyboard."""

    hide_requested = Signal()

    _KEY_H = 40
    _CODE_H = 30
    _NUM_H = 35
    _HEADER_H = 26

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("programmingKeyboard")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._target: Optional[QWidget] = None
        self._shift = False
        self._ctrl = False
        self._alt = False
        self._mod_buttons: dict[str, QPushButton] = {}
        self._shiftable: list[tuple[QPushButton, _KeySpec]] = []
        self._repeat_spec: Optional[_KeySpec] = None
        self._repeat_modifiers: Optional[tuple[bool, bool, bool]] = None

        self._repeat_delay_timer = QTimer(self)
        self._repeat_delay_timer.setSingleShot(True)
        self._repeat_delay_timer.setInterval(380)
        self._repeat_delay_timer.timeout.connect(self._start_repeat)

        self._repeat_timer = QTimer(self)
        self._repeat_timer.setInterval(65)
        self._repeat_timer.timeout.connect(self._repeat_tick)

        self._build_ui()
        self.refresh_theme()
        self._preferred_height = self._measure_height()
        self.setFixedHeight(self._preferred_height)
        register_refresher(self, lambda kb: kb.refresh_theme())

    # ── construction ────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 6)
        layout.setSpacing(3)
        self._layout = layout

        layout.addLayout(self._build_header())

        layout.addLayout(self._key_row(
            [(_code_spec(s), 10) for s in _CODE_ROW_1], self._CODE_H,
        ))
        layout.addLayout(self._key_row(
            [(_code_spec(s), 10) for s in _CODE_ROW_2], self._CODE_H,
        ))
        layout.addLayout(self._key_row(
            [(_number_spec(d), 10) for d in "1234567890"], self._NUM_H,
        ))
        layout.addLayout(self._key_row(
            [(_letter_spec(c), 10) for c in "qwertyuiop"], self._KEY_H,
        ))
        layout.addLayout(self._key_row(
            [(None, 5)] + [(_letter_spec(c), 10) for c in "asdfghjkl"] + [(None, 5)],
            self._KEY_H,
        ))
        layout.addLayout(self._key_row(
            [
                (_KeySpec(
                    text="Shift", kind="mod", action="modifier", modifier="shift",
                    tooltip="Shift (one-shot): uppercase letters, shifted numbers, select with arrows",
                ), 15),
                *[(_letter_spec(c), 10) for c in "zxcvbnm"],
                (_KeySpec(
                    text="⌫", kind="special", key=Qt.Key.Key_Backspace, value="",
                    action="backspace", repeat=True,
                    tooltip="Backspace (hold to repeat)",
                ), 17),
            ],
            self._KEY_H,
        ))
        layout.addLayout(self._key_row(
            [
                (_KeySpec(
                    text="Ctrl", kind="mod", action="modifier", modifier="ctrl",
                    tooltip="Ctrl (one-shot): tap Ctrl then a key, e.g. Ctrl+C, Ctrl+V, Ctrl+S, Ctrl+Enter",
                ), 11),
                (_KeySpec(
                    text="Alt", kind="mod", action="modifier", modifier="alt",
                    tooltip="Alt (one-shot): tap Alt then a key",
                ), 11),
                (_KeySpec(
                    text="Tab", kind="mod", key=Qt.Key.Key_Tab, value="\t",
                    action="tab", tooltip="Tab / indent (accepts IntelliSense and ghost text)",
                ), 13),
                (_KeySpec(
                    text="Space", kind="space", key=Qt.Key.Key_Space, value=" ",
                    action="char", tooltip="Space",
                ), 34),
                (_KeySpec(
                    text="←", kind="mod", key=Qt.Key.Key_Left, action="left", repeat=True,
                    tooltip="Cursor left (hold to repeat)",
                ), 10),
                (_KeySpec(
                    text="↓", kind="mod", key=Qt.Key.Key_Down, action="down", repeat=True,
                    tooltip="Cursor down (hold to repeat)",
                ), 10),
                (_KeySpec(
                    text="↑", kind="mod", key=Qt.Key.Key_Up, action="up", repeat=True,
                    tooltip="Cursor up (hold to repeat)",
                ), 10),
                (_KeySpec(
                    text="→", kind="mod", key=Qt.Key.Key_Right, action="right", repeat=True,
                    tooltip="Cursor right (hold to repeat)",
                ), 10),
                (_KeySpec(
                    text="Enter", kind="accent", key=Qt.Key.Key_Return, value="\r",
                    action="enter", tooltip="Enter / Return (auto-indents in the editor; Ctrl+Enter sends in AI chat)",
                ), 17),
            ],
            self._KEY_H,
        ))

    def _build_header(self) -> QHBoxLayout:
        header = QHBoxLayout()
        header.setContentsMargins(2, 0, 2, 0)
        header.setSpacing(6)

        title = QLabel("DEVROOM  ·  CODE KEYBOARD")
        title.setObjectName("kbTitle")
        title_font = QFont("Segoe UI", 8)
        title_font.setBold(True)
        title_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.2)
        title.setFont(title_font)
        header.addWidget(title)

        self._mods_label = QLabel("")
        self._mods_label.setObjectName("kbMods")
        header.addWidget(self._mods_label)
        header.addStretch(1)

        for action, icon_name, tip in (
            ("undo", "undo", "Undo (Ctrl+Z)"),
            ("redo", "redo", "Redo (Ctrl+Y)"),
            ("copy", "copy", "Copy selection"),
            ("paste", "paste", "Paste"),
            ("cut", "cut", "Cut selection"),
        ):
            btn = QPushButton()
            btn.setObjectName("kbAction")
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setFixedSize(30, self._HEADER_H)
            btn.setToolTip(tip)
            set_icon(btn, icon_name, None, 15)
            btn.clicked.connect(lambda _=False, a=action: self._do_action(a))
            header.addWidget(btn)

        self._hide_btn = QPushButton("Hide")
        self._hide_btn.setObjectName("kbHide")
        self._hide_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._hide_btn.setFixedHeight(self._HEADER_H)
        self._hide_btn.setToolTip("Hide the keyboard (tap any text input to bring it back)")
        set_icon(self._hide_btn, "chevron-down", "accent", 14)
        self._hide_btn.clicked.connect(self.hide_requested.emit)
        header.addWidget(self._hide_btn)

        return header

    def _key_row(self, items: list[tuple[Optional[_KeySpec], int]], height: int) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        for spec, stretch in items:
            if spec is None:
                row.addStretch(stretch)
                continue
            row.addWidget(self._make_key(spec, height), stretch)
        return row

    def _make_key(self, spec: _KeySpec, height: int) -> QPushButton:
        btn = QPushButton(spec.text)
        btn.setObjectName("kbKey")
        btn.setProperty("kind", spec.kind)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setAutoDefault(False)
        btn.setDefault(False)
        btn.setFixedHeight(height)
        btn.setMinimumWidth(22)
        btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        if spec.tooltip:
            btn.setToolTip(spec.tooltip)
        if spec.action == "modifier":
            btn.setCheckable(True)
            self._mod_buttons[spec.modifier] = btn
        if spec.shift_text:
            self._shiftable.append((btn, spec))
        if spec.repeat:
            btn.pressed.connect(lambda s=spec: self._on_repeat_pressed(s))
            btn.released.connect(self._on_repeat_released)
        else:
            btn.clicked.connect(lambda _=False, s=spec: self._dispatch(s))
        return btn

    def _measure_height(self) -> int:
        self._layout.activate()
        return int(self._layout.sizeHint().height())

    def preferred_height(self) -> int:
        return self._preferred_height

    # ── target / state ──────────────────────────────────────────────────
    def set_target(self, target: Optional[QWidget]) -> None:
        self._target = target
        self._reset_modifiers()

    def _current_target(self) -> Optional[QWidget]:
        target = self._target
        if target is None:
            return None
        try:
            if target.isVisible() and target.isEnabled() and not target.isReadOnly():
                return target
        except RuntimeError:
            self._target = None
        return None

    @staticmethod
    def _ensure_focus(target: QWidget) -> None:
        app = QApplication.instance()
        if app is None:
            return
        if app.focusWidget() is not target:
            try:
                target.setFocus(Qt.FocusReason.OtherFocusReason)
            except RuntimeError:
                pass

    # ── modifier handling ───────────────────────────────────────────────
    def _toggle_modifier(self, mod: str) -> None:
        if mod == "shift":
            self._shift = not self._shift
        elif mod == "ctrl":
            self._ctrl = not self._ctrl
            if self._ctrl:
                self._alt = False
        elif mod == "alt":
            self._alt = not self._alt
            if self._alt:
                self._ctrl = False
        self._update_modifier_visuals()

    def _reset_modifiers(self) -> None:
        if not (self._shift or self._ctrl or self._alt):
            return
        self._shift = self._ctrl = self._alt = False
        self._update_modifier_visuals()

    def _update_modifier_visuals(self) -> None:
        states = {"shift": self._shift, "ctrl": self._ctrl, "alt": self._alt}
        for name, btn in self._mod_buttons.items():
            btn.setChecked(bool(states.get(name)))
        for btn, spec in self._shiftable:
            btn.setText(spec.shift_text if (self._shift and spec.shift_text) else spec.text)
        active = [name.upper() for name in ("ctrl", "alt", "shift") if states[name]]
        self._mods_label.setText((" + ".join(active) + " ON") if active else "")

    # ── key dispatch ────────────────────────────────────────────────────
    @staticmethod
    def _send_key(target: QWidget, key: int, mods: Qt.KeyboardModifier, text: str = "") -> None:
        app = QApplication.instance()
        if app is None:
            return
        app.sendEvent(target, QKeyEvent(QEvent.Type.KeyPress, key, mods, text))
        app.sendEvent(target, QKeyEvent(QEvent.Type.KeyRelease, key, mods, text))

    def _dispatch(
        self,
        spec: _KeySpec,
        *,
        modifiers: Optional[tuple[bool, bool, bool]] = None,
        reset: bool = True,
    ) -> None:
        if spec.action == "modifier":
            self._toggle_modifier(spec.modifier)
            return
        target = self._current_target()
        if target is None:
            self._reset_modifiers()
            return
        self._ensure_focus(target)

        if modifiers is not None:
            ctrl, alt, shift = modifiers
        else:
            ctrl, alt, shift = self._ctrl, self._alt, self._shift
        mods = Qt.KeyboardModifier.NoModifier
        if ctrl:
            mods |= Qt.KeyboardModifier.ControlModifier
        if alt:
            mods |= Qt.KeyboardModifier.AltModifier

        if spec.action == "char":
            use_shift = bool(shift and spec.shift_value)
            text = spec.shift_value if use_shift else (spec.value or spec.text)
            key = spec.shift_key if use_shift else spec.key
            if use_shift:
                mods |= Qt.KeyboardModifier.ShiftModifier
            self._send_key(target, key, mods, text)
        elif spec.action == "enter":
            self._send_key(target, spec.key, mods, spec.value)
        elif spec.action == "tab":
            if shift:
                mods |= Qt.KeyboardModifier.ShiftModifier
                self._send_key(target, Qt.Key.Key_Backtab, mods, "")
            else:
                self._send_key(target, spec.key, mods, spec.value)
        elif spec.action in ("left", "right", "up", "down"):
            if shift:
                mods |= Qt.KeyboardModifier.ShiftModifier
            self._send_key(target, spec.key, mods, "")
        elif spec.action == "backspace":
            self._send_key(target, spec.key, mods, "")
        else:
            self._send_key(target, spec.key, mods, spec.value)

        if reset:
            self._reset_modifiers()

    # ── press-and-hold repeat ───────────────────────────────────────────
    def _on_repeat_pressed(self, spec: _KeySpec) -> None:
        self._repeat_spec = spec
        # Capture modifiers for the whole repeat sequence so holding
        # Shift+Right extends the selection on every tick, not just the first.
        self._repeat_modifiers = (self._ctrl, self._alt, self._shift)
        self._dispatch(spec, reset=False)
        self._repeat_delay_timer.start()

    def _start_repeat(self) -> None:
        if self._repeat_spec is not None:
            self._repeat_timer.start()

    def _repeat_tick(self) -> None:
        if self._repeat_spec is not None:
            self._dispatch(
                self._repeat_spec,
                modifiers=self._repeat_modifiers,
                reset=False,
            )
        else:
            self._repeat_timer.stop()

    def _on_repeat_released(self) -> None:
        self.stop_repeat()

    def stop_repeat(self) -> None:
        self._repeat_delay_timer.stop()
        self._repeat_timer.stop()
        self._repeat_spec = None
        self._repeat_modifiers = None
        self._reset_modifiers()

    def prepare_hide(self) -> None:
        self.stop_repeat()
        self._reset_modifiers()

    # ── header actions ──────────────────────────────────────────────────
    def _do_action(self, action: str) -> None:
        target = self._current_target()
        if target is None:
            return
        self._ensure_focus(target)
        method = getattr(target, action, None)
        if callable(method):
            try:
                method()
            except RuntimeError:
                return

    # ── appearance ──────────────────────────────────────────────────────
    def _palette(self) -> dict[str, str]:
        if is_light_theme():
            return {
                "bg": "#e6e9ef", "border": "#bcc0cc", "muted": "#6c6f85",
                "accent": "#1e66f5", "accent_hi": "#4c7df7", "accent_deep": "#1550c8",
                "on_accent": "#ffffff",
                "key_bg": "#ffffff", "key_hover": "#f4f6fc", "key_press": "#dce0e8",
                "key_text": "#4c4f69", "key_border": "#c7ccd9", "key_depth": "#aeb6c8",
                "code_bg": "#f1f2fa", "code_text": "#6d3fc0", "code_depth": "#c3c7d8",
                "num_bg": "#f8f9fd", "num_text": "#4c4f69", "num_depth": "#c3c7d8",
                "mod_bg": "#dce0e8", "mod_text": "#4c4f69", "mod_border": "#bcc0cc",
                "mod_depth": "#9fa8bd",
                "special_bg": "#f8e8f1", "special_text": "#b4235a",
                "special_border": "#e5bfd4", "special_depth": "#d4a4be",
            }
        return {
            "bg": "#181926", "border": "#363a4f", "muted": "#7f86a3",
            "accent": "#8aadf4", "accent_hi": "#b7bdf8", "accent_deep": "#4f68b8",
            "on_accent": "#11131f",
            "key_bg": "#282c42", "key_hover": "#343955", "key_press": "#494d64",
            "key_text": "#cad3f5", "key_border": "#343a54", "key_depth": "#12141f",
            "code_bg": "#22263a", "code_text": "#c6a0f6", "code_depth": "#10121c",
            "num_bg": "#24283c", "num_text": "#cad3f5", "num_depth": "#111320",
            "mod_bg": "#1f2233", "mod_text": "#b8c0e0", "mod_border": "#363a4f",
            "mod_depth": "#0f111c",
            "special_bg": "#352a44", "special_text": "#f5bde6",
            "special_border": "#4a3a5e", "special_depth": "#1a1322",
        }

    def refresh_theme(self) -> None:
        """Re-apply the keyboard stylesheet for the active theme / mode."""
        p = self._palette()
        floating = bool(self.property("floating"))
        if floating:
            container = (
                f"QWidget#programmingKeyboard {{ background-color: {p['bg']}; "
                f"border: 1px solid {p['border']}; border-radius: 16px; }}"
            )
        else:
            container = (
                f"QWidget#programmingKeyboard {{ background-color: {p['bg']}; "
                f"border: none; border-top: 2px solid {p['accent']}; }}"
            )

        self.setStyleSheet(f"""
{container}
QLabel#kbTitle {{
    color: {p['muted']};
    background: transparent;
    font-size: 11px;
    font-weight: 700;
}}
QLabel#kbMods {{
    color: {p['accent']};
    background: transparent;
    font-size: 11px;
    font-weight: 700;
    padding: 0px 4px;
}}
QPushButton#kbAction {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 0px;
}}
QPushButton#kbAction:hover {{
    background-color: {p['key_hover']};
}}
QPushButton#kbAction:pressed {{
    background-color: {p['key_press']};
}}
QPushButton#kbHide {{
    background-color: {p['mod_bg']};
    color: {p['mod_text']};
    border: 1px solid {p['mod_border']};
    border-bottom: 2px solid {p['mod_depth']};
    border-radius: 7px;
    padding: 0px 9px;
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#kbHide:hover {{
    background-color: {p['key_hover']};
}}
QPushButton#kbHide:pressed {{
    background-color: {p['key_press']};
    border-bottom-width: 1px;
}}
QPushButton#kbKey {{
    background-color: {p['key_bg']};
    color: {p['key_text']};
    border: 1px solid {p['key_border']};
    border-bottom: 3px solid {p['key_depth']};
    border-radius: 8px;
    padding: 0px;
    font-family: "Segoe UI", sans-serif;
    font-size: 16px;
    font-weight: 600;
}}
QPushButton#kbKey:hover {{
    background-color: {p['key_hover']};
}}
QPushButton#kbKey:pressed {{
    background-color: {p['accent']};
    color: {p['on_accent']};
    border-color: {p['accent']};
    border-bottom: 1px solid {p['accent_deep']};
    padding-top: 2px;
}}
QPushButton#kbKey[kind="code"] {{
    background-color: {p['code_bg']};
    color: {p['code_text']};
    border-color: {p['key_border']};
    border-bottom: 3px solid {p['code_depth']};
    font-family: "Cascadia Mono", "Consolas", "Courier New", monospace;
    font-size: 15px;
    font-weight: 700;
}}
QPushButton#kbKey[kind="code"]:pressed {{
    background-color: {p['accent']};
    color: {p['on_accent']};
    border-color: {p['accent']};
    border-bottom: 1px solid {p['accent_deep']};
}}
QPushButton#kbKey[kind="num"] {{
    background-color: {p['num_bg']};
    color: {p['num_text']};
    border-bottom: 3px solid {p['num_depth']};
    font-size: 14px;
    font-weight: 600;
}}
QPushButton#kbKey[kind="mod"] {{
    background-color: {p['mod_bg']};
    color: {p['mod_text']};
    border-color: {p['mod_border']};
    border-bottom: 3px solid {p['mod_depth']};
    font-size: 13px;
    font-weight: 600;
}}
QPushButton#kbKey[kind="mod"]:checked {{
    background-color: {p['accent']};
    color: {p['on_accent']};
    border-color: {p['accent_hi']};
    border-bottom: 3px solid {p['accent_deep']};
}}
QPushButton#kbKey[kind="special"] {{
    background-color: {p['special_bg']};
    color: {p['special_text']};
    border-color: {p['special_border']};
    border-bottom: 3px solid {p['special_depth']};
    font-size: 18px;
    font-weight: 700;
}}
QPushButton#kbKey[kind="accent"] {{
    background-color: {p['accent']};
    color: {p['on_accent']};
    border-color: {p['accent_hi']};
    border-bottom: 3px solid {p['accent_deep']};
    font-size: 14px;
    font-weight: 700;
}}
QPushButton#kbKey[kind="accent"]:hover {{
    background-color: {p['accent_hi']};
}}
QPushButton#kbKey[kind="accent"]:pressed {{
    background-color: {p['accent_deep']};
    color: {p['on_accent']};
    border-color: {p['accent_deep']};
}}
QPushButton#kbKey[kind="space"] {{
    font-size: 12px;
    font-weight: 600;
    color: {p['muted']};
}}
""")


# ─────────────────────────────────────────────────────────────────────────────
# Focus / visibility controller
# ─────────────────────────────────────────────────────────────────────────────
class TouchModeController(QObject):
    """Shows the :class:`ProgrammingKeyboard` for text inputs in Touch Mode."""

    # Emitted when the keyboard becomes visible / hidden (used by MainWindow to
    # switch to a code+keyboard-only "focus mode" while typing).
    visibility_changed = Signal(bool)
    # Emitted right before the keyboard is docked inside the main window, so the
    # window can snapshot its splitter layout before the keyboard shrinks it.
    keyboard_opening = Signal()

    def __init__(self, main_window: QWidget, parent: Optional[QObject] = None) -> None:
        super().__init__(parent if parent is not None else main_window)
        self._main_window = main_window
        self.keyboard = ProgrammingKeyboard()
        self.keyboard.hide_requested.connect(self.hide_keyboard)

        self._target: Optional[QWidget] = None
        self._host: Optional[QWidget] = None
        self._embedded_layout: Optional[QBoxLayout] = None
        self._floating = False
        self._repositioning = False
        self._shut_down = False
        self._keyboard_visible = False
        # Editors defer keyboard opening on press: a drag scrolls, a tap opens.
        self._pending_tap_target: Optional[QWidget] = None
        self._pending_tap_watched: Optional[QWidget] = None

        self._focus_timer = QTimer(self)
        self._focus_timer.setSingleShot(True)
        self._focus_timer.setInterval(0)
        self._focus_timer.timeout.connect(self._sync_with_focus)

        app = QApplication.instance()
        if app is not None:
            app.focusChanged.connect(self._on_focus_changed)
            app.installEventFilter(self)

    # ── helpers ─────────────────────────────────────────────────────────
    @staticmethod
    def _is_keyboard_widget(watched: object, keyboard: QWidget) -> bool:
        return watched is keyboard or (
            isinstance(watched, QWidget) and keyboard.isAncestorOf(watched)
        )

    @staticmethod
    def _is_popup_window(window: Optional[QWidget]) -> bool:
        if window is None:
            return False
        try:
            flags = window.windowFlags()
        except RuntimeError:
            return False
        return (flags & Qt.WindowType.WindowType_Mask) == Qt.WindowType.Popup

    def _find_text_input(self, widget: Optional[QWidget]) -> Optional[QWidget]:
        """Return the editable text widget enclosing ``widget`` (if any)."""
        w: Optional[QWidget] = widget
        while w is not None:
            if w is self.keyboard:
                return None
            if isinstance(w, (QLineEdit, QPlainTextEdit, QTextEdit)):
                try:
                    if w.isReadOnly() or not w.isEnabled():
                        return None
                except RuntimeError:
                    return None
                return w
            if isinstance(w, QAbstractSpinBox):
                edit = w.lineEdit() if hasattr(w, "lineEdit") else w.findChild(QLineEdit)
                if edit is not None and edit.isEnabled() and not edit.isReadOnly():
                    return edit
                return None
            if isinstance(w, QComboBox):
                if w.isEditable():
                    edit = w.lineEdit()
                    if edit is not None and edit.isEnabled() and not edit.isReadOnly():
                        return edit
                return None
            w = w.parentWidget()
        return None

    @staticmethod
    def _embed_layout_for(host: QWidget) -> Optional[QBoxLayout]:
        if isinstance(host, QMainWindow):
            central = host.centralWidget()
            layout = central.layout() if central is not None else None
        else:
            layout = host.layout()
        if isinstance(layout, QBoxLayout) and layout.direction() == QBoxLayout.Direction.TopToBottom:
            return layout
        return None

    def _can_embed(self, host: QWidget, layout: QBoxLayout) -> bool:
        if host is self._main_window:
            return True
        try:
            screen = host.screen() or QApplication.primaryScreen()
            avail_h = screen.availableGeometry().height()
            min_h = layout.minimumSize().height()
            kb_h = self.keyboard.preferred_height()
            return min_h + kb_h <= max(320, avail_h - 60)
        except Exception:  # noqa: BLE001
            return False

    # ── events ──────────────────────────────────────────────────────────
    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if self._shut_down:
            return False
        try:
            if not active_touch_mode():
                return False
            et = event.type()

            if et == QEvent.Type.ApplicationDeactivate:
                self._clear_pending_tap()
                self.hide_keyboard()
                return False

            if self._is_keyboard_widget(watched, self.keyboard):
                return False

            if (
                self._host is not None
                and watched is self._host
                and et in (QEvent.Type.Hide, QEvent.Type.Close)
            ):
                self.hide_keyboard()
                return False

            if self._floating and self._host is not None and watched is self._host:
                if et in (QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.Show):
                    self._reposition_floating()
                return False

            if et == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                pending_target = self._pending_tap_target
                pending_watched = self._pending_tap_watched
                self._clear_pending_tap()
                if pending_target is not None and watched is pending_watched:
                    try:
                        # A drag (scroll gesture) must not pop the keyboard open.
                        if (
                            not getattr(pending_target, "_touch_dragging", False)
                            and pending_target.isVisible()
                            and pending_target.isEnabled()
                        ):
                            app = QApplication.instance()
                            if app is not None and app.focusWidget() is not pending_target:
                                pending_target.setFocus(Qt.FocusReason.MouseFocusReason)
                            self.show_keyboard(pending_target)
                    except RuntimeError:
                        pass
                return False

            if et == QEvent.Type.MouseButtonPress and isinstance(watched, QWidget):
                target = self._find_text_input(watched)
                if target is not None:
                    if target.isVisible() and target.isEnabled():
                        viewport_getter = getattr(target, "viewport", None)
                        is_editor_viewport = False
                        if getattr(target, "uses_touch_drag_scroll", False) and callable(viewport_getter):
                            try:
                                is_editor_viewport = watched is viewport_getter()
                            except RuntimeError:
                                is_editor_viewport = False
                        if is_editor_viewport and event.button() == Qt.MouseButton.LeftButton:
                            # Wait for mouse release to distinguish a tap from a
                            # drag-scroll in the code editor.
                            self._pending_tap_target = target
                            self._pending_tap_watched = watched
                        else:
                            app = QApplication.instance()
                            if app is not None and app.focusWidget() is not target:
                                target.setFocus(Qt.FocusReason.MouseFocusReason)
                            self.show_keyboard(target)
        except RuntimeError:
            # The keyboard or controller was deleted (e.g. during shutdown).
            return False
        except Exception:  # noqa: BLE001
            logger.exception("Touch keyboard event filter failed")
            return False
        return False

    def _on_focus_changed(self, _old: Optional[QWidget], new: Optional[QWidget]) -> None:
        if self._shut_down or not active_touch_mode():
            return
        if new is None:
            # Focus can momentarily become None while clicking non-focusable
            # chrome; decide once the event loop settles.
            self._focus_timer.start()
            return
        if self._is_keyboard_widget(new, self.keyboard):
            return
        target = self._find_text_input(new)
        if target is not None:
            try:
                if target.isVisible():
                    self.show_keyboard(target)
                    return
            except RuntimeError:
                pass
        self.hide_keyboard()

    def _sync_with_focus(self) -> None:
        if self._shut_down or not active_touch_mode():
            return
        app = QApplication.instance()
        current = app.focusWidget() if app is not None else None
        if current is None or self._is_keyboard_widget(current, self.keyboard):
            self.hide_keyboard()
            return
        target = self._find_text_input(current)
        if target is not None and target.isVisible():
            self.show_keyboard(target)
        else:
            self.hide_keyboard()

    # ── show / hide ─────────────────────────────────────────────────────
    def show_keyboard(self, target: QWidget) -> None:
        if self._shut_down or not active_touch_mode():
            return
        target = self._find_text_input(target) or target
        try:
            if not (target.isVisible() and target.isEnabled() and not target.isReadOnly()):
                return
        except RuntimeError:
            return

        host = target.window()
        if host is None or host is self.keyboard:
            return
        if self._is_popup_window(host):
            active = QApplication.activeWindow()
            if (
                active is not None
                and active is not self.keyboard
                and not self._is_popup_window(active)
            ):
                host = active
            else:
                host = self._main_window

        self._target = target
        self.keyboard.set_target(target)
        if host is self._main_window and not self.is_embedded_in(self._main_window):
            # Let the main window record its layout before the keyboard docks.
            try:
                self.keyboard_opening.emit()
            except RuntimeError:
                pass
        self._attach_to(host)
        # Always notify (even when already visible) so the main window can
        # re-evaluate whether its code-only focus mode applies to the new target.
        self._set_keyboard_visible_state(True, force=True)
        if isinstance(target, (QPlainTextEdit, QTextEdit)):
            try:
                target.ensureCursorVisible()
            except RuntimeError:
                pass

    def _set_keyboard_visible_state(self, visible: bool, force: bool = False) -> None:
        visible = bool(visible)
        if not force and visible == self._keyboard_visible:
            return
        self._keyboard_visible = visible
        try:
            self.visibility_changed.emit(visible)
        except RuntimeError:
            pass

    def is_embedded_in(self, window: QWidget) -> bool:
        """True when the keyboard is currently docked inside ``window``."""
        return self._embedded_layout is not None and self._host is window

    def current_target(self) -> Optional[QWidget]:
        """The widget currently receiving the keyboard's key events."""
        return self._target

    def _detach_keyboard(self) -> None:
        kb = self.keyboard
        kb.prepare_hide()
        if self._embedded_layout is not None:
            try:
                self._embedded_layout.removeWidget(kb)
            except RuntimeError:
                pass
        kb.hide()
        if kb.parentWidget() is not None:
            kb.setParent(None)
        self._embedded_layout = None
        self._floating = False
        self._host = None

    def _attach_to(self, host: QWidget) -> None:
        kb = self.keyboard
        layout = self._embed_layout_for(host)

        if layout is not None and self._can_embed(host, layout):
            if (
                self._host is host
                and self._embedded_layout is layout
                and not self._floating
                and kb.parentWidget() is (layout.parentWidget() or host)
            ):
                if not kb.isVisible():
                    kb.show()
                return
            self._detach_keyboard()
            kb.hide()
            kb.setParent(None)
            kb.setMinimumWidth(0)
            kb.setMaximumWidth(16777215)
            kb.setProperty("floating", False)
            parent_widget = layout.parentWidget() or host
            kb.setParent(parent_widget)
            kb.setWindowFlags(Qt.WindowType.Widget)
            kb.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            layout.addWidget(kb)
            kb.refresh_theme()
            self._embedded_layout = layout
            self._host = host
            self._floating = False
            kb.show()
            kb.setFixedHeight(self.keyboard.preferred_height())
            return

        # Floating tool panel (dialogs / windows without a vertical layout).
        if self._host is host and self._floating and kb.isVisible():
            self._reposition_floating()
            return
        self._detach_keyboard()
        kb.hide()
        kb.setParent(None)
        kb.setParent(host)
        kb.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        kb.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        kb.setProperty("floating", True)
        kb.refresh_theme()
        self._embedded_layout = None
        self._host = host
        self._floating = True
        self._reposition_floating()
        kb.show()
        kb.raise_()

    def _reposition_floating(self) -> None:
        if not self._floating or self._host is None or self._repositioning:
            return
        host = self._host
        kb = self.keyboard
        self._repositioning = True
        try:
            screen = host.screen() or QApplication.primaryScreen()
            if screen is None:
                return
            avail = screen.availableGeometry()
            kb_h = kb.preferred_height()
            width = max(760, min(host.width(), 1480))
            width = min(width, avail.width() - 16)
            kb.setFixedWidth(width)
            kb.resize(width, kb_h)

            host_origin = host.mapToGlobal(QPoint(0, 0))
            host_bottom = host_origin.y() + host.height()
            avail_bottom = avail.y() + avail.height()

            def _x_for(origin_x: int) -> int:
                x = origin_x + (host.width() - width) // 2
                return max(avail.x() + 8, min(x, avail.x() + avail.width() - width - 8))

            x = _x_for(host_origin.x())
            if host_bottom + kb_h + 12 <= avail_bottom:
                y = host_bottom + 8
            else:
                y = avail_bottom - kb_h - 8

            # Keep the focused field visible: nudge the host window up when the
            # keyboard would cover the input (clamped so its top stays on screen).
            target = self._target
            if target is not None:
                try:
                    t_top = target.mapToGlobal(QPoint(0, 0)).y()
                    t_bottom = t_top + max(32, min(target.height(), 80))
                    if t_bottom > y - 8:
                        room = max(0, host_origin.y() - avail.y())
                        shift = min(t_bottom - (y - 8), room)
                        if shift > 0:
                            host.move(host.x(), host.y() - shift)
                            host_origin = host.mapToGlobal(QPoint(0, 0))
                            host_bottom = host_origin.y() + host.height()
                            x = _x_for(host_origin.x())
                            if host_bottom + kb_h + 12 <= avail_bottom:
                                y = host_bottom + 8
                except RuntimeError:
                    pass

            kb.move(x, y)
        except RuntimeError:
            return
        finally:
            self._repositioning = False

    def _clear_pending_tap(self) -> None:
        self._pending_tap_target = None
        self._pending_tap_watched = None

    def hide_keyboard(self) -> None:
        if self._shut_down:
            return
        self._clear_pending_tap()
        was_visible = self.keyboard.isVisible()
        self._detach_keyboard()
        self._target = None
        self.keyboard.set_target(None)
        self._set_keyboard_visible_state(False)
        if was_visible:
            logger.debug("On-screen keyboard hidden")

    def on_touch_mode_changed(self) -> None:
        """React when the Touch Mode setting is switched at runtime."""
        if self._shut_down:
            return
        if not active_touch_mode():
            self.hide_keyboard()
            return
        app = QApplication.instance()
        current = app.focusWidget() if app is not None else None
        if current is not None and not self._is_keyboard_widget(current, self.keyboard):
            target = self._find_text_input(current)
            if target is not None and target.isVisible():
                self.show_keyboard(target)

    def toggle_for_focus(self) -> None:
        """Manual show/hide (used by shortcuts / menu actions if needed)."""
        if self.keyboard.isVisible():
            self.hide_keyboard()
            return
        app = QApplication.instance()
        current = app.focusWidget() if app is not None else None
        if current is not None:
            target = self._find_text_input(current)
            if target is not None and target.isVisible():
                self.show_keyboard(target)
                return
        editor = getattr(self._main_window, "_current_editor", None)
        if callable(editor):
            ed = editor()
            if ed is not None and ed.isVisible():
                ed.setFocus(Qt.FocusReason.OtherFocusReason)
                self.show_keyboard(ed)

    def shutdown(self) -> None:
        if self._shut_down:
            return
        self._shut_down = True
        try:
            self._focus_timer.stop()
            self._clear_pending_tap()
            self._detach_keyboard()
            self._target = None
            self.keyboard.set_target(None)
            self._set_keyboard_visible_state(False)
        except Exception:  # noqa: BLE001
            pass
        app = QApplication.instance()
        if app is not None:
            try:
                app.focusChanged.disconnect(self._on_focus_changed)
            except Exception:  # noqa: BLE001
                pass
            try:
                app.removeEventFilter(self)
            except Exception:  # noqa: BLE001
                pass
        try:
            self.keyboard.close()
            self.keyboard.deleteLater()
        except Exception:  # noqa: BLE001
            pass
