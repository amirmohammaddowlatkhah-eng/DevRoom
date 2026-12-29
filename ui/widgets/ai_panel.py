"""
Modern AI Assistant Panel for DevRoom (dark theme, OpenCode-style layout).

Features:
- Clean chat stream: right-aligned user bubbles, plain assistant text, code cards
- Live, expandable tool timeline for every tool the agent uses (shell, edits,
  searches, time lookups, ...) including outputs, diffs and image previews
- Partial file editing (apply_edit / edit_file_lines) and create_file tools
- Free web search with no API key and time/date tools
- Persistent conversation switcher & history
- Editor/Chat mode and Auto/Manual tools selectors
- Attachment thumbnails, early-stop detection with one-click 'Continue' bar
"""
from __future__ import annotations

import json
import logging
import re
import threading
from pathlib import Path
from typing import Iterable, Optional

from PySide6.QtCore import QRectF, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from agent.compaction import delete_checkpoint as delete_session_checkpoint
from agent.compaction import estimate_prompt_tokens
from agent.loop import AgentLoop, TRUNCATION_MARKER
from ai.token_usage import format_token_count
from app.config import get_config
from app.constants import AIEditorMode, ToolMode, USER_DATA_ROOT
from app.storage import clear_directory
from core.file_ops import create_file
from core.workspace import get_workspace
from memory.json_store import get_json_store
from ui.common.icons import (
    register_refresher,
    set_combo_icon,
    set_icon,
    set_label_icon,
)

logger = logging.getLogger(__name__)

_CODE_FENCE_RE = re.compile(r"```([A-Za-z0-9_+.\-]*)[ \t]*\r?\n(.*?)```", re.DOTALL)

# ── theme tokens ─────────────────────────────────────────────────────────
# Style strings in this module are templates: addresses like ``{bg}`` or
# ``{accent}`` are resolved from the active theme by :func:`_set_style`.
# Every styled widget remembers its template, so :meth:`AIPanel.apply_theme`
# can re-colour the whole panel (including existing bubbles) on theme switch.
BG = "bg"
BG_SOFT = "base"
CARD = "surface"
CARD_HOVER = "surface_hover"
BORDER = "border"
BORDER_SOFT = "border_soft"
TEXT = "text"
MUTED = "muted"
DIM = "dim"
ACCENT = "accent"
SUCCESS = "success"
WARN = "warn"
DANGER = "danger"
PURPLE = "purple"
TEAL = "teal"

_STYLE_PROP = "devroomThemeQss"
_STYLE_TOKEN_RE = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


def _palette() -> dict[str, str]:
    """Colours for the active theme plus AI-panel derived tokens."""
    from ui.theme_manager import active_colors, contrast_text, is_light_theme, mix_hex

    c = active_colors()
    toward = "#000000" if is_light_theme() else "#ffffff"
    c.setdefault("on_accent", contrast_text(c["accent"]))
    c["on_warn"] = contrast_text(c["warn"])
    c["warn_hover"] = mix_hex(c["warn"], toward, 0.18)
    c["user_bubble_bg"] = mix_hex(c["base"], c["accent"], 0.16)
    c["user_bubble_border"] = mix_hex(c["border"], c["accent"], 0.25)
    c["system_bubble_bg"] = mix_hex(c["base"], c["danger"], 0.16)
    c["system_fg"] = mix_hex(c["text"], c["danger"], 0.35)
    c["continue_bg"] = mix_hex(c["base"], c["warn"], 0.14)
    c["danger_tint"] = mix_hex(c["base"], c["danger"], 0.22)
    c["accent_tint"] = mix_hex(c["base"], c["accent"], 0.18)
    c["warn_tint"] = mix_hex(c["base"], c["warn"], 0.18)
    c["meter_track"] = mix_hex(c["base"], c["border"], 0.35)
    return c


def _fill_style(template: str) -> str:
    pal = _palette()
    return _STYLE_TOKEN_RE.sub(lambda m: pal.get(m.group(1), m.group(0)), template)


def _set_style(widget: QWidget, template: str) -> None:
    """Apply a themed QSS template and remember it for live theme switches."""
    widget.setProperty(_STYLE_PROP, template)
    widget.setStyleSheet(_fill_style(template))


def _refresh_widget_tree(root: QWidget) -> None:
    """Re-resolve every stored style template in *root*'s widget tree."""
    widgets = [root, *root.findChildren(QWidget)]
    for widget in widgets:
        template = widget.property(_STYLE_PROP)
        if isinstance(template, str) and template:
            widget.setStyleSheet(_fill_style(template))

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".ico", ".tiff"}

_LANG_EXT_MAP = {
    "python": ".py",
    "py": ".py",
    "javascript": ".js",
    "js": ".js",
    "typescript": ".ts",
    "ts": ".ts",
    "html": ".html",
    "css": ".css",
    "json": ".json",
    "bash": ".sh",
    "sh": ".sh",
    "sql": ".sql",
    "markdown": ".md",
    "md": ".md",
    "c": ".c",
    "cpp": ".cpp",
    "c++": ".cpp",
    "java": ".java",
    "csharp": ".cs",
    "cs": ".cs",
    "go": ".go",
    "rust": ".rs",
    "rs": ".rs",
    "php": ".php",
    "ruby": ".rb",
    "rb": ".rb",
    "yaml": ".yaml",
    "yml": ".yml",
    "xml": ".xml",
    "powershell": ".ps1",
    "ps1": ".ps1",
    "bat": ".bat",
    "cmd": ".bat",
    "text": ".txt",
    "txt": ".txt",
}


# ── small helpers ────────────────────────────────────────────────────────
def _clip(value, limit: int = 4000) -> str:
    text = "" if value is None else str(value)
    if len(text) <= limit:
        return text
    return text[: limit - 24] + "\n… [truncated]"


def _is_image_path(path: str) -> bool:
    try:
        p = Path(str(path))
        return p.suffix.lower() in IMAGE_EXTS and p.is_file()
    except OSError:
        return False


def _trim_object(obj, limit: int = 4000):
    """Recursively cap long strings so conversation JSON stays small."""
    if isinstance(obj, str):
        return _clip(obj, limit)
    if isinstance(obj, dict):
        return {str(k): _trim_object(v, limit) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_trim_object(v, limit) for v in obj]
    return obj


def _tool_icon(name: str) -> tuple[str, str]:
    mapping = {
        "run_command": ("terminal", "accent"),
        "create_file": ("file-plus", "success"),
        "apply_edit": ("edit", "warn"),
        "edit_file_lines": ("edit", "warn"),
        "read_file": ("file-text", "accent"),
        "read_file_lines": ("file-text", "accent"),
        "list_dir": ("folder", "accent"),
        "make_dir": ("folder-plus", "accent"),
        "copy_path": ("copy", "accent"),
        "delete_file": ("trash", "danger"),
        "move_path": ("move", "accent"),
        "get_file_info": ("info", "accent"),
        "diff_files": ("git-compare", "accent"),
        "replace_in_files": ("replace", "warn"),
        "find_files": ("file-search", "accent"),
        "search_code": ("search", "accent"),
        "get_project_tree": ("folder", "accent"),
        "analyze_project": ("chart-bar", "accent"),
        "get_environment_info": ("monitor", "accent"),
        "web_search": ("search", "teal"),
        "web_fetch": ("globe", "teal"),
        "get_current_time": ("clock", "purple"),
        "calculate_time": ("calculator", "purple"),
        "analyze_code": ("file-search", "accent"),
        "list_symbols": ("list", "accent"),
        "find_symbol": ("function", "accent"),
        "check_syntax": ("shield-check", "accent"),
        "debug_run": ("play", "success"),
        "run_tests": ("test-tube", "success"),
        "git_status": ("git-branch", "accent"),
        "git_diff": ("git-compare", "accent"),
        "git_log": ("git-commit", "accent"),
        "git_show": ("git", "accent"),
        "remember": ("brain", "purple"),
        "recall": ("brain", "purple"),
    }
    return mapping.get(name, ("wrench", "muted"))


def _extract_images(result, args) -> list[str]:
    found: list[str] = []

    def add(value):
        if isinstance(value, str):
            if _is_image_path(value) and value not in found:
                found.append(value)
        elif isinstance(value, (list, tuple)):
            for item in value:
                add(item)
        elif isinstance(value, dict):
            for key in ("path", "image", "file", "url"):
                if key in value:
                    add(value[key])

    for source in (result, args):
        if isinstance(source, dict):
            for key in ("images", "image_paths", "image", "screenshot", "screenshots"):
                if key in source:
                    add(source[key])
            path_val = source.get("path")
            if isinstance(path_val, str) and _is_image_path(path_val):
                add(path_val)
    return found


class _ImageStrip(QWidget):
    """Horizontal strip of image thumbnails (attachments / tool images)."""

    def __init__(self, paths: Iterable[str], height: int = 72, parent=None) -> None:
        super().__init__(parent)
        self.setStyleSheet("background: transparent;")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        shown = 0
        for path in paths:
            try:
                pix = QPixmap(str(path))
            except Exception:  # noqa: BLE001
                continue
            if pix.isNull():
                continue
            scaled = pix.scaledToHeight(height, Qt.TransformationMode.SmoothTransformation)
            if scaled.width() > 220:
                scaled = pix.scaled(
                    220, height,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            lbl = QLabel()
            lbl.setPixmap(scaled)
            lbl.setFixedSize(scaled.size())
            lbl.setToolTip(str(path))
            _set_style(
                lbl,
                "border: 1px solid {border}; border-radius: 6px; background-color: {bg};",
            )
            layout.addWidget(lbl)
            shown += 1
        if shown == 0:
            self.hide()
        layout.addStretch(1)


# ── agent worker ─────────────────────────────────────────────────────────
class _AgentWorker(QThread):
    """Runs AgentLoop in a background thread; streams UI signals back."""

    status_updated = Signal(str)
    response_ready = Signal(str)
    failed = Signal(str)
    confirm_requested = Signal(str, str)
    shell_approval_requested = Signal(object)
    cmd_status_changed = Signal(bool, str)
    tool_event = Signal(object)
    context_reset = Signal(object)
    usage_updated = Signal(object)

    def __init__(
        self,
        client,
        user_message: str,
        history: list[dict],
        checkpoint: str = "",
        session_id: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._user_message = user_message
        self._history = list(history)
        self._checkpoint = checkpoint or ""
        self._session_id = session_id or "default"
        self._cancelled = False

        self._confirm_event = threading.Event()
        self._confirm_result = False
        self._shell_event = threading.Event()
        self._shell_choice = "deny"

    def cancel(self) -> None:
        self._cancelled = True
        self._confirm_result = False
        self._confirm_event.set()
        # Unblock a pending shell approval prompt as a denial.
        self._shell_choice = "deny"
        self._shell_event.set()

    def provide_confirmation(self, allowed: bool) -> None:
        self._confirm_result = allowed
        self._confirm_event.set()

    def provide_shell_approval(self, choice: str) -> None:
        """Receive Allow once / Allow always / Deny from the UI thread."""
        self._shell_choice = str(choice or "deny")
        self._shell_event.set()

    def _confirm_callback(self, tool_name: str, args: dict) -> bool:
        if self._cancelled:
            return False
        self._confirm_event.clear()
        self.confirm_requested.emit(tool_name, json.dumps(args, indent=2, ensure_ascii=False))
        self._confirm_event.wait()
        return self._confirm_result

    def _shell_approval_callback(self, request: dict) -> str:
        if self._cancelled:
            return "deny"
        self._shell_choice = "deny"
        self._shell_event.clear()
        self.shell_approval_requested.emit(request)
        self._shell_event.wait()
        return self._shell_choice

    def run(self) -> None:
        try:
            loop = AgentLoop(
                client=self._client,
                shell_approval=self._shell_approval_callback,
                on_status=self.status_updated.emit,
                is_cancelled=lambda: self._cancelled,
                on_cmd_status=self.cmd_status_changed.emit,
                on_tool_event=self.tool_event.emit,
                on_context_reset=self.context_reset.emit,
                on_usage=self.usage_updated.emit,
                session_id=self._session_id,
            )
            reply = loop.run(
                self._user_message,
                history=self._history,
                checkpoint=self._checkpoint,
            )
            self.response_ready.emit(reply)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Agent execution failed")
            self.failed.emit(str(exc))


# ── code card ────────────────────────────────────────────────────────────
class CodeBlockCard(QFrame):
    """Styled code container with header, Copy button, and Create File button."""

    file_created = Signal(str)

    def __init__(self, language: str, code: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._lang = (language or "python").strip().lower()
        self._code = code.strip("\r\n")
        self._build_ui()

    def _build_ui(self) -> None:
        _set_style(
            self,
            "CodeBlockCard { background-color: {base}; border: 1px solid {border}; "
            "border-radius: 10px; }",
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QFrame()
        _set_style(
            header,
            "background-color: {surface}; border-top-left-radius: 10px; "
            "border-top-right-radius: 10px; border-bottom: 1px solid {border_soft};",
        )
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(10, 5, 8, 5)
        h_layout.setSpacing(6)

        lang_lbl = QLabel(self._lang.upper() if self._lang else "CODE")
        _set_style(
            lang_lbl,
            "color: {muted}; font-weight: 600; font-size: 10px; "
            "letter-spacing: 0.5px; background: transparent;",
        )
        h_layout.addWidget(lang_lbl)
        h_layout.addStretch()

        self.copy_btn = QPushButton("Copy")
        self.copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_icon(self.copy_btn, "copy", "muted", 12)
        _set_style(
            self.copy_btn,
            "QPushButton { background-color: transparent; color: {muted}; font-size: 11px; "
            "padding: 3px 8px; border-radius: 5px; border: 1px solid transparent; }"
            "QPushButton:hover { background-color: {surface_hover}; color: {text}; }",
        )
        self.copy_btn.clicked.connect(self._on_copy)
        h_layout.addWidget(self.copy_btn)

        self.create_btn = QPushButton("Create File")
        self.create_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_icon(self.create_btn, "file-plus", "on-accent", 12)
        _set_style(
            self.create_btn,
            "QPushButton { background-color: {accent}; color: {on_accent}; font-weight: 600; "
            "font-size: 11px; padding: 3px 9px; border-radius: 5px; border: none; }"
            "QPushButton:hover { background-color: {accent_hover}; }",
        )
        self.create_btn.clicked.connect(self._on_create_file)
        h_layout.addWidget(self.create_btn)

        layout.addWidget(header)

        code_view = QPlainTextEdit()
        code_view.setReadOnly(True)
        code_view.setPlainText(self._code)
        code_view.setFont(QFont("Cascadia Code", 10))
        code_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        _set_style(
            code_view,
            "QPlainTextEdit { background-color: {base}; color: {text}; border: none; "
            "border-bottom-left-radius: 10px; border-bottom-right-radius: 10px; "
            "padding: 8px 10px; selection-background-color: {selection_bg}; }",
        )
        line_count = max(2, min(22, len(self._code.splitlines()) + 1))
        line_h = code_view.fontMetrics().height()
        code_view.setFixedHeight(line_count * line_h + 20)
        layout.addWidget(code_view)

    def _on_copy(self) -> None:
        cb = QApplication.clipboard()
        if cb:
            cb.setText(self._code)
        self.copy_btn.setText("Copied")
        QTimer.singleShot(1500, lambda: self.copy_btn.setText("Copy"))

    def _on_create_file(self) -> None:
        ws = get_workspace()
        base_dir = ws.root if (ws.is_open and ws.root) else USER_DATA_ROOT
        default_ext = _LANG_EXT_MAP.get(self._lang, ".py")
        default_name = f"generated_script{default_ext}"

        name, ok = QInputDialog.getText(
            self,
            "Create File in Workspace",
            f"File name (in {base_dir}):",
            text=default_name,
        )
        if not ok or not name.strip():
            return

        target = Path(base_dir) / name.strip()
        try:
            overwrite = False
            if target.exists():
                ans = QMessageBox.question(
                    self,
                    "File Exists",
                    f"'{target.name}' already exists. Overwrite it?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if ans != QMessageBox.StandardButton.Yes:
                    return
                overwrite = True

            create_file(target, self._code + "\n", overwrite=overwrite)
            self.file_created.emit(str(target))
            self.create_btn.setText("Created")
            QTimer.singleShot(1800, lambda: self.create_btn.setText("Create File"))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Create File Failed", str(exc))


# ── theme refresh hook ───────────────────────────────────────────────────
def _refresh_ai_theme(panel: "AIPanel") -> None:
    """Theme-refresh callback (module level keeps the icon registry weak)."""
    panel.apply_theme()


# ── tool timeline ────────────────────────────────────────────────────────
class _ToolRow(QWidget):
    """One expandable tool call row inside the timeline."""

    def __init__(self, event: dict, parent=None) -> None:
        super().__init__(parent)
        self._event = dict(event or {})
        self._expanded = False
        self._user_toggled = False
        self._detail_built = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        self.header_btn = QPushButton()
        self.header_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.header_btn.setCheckable(True)
        self.header_btn.setMinimumWidth(0)
        self.header_btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        _set_style(
            self.header_btn,
            "QPushButton { background: transparent; color: {muted}; font-size: 12px; "
            "text-align: left; padding: 4px 6px; border: none; border-radius: 6px; }"
            "QPushButton:hover { background-color: {surface}; color: {text}; }",
        )
        self.header_btn.clicked.connect(self._on_header_clicked)
        layout.addWidget(self.header_btn)

        self.detail = QFrame()
        self.detail.setStyleSheet("background: transparent; border: none;")
        self.detail_layout = QVBoxLayout(self.detail)
        self.detail_layout.setContentsMargins(26, 2, 6, 8)
        self.detail_layout.setSpacing(6)
        self.detail.hide()
        layout.addWidget(self.detail)

        self._refresh_header()

    # -- public ---------------------------------------------------------
    @property
    def tool_event(self) -> dict:
        return self._event

    def update_event(self, event: dict) -> None:
        self._event = dict(event or {})
        self._refresh_header()
        if self._event.get("phase") == "end":
            self._build_detail()
            if not self._user_toggled and not self._expanded:
                self._set_expanded(self._auto_expand())
            else:
                self.detail.updateGeometry()
                self.updateGeometry()
                if self.layout() is not None:
                    self.layout().activate()

    # -- presentation ---------------------------------------------------
    def _title(self) -> str:
        ev = self._event
        name = ev.get("name") or "tool"
        args = ev.get("args") or {}
        result = ev.get("result") or {}
        phase = ev.get("phase", "end")

        def one(value, limit=64) -> str:
            flat = " ".join(str(value or "").split())
            return flat if len(flat) <= limit else flat[: limit - 1] + "…"

        if name == "run_command":
            return f"Shell  {one(args.get('command', ''))}"
        if name in ("apply_edit", "edit_file_lines", "create_file", "read_file",
                    "read_file_lines", "delete_file", "make_dir", "get_file_info",
                    "list_dir", "list_symbols", "analyze_code", "debug_run", "check_syntax"):
            verb = {
                "apply_edit": "Edit",
                "edit_file_lines": "Edit",
                "create_file": "Create",
                "read_file": "Read",
                "read_file_lines": "Read",
                "delete_file": "Delete",
                "make_dir": "Mkdir",
                "get_file_info": "Info",
                "list_dir": "List",
                "list_symbols": "Symbols",
                "analyze_code": "Analyze",
                "debug_run": "Run",
                "check_syntax": "Syntax",
            }[name]
            raw_path = str(args.get("path", ""))
            shown = Path(raw_path).name if raw_path else ""
            if raw_path and shown:
                parent_name = Path(raw_path).parent.name
                if parent_name:
                    shown = f"{parent_name}/{shown}"
            return f"{verb}  {one(shown or raw_path or '(project root)', 56)}"
        if name in ("move_path", "copy_path"):
            verb = "Move" if name == "move_path" else "Copy"
            return f"{verb}  {one(args.get('src', ''), 40)} → {one(args.get('dst', ''), 40)}"
        if name == "diff_files":
            return f"Diff  {one(args.get('path_a', ''), 36)} ↔ {one(args.get('path_b', ''), 36)}"
        if name == "replace_in_files":
            return f"Replace  {one(args.get('pattern', ''), 40)} in {one(args.get('glob', '*'), 24)}"
        if name == "find_files":
            return f"Find files  {one(args.get('pattern', '*'), 44)}"
        if name == "search_code":
            return f"Search code  {one(args.get('query', ''), 44)}"
        if name == "run_tests":
            return f"Tests  {one(args.get('target', '') or 'project', 44)}"
        if name in ("web_search",):
            return f"Search  {one(args.get('query', ''))}"
        if name == "web_fetch":
            return f"Fetch  {one(args.get('url', ''))}"
        if name == "get_current_time":
            return f"Time  {one(args.get('timezone_name', 'local'), 36)}"
        if name == "calculate_time":
            return f"Time  {one(args.get('operation', 'calc'), 24)}"
        if name in ("remember", "recall"):
            return f"Memory  {one(args.get('key', ''), 48)}"
        if name == "unknown":
            return f"Tool  {one(ev.get('raw_name', ''), 48)}"
        if phase == "start":
            return f"{name}  running…"
        if isinstance(result, dict) and result.get("error"):
            return f"{name}  {one(result.get('error'), 52)}"
        return f"{name.replace('_', ' ').title()}"

    def _refresh_header(self) -> None:
        ev = self._event
        name = ev.get("name") or "tool"
        icon_name, icon_color = _tool_icon(name)
        phase = ev.get("phase", "end")
        if phase == "start":
            icon_name, icon_color = "loader", "accent"
            suffix = "  · running…"
        else:
            ok = bool(ev.get("ok", True))
            if not ok:
                icon_name, icon_color = "alert-circle", "danger"
            else:
                icon_name, icon_color = ("check-circle", "success")
            duration = ev.get("duration_ms")
            suffix = f"  · {duration / 1000:.2f}s" if isinstance(duration, (int, float)) and duration >= 1000 else ""
        arrow = "▾" if self._expanded else "▸"
        self.header_btn.setText(f" {self._title()}{suffix}   {arrow}")
        self.header_btn.setToolTip(f"{self._title()}{suffix}")
        set_icon(self.header_btn, icon_name, icon_color, 13)
        self.header_btn.setChecked(self._expanded)

    def _on_header_clicked(self) -> None:
        self._user_toggled = True
        self._set_expanded(not self._expanded)

    def _set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        if self._expanded and not self._detail_built:
            self._build_detail()
        self.detail.setVisible(self._expanded)
        if self._expanded:
            self.detail.adjustSize()
        self._refresh_header()
        self.detail.updateGeometry()
        self.updateGeometry()
        if self.layout() is not None:
            self.layout().activate()

    def _auto_expand(self) -> bool:
        ev = self._event
        name = ev.get("name")
        if name in ("run_command", "apply_edit", "edit_file_lines", "web_search"):
            return True
        if ev.get("ok") is False:
            return True
        return False

    # -- detail ---------------------------------------------------------
    def _clear_detail(self) -> None:
        while self.detail_layout.count():
            item = self.detail_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _add_label(self, text: str, color: str = TEXT, mono: bool = True,
                   parent_layout: Optional[QVBoxLayout] = None, bg: str = "transparent") -> QLabel:
        lbl = QLabel(_clip(text, 6000))
        lbl.setTextFormat(Qt.TextFormat.PlainText)
        lbl.setWordWrap(True)
        lbl.setMinimumWidth(0)
        # Inside an expanding box/column, allow the label to shrink so long paths
        # and URLs wrap instead of forcing the whole panel wider.
        lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        family = '"Cascadia Code", "Consolas", monospace' if mono else '"Segoe UI", sans-serif'
        _set_style(
            lbl,
            f"font-family: {family}; font-size: 12px; color: {{{color}}}; "
            f"background-color: {bg}; border: none;",
        )
        (parent_layout or self.detail_layout).addWidget(lbl)
        return lbl

    def _add_box(self) -> QVBoxLayout:
        frame = QFrame()
        _set_style(
            frame,
            "QFrame { background-color: {bg}; border: 1px solid {border_soft}; "
            "border-radius: 8px; }",
        )
        box = QVBoxLayout(frame)
        box.setContentsMargins(9, 7, 9, 7)
        box.setSpacing(4)
        self.detail_layout.addWidget(frame)
        return box

    def _add_images(self, result, args) -> None:
        images = _extract_images(result, args)
        if images:
            strip = _ImageStrip(images, height=84)
            self.detail_layout.addWidget(strip)

    def _build_detail(self) -> None:
        self._detail_built = True
        self._clear_detail()
        ev = self._event
        name = ev.get("name") or "tool"
        args = ev.get("args") or {}
        result = ev.get("result") if isinstance(ev.get("result"), dict) else {}
        phase = ev.get("phase", "end")

        if phase != "end":
            self._add_label("Running…", MUTED)
            return

        ok = bool(ev.get("ok", True))
        error = result.get("error") if isinstance(result, dict) else None

        if name == "run_command":
            box = self._add_box()
            command = str(args.get("command", ""))
            self._add_label(f"$ {command}", TEXT, parent_layout=box)
            stdout = str(result.get("stdout") or "")
            stderr = str(result.get("stderr") or "")
            if stdout.strip():
                self._add_label(stdout.rstrip(), TEXT, parent_layout=box)
            if stderr.strip():
                self._add_label(stderr.rstrip(), DANGER, parent_layout=box)
            if error:
                self._add_label(str(error), DANGER, parent_layout=box)
            code = result.get("exit_code")
            if code is not None:
                color = SUCCESS if code == 0 else DANGER
                self._add_label(f"Exit {code}", color, parent_layout=box)

        elif name in ("apply_edit", "edit_file_lines"):
            box = self._add_box()
            if ok:
                self._add_label(str(result.get("message") or "Edited"), SUCCESS, parent_layout=box)
            old = str(result.get("old") or "")
            new = str(result.get("new") or "")
            if old:
                self._add_label("- " + old.replace("\n", "\n- "), DANGER, parent_layout=box)
            if new:
                self._add_label("+ " + new.replace("\n", "\n+ "), SUCCESS, parent_layout=box)
            if error:
                self._add_label(str(error), DANGER, parent_layout=box)

        elif name == "create_file":
            box = self._add_box()
            if ok:
                self._add_label(str(result.get("message") or "Created"), SUCCESS, parent_layout=box)
            content = str(result.get("content") or args.get("content") or "")
            if content:
                self._add_label(content, TEXT, parent_layout=box)
            if error:
                self._add_label(str(error), DANGER, parent_layout=box)

        elif name == "read_file":
            box = self._add_box()
            if ok:
                self._add_label(str(result.get("path") or args.get("path") or ""), MUTED, parent_layout=box)
                self._add_label(str(result.get("content") or ""), TEXT, parent_layout=box)
            else:
                self._add_label(str(error or "Failed"), DANGER, parent_layout=box)

        elif name == "web_search":
            box = self._add_box()
            if ok:
                engine = result.get("engine")
                if engine:
                    self._add_label(f"engine: {engine}  ·  query: {result.get('query', '')}", MUTED, parent_layout=box)
                for i, item in enumerate(result.get("results") or [], 1):
                    self._add_label(
                        f"{i}. {item.get('title', '')}\n   {item.get('href', '')}\n   {item.get('body', '')}",
                        TEXT,
                        parent_layout=box,
                    )
            else:
                self._add_label(str(error or "Search failed"), DANGER, parent_layout=box)

        elif name == "web_fetch":
            box = self._add_box()
            if ok:
                if result.get("title"):
                    self._add_label(str(result["title"]), MUTED, parent_layout=box)
                self._add_label(str(result.get("text") or ""), TEXT, parent_layout=box)
            else:
                self._add_label(str(error or "Fetch failed"), DANGER, parent_layout=box)

        elif name in ("get_current_time", "calculate_time") or name in ("remember", "recall"):
            box = self._add_box()
            if not ok and error:
                self._add_label(str(error), DANGER, parent_layout=box)
            else:
                if name == "get_current_time" and result.get("formatted"):
                    self._add_label(f"{result['formatted']}  ({result.get('timezone', '')}, UTC{result.get('utc_offset', '')})",
                                    PURPLE, parent_layout=box)
                elif name == "calculate_time" and result.get("ok"):
                    self._add_label(json.dumps(result, indent=2, ensure_ascii=False), PURPLE, parent_layout=box)
                else:
                    self._add_label(json.dumps(result, indent=2, ensure_ascii=False), TEXT, parent_layout=box)

        else:
            box = self._add_box()
            payload = result if result else {"args": args}
            if not ok and error:
                self._add_label(str(error), DANGER, parent_layout=box)
            self._add_label(json.dumps(payload, indent=2, ensure_ascii=False, default=str), TEXT, parent_layout=box)

        if not ok and error and name not in ("run_command", "apply_edit", "edit_file_lines",
                                              "create_file", "read_file", "web_search",
                                              "web_fetch", "get_current_time", "calculate_time"):
            self._add_label(str(error), DANGER)

        self._add_images(result, args)


class ToolTimelineWidget(QWidget):
    """OpenCode-style tool activity block: summary line + expandable tool rows."""

    def __init__(self, events: Optional[list[dict]] = None, parent=None) -> None:
        super().__init__(parent)
        self.setStyleSheet("background: transparent;")
        self._rows: dict[str, _ToolRow] = {}
        self._row_order: list[_ToolRow] = []
        self._expanded = True

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(3)

        self.summary_btn = QPushButton("Tools")
        self.summary_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.summary_btn.setCheckable(True)
        self.summary_btn.setChecked(True)
        self.summary_btn.setMinimumWidth(0)
        self.summary_btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        _set_style(
            self.summary_btn,
            "QPushButton { background: transparent; color: {muted}; font-size: 12px; "
            "text-align: left; padding: 4px 6px; border: none; border-radius: 6px; }"
            "QPushButton:hover { background-color: {surface}; color: {text}; }",
        )
        self.summary_btn.clicked.connect(self._toggle_body)
        layout.addWidget(self.summary_btn)

        self.body = QWidget()
        self.body.setStyleSheet("background: transparent;")
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(16, 0, 0, 0)
        self.body_layout.setSpacing(1)
        layout.addWidget(self.body)

        for ev in events or []:
            self.add_event(ev)
        self._update_summary()

    def add_event(self, event: dict) -> None:
        if not isinstance(event, dict):
            return
        phase = event.get("phase", "end")
        call_id = str(event.get("id") or "")
        key = call_id or f"anon_{len(self._row_order)}"
        row = self._rows.get(key) if call_id else None

        if row is not None and phase == "end":
            row.update_event(event)
        elif row is not None and phase == "start":
            row.update_event(event)
        else:
            row = _ToolRow(event)
            if call_id:
                self._rows[key] = row
            self._row_order.append(row)
            self.body_layout.addWidget(row)
            if phase == "end":
                row.update_event(event)

        self._update_summary()
        self.body.setVisible(self._expanded)
        self.body.updateGeometry()
        self.updateGeometry()
        if self.layout() is not None:
            self.layout().activate()
        parent = self.parentWidget()
        if parent is not None:
            if parent.layout() is not None:
                parent.layout().activate()
            parent.updateGeometry()

    def _toggle_body(self) -> None:
        self._expanded = not self._expanded
        self.body.setVisible(self._expanded)
        self._update_summary()

    def _update_summary(self) -> None:
        events = [row.tool_event for row in self._row_order]
        ends = [e for e in events if e.get("phase", "end") == "end"]
        running = len(events) - len(ends)

        edited: list[str] = []
        created: list[str] = []
        commands = searches = reads = fetches = 0
        misc: list[str] = []
        for ev in ends:
            name = ev.get("name")
            args = ev.get("args") or {}
            if name in ("apply_edit", "edit_file_lines"):
                base = Path(str(args.get("path", ""))).name or "file"
                if base not in edited:
                    edited.append(base)
            elif name == "create_file":
                base = Path(str(args.get("path", ""))).name or "file"
                if base not in created:
                    created.append(base)
            elif name == "run_command":
                commands += 1
            elif name == "web_search":
                searches += 1
            elif name == "read_file":
                reads += 1
            elif name == "replace_in_files":
                glob_label = str(args.get("glob", "") or "files")
                if glob_label not in edited:
                    edited.append(glob_label)
            elif name == "find_files":
                if "Find files" not in misc:
                    misc.append("Find files")
            elif name == "search_code":
                if "Searched code" not in misc:
                    misc.append("Searched code")
            elif name == "read_file_lines":
                reads += 1
            elif name == "run_tests":
                if "Ran tests" not in misc:
                    misc.append("Ran tests")
            elif name == "web_fetch":
                fetches += 1
            elif name in ("get_current_time", "calculate_time"):
                if "Checked time" not in misc:
                    misc.append("Checked time")
            elif name == "remember":
                pass
            else:
                label = str(name or "tool").replace("_", " ").capitalize()
                if label not in misc:
                    misc.append(label)

        parts: list[str] = []
        if edited:
            names = ", ".join(edited[:3]) + ("…" if len(edited) > 3 else "")
            parts.append(f"Edited {names}")
        if created:
            names = ", ".join(created[:3]) + ("…" if len(created) > 3 else "")
            parts.append(f"Created {names}")
        if commands:
            parts.append(f"Ran {commands} command{'s' if commands != 1 else ''}")
        if searches:
            parts.append(f"Searched {searches} quer{'ies' if searches != 1 else 'y'}")
        if reads:
            parts.append(f"Read {reads} file{'s' if reads != 1 else ''}")
        if fetches:
            parts.append(f"Fetched {fetches} page{'s' if fetches != 1 else ''}")
        parts.extend(misc)
        if running:
            parts.append(f"{running} running")
        if not parts:
            parts.append("Tools")
        arrow = "▾" if self._expanded else "▸"
        self.summary_btn.setText(f"  {' · '.join(parts)}   {arrow}")
        # Use a distinct icon colour for failures.
        failed = any(e.get("ok") is False for e in ends)
        set_icon(self.summary_btn, "alert-circle" if failed else "wrench",
                  "danger" if failed else "muted", 13)


# ── chat bubbles ─────────────────────────────────────────────────────────
class ChatBubbleWidget(QWidget):
    """Chat message renderer: user bubble on right, plain assistant stream."""

    open_created_file = Signal(str)

    def __init__(
        self,
        role: str,
        text: str,
        attachments: Optional[list[str]] = None,
        tools: Optional[list[dict]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._role = role
        self._text = text
        self._attachments = attachments or []
        self._tools = tools or []
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 3, 0, 3)
        outer.setSpacing(0)

        is_user = self._role == "user"
        is_system = self._role == "system"

        bubble = QFrame()
        bubble.setObjectName("bubble")
        if is_user:
            bubble.setMaximumWidth(600)
            bubble.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Minimum)
            _set_style(
                bubble,
                "QFrame#bubble { background-color: {user_bubble_bg}; "
                "border: 1px solid {user_bubble_border}; border-radius: 14px; }",
            )
            outer.addStretch(1)
            outer.addWidget(bubble)
        elif is_system:
            _set_style(
                bubble,
                "QFrame#bubble { background-color: {system_bubble_bg}; "
                "border: 1px solid {danger}; border-radius: 10px; }",
            )
            outer.addWidget(bubble, stretch=1)
        else:
            bubble.setStyleSheet("QFrame#bubble { background: transparent; border: none; }")
            outer.addWidget(bubble, stretch=1)

        b_layout = QVBoxLayout(bubble)
        if is_user:
            b_layout.setContentsMargins(12, 8, 12, 9)
            b_layout.setSpacing(6)
        elif is_system:
            b_layout.setContentsMargins(12, 8, 12, 8)
            b_layout.setSpacing(6)
        else:
            b_layout.setContentsMargins(0, 0, 0, 0)
            b_layout.setSpacing(7)

        if self._attachments:
            self._add_attachments(b_layout)

        if is_system:
            lbl = self._make_prose_label(self._text, color="system_fg", allow_shrink=True)
            b_layout.addWidget(lbl)
            return

        if not is_user and self._tools:
            timeline = ToolTimelineWidget(self._tools)
            b_layout.addWidget(timeline)

        if self._text:
            self._render_segments(b_layout, self._text, allow_shrink=not is_user)

    def _add_attachments(self, layout: QVBoxLayout) -> None:
        images = [p for p in self._attachments if _is_image_path(p)]
        files = [p for p in self._attachments if p not in images]
        if images:
            layout.addWidget(_ImageStrip(images, height=84))
        for path in files:
            lbl = QLabel(Path(path).name)
            lbl.setWordWrap(True)
            _set_style(
                lbl,
                "font-size: 11px; color: {warn}; background-color: {base}; "
                "border-radius: 5px; padding: 3px 8px;",
            )
            layout.addWidget(lbl, alignment=Qt.AlignmentFlag.AlignLeft)

    def _render_segments(self, layout: QVBoxLayout, text: str, allow_shrink: bool = True) -> None:
        pos = 0
        found = False
        for match in _CODE_FENCE_RE.finditer(text):
            found = True
            before = text[pos:match.start()].strip()
            if before:
                layout.addWidget(self._make_prose_label(before, allow_shrink=allow_shrink))

            lang = match.group(1) or "python"
            code = match.group(2)
            card = CodeBlockCard(lang, code)
            card.file_created.connect(self.open_created_file.emit)
            layout.addWidget(card)
            pos = match.end()

        tail = text[pos:].strip() if found else text.strip()
        if tail:
            layout.addWidget(self._make_prose_label(tail, allow_shrink=allow_shrink))

    def _make_prose_label(self, content: str, color: str = TEXT,
                          allow_shrink: bool = False) -> QLabel:
        lbl = QLabel(content)
        lbl.setTextFormat(Qt.TextFormat.PlainText)
        lbl.setWordWrap(True)
        lbl.setMinimumWidth(0)
        if allow_shrink:
            lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        _set_style(
            lbl,
            f"background: transparent; color: {{{color}}}; font-size: 13px;",
        )
        return lbl


# ── context token meter ──────────────────────────────────────────────────
class _TokenUsageBar(QWidget):
    """Slim rounded progress track painted with the active theme palette."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._percent = 0.0
        self._tone = ACCENT
        self.setFixedHeight(7)
        self.setMinimumWidth(40)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def percent(self) -> float:
        return self._percent

    def tone(self) -> str:
        return self._tone

    def set_usage(self, percent: float, tone: str = ACCENT) -> None:
        self._percent = max(0.0, min(100.0, float(percent or 0.0)))
        self._tone = tone
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        pal = _palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.0, 0.0, -0.5, -0.5)
        radius = rect.height() / 2.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(pal.get("meter_track", pal.get(BORDER_SOFT, "#333333"))))
        painter.drawRoundedRect(rect, radius, radius)

        fraction = self._percent / 100.0
        if fraction > 0.0:
            width = max(rect.height(), rect.width() * fraction)
            fill = QRectF(rect.x(), rect.y(), min(width, rect.width()), rect.height())
            gradient = QLinearGradient(fill.topLeft(), fill.topRight())
            gradient.setColorAt(0.0, QColor(pal.get(ACCENT, "#4c8bf5")))
            gradient.setColorAt(1.0, QColor(pal.get(self._tone, pal.get(ACCENT, "#4c8bf5"))))
            painter.setBrush(gradient)
            painter.drawRoundedRect(fill, radius, radius)
        painter.end()


# ── main AI panel ────────────────────────────────────────────────────────
class AIPanel(QWidget):
    """Modern fused AI assistant panel with tool timeline, code cards and Continue."""

    file_open_requested = Signal(str)
    ai_share_toggled = Signal(bool)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._config = get_config()
        self._store = get_json_store()
        self._client = None
        self._worker: Optional[_AgentWorker] = None
        self._model_active = False
        self._model_name = ""
        self._messages: list[dict] = []
        self._attached_files: list[str] = []
        self._conv_id: str = self._store.create_conversation("New Chat")
        self._live_tools_widget: Optional[ToolTimelineWidget] = None
        self._live_tool_events: list[dict] = []
        # Hidden per-conversation continuation state (never rendered).
        self._context_checkpoint: str = ""
        self._context_base_index: int = 0
        self._pending_checkpoint: str = ""
        self._compacting_row: Optional[QLabel] = None
        self._token_usage: dict = {}
        self._build_ui()
        register_refresher(self, _refresh_ai_theme)
        self._reload_history_combo()

    def apply_theme(self) -> None:
        """Re-colour the panel chrome and every visible bubble for the active theme."""
        _refresh_widget_tree(self)
        if hasattr(self, "token_usage_bar"):
            self.token_usage_bar.update()
        self.update()

    # ── UI construction ──────────────────────────────────────────────────
    def _build_ui(self) -> None:
        _set_style(self, "AIPanel { background-color: {bg}; }")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Header: title + model pill
        header = QWidget()
        _set_style(header, "background-color: {bg};")
        head_layout = QHBoxLayout(header)
        head_layout.setContentsMargins(12, 9, 10, 3)
        head_layout.setSpacing(7)

        title_icon = QLabel()
        set_label_icon(title_icon, "sparkles", "accent", 16)
        head_layout.addWidget(title_icon)
        title = QLabel("DevRoom AI")
        _set_style(
            title,
            "font-weight: 700; font-size: 13px; color: {text}; background: transparent;",
        )
        head_layout.addWidget(title)
        head_layout.addStretch()

        self.share_btn = QPushButton("Share AI")
        self.share_btn.setCheckable(True)
        set_icon(self.share_btn, "broadcast", "teal", 12)
        self.share_btn.setToolTip(
            "Share the model running on this PC with all members of your team session "
            "(off by default)."
        )
        _set_style(
            self.share_btn,
            "QPushButton { background-color: transparent; color: {muted}; padding: 3px 7px; "
            "font-size: 11px; border: 1px solid {border_soft}; border-radius: 6px; }"
            "QPushButton:hover { background-color: {surface}; color: {text}; }",
        )
        self.share_btn.setVisible(False)
        self.share_btn.toggled.connect(self._on_share_toggled)
        head_layout.addWidget(self.share_btn)

        self.model_label = QLabel("No model")
        _set_style(self.model_label, self._model_label_style(False))
        head_layout.addWidget(self.model_label)
        layout.addWidget(header)

        # History row
        hist_row = QHBoxLayout()
        hist_row.setContentsMargins(12, 0, 10, 4)
        hist_row.setSpacing(4)
        self.history_combo = QComboBox()
        self.history_combo.setToolTip("Switch saved conversation")
        self.history_combo.setMinimumWidth(0)
        self.history_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        _set_style(
            self.history_combo,
            "QComboBox { background-color: {base}; color: {muted}; border: 1px solid {border_soft}; "
            "border-radius: 6px; padding: 3px 8px; font-size: 11px; }"
            "QComboBox:hover { border-color: {border}; color: {text}; }"
            "QComboBox QAbstractItemView { background-color: {base}; color: {text}; "
            "border: 1px solid {border}; selection-background-color: {surface_hover}; outline: none; }",
        )
        self.history_combo.currentIndexChanged.connect(self._on_history_selected)
        hist_row.addWidget(self.history_combo, stretch=1)

        self.new_chat_btn = QPushButton()
        self.new_chat_btn.setToolTip("New conversation")
        set_icon(self.new_chat_btn, "plus", "muted", 13)
        self.new_chat_btn.setFixedSize(26, 24)
        self.new_chat_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        _set_style(self.new_chat_btn, self._ghost_btn_style())
        self.new_chat_btn.clicked.connect(self._on_new_chat)
        hist_row.addWidget(self.new_chat_btn)

        self.del_chat_btn = QPushButton()
        self.del_chat_btn.setToolTip("Delete current conversation")
        set_icon(self.del_chat_btn, "trash", "muted", 13)
        self.del_chat_btn.setFixedSize(26, 24)
        self.del_chat_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        _set_style(self.del_chat_btn, self._ghost_btn_style())
        self.del_chat_btn.clicked.connect(self._on_delete_chat)
        hist_row.addWidget(self.del_chat_btn)
        layout.addLayout(hist_row)

        # Active file context line
        self.context_label = QLabel("No active file context")
        _set_style(
            self.context_label,
            "color: {dim}; font-size: 10px; background: transparent; padding: 0 13px 4px 13px;",
        )
        self.context_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.context_label)

        # Chat scroll area: centered max-width column
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setMinimumWidth(0)
        _set_style(
            self.scroll_area,
            "QScrollArea { background-color: {bg}; border: none; }"
            "QScrollArea > QWidget > QWidget { background-color: transparent; }",
        )
        self.chat_container = QWidget()
        _set_style(self.chat_container, "background-color: {bg};")
        outer = QHBoxLayout(self.chat_container)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.chat_column = QWidget()
        self.chat_column.setStyleSheet("background: transparent;")
        self.chat_column.setMaximumWidth(780)
        self.chat_column.setMinimumWidth(0)
        self.chat_column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.chat_layout = QVBoxLayout(self.chat_column)
        self.chat_layout.setContentsMargins(14, 10, 14, 12)
        self.chat_layout.setSpacing(7)
        self.chat_layout.addStretch(1)
        outer.addStretch(1)
        outer.addWidget(self.chat_column, stretch=100)
        outer.addStretch(1)

        self.scroll_area.setWidget(self.chat_container)
        layout.addWidget(self.scroll_area, stretch=1)

        # Status line
        self.status_label = QLabel("")
        _set_style(
            self.status_label,
            "color: {muted}; font-size: 11px; background: transparent; padding: 0 16px;",
        )
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        # Compact CMD status indicator
        self.cmd_status_bar = QFrame()
        cmd_layout = QHBoxLayout(self.cmd_status_bar)
        cmd_layout.setContentsMargins(16, 1, 16, 2)
        cmd_layout.setSpacing(5)
        self.cmd_status_icon = QLabel()
        cmd_layout.addWidget(self.cmd_status_icon)
        self.cmd_status_label = QLabel("CMD idle")
        cmd_layout.addWidget(self.cmd_status_label, stretch=1)
        self._apply_cmd_status_style(False)
        layout.addWidget(self.cmd_status_bar)

        # Continue bar
        self.continue_bar = QFrame()
        _set_style(
            self.continue_bar,
            "QFrame { background-color: {continue_bg}; border: 1px solid {warn}; "
            "border-radius: 8px; }",
        )
        cont_layout = QHBoxLayout(self.continue_bar)
        cont_layout.setContentsMargins(10, 5, 10, 5)
        cont_layout.setSpacing(8)

        self.continue_icon = QLabel()
        set_label_icon(self.continue_icon, "alert-triangle", "warn", 14)
        cont_layout.addWidget(self.continue_icon)
        self.continue_label = QLabel("Model stopped early before finishing.")
        _set_style(
            self.continue_label,
            "color: {warn}; font-size: 11px; background: transparent; border: none;",
        )
        cont_layout.addWidget(self.continue_label, stretch=1)

        self.continue_btn = QPushButton("Continue")
        self.continue_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_icon(self.continue_btn, "play", "on-accent", 12)
        _set_style(
            self.continue_btn,
            "QPushButton { background-color: {warn}; color: {on_warn}; font-weight: 600; "
            "font-size: 11px; padding: 4px 10px; border-radius: 6px; border: none; }"
            "QPushButton:hover { background-color: {warn_hover}; }",
        )
        self.continue_btn.clicked.connect(self._on_continue)
        cont_layout.addWidget(self.continue_btn)

        self.continue_bar.hide()
        cont_wrap = QWidget()
        cont_wrap.setStyleSheet("background: transparent;")
        cont_wrap_layout = QVBoxLayout(cont_wrap)
        cont_wrap_layout.setContentsMargins(12, 2, 12, 4)
        cont_wrap_layout.addWidget(self.continue_bar)
        layout.addWidget(cont_wrap)

        # Context token budget: used tokens / total context window.
        meter_wrap = QWidget()
        meter_wrap.setStyleSheet("background: transparent;")
        mw_layout = QVBoxLayout(meter_wrap)
        mw_layout.setContentsMargins(10, 0, 10, 5)
        mw_layout.setSpacing(0)

        self.token_meter = QFrame()
        self.token_meter.setObjectName("tokenMeter")
        _set_style(
            self.token_meter,
            "QFrame#tokenMeter { background-color: {base}; border: 1px solid {border_soft}; "
            "border-radius: 10px; }",
        )
        meter_layout = QVBoxLayout(self.token_meter)
        meter_layout.setContentsMargins(10, 5, 10, 7)
        meter_layout.setSpacing(5)

        meter_row = QHBoxLayout()
        meter_row.setContentsMargins(0, 0, 0, 0)
        meter_row.setSpacing(5)
        self.token_icon = QLabel()
        set_label_icon(self.token_icon, "gauge", "accent", 13)
        meter_row.addWidget(self.token_icon)
        self.token_title = QLabel("Context window")
        _set_style(
            self.token_title,
            "color: {muted}; font-size: 10px; font-weight: 600; background: transparent; "
            "border: none;",
        )
        meter_row.addWidget(self.token_title)
        meter_row.addStretch(1)

        self.token_count_label = QLabel("0 / 8,192 tokens")
        _set_style(
            self.token_count_label,
            "color: {text}; font-size: 11px; font-weight: 600; background: transparent; "
            "border: none;",
        )
        meter_row.addWidget(self.token_count_label)

        self.token_percent_label = QLabel("0%")
        self.token_percent_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        meter_row.addWidget(self.token_percent_label)
        meter_layout.addLayout(meter_row)

        self.token_usage_bar = _TokenUsageBar()
        meter_layout.addWidget(self.token_usage_bar)

        mw_layout.addWidget(self.token_meter)
        layout.addWidget(meter_wrap)

        # Composer
        composer_wrap = QWidget()
        composer_wrap.setStyleSheet("background: transparent;")
        cw_layout = QVBoxLayout(composer_wrap)
        cw_layout.setContentsMargins(10, 3, 10, 10)
        cw_layout.setSpacing(0)

        self.composer = QFrame()
        self.composer.setObjectName("composer")
        _set_style(
            self.composer,
            "QFrame#composer { background-color: {surface}; border: 1px solid {border}; "
            "border-radius: 12px; }",
        )
        comp_layout = QVBoxLayout(self.composer)
        comp_layout.setContentsMargins(10, 7, 10, 7)
        comp_layout.setSpacing(5)

        self.attach_bar = QFrame()
        self.attach_bar.setVisible(False)
        self.attach_bar.setStyleSheet("background: transparent; border: none;")
        self.attach_layout = QHBoxLayout(self.attach_bar)
        self.attach_layout.setContentsMargins(0, 0, 0, 2)
        self.attach_layout.setSpacing(6)
        comp_layout.addWidget(self.attach_bar)

        self.input_box = QPlainTextEdit()
        self.input_box.setPlaceholderText("Ask anything…  (Ctrl+Enter to send)")
        self.input_box.setMinimumHeight(40)
        self.input_box.setMaximumHeight(96)
        self.input_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.input_box.setFixedHeight(44)
        _set_style(
            self.input_box,
            "QPlainTextEdit { background-color: transparent; color: {text}; border: none; "
            "padding: 2px 2px; font-size: 13px; selection-background-color: {selection_bg}; }",
        )
        self.input_box.installEventFilter(self)
        comp_layout.addWidget(self.input_box)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(5)

        self.attach_btn = QPushButton()
        self.attach_btn.setToolTip("Attach files / images to your prompt")
        self.attach_btn.setAccessibleName("Add Files")
        set_icon(self.attach_btn, "plus", "muted", 15)
        self.attach_btn.setFixedSize(26, 26)
        self.attach_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        _set_style(
            self.attach_btn,
            "QPushButton { background-color: transparent; border: 1px solid {border_soft}; "
            "border-radius: 13px; padding: 0; }"
            "QPushButton:hover { background-color: {surface_hover}; border-color: {border}; }",
        )
        self.attach_btn.clicked.connect(self._on_attach_files)
        btn_row.addWidget(self.attach_btn)

        # Mode / tools selectors in the composer footer, like OpenCode's "Build" row.
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Chat Mode", AIEditorMode.CHAT.value)
        self.mode_combo.addItem("Editor Mode", AIEditorMode.EDITOR.value)
        set_combo_icon(self.mode_combo, 0, "message-circle", "accent", 13)
        set_combo_icon(self.mode_combo, 1, "code", "teal", 13)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)

        self.tools_combo = QComboBox()
        self.tools_combo.addItem("Tools: Auto", ToolMode.AUTO.value)
        self.tools_combo.addItem("Tools: Manual", ToolMode.MANUAL.value)
        set_combo_icon(self.tools_combo, 0, "magic-wand", "purple", 13)
        set_combo_icon(self.tools_combo, 1, "hand", "warn", 13)
        self.tools_combo.currentIndexChanged.connect(self._on_tools_mode_changed)

        footer_style = (
            "QComboBox { background-color: transparent; color: {muted}; border: none; "
            "border-radius: 5px; padding: 2px 5px; font-size: 11px; }"
            "QComboBox:hover { background-color: {surface_hover}; color: {text}; }"
            "QComboBox::drop-down { width: 16px; border: none; }"
            "QComboBox QAbstractItemView { background-color: {base}; color: {text}; "
            "border: 1px solid {border}; selection-background-color: {surface_hover}; outline: none; }"
        )
        _set_style(self.mode_combo, footer_style)
        _set_style(self.tools_combo, footer_style)
        btn_row.addWidget(self.mode_combo)
        btn_row.addWidget(self.tools_combo)
        btn_row.addStretch(1)

        self.stop_btn = QPushButton()
        self.stop_btn.setToolTip("Stop generating")
        self.stop_btn.setAccessibleName("Stop")
        set_icon(self.stop_btn, "stop", DANGER, 14)
        self.stop_btn.setFixedSize(30, 30)
        self.stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        _set_style(
            self.stop_btn,
            "QPushButton { background-color: transparent; border: 1px solid {border}; "
            "border-radius: 15px; padding: 0; }"
            "QPushButton:hover { background-color: {danger_tint}; border-color: {danger}; }"
            "QPushButton:disabled { border-color: {border_soft}; }",
        )
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._on_stop)
        btn_row.addWidget(self.stop_btn)

        self.send_btn = QPushButton()
        self.send_btn.setToolTip("Send (Ctrl+Enter)")
        self.send_btn.setAccessibleName("Send")
        set_icon(self.send_btn, "arrow-up", "on-accent", 15)
        self.send_btn.setFixedSize(30, 30)
        self.send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        _set_style(
            self.send_btn,
            "QPushButton { background-color: {accent}; border: none; border-radius: 15px; padding: 0; }"
            "QPushButton:hover { background-color: {accent_hover}; }"
            "QPushButton:disabled { background-color: {button}; }",
        )
        self.send_btn.clicked.connect(self._on_send)
        btn_row.addWidget(self.send_btn)
        comp_layout.addLayout(btn_row)

        cw_layout.addWidget(self.composer)
        layout.addWidget(composer_wrap)

        self._update_context_display()
        self._apply_initial_modes()
        self._refresh_token_meter()

    @staticmethod
    def _ghost_btn_style() -> str:
        return (
            "QPushButton { background-color: transparent; border: none; border-radius: 6px; padding: 0; }"
            "QPushButton:hover { background-color: {surface}; }"
        )

    @staticmethod
    def _model_label_style(active: bool, color: str = "") -> str:
        if active:
            fg = color or SUCCESS
            return (
                "background-color: {base}; border: 1px solid {border}; "
                f"border-radius: 9px; padding: 1px 8px; font-size: 10px; color: {{{fg}}};"
            )
        return (
            "background-color: {base}; border: 1px solid {border_soft}; "
            "border-radius: 9px; padding: 1px 8px; font-size: 10px; color: {muted};"
        )

    def _apply_initial_modes(self) -> None:
        mode = self._config.get("ai_editor_mode", AIEditorMode.CHAT.value)
        idx = self.mode_combo.findData(mode)
        if idx >= 0:
            self.mode_combo.setCurrentIndex(idx)

        tool_mode = self._config.get("tool_mode", ToolMode.AUTO.value)
        idx = self.tools_combo.findData(tool_mode)
        if idx >= 0:
            self.tools_combo.setCurrentIndex(idx)

    # ── Conversation History ─────────────────────────────────────────────
    def _reload_history_combo(self) -> None:
        self.history_combo.blockSignals(True)
        self.history_combo.clear()
        conv_ids = self._store.list_conversations()
        if self._conv_id not in conv_ids:
            conv_ids.append(self._conv_id)

        for cid in reversed(conv_ids):
            data = self._store.load_conversation(cid) or {}
            title = data.get("title") or cid[:8]
            self.history_combo.addItem(title, cid)

        idx = self.history_combo.findData(self._conv_id)
        if idx >= 0:
            self.history_combo.setCurrentIndex(idx)
        self.history_combo.blockSignals(False)

    def _worker_running(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def _from_stale_worker(self) -> bool:
        """Ignore signals from an older worker after a new turn replaced it."""
        sender = self.sender()
        return sender is not None and sender is not self._worker

    def _on_history_selected(self, index: int) -> None:
        if self._worker_running():
            # Switching conversations mid-turn would route the reply into the
            # wrong history; restore the combo to the active conversation.
            self._reload_history_combo()
            return
        cid = self.history_combo.itemData(index)
        if not cid or cid == self._conv_id:
            return
        data = self._store.load_conversation(cid)
        if not data:
            self._reload_history_combo()
            return
        self._conv_id = cid
        self._messages = list(data.get("messages", []))
        self._context_checkpoint = str(data.get("context_checkpoint") or "")
        try:
            self._context_base_index = int(data.get("context_base_index") or 0)
        except (TypeError, ValueError):
            self._context_base_index = 0
        self._context_base_index = max(0, min(self._context_base_index, len(self._messages)))
        self._pending_checkpoint = ""
        self._live_tools_widget = None
        self._live_tool_events = []
        self.continue_bar.hide()
        self.status_label.setText("")
        self._show_compacting(False)
        self._on_cmd_status(False, "")
        self._clear_bubbles()
        for m in self._messages:
            role = m.get("role", "assistant")
            self._add_bubble(
                role,
                m.get("content", ""),
                attachments=m.get("attachments") or None,
                tools=m.get("tools") or None,
            )
        self.status_label.setText("")
        self._sync_token_usage_estimate()

    def _on_new_chat(self) -> None:
        if self._worker_running():
            return
        delete_session_checkpoint(self._conv_id)
        self._messages.clear()
        self._attached_files.clear()
        self._refresh_attach_bar()
        self._clear_bubbles()
        self._live_tools_widget = None
        self._live_tool_events = []
        self._context_checkpoint = ""
        self._context_base_index = 0
        self._pending_checkpoint = ""
        self._show_compacting(False)
        self.continue_bar.hide()
        self.status_label.setText("")
        self._on_cmd_status(False, "")
        self._conv_id = self._store.create_conversation("New Chat")
        self._reload_history_combo()
        self._sync_token_usage_estimate()

    def _on_delete_chat(self) -> None:
        if self._worker_running():
            return
        delete_session_checkpoint(self._conv_id)
        self._store.delete_conversation(self._conv_id)
        self._on_new_chat()

    def clear_all_conversations(self) -> int:
        """Delete all stored conversations and start a fresh chat.

        Returns the number of removed conversation files, or ``-1`` when an AI
        response is still running (nothing is deleted in that case).
        """
        if self._worker and self._worker.isRunning():
            return -1
        removed = 0
        for cid in list(self._store.list_conversations()):
            delete_session_checkpoint(cid)
            try:
                self._store.delete_conversation(cid)
                removed += 1
            except Exception:  # noqa: BLE001
                logger.exception("Could not delete conversation %s", cid)
        try:
            from agent.compaction import checkpoint_dir

            clear_directory(checkpoint_dir())
        except Exception:  # noqa: BLE001
            logger.debug("Could not clear checkpoint files", exc_info=True)
        self._on_new_chat()
        return removed

    def current_conversation_snapshot(self) -> dict:
        """Return a plain copy of the open conversation for team sharing."""
        first = self._messages[0] if self._messages else {}
        title = str(first.get("content") or "New Chat")[:60].replace("\n", " ").strip() or "New Chat"
        messages = [
            {"role": str(m.get("role") or "user"), "content": str(m.get("content") or "")}
            for m in self._messages
            if isinstance(m, dict) and str(m.get("content") or "").strip()
        ]
        return {"id": str(getattr(self, "_conv_id", "") or ""), "title": title, "messages": messages}

    def _persist_conversation(self) -> None:
        try:
            title = self._messages[0]["content"][:36] if self._messages else "New Chat"
            payload = {"id": self._conv_id, "title": title, "messages": self._messages}
            if self._context_checkpoint:
                payload["context_checkpoint"] = self._context_checkpoint
                payload["context_base_index"] = max(
                    0, min(self._context_base_index, len(self._messages))
                )
            self._store.save_conversation(self._conv_id, payload)
            self._reload_history_combo()
        except Exception:  # noqa: BLE001
            logger.debug("Could not persist conversation", exc_info=True)

    # ── File Attachments ─────────────────────────────────────────────────
    def _on_attach_files(self) -> None:
        ws = get_workspace()
        start_dir = str(ws.root) if (ws.is_open and ws.root) else str(Path.home())
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Select Files to Attach",
            start_dir,
            "All Files (*);;Images (*.png *.jpg *.jpeg *.webp *.gif *.bmp);;Python Files (*.py *.pyw)",
        )
        if not paths:
            return
        for p in paths:
            if p not in self._attached_files:
                self._attached_files.append(p)
        self._refresh_attach_bar()

    def _remove_attachment(self, path: str) -> None:
        if path in self._attached_files:
            self._attached_files.remove(path)
            self._refresh_attach_bar()

    def _refresh_attach_bar(self) -> None:
        while self.attach_layout.count():
            item = self.attach_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        if not self._attached_files:
            self.attach_bar.setVisible(False)
            return

        self.attach_bar.setVisible(True)
        for path in self._attached_files:
            card = QFrame()
            _set_style(
                card,
                "QFrame { background-color: {bg}; border: 1px solid {border}; border-radius: 8px; }",
            )
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(5, 5, 5, 5)
            card_layout.setSpacing(3)

            if _is_image_path(path):
                pix = QPixmap(path)
                if not pix.isNull():
                    thumb = pix.scaled(
                        64, 44,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    img = QLabel()
                    img.setPixmap(thumb)
                    img.setFixedSize(thumb.size())
                    img.setToolTip(path)
                    img.setStyleSheet("border: none; background: transparent;")
                    card_layout.addWidget(img)
                else:
                    name_lbl = QLabel(Path(path).name)
                    _set_style(name_lbl, "border: none; color: {text}; font-size: 11px;")
                    card_layout.addWidget(name_lbl)
            else:
                chip = QPushButton(Path(path).name)
                set_icon(chip, "file", "accent", 12)
                chip.setToolTip(path)
                chip.setCursor(Qt.CursorShape.PointingHandCursor)
                _set_style(
                    chip,
                    "QPushButton { background-color: {surface}; color: {text}; font-size: 11px; "
                    "padding: 3px 7px; border-radius: 5px; border: none; }"
                    "QPushButton:hover { background-color: {surface_hover}; }",
                )
                chip.clicked.connect(lambda _c=False, p=path: self._remove_attachment(p))
                card_layout.addWidget(chip)
                self.attach_layout.addWidget(card)
                continue

            remove_btn = QPushButton("×")
            remove_btn.setToolTip("Remove attachment")
            remove_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            remove_btn.setFixedSize(18, 18)
            _set_style(
                remove_btn,
                "QPushButton { background-color: {surface_hover}; color: {text}; border: none; "
                "border-radius: 9px; font-size: 12px; font-weight: bold; padding: 0; }"
                "QPushButton:hover { background-color: {danger}; color: {on_accent}; }",
            )
            remove_btn.clicked.connect(lambda _c=False, p=path: self._remove_attachment(p))
            card_layout.addWidget(remove_btn, alignment=Qt.AlignmentFlag.AlignRight)
            self.attach_layout.addWidget(card)
        self.attach_layout.addStretch()

    def _build_attached_context(self) -> str:
        if not self._attached_files:
            return ""
        chunks: list[str] = ["\n\n--- Manually Attached Files ---"]
        for p_str in self._attached_files:
            p = Path(p_str)
            try:
                if _is_image_path(p_str):
                    chunks.append(
                        f"\nImage attached by the user: {p} (displayed as a thumbnail in the chat)"
                    )
                    continue
                content = p.read_text(encoding="utf-8", errors="replace")[:15_000]
                lang = _LANG_EXT_MAP.get(p.suffix.lower().lstrip("."), "")
                chunks.append(f"\nFile: {p}\n```{lang}\n{content}\n```")
            except Exception as exc:  # noqa: BLE001
                chunks.append(f"\nFile: {p} [Could not read: {exc}]")
        return "\n".join(chunks)

    # ── Context & Model State ────────────────────────────────────────────
    def update_context(self, info: dict) -> None:
        self._context_info = info
        self._update_context_display()

    def _update_context_display(self) -> None:
        info = getattr(self, "_context_info", {})
        parts: list[str] = []
        active = info.get("active_file")
        if active:
            parts.append(Path(active).name)
        n_tabs = info.get("open_tabs", 0)
        if n_tabs:
            parts.append(f"{n_tabs} tab(s)")
        sel = info.get("selection_lines")
        if sel:
            parts.append(f"sel: {sel}L")
        errs = info.get("recent_errors")
        if errs:
            parts.append(f"{errs} error(s)")
        text = " · ".join(parts) if parts else "No active file context"
        self.context_label.setText(text)
        self.context_label.setToolTip(text)

    def _update_send_enabled(self, *, force: bool = False) -> None:
        running = False if force else self._worker_running()
        self.send_btn.setEnabled(
            bool(self._model_active and self._client is not None and not running)
        )

    def set_model_active(self, active: bool, name: str) -> None:
        self._model_active = active
        self._model_name = name
        self.model_label.setText(f"● {name}" if active else "No model")
        _set_style(self.model_label, self._model_label_style(active))
        if not active:
            self._client = None
            # Usage from the unloaded model must not linger on the meter.
            self._token_usage = {}
        self._update_send_enabled()
        try:
            self._refresh_token_meter()
        except Exception:  # noqa: BLE001
            pass

    def set_client(self, client) -> None:
        self._client = client
        # Usage/context from the previous backend is stale after a switch.
        self._token_usage = {}
        self._update_send_enabled()
        try:
            self._refresh_token_meter()
        except Exception:  # noqa: BLE001
            pass

    # ── host-shared AI controls ──────────────────────────────────────────
    def _on_share_toggled(self, checked: bool) -> None:
        self.share_btn.setText("Sharing AI" if checked else "Share AI")
        self.ai_share_toggled.emit(bool(checked))

    def set_host_share_available(self, available: bool, enabled: bool = False) -> None:
        """Show the host-only 'Share AI' toggle with the current state."""
        self.share_btn.blockSignals(True)
        self.share_btn.setChecked(bool(enabled))
        self.share_btn.setText("Sharing AI" if enabled else "Share AI")
        self.share_btn.blockSignals(False)
        self.share_btn.setVisible(bool(available))

    def set_share_state(self, enabled: bool) -> None:
        self.share_btn.blockSignals(True)
        self.share_btn.setChecked(bool(enabled))
        self.share_btn.setText("Sharing AI" if enabled else "Share AI")
        self.share_btn.blockSignals(False)

    def set_model_source_text(self, text: str, *, active: bool, using_host: bool = False) -> None:
        """Update the model badge (e.g. '● Llama (host-shared)')."""
        self._model_active = bool(active)
        if active:
            self._model_name = text
        self.model_label.setText(f"● {text}" if active else "No model")
        color = ACCENT if using_host and active else (SUCCESS if active else MUTED)
        _set_style(self.model_label, self._model_label_style(active, color))
        if not active:
            self._client = None
            self._token_usage = {}
        self._update_send_enabled()
        try:
            self._refresh_token_meter()
        except Exception:  # noqa: BLE001
            pass

    def set_client_enabled(self, enabled: bool) -> None:
        self.send_btn.setEnabled(
            bool(enabled and self._model_active and self._client is not None)
        )

    def _on_mode_changed(self) -> None:
        self._config.set("ai_editor_mode", self.mode_combo.currentData())

    def _on_tools_mode_changed(self) -> None:
        self._config.set("tool_mode", self.tools_combo.currentData())

    # ── Bubble Rendering ─────────────────────────────────────────────────
    def _clear_bubbles(self) -> None:
        self._compacting_row = None
        while self.chat_layout.count() > 1:
            item = self.chat_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _insert_chat_widget(self, widget: QWidget) -> None:
        self.chat_layout.insertWidget(self.chat_layout.count() - 1, widget)
        QTimer.singleShot(30, self._scroll_to_bottom)

    def _show_compacting(self, visible: bool) -> None:
        """Transient in-chat 'Compacting...' indicator (never persisted)."""
        if visible:
            if self._compacting_row is None:
                lbl = QLabel("Compacting...")
                lbl.setObjectName("compactingIndicator")
                _set_style(
                    lbl,
                    "color: {accent}; font-size: 12px; font-weight: 600; "
                    "background: transparent; padding: 3px 6px;",
                )
                self.chat_layout.insertWidget(self.chat_layout.count() - 1, lbl)
                self._compacting_row = lbl
            self._compacting_row.show()
            self._scroll_to_bottom()
            return
        row = self._compacting_row
        self._compacting_row = None
        if row is not None:
            self.chat_layout.removeWidget(row)
            row.deleteLater()

    def _on_status_updated(self, text: str) -> None:
        if self._from_stale_worker():
            return
        self.status_label.setText(text)
        if "Compacting..." in (text or ""):
            self._show_compacting(True)
        elif self._compacting_row is not None:
            self._show_compacting(False)

    def _add_bubble(
        self,
        role: str,
        text: str,
        attachments: Optional[list[str]] = None,
        tools: Optional[list[dict]] = None,
    ) -> None:
        bubble = ChatBubbleWidget(role, text, attachments=attachments, tools=tools)
        bubble.open_created_file.connect(self.file_open_requested.emit)
        self._insert_chat_widget(bubble)

    def add_assistant_message(self, text: str, *, persist: bool = True) -> None:
        """Append a programmatic assistant message (e.g. AI Debug report)."""
        clean = str(text or "").strip()
        if not clean:
            return
        self._messages.append({"role": "assistant", "content": clean})
        self._add_bubble("assistant", clean)
        self._sync_token_usage_estimate()
        if persist:
            self._persist_conversation()

    def _add_tool_timeline(self) -> None:
        if self._live_tools_widget is None:
            self._live_tools_widget = ToolTimelineWidget([])
            self._insert_chat_widget(self._live_tools_widget)

    def _scroll_to_bottom(self) -> None:
        sb = self.scroll_area.verticalScrollBar()
        if sb:
            sb.setValue(sb.maximum())

    # ── Shell approval prompt ────────────────────────────────────────────
    def _on_shell_approval_requested(self, request, worker=None) -> None:
        """Ask Allow once / Allow always for this command / Deny."""
        if worker is None:
            sender = self.sender()
            worker = sender if sender is not None else self._worker
        choice = "deny"
        try:
            data = request if isinstance(request, dict) else {}
            command = str(data.get("command") or "")
            cwd = str(data.get("cwd") or "")
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle("Allow shell command?")
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.setText(
                "The AI agent wants to run this shell command:\n\n"
                f"{command}\n\n"
                f"Working directory:\n{cwd}"
            )
            allow_once = box.addButton("Allow once", QMessageBox.ButtonRole.AcceptRole)
            allow_always = box.addButton(
                "Allow always for this command", QMessageBox.ButtonRole.ActionRole
            )
            deny = box.addButton("Deny", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(deny)
            box.setEscapeButton(deny)
            box.exec()
            clicked = box.clickedButton()
            if clicked is allow_once:
                choice = "once"
            elif clicked is allow_always:
                choice = "always"
            elif clicked is deny or clicked is None:
                choice = "deny"
        except Exception:  # noqa: BLE001 — never leave the worker blocked
            logger.exception("Shell approval prompt failed")
            choice = "deny"
        finally:
            if worker is not None:
                worker.provide_shell_approval(choice)

    # ── Tool events ──────────────────────────────────────────────────────
    def _on_tool_event(self, event) -> None:
        if self._from_stale_worker() or not isinstance(event, dict):
            return
        self._add_tool_timeline()
        if self._live_tools_widget is not None:
            self._live_tools_widget.add_event(event)
        if event.get("phase") == "end":
            self._live_tool_events.append(_trim_object(event, 3000))
        self._scroll_to_bottom()

    # ── Token usage meter ────────────────────────────────────────────────
    @staticmethod
    def _token_tone(percent: float) -> str:
        """Colour token for the meter: calm accent → warn → danger."""
        if percent >= 85.0:
            return DANGER
        if percent >= 60.0:
            return WARN
        return ACCENT

    @staticmethod
    def _usage_int(value) -> int:
        try:
            return max(0, int(float(value or 0)))
        except (TypeError, ValueError):
            return 0

    def _config_context_window(self) -> int:
        try:
            value = int(self._config.effective_context_size() or 0)
        except Exception:  # noqa: BLE001
            value = 0
        return max(1024, value) if value > 0 else 8192

    def _live_context_window(self) -> int:
        """Real context size from the connected llama-server (0 if unavailable)."""
        client = getattr(self, "_client", None)
        getter = getattr(client, "get_context_size", None)
        if callable(getter):
            try:
                value = int(getter() or 0)
                if value > 0:
                    return max(1024, value)
            except Exception:  # noqa: BLE001
                pass
        for attr in ("context_size", "context_window", "n_ctx"):
            try:
                value = int(getattr(client, attr, 0) or 0)
            except (TypeError, ValueError):
                value = 0
            if value > 0:
                return max(1024, value)
        return 0

    def _context_window_size(self) -> int:
        # The running server's /props value is the truth; it also protects the
        # meter when llama-server capped the requested context.
        live = self._live_context_window()
        if live > 0:
            return live
        return self._config_context_window()

    def _on_usage_updated(self, info) -> None:
        """Receive real (or estimated) token usage from the agent loop."""
        if self._from_stale_worker() or not isinstance(info, dict):
            return
        self._token_usage = dict(info)
        self._refresh_token_meter()

    def _sync_token_usage_estimate(self) -> None:
        """Show a quick estimate from visible history until the model replies."""
        messages = [
            {"role": m.get("role"), "content": m.get("content")}
            for m in self._messages
            if m.get("role") in ("user", "assistant") and m.get("content")
        ]
        if not messages:
            self._token_usage = {}
        else:
            estimated = max(0, int(estimate_prompt_tokens(messages)))
            self._token_usage = {
                "prompt_tokens": estimated,
                "completion_tokens": 0,
                "total_tokens": estimated,
                "used_tokens": estimated,
                "context_window": self._live_context_window()
                or self._config_context_window(),
                "step": 0,
                "cumulative_prompt_tokens": 0,
                "cumulative_completion_tokens": 0,
                "cumulative_total_tokens": 0,
                "estimated": True,
            }
        self._refresh_token_meter()

    def _refresh_token_meter(self) -> None:
        usage = self._token_usage if isinstance(self._token_usage, dict) else {}
        window = self._context_window_size()
        used = self._usage_int(usage.get("used_tokens"))
        if used <= 0:
            used = self._usage_int(usage.get("total_tokens"))
        if used <= 0:
            used = self._usage_int(usage.get("prompt_tokens")) + self._usage_int(
                usage.get("completion_tokens")
            )
        percent = max(0.0, min(100.0, 100.0 * used / window)) if window > 0 else 0.0
        estimated = bool(usage.get("estimated"))
        tone = self._token_tone(percent)

        prefix = "~" if estimated and used > 0 else ""
        self.token_count_label.setText(
            f"{prefix}{format_token_count(used)} / {format_token_count(window)} tokens"
        )
        if 0.0 < percent < 1.0:
            percent_text = "<1%"
        else:
            percent_text = f"{percent:.0f}%"
        self.token_percent_label.setText(percent_text)

        tint = {
            ACCENT: ("accent_tint", "accent"),
            WARN: ("warn_tint", "warn"),
            DANGER: ("danger_tint", "danger"),
        }.get(tone, ("accent_tint", "accent"))
        _set_style(
            self.token_percent_label,
            f"QLabel {{ background-color: {{{tint[0]}}}; color: {{{tint[1]}}}; "
            "border: none; border-radius: 8px; padding: 1px 7px; font-size: 10px; "
            "font-weight: 700; }",
        )
        self.token_usage_bar.set_usage(percent, tone)

        lines = [
            "Context window usage",
            f"Used: {'~' if estimated and used > 0 else ''}{format_token_count(used)} tokens",
            f"Total context: {format_token_count(window)} tokens",
            f"Remaining: {format_token_count(max(0, window - used))} tokens",
        ]
        if usage:
            prompt = self._usage_int(usage.get("prompt_tokens"))
            completion = self._usage_int(usage.get("completion_tokens"))
            if prompt or completion:
                lines.append(
                    f"Last call: {format_token_count(prompt)} in / "
                    f"{format_token_count(completion)} out"
                )
            c_prompt = self._usage_int(usage.get("cumulative_prompt_tokens"))
            c_completion = self._usage_int(usage.get("cumulative_completion_tokens"))
            if c_prompt or c_completion:
                lines.append(
                    f"This turn: {format_token_count(c_prompt)} in / "
                    f"{format_token_count(c_completion)} out"
                )
            if estimated:
                lines.append("Estimated (no exact usage reported yet)")
        tooltip = "\n".join(lines)
        self.token_meter.setToolTip(tooltip)
        self.token_count_label.setToolTip(tooltip)
        self.token_percent_label.setToolTip(tooltip)
        self.token_title.setToolTip(tooltip)
        self.token_usage_bar.setToolTip(tooltip)

    def _on_context_reset(self, info) -> None:
        """Store the latest internal checkpoint for this turn (hidden from UI)."""
        if self._from_stale_worker():
            return
        if isinstance(info, dict):
            checkpoint = str(info.get("checkpoint") or "").strip()
            if checkpoint:
                self._pending_checkpoint = checkpoint

    def _commit_pending_checkpoint(self, base_index: int) -> None:
        if not self._pending_checkpoint:
            return
        self._context_checkpoint = self._pending_checkpoint
        self._pending_checkpoint = ""
        self._context_base_index = max(0, min(int(base_index), len(self._messages)))

    # ── Send / Continue / Stop ───────────────────────────────────────────
    def _on_continue(self) -> None:
        if self._worker_running():
            return
        if not self._model_active or not self._client:
            return
        self.continue_bar.hide()
        self.input_box.setPlainText(
            "Continue from the exact point where you stopped. Do not repeat earlier parts."
        )
        self._on_send()

    def _on_send(self) -> None:
        if self._worker_running():
            return
        text = self.input_box.toPlainText().strip()
        if not text:
            return
        if not self._model_active or not self._client:
            QMessageBox.information(
                self, "No model",
                "Please load a model first from AI → Settings → Models.",
            )
            return

        self.continue_bar.hide()
        attached_snapshot = list(self._attached_files)
        extra_files_prompt = self._build_attached_context()

        self.input_box.clear()
        self._attached_files.clear()
        self._refresh_attach_bar()

        self._live_tools_widget = None
        self._live_tool_events = []
        self._pending_checkpoint = ""
        self._show_compacting(False)
        user_msg: dict = {"role": "user", "content": text}
        if attached_snapshot:
            user_msg["attachments"] = attached_snapshot
        self._messages.append(user_msg)
        full_prompt = text + extra_files_prompt
        # Keep the full prompt (including attachment content) only for this turn;
        # stored history keeps the concise user text.  After an earlier compaction
        # only the saved checkpoint + messages produced since then are replayed.
        history_for_worker = []
        if self._context_checkpoint:
            start = max(0, min(self._context_base_index, len(self._messages) - 1))
            prior_messages = self._messages[start:-1]
        else:
            prior_messages = self._messages[:-1]
        for m in prior_messages:
            if m.get("role") in ("user", "assistant") and m.get("content"):
                history_for_worker.append({"role": m["role"], "content": m["content"]})

        self._add_bubble("user", text, attachments=attached_snapshot)
        self._persist_conversation()
        self._sync_token_usage_estimate()

        self.send_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.status_label.setText("Thinking…")
        self._on_cmd_status(False, "")

        self._worker = _AgentWorker(
            self._client,
            full_prompt,
            history_for_worker,
            checkpoint=self._context_checkpoint,
            session_id=self._conv_id,
            parent=self,
        )
        self._worker.status_updated.connect(self._on_status_updated)
        self._worker.cmd_status_changed.connect(self._on_cmd_status)
        self._worker.tool_event.connect(self._on_tool_event)
        worker = self._worker
        worker.shell_approval_requested.connect(
            lambda req, w=worker: self._on_shell_approval_requested(req, w)
        )
        self._worker.context_reset.connect(self._on_context_reset)
        self._worker.usage_updated.connect(self._on_usage_updated)
        self._worker.response_ready.connect(self._on_response_ready)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _apply_cmd_status_style(self, active: bool) -> None:
        _set_style(self.cmd_status_bar, "background-color: {bg}; border: none;")
        if active:
            _set_style(
                self.cmd_status_label,
                "color: {success}; font-size: 10px; font-weight: 600; "
                "background: transparent; border: none;",
            )
            set_label_icon(self.cmd_status_icon, "terminal", "success", 12)
        else:
            _set_style(
                self.cmd_status_label,
                "color: {dim}; font-size: 10px; background: transparent; border: none;",
            )
            set_label_icon(self.cmd_status_icon, "terminal", "muted", 12)

    def _on_cmd_status(self, active: bool, command: str) -> None:
        """Live indicator: is the CMD tool in use right now?"""
        if self._from_stale_worker():
            return
        self._apply_cmd_status_style(active)
        if active:
            cmd = " ".join((command or "").split())
            if len(cmd) > 80:
                cmd = cmd[:79] + "…"
            self.cmd_status_label.setText(f"CMD running  ▸  {cmd}")
        else:
            self.cmd_status_label.setText("CMD idle")

    def _on_stop(self) -> None:
        if self._worker and self._worker.isRunning():
            self.status_label.setText("Stopping…")
            self._show_compacting(False)
            self._worker.cancel()

    def _on_response_ready(self, reply: str) -> None:
        if self._from_stale_worker():
            return
        truncated = TRUNCATION_MARKER in reply
        clean_reply = reply.replace(TRUNCATION_MARKER, "").strip()

        tool_events = list(self._live_tool_events)
        self._live_tools_widget = None
        self._live_tool_events = []
        self._show_compacting(False)

        # If compaction happened during this turn, the final reply is the first
        # post-compaction message; next turns replay only from here onward.
        reply_index = len(self._messages)
        msg: dict = {"role": "assistant", "content": clean_reply}
        if tool_events:
            msg["tools"] = tool_events
        self._messages.append(msg)
        self._commit_pending_checkpoint(reply_index)

        # The live tool timeline is already in the chat; only add a text bubble.
        if clean_reply or not tool_events:
            self._add_bubble("assistant", clean_reply or "(continued)")

        self._persist_conversation()
        self.status_label.setText("")
        self._on_cmd_status(False, "")
        self._restore_buttons()

        if truncated:
            self.continue_label.setText("Output limit reached mid-way.")
            self.continue_bar.show()
        else:
            self.continue_bar.hide()

    def _on_failed(self, err: str) -> None:
        if self._from_stale_worker():
            return
        self._live_tools_widget = None
        self._live_tool_events = []
        self._show_compacting(False)
        had_checkpoint = bool(self._pending_checkpoint)
        self._commit_pending_checkpoint(len(self._messages))
        self._add_bubble("system", f"Error: {err}")
        if had_checkpoint:
            self._persist_conversation()
        self.status_label.setText("")
        self._on_cmd_status(False, "")
        self._restore_buttons()

    def _restore_buttons(self) -> None:
        self.stop_btn.setEnabled(False)
        self._update_send_enabled(force=True)

    def eventFilter(self, obj, event) -> bool:
        if obj is self.input_box and event.type() == event.Type.KeyPress:
            if (
                event.key() == Qt.Key.Key_Return
                and event.modifiers() & Qt.KeyboardModifier.ControlModifier
            ):
                self._on_send()
                return True
        return super().eventFilter(obj, event)
