"""
Settings dialog for DevRoom.
Tabs:
  - AI       : default mode, tool mode, inline AI toggles, autonomy note
  - Models   : full model manager (library folder, shortcuts, load settings,
               async load/unload, open folder, refresh)
  - Hardware : detected hardware + inference backend
  - UI       : theme, font, Touch Mode (large UI + on-screen code keyboard)
  - Editor   : indentation, wrapping, diagnostics and saving behaviour
  - Terminal : font, scrollback, shell program, workspace following
  - Web & Search : preferred search engine, limits, network timeout
  - Backups  : automatic backup toggle, limits, cleanup actions
  - Storage  : data locations, conversation/memory cleanup
  - Updates  : auto-update, check now, changelog
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from PySide6.QtCore import QRectF, QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ai.hardware import detect_hardware
from app import storage
from app.config import DEFAULTS, get_config
from app.constants import (
    AIEditorMode,
    BACKUPS_DIR,
    Backend,
    CONFIG_FILE,
    CONVERSATIONS_DIR,
    LOGS_DIR,
    MEMORY_DIR,
    ToolMode,
    USER_DATA_ROOT,
)
from ui.common.icons import set_combo_icon, set_icon, set_tab_icon
from ui.theme_manager import (
    ACCENT_CHOICES,
    ACCENT_COLORS,
    DEFAULT_UI_FONT_SIZE,
    DENSITY_CHOICES,
    MAX_UI_FONT_SIZE,
    MIN_UI_FONT_SIZE,
    THEME_ORDER,
    THEMES,
    Theme,
    active_colors,
    active_look,
    apply_look,
    get_theme,
    is_light_theme,
    normalize_theme,
)
from ui.widgets.model_manager import ModelManagerPanel

logger = logging.getLogger(__name__)


class _UpdateDownloadWorker(QThread):
    """Download/verify/resume an update installer without blocking the UI."""

    progress = Signal(int, int)
    stage = Signal(str)
    finished_ok = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, release: Any, etag: Any = None, parent=None) -> None:
        super().__init__(parent)
        self._release = release
        self._etag = etag
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:  # noqa: D401 - QThread entry
        from app.updater.downloader import DownloadCancelled

        try:
            from app.updater.controller import download_and_stage

            pending = download_and_stage(
                self._release,
                etag=self._etag,
                progress=lambda done, total: self.progress.emit(int(done), int(total)),
                stage=lambda text: self.stage.emit(str(text)),
                cancel=self._cancel_event.is_set,
                inspect_signature=True,
            )
        except DownloadCancelled:
            self.cancelled.emit()
            return
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc) or type(exc).__name__)
            return
        if pending is None:
            reason = ""
            try:
                from app.updater.controller import last_stage_error

                reason = last_stage_error()
            except Exception:  # noqa: BLE001
                reason = ""
            self.failed.emit(
                reason
                or "The update could not be downloaded or verified. Check the update log for details."
            )
            return
        self.finished_ok.emit(pending)


class _Values:
    """Read-only config-like view over a plain dict (used by Restore Defaults)."""

    def __init__(self, data: dict[str, Any]) -> None:
        self._data = dict(data)

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def get_int(self, key: str, default: int = 0) -> int:
        try:
            return int(self._data.get(key, default))
        except (TypeError, ValueError):
            return default

    def get_bool(self, key: str, default: bool = False) -> bool:
        val = self._data.get(key, default)
        if isinstance(val, str):
            return val.lower() == "true"
        return bool(val)


class ThemeCard(QPushButton):
    """Clickable theme preview card drawn entirely with the card's own palette.

    It deliberately ignores the global stylesheet so every card shows its
    theme's colours (window, sidebar, syntax accents) even while another theme
    is active.
    """

    CARD_W = 238
    CARD_H = 126

    def __init__(self, theme: Theme, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self.key = theme.key
        self.setCheckable(True)
        self.setFlat(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(self.CARD_W, self.CARD_H)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip(f"{theme.name} — {theme.tagline}")
        self.setAccessibleName(f"{theme.name} theme")
        self.setAccessibleDescription(theme.tagline)

    def sizeHint(self) -> QSize:
        return QSize(self.CARD_W, self.CARD_H)

    def enterEvent(self, event) -> None:  # noqa: N802 (Qt API)
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 (Qt API)
        self.update()
        super().leaveEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802 (Qt API)
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802 (Qt API)
        self.update()
        super().focusOutEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt API)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        th = self.theme
        active = self.isChecked()
        hovered = self.underMouse()
        try:
            live = active_colors()
        except Exception:  # noqa: BLE001
            live = {}
        accent = live.get("accent", th.accent) if active else th.accent
        on_accent = live.get("on_accent", th.on_accent) if active else th.on_accent

        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        border_color = accent if (active or hovered or self.hasFocus()) else th.border
        painter.setPen(QPen(QColor(border_color), 2.0 if active else 1.0))
        painter.setBrush(QColor(th.base))
        painter.drawRoundedRect(rect, 10, 10)

        # ── Mini window mock: title dots, sidebar, syntax lines ────────
        pv = QRectF(12, 10, self.width() - 24, 64)
        painter.setPen(QPen(QColor(th.border), 1))
        painter.setBrush(QColor(th.bg))
        painter.drawRoundedRect(pv, 6, 6)

        painter.setPen(Qt.PenStyle.NoPen)
        for i, dot_color in enumerate((th.danger, th.warn, th.success)):
            painter.setBrush(QColor(dot_color))
            painter.drawEllipse(QRectF(pv.left() + 7 + i * 7, pv.top() + 5, 4.5, 4.5))

        sidebar = QRectF(pv.left() + 6, pv.top() + 15, 34, pv.height() - 21)
        painter.setBrush(QColor(th.surface))
        painter.drawRoundedRect(sidebar, 3, 3)
        painter.setBrush(QColor(th.muted))
        for i, width in enumerate((22, 14, 25, 18)):
            painter.drawRoundedRect(
                QRectF(sidebar.left() + 5, sidebar.top() + 5 + i * 8, width, 3), 1.5, 1.5
            )

        editor_left = pv.left() + 48
        editor_top = pv.top() + 17
        lines = (
            (th.accent, 6, 42),
            (th.success, 14, 54),
            (th.purple, 6, 26),
            (th.orange, 38, 18),
            (th.teal, 14, 46),
            (th.muted, 6, 32),
        )
        for i, (color, indent, width) in enumerate(lines):
            painter.setBrush(QColor(color))
            painter.drawRoundedRect(
                QRectF(editor_left + indent, editor_top + i * 7, width, 4), 2, 2
            )

        # ── Selected check badge ───────────────────────────────────────
        if active:
            size = 20.0
            badge = QRectF(self.width() - size - 8, 8, size, size)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(accent))
            painter.drawEllipse(badge)
            check_pen = QPen(QColor(on_accent), 2.0)
            check_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            check_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(check_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            cx, cy = badge.center().x(), badge.center().y()
            painter.drawLine(
                int(cx - 4), int(cy + 0.5), int(cx - 1), int(cy + 3.5)
            )
            painter.drawLine(
                int(cx - 1), int(cy + 3.5), int(cx + 4.5), int(cy - 3)
            )

        # ── Name + tagline ─────────────────────────────────────────────
        name_font = painter.font()
        name_font.setBold(True)
        name_font.setPixelSize(12)
        painter.setFont(name_font)
        painter.setPen(QColor(th.text))
        name_rect = QRectF(12, 80, self.width() - 24, 18)
        painter.drawText(
            name_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            painter.fontMetrics().elidedText(
                th.name, Qt.TextElideMode.ElideRight, int(name_rect.width())
            ),
        )

        tag_font = painter.font()
        tag_font.setBold(False)
        tag_font.setPixelSize(10)
        painter.setFont(tag_font)
        painter.setPen(QColor(th.muted))
        tag_rect = QRectF(12, 99, self.width() - 24, 16)
        painter.drawText(
            tag_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            painter.fontMetrics().elidedText(
                th.tagline, Qt.TextElideMode.ElideRight, int(tag_rect.width())
            ),
        )
        painter.end()


class SettingsDialog(QDialog):
    """Full settings dialog with a dedicated Models tab (library + load settings)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("DevRoom Settings")
        self.setMinimumSize(1040, 720)
        self.resize(1180, 800)
        self._config = get_config()
        self._hw = detect_hardware()
        # Manual update state (Updates tab).
        self._available_release: Any = None
        self._available_etag: Any = None
        self._update_worker: Any = None
        self._update_busy = False
        self._update_installing = False
        self._update_download_version = ""
        self._update_download_total = 0
        self._update_download_started = 0.0
        self._update_available_skipped = False
        self._update_available_mandatory = False
        # Live-preview state (UI tab): changes apply instantly and are rolled
        # back on Cancel; Save commits them to config.
        self._look_updating = False
        self._look_committed = False
        self._preview_dirty = False
        self._initial_look: dict[str, Any] = active_look()
        self._build_ui()
        self._apply_values(self._config)
        self._refresh_backup_usage()
        self._refresh_storage_summary()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_ai_tab(), "AI")
        self.models_panel = ModelManagerPanel(self._config, self._hw, self)
        self.tabs.addTab(self.models_panel, "Models")
        self.tabs.addTab(self._build_hardware_tab(), "Hardware")
        self.tabs.addTab(self._build_ui_tab(), "UI")
        self.tabs.addTab(self._build_editor_tab(), "Editor")
        self.tabs.addTab(self._build_terminal_tab(), "Terminal")
        self.tabs.addTab(self._build_web_tab(), "Web & Search")
        self.tabs.addTab(self._build_backup_tab(), "Backups")
        self.tabs.addTab(self._build_storage_tab(), "Storage")
        self.tabs.addTab(self._build_updates_tab(), "Updates")
        tab_icons = (
            ("sparkles", "accent"),
            ("box", "teal"),
            ("cpu", "purple"),
            ("palette", "pink"),
            ("code", "teal"),
            ("terminal", "accent"),
            ("globe", "purple"),
            ("archive", "warn"),
            ("database", "pink"),
            ("cloud-download", "teal"),
        )
        for index, (name, color) in enumerate(tab_icons):
            set_tab_icon(self.tabs, index, name, color, 16)
        layout.addWidget(self.tabs, stretch=1)

        btn_row = QHBoxLayout()
        self.restore_defaults_btn = QPushButton("Restore Defaults")
        set_icon(self.restore_defaults_btn, "rotate-ccw", None, 14)
        self.restore_defaults_btn.setToolTip(
            "Reset every option in this dialog to its default value.\n"
            "Nothing is saved until you click Save."
        )
        self.restore_defaults_btn.clicked.connect(self._on_restore_defaults)
        btn_row.addWidget(self.restore_defaults_btn)
        btn_row.addStretch()
        save_btn = QPushButton("Save")
        save_btn.setObjectName("primary")
        set_icon(save_btn, "check", "on-accent", 14)
        save_btn.clicked.connect(self._on_save)
        btn_row.addWidget(save_btn)
        cancel_btn = QPushButton("Cancel")
        set_icon(cancel_btn, "x", None, 14)
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)
        layout.addLayout(btn_row)

    # ── layout / style helpers ───────────────────────────────────────────
    @staticmethod
    def _is_light_theme() -> bool:
        try:
            return is_light_theme()
        except Exception:  # noqa: BLE001
            return False

    def _page(self) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(10)
        return page, outer

    def _scroll_tab(self, content: QWidget) -> QScrollArea:
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        area.viewport().setAutoFillBackground(False)
        area.setWidget(content)
        return area

    def _section_label(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("sectionLabel")
        return label

    def _note_label(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("noteLabel")
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return label

    def _new_form(self) -> QFormLayout:
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(8)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        return form

    @staticmethod
    def _select_combo_data(combo: QComboBox, value: Any, fallback: Any = None) -> None:
        idx = combo.findData(value)
        if idx < 0 and fallback is not None:
            idx = combo.findData(fallback)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    @staticmethod
    def _clamped_int(cfg: Any, key: str, default: int, minimum: int, maximum: int) -> int:
        try:
            value = int(cfg.get_int(key, default))
        except Exception:  # noqa: BLE001
            value = default
        return max(minimum, min(maximum, value))

    @staticmethod
    def _set_spin(spin: QSpinBox, value: int) -> None:
        try:
            number = int(value)
        except (TypeError, ValueError):
            number = spin.minimum()
        spin.setValue(max(spin.minimum(), min(spin.maximum(), number)))

    @staticmethod
    def _open_folder(path: Path) -> None:
        try:
            target = Path(path)
            target.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
        except Exception:  # noqa: BLE001
            logger.exception("Could not open folder %s", path)

    # ── AI ───────────────────────────────────────────────────────────────
    def _build_ai_tab(self) -> QWidget:
        w = QWidget()
        outer = QVBoxLayout(w)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(10)
        outer.addWidget(self._section_label("Assistant"))
        form = self._new_form()
        outer.addLayout(form)

        self.ai_mode = QComboBox()
        self.ai_mode.addItem("Chat (explanation + code)", AIEditorMode.CHAT.value)
        self.ai_mode.addItem("Editor (code only)", AIEditorMode.EDITOR.value)
        set_combo_icon(self.ai_mode, 0, "message-circle", "accent", 14)
        set_combo_icon(self.ai_mode, 1, "code", "teal", 14)
        form.addRow("Default AI mode:", self.ai_mode)

        self.tools_mode = QComboBox()
        self.tools_mode.addItem("Auto (model decides)", ToolMode.AUTO.value)
        self.tools_mode.addItem("Manual (you select)", ToolMode.MANUAL.value)
        set_combo_icon(self.tools_mode, 0, "magic-wand", "purple", 14)
        set_combo_icon(self.tools_mode, 1, "hand", "warn", 14)
        form.addRow("Tool selection:", self.tools_mode)

        self.agent_permissions = QComboBox()
        self.agent_permissions.addItem("Safe (read-only tools)", "safe")
        self.agent_permissions.addItem("Trusted (read, edit, shell — default)", "trusted")
        self.agent_permissions.addItem("Full (everything, including web)", "full")
        self.agent_permissions.setToolTip(
            "Policy enforced before every agent tool call:\n"
            "• Safe — only reading/searching is allowed; file edits, shell and web are refused.\n"
            "• Trusted — reading, editing and shell commands run; web tools follow the web toggle.\n"
            "• Full — every tool is allowed (web included).\n"
            "Every allowed/denied call is written to the agent audit log."
        )
        form.addRow("Agent permissions:", self.agent_permissions)

        self.shell_execution_mode = QComboBox()
        self.shell_execution_mode.addItem("Always ask (read-only whitelist auto-runs)", "always_ask")
        self.shell_execution_mode.addItem("Whitelist only (never prompt, deny others)", "whitelist_only")
        self.shell_execution_mode.addItem("Deny all shell commands", "deny_all")
        self.shell_execution_mode.setToolTip(
            "Approval policy for agent shell commands:\n"
            "• Always ask (default) — safe read-only commands (ls, cat, pwd, git status, "
            "git log, echo, which, python --version, ...) run directly; every other command "
            "shows Allow once / Allow always for this command / Deny.\n"
            "• Whitelist only — only whitelisted or previously allowed commands run; "
            "everything else is denied without prompting.\n"
            "• Deny all — no shell command is allowed.\n"
            "Decisions are logged in the agent audit log; 'Allow always' per-project entries "
            "are kept in DevRoom's user-data folder (not inside the project)."
        )
        form.addRow("Shell execution:", self.shell_execution_mode)

        self.rag_enabled = QCheckBox(
            "Use the local project index (RAG) to attach relevant code to agent prompts"
        )
        self.rag_enabled.setToolTip(
            "Builds/updates an incremental local index under the DevRoom data folder and "
            "attaches the most relevant snippets to each agent turn. No network access."
        )
        form.addRow(self.rag_enabled)

        outer.addWidget(self._section_label("Inline AI features"))
        inline_form = self._new_form()
        outer.addLayout(inline_form)

        self.inline_suggestions = QCheckBox("Enable inline code suggestions (ghost text)")
        self.inline_suggestions.setToolTip(
            "Shows dim AI ghost text while typing in the editor. Press Tab or Alt+Tab to accept, Esc to dismiss."
        )
        inline_form.addRow(self.inline_suggestions)

        self.inline_ghost_delay = QSpinBox()
        self.inline_ghost_delay.setRange(150, 5000)
        self.inline_ghost_delay.setSingleStep(50)
        self.inline_ghost_delay.setSuffix(" ms")
        self.inline_ghost_delay.setToolTip(
            "How long typing must pause before the editor asks the model for a suggestion."
        )
        inline_form.addRow("Suggestion delay:", self.inline_ghost_delay)
        self.inline_suggestions.toggled.connect(self.inline_ghost_delay.setEnabled)

        self.inline_debug = QCheckBox("Enable AI Debug (F9: scan and fix the active file)")
        self.inline_debug.setToolTip(
            "Allows Run → AI Debug Current File (F9) to analyze the active file and propose fixes."
        )
        inline_form.addRow(self.inline_debug)

        outer.addWidget(self._section_label("Web access"))
        self.allow_web = QCheckBox("Allow AI to search the web (DuckDuckGo)")
        self.allow_web.setToolTip(
            "When off, the assistant's web_search and web_fetch tools are hidden and refused."
        )
        outer.addWidget(self.allow_web)
        outer.addWidget(
            self._note_label(
                "Search engine, result count, page length limit and network timeout are configured "
                "in the Web & Search tab."
            )
        )

        outer.addWidget(self._section_label("Permissions"))
        self.cmd_status_note = QLabel(
            "Shell commands follow the Shell execution policy above: read-only whitelisted "
            "commands run directly; other commands ask for Allow once / Allow always / Deny "
            "(or are denied outright in Whitelist only / Deny all modes).\n"
            "The Agent permissions policy still applies: Safe = read-only, Trusted (default) = "
            "read/edit/shell, Full = everything. Shell approvals and decisions are logged in "
            "the agent audit log; 'Allow always' entries are saved in DevRoom's user-data "
            "folder under shell_allowlists (outside the project, so the agent cannot edit them)."
        )
        self.cmd_status_note.setWordWrap(True)
        self.cmd_status_note.setStyleSheet("color: #a6e3a1; font-size: 11px;")
        outer.addWidget(self.cmd_status_note)

        outer.addWidget(
            self._note_label(
                "Changes apply to open editors and the terminal immediately after clicking Save."
            )
        )
        outer.addStretch(1)
        return self._scroll_tab(w)

    def _build_hardware_tab(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)

        gpu = ", ".join(f"{g.name} ({g.vram_gb:.1f}GB)" for g in self._hw.gpus) or "None"
        info = QLabel(
            f"RAM: {self._hw.total_ram_gb:.1f} GB\n"
            f"CPU: {self._hw.cpu_cores} cores / {self._hw.cpu_threads} threads\n"
            f"GPU: {gpu}\n"
            f"Recommended backend: {self._hw.recommended_backend().value.upper()}"
        )
        info.setWordWrap(True)
        form.addRow("Detected:", info)

        self.backend = QComboBox()
        for b in Backend:
            self.backend.addItem(b.value.upper(), b.value)
            set_combo_icon(self.backend, self.backend.count() - 1, "chip", "accent", 14)
        idx = self.backend.findData(self._config.get("backend"))
        if idx >= 0:
            self.backend.setCurrentIndex(idx)
        self.backend.setToolTip(
            "Inference backend used to launch llama-server. AUTO picks the best "
            "available binary for your detected GPU."
        )
        form.addRow("Backend:", self.backend)

        note = QLabel(
            "Model load parameters (context size, GPU offload, threads, KV cache, "
            "MoE offload, architecture options, speculative decoding, ...) are configured "
            "in the Models tab → “Load Settings”."
        )
        note.setWordWrap(True)
        note.setObjectName("noteLabel")
        form.addRow(note)

        return w

    # ── UI ───────────────────────────────────────────────────────────────
    def _theme_for_card(self, key: str) -> Theme:
        """Return the Theme shown on a gallery card (``auto`` resolves now)."""
        if key == "auto":
            resolved = get_theme(normalize_theme("auto"))
            return replace(
                resolved,
                key="auto",
                name="Auto (Follow System)",
                tagline="Matches Windows dark / light mode",
            )
        return THEMES.get(key, THEMES["dark"])

    @staticmethod
    def _accent_swatch(name: str) -> QIcon:
        """Small painted colour dot used as the accent picker's item icon."""
        pm = QPixmap(16, 16)
        pm.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = active_colors()
        if name and name in ACCENT_COLORS:
            color = ACCENT_COLORS[name]["light" if is_light_theme() else "dark"]
        else:
            color = palette["accent"]
        painter.setPen(QPen(QColor(palette["border"]), 1))
        painter.setBrush(QColor(color))
        painter.drawEllipse(QRectF(1.5, 1.5, 13, 13))
        painter.end()
        return QIcon(pm)

    def _refresh_accent_icons(self) -> None:
        if not hasattr(self, "ui_accent"):
            return
        for index in range(self.ui_accent.count()):
            name = self.ui_accent.itemData(index) or ""
            self.ui_accent.setItemIcon(index, self._accent_swatch(name))

    def _build_ui_tab(self) -> QWidget:
        page, outer = self._page()

        outer.addWidget(self._section_label("Theme gallery"))
        outer.addWidget(
            self._note_label(
                "Click a theme to preview it live across DevRoom. Nothing is saved "
                "until you click Save; Cancel restores your previous look."
            )
        )

        self.theme_group = QButtonGroup(self)
        self.theme_group.setExclusive(True)
        self.theme_cards: dict[str, ThemeCard] = {}
        gallery = QGridLayout()
        gallery.setHorizontalSpacing(12)
        gallery.setVerticalSpacing(12)
        gallery.setContentsMargins(0, 4, 0, 4)
        card_keys = ["auto"] + list(THEME_ORDER)
        columns = 4
        for index, key in enumerate(card_keys):
            card = ThemeCard(self._theme_for_card(key), page)
            card.clicked.connect(self._on_look_control_changed)
            self.theme_group.addButton(card)
            self.theme_cards[key] = card
            gallery.addWidget(card, index // columns, index % columns)
        for column in range(columns):
            gallery.setColumnStretch(column, 1)
        outer.addLayout(gallery)

        outer.addWidget(self._section_label("Personalize"))
        form = self._new_form()

        self.ui_accent = QComboBox()
        for name, label in ACCENT_CHOICES:
            self.ui_accent.addItem(label, name)
        self._refresh_accent_icons()
        self.ui_accent.setToolTip(
            "Override the theme's highlight colour for buttons, focus rings, tabs and "
            "syntax accents. Choose 'Theme default' to use each theme's own signature accent."
        )
        self.ui_accent.currentIndexChanged.connect(self._on_look_control_changed)
        form.addRow("Accent colour:", self.ui_accent)

        self.ui_density = QComboBox()
        for key, label in DENSITY_CHOICES:
            self.ui_density.addItem(label, key)
        self.ui_density.setToolTip(
            "Controls padding and spacing of menus, toolbar, tabs, inputs and lists."
        )
        self.ui_density.currentIndexChanged.connect(self._on_look_control_changed)
        form.addRow("Interface density:", self.ui_density)

        radius_row = QHBoxLayout()
        radius_row.setContentsMargins(0, 0, 0, 0)
        radius_row.setSpacing(10)
        self.ui_radius = QSlider(Qt.Orientation.Horizontal)
        self.ui_radius.setRange(0, 16)
        self.ui_radius.setSingleStep(1)
        self.ui_radius.setPageStep(2)
        self.ui_radius.setToolTip(
            "Roundness of buttons, inputs, menus and popups (0 = square, 16 = pill-like)."
        )
        self.ui_radius.valueChanged.connect(self._on_radius_changed)
        self.ui_radius_value = QLabel("6 px")
        self.ui_radius_value.setObjectName("noteLabel")
        self.ui_radius_value.setMinimumWidth(44)
        self.ui_radius_value.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        radius_row.addWidget(self.ui_radius, stretch=1)
        radius_row.addWidget(self.ui_radius_value)
        form.addRow("Corner radius:", radius_row)

        self.ui_font_size = QSpinBox()
        self.ui_font_size.setRange(MIN_UI_FONT_SIZE, MAX_UI_FONT_SIZE)
        self.ui_font_size.setSuffix(" px")
        self.ui_font_size.setToolTip(
            "Base interface font size for menus, panels, dialogs and lists. "
            "The code editor and terminal keep their own font sizes (see below)."
        )
        self.ui_font_size.valueChanged.connect(self._on_look_control_changed)
        form.addRow("Interface font size:", self.ui_font_size)

        self.touch_mode = QCheckBox(
            "Enable Touch Mode (large touch-friendly UI + on-screen programming keyboard)"
        )
        self.touch_mode.setChecked(self._config.get_bool("touch_mode"))
        self.touch_mode.setToolTip(
            "Makes buttons, tabs, inputs, scrollbars and the file tree finger-friendly, "
            "and opens a custom programming keyboard whenever you tap a text input."
        )
        self.touch_mode.toggled.connect(self._on_look_control_changed)
        form.addRow(self.touch_mode)
        outer.addLayout(form)

        outer.addWidget(
            self._note_label(
                "In Touch Mode, tapping the editor or any text field pops up DevRoom's "
                "code keyboard with quick symbols, sticky Shift/Ctrl/Alt, arrows, Tab and Enter."
            )
        )

        outer.addWidget(self._section_label("Code editor"))
        editor_form = self._new_form()
        self.font_family = QLineEdit(self._config.get("font_family") or "")
        self.font_family.setPlaceholderText("Auto-detect")
        self.font_family.setToolTip(
            "Monospace font used by the code editor. Leave empty to auto-detect a programming font."
        )
        editor_form.addRow("Editor font family:", self.font_family)

        self.font_size = QSpinBox()
        self.font_size.setRange(8, 32)
        self.font_size.setValue(self._config.get_int("font_size", 11))
        editor_form.addRow("Editor font size:", self.font_size)
        outer.addLayout(editor_form)

        outer.addStretch(1)
        return self._scroll_tab(page)

    # ── Editor ───────────────────────────────────────────────────────────
    def _build_editor_tab(self) -> QWidget:
        page, outer = self._page()

        outer.addWidget(self._section_label("Indentation & typing"))
        form = self._new_form()
        self.editor_tab_size = QSpinBox()
        self.editor_tab_size.setRange(2, 8)
        self.editor_tab_size.setSuffix(" spaces")
        self.editor_tab_size.setToolTip(
            "Number of spaces inserted by Tab and used for auto-indent and indentation guides."
        )
        form.addRow("Tab size:", self.editor_tab_size)

        self.editor_auto_indent = QCheckBox("Auto-indent new lines (extra indent after ':')")
        self.editor_auto_indent.setToolTip(
            "Pressing Enter after a block opener such as 'if ...:' or 'def ...:' indents the new line by one tab level."
        )
        form.addRow(self.editor_auto_indent)

        self.editor_auto_close_pairs = QCheckBox(
            "Auto-close brackets and quotes  ()  []  {}  \"\"  ''"
        )
        self.editor_auto_close_pairs.setToolTip(
            "Typing an opening bracket or quote inserts its closing partner and places the cursor between them."
        )
        form.addRow(self.editor_auto_close_pairs)
        outer.addLayout(form)

        outer.addWidget(self._section_label("Display"))
        display_form = self._new_form()
        self.editor_word_wrap = QCheckBox("Wrap long lines to the editor width")
        display_form.addRow(self.editor_word_wrap)

        self.editor_diagnostics = QCheckBox(
            "Show live Python diagnostics (red squiggles + hover messages)"
        )
        self.editor_diagnostics.setToolTip(
            "Analyzes the active Python file while you type and underlines detected errors."
        )
        display_form.addRow(self.editor_diagnostics)
        outer.addLayout(display_form)

        outer.addWidget(self._section_label("Saving"))
        save_form = self._new_form()
        self.editor_trim_whitespace = QCheckBox("Trim trailing whitespace when saving")
        save_form.addRow(self.editor_trim_whitespace)

        self.editor_auto_save = QCheckBox("Auto-save modified files")
        self.editor_auto_save.setToolTip(
            "Silently saves modified files that already exist on disk. Never creates new files."
        )
        save_form.addRow(self.editor_auto_save)

        self.editor_auto_save_interval = QSpinBox()
        self.editor_auto_save_interval.setRange(5, 600)
        self.editor_auto_save_interval.setSuffix(" s")
        save_form.addRow("Auto-save interval:", self.editor_auto_save_interval)
        self.editor_auto_save.toggled.connect(self.editor_auto_save_interval.setEnabled)
        outer.addLayout(save_form)

        outer.addWidget(
            self._note_label(
                "Editor font family and size are configured in the UI tab. "
                "Changes apply immediately to open editors after clicking Save."
            )
        )
        outer.addStretch(1)
        return self._scroll_tab(page)

    # ── Terminal ─────────────────────────────────────────────────────────
    def _build_terminal_tab(self) -> QWidget:
        page, outer = self._page()

        outer.addWidget(self._section_label("Appearance"))
        form = self._new_form()
        self.terminal_font_family = QLineEdit()
        self.terminal_font_family.setPlaceholderText("Cascadia Code")
        form.addRow("Font family:", self.terminal_font_family)

        self.terminal_font_size = QSpinBox()
        self.terminal_font_size.setRange(6, 48)
        self.terminal_font_size.setSuffix(" pt")
        form.addRow("Font size:", self.terminal_font_size)

        self.terminal_scrollback = QSpinBox()
        self.terminal_scrollback.setRange(100, 200000)
        self.terminal_scrollback.setSingleStep(500)
        self.terminal_scrollback.setSuffix(" lines")
        self.terminal_scrollback.setToolTip(
            "Maximum number of output lines kept in the terminal; older lines are discarded first."
        )
        form.addRow("Scrollback:", self.terminal_scrollback)
        outer.addLayout(form)

        outer.addWidget(self._section_label("Shell"))
        shell_form = self._new_form()
        self.terminal_shell = QLineEdit()
        self.terminal_shell.setPlaceholderText("Auto (cmd.exe on Windows, /bin/sh elsewhere)")
        self.terminal_shell.setToolTip(
            "Executable used for shell commands entered in the terminal.\n"
            "Leave empty for the system default. PowerShell (powershell.exe / pwsh.exe) "
            "receives -Command; other programs receive /c on Windows and -c elsewhere."
        )
        shell_form.addRow("Shell executable:", self.terminal_shell)

        self.terminal_follow_workspace = QCheckBox(
            "Follow workspace folder when a project is opened"
        )
        shell_form.addRow(self.terminal_follow_workspace)
        outer.addLayout(shell_form)

        outer.addWidget(
            self._note_label(
                "The built-in terminal runs Python files with the configured Python interpreter and "
                "passes other commands to the shell above. Changes apply to the open terminal after clicking Save."
            )
        )
        outer.addStretch(1)
        return self._scroll_tab(page)

    # ── Web & Search ─────────────────────────────────────────────────────
    def _build_web_tab(self) -> QWidget:
        page, outer = self._page()

        outer.addWidget(self._section_label("Web search"))
        form = self._new_form()
        self.search_engine = QComboBox()
        self.search_engine.addItem("DuckDuckGo (with Bing & Wikipedia fallbacks)", "duckduckgo")
        self.search_engine.addItem("Bing (with DuckDuckGo & Wikipedia fallbacks)", "bing")
        self.search_engine.addItem("Wikipedia (with DuckDuckGo & Bing fallbacks)", "wikipedia")
        set_combo_icon(self.search_engine, 0, "search", "accent", 14)
        set_combo_icon(self.search_engine, 1, "globe", "purple", 14)
        set_combo_icon(self.search_engine, 2, "book-open", "teal", 14)
        self.search_engine.setToolTip(
            "Preferred free provider. If it fails or returns nothing, the remaining free providers are tried automatically."
        )
        form.addRow("Preferred engine:", self.search_engine)

        self.web_search_max_results = QSpinBox()
        self.web_search_max_results.setRange(1, 10)
        self.web_search_max_results.setSuffix(" results")
        self.web_search_max_results.setToolTip(
            "Default result count for web_search when the AI does not ask for a specific number (1–10)."
        )
        form.addRow("Default results:", self.web_search_max_results)
        outer.addLayout(form)

        outer.addWidget(self._section_label("Page fetching & network"))
        fetch_form = self._new_form()
        self.web_fetch_max_chars = QSpinBox()
        self.web_fetch_max_chars.setRange(500, 30000)
        self.web_fetch_max_chars.setSingleStep(500)
        self.web_fetch_max_chars.setSuffix(" chars")
        self.web_fetch_max_chars.setToolTip(
            "Default limit on readable text returned by web_fetch (500–30,000 characters)."
        )
        fetch_form.addRow("Default page text limit:", self.web_fetch_max_chars)

        self.web_request_timeout = QSpinBox()
        self.web_request_timeout.setRange(3, 120)
        self.web_request_timeout.setSuffix(" s")
        self.web_request_timeout.setToolTip(
            "How long a single search or page download may wait before timing out (3–120 seconds)."
        )
        fetch_form.addRow("Network timeout:", self.web_request_timeout)
        outer.addLayout(fetch_form)

        outer.addWidget(
            self._note_label(
                "Web search and page fetching are free and need no API key. "
                "Use “Allow AI to search the web” in the AI tab to turn web access on or off for the assistant."
            )
        )
        outer.addStretch(1)
        return self._scroll_tab(page)

    # ── Backups ──────────────────────────────────────────────────────────
    def _build_backup_tab(self) -> QWidget:
        page, outer = self._page()

        outer.addWidget(self._section_label("Automatic backups"))
        self.backups_enabled = QCheckBox(
            "Enable automatic backups before files are modified or deleted"
        )
        self.backups_enabled.toggled.connect(self._update_backup_controls_enabled)
        outer.addWidget(self.backups_enabled)
        outer.addWidget(
            self._note_label(
                f"Any file modified, overwritten or deleted through DevRoom (under the per-file limit) "
                f"is copied first. Backups are stored in {BACKUPS_DIR}."
            )
        )

        outer.addWidget(self._section_label("Limits"))
        form = self._new_form()
        self.backup_retention_days = QSpinBox()
        self.backup_retention_days.setRange(1, 365)
        self.backup_retention_days.setSuffix(" days")
        form.addRow("Keep backups for:", self.backup_retention_days)

        self.backup_max_total_mb = QSpinBox()
        self.backup_max_total_mb.setRange(50, 10240)
        self.backup_max_total_mb.setSingleStep(50)
        self.backup_max_total_mb.setSuffix(" MB")
        form.addRow("Total backups size cap:", self.backup_max_total_mb)

        self.backup_max_file_mb = QSpinBox()
        self.backup_max_file_mb.setRange(1, 2048)
        self.backup_max_file_mb.setSuffix(" MB")
        form.addRow("Skip files larger than:", self.backup_max_file_mb)
        outer.addLayout(form)

        outer.addWidget(self._section_label("Backups folder"))
        self.backup_usage_label = self._note_label("")
        outer.addWidget(self.backup_usage_label)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.open_backups_btn = QPushButton("Open backups folder")
        set_icon(self.open_backups_btn, "folder-open", "accent", 14)
        self.open_backups_btn.clicked.connect(lambda: self._open_folder(BACKUPS_DIR))
        actions.addWidget(self.open_backups_btn)

        self.cleanup_backups_btn = QPushButton("Clean up expired backups")
        set_icon(self.cleanup_backups_btn, "refresh", "warn", 14)
        self.cleanup_backups_btn.setToolTip(
            "Deletes backups older than the retention period above and trims the oldest files "
            "until the total size cap is met (uses the values currently shown in this tab)."
        )
        self.cleanup_backups_btn.clicked.connect(self._on_cleanup_backups)
        actions.addWidget(self.cleanup_backups_btn)

        self.clear_backups_btn = QPushButton("Delete all backups")
        set_icon(self.clear_backups_btn, "trash", "danger", 14)
        self.clear_backups_btn.clicked.connect(self._on_clear_backups)
        actions.addWidget(self.clear_backups_btn)
        actions.addStretch(1)
        outer.addLayout(actions)

        self.backup_status = self._note_label("")
        outer.addWidget(self.backup_status)
        outer.addStretch(1)
        return self._scroll_tab(page)

    def _update_backup_controls_enabled(self, *_args) -> None:
        enabled = self.backups_enabled.isChecked()
        for spin in (
            self.backup_retention_days,
            self.backup_max_total_mb,
            self.backup_max_file_mb,
        ):
            spin.setEnabled(enabled)

    def _refresh_backup_usage(self) -> None:
        try:
            total, count = storage.dir_stats(BACKUPS_DIR)
        except Exception:  # noqa: BLE001
            total, count = 0, 0
        if hasattr(self, "backup_usage_label"):
            self.backup_usage_label.setText(
                f"Folder: {BACKUPS_DIR}\n"
                f"Currently stored: {storage.format_bytes(total)} in {count} file(s)."
            )

    def _on_cleanup_backups(self) -> None:
        try:
            from core.file_ops import prune_backups_now

            removed = prune_backups_now(
                retention_days=self.backup_retention_days.value(),
                max_total_bytes=self.backup_max_total_mb.value() * 1024 * 1024,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Backup cleanup failed")
            self.backup_status.setText(f"Cleanup failed: {exc}")
            return
        self._refresh_backup_usage()
        self._refresh_storage_summary()
        self.backup_status.setText(f"Removed {removed} expired or oversized backup file(s).")

    def _on_clear_backups(self) -> None:
        if QMessageBox.question(
            self,
            "Delete all backups",
            f"Delete every backup file in:\n{BACKUPS_DIR}\n\nThis cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            from core.file_ops import clear_all_backups

            removed = clear_all_backups()
        except Exception as exc:  # noqa: BLE001
            logger.exception("Could not delete backups")
            self.backup_status.setText(f"Could not delete backups: {exc}")
            return
        self._refresh_backup_usage()
        self._refresh_storage_summary()
        self.backup_status.setText(f"Deleted {removed} backup file(s).")

    # ── Storage ──────────────────────────────────────────────────────────
    def _build_storage_tab(self) -> QWidget:
        page, outer = self._page()

        outer.addWidget(self._section_label("Data locations"))
        self.storage_summary = self._note_label("")
        outer.addWidget(self.storage_summary)

        locations = QHBoxLayout()
        locations.setSpacing(8)
        open_data_btn = QPushButton("Open data folder")
        set_icon(open_data_btn, "folder-open", "accent", 14)
        open_data_btn.clicked.connect(lambda: self._open_folder(USER_DATA_ROOT))
        locations.addWidget(open_data_btn)

        open_conversations_btn = QPushButton("Open conversations folder")
        set_icon(open_conversations_btn, "folder-open", "accent", 14)
        open_conversations_btn.clicked.connect(lambda: self._open_folder(CONVERSATIONS_DIR))
        locations.addWidget(open_conversations_btn)

        open_logs_btn = QPushButton("Open logs folder")
        set_icon(open_logs_btn, "folder-open", "accent", 14)
        open_logs_btn.clicked.connect(lambda: self._open_folder(LOGS_DIR))
        locations.addWidget(open_logs_btn)
        locations.addStretch(1)
        outer.addLayout(locations)

        outer.addWidget(self._section_label("Cleanup"))
        cleanup = QHBoxLayout()
        cleanup.setSpacing(8)
        self.clear_conversations_btn = QPushButton("Delete all conversations")
        set_icon(self.clear_conversations_btn, "message-circle", "danger", 14)
        self.clear_conversations_btn.clicked.connect(self._on_clear_conversations)
        cleanup.addWidget(self.clear_conversations_btn)

        self.clear_memory_btn = QPushButton("Clear saved memory")
        set_icon(self.clear_memory_btn, "brain", "danger", 14)
        self.clear_memory_btn.setToolTip(
            "Forgets values stored by the AI (remember/recall) and saved project references."
        )
        self.clear_memory_btn.clicked.connect(self._on_clear_memory)
        cleanup.addWidget(self.clear_memory_btn)
        cleanup.addStretch(1)
        outer.addLayout(cleanup)

        outer.addWidget(
            self._note_label(
                "Delete all conversations removes every saved chat history (the AI panel starts a new chat). "
                "Clear saved memory removes remembered facts and project references. "
                "Neither action deletes your project files, models, settings or backups.\n"
                "Use “Restore Defaults” at the bottom of this dialog to reset all options; "
                "nothing is saved until you click Save."
            )
        )
        self.storage_status = self._note_label("")
        outer.addWidget(self.storage_status)
        outer.addStretch(1)
        return self._scroll_tab(page)

    def _refresh_storage_summary(self) -> None:
        if not hasattr(self, "storage_summary"):
            return
        conv_bytes, conv_count = storage.dir_stats(CONVERSATIONS_DIR)
        mem_bytes, mem_count = storage.dir_stats(MEMORY_DIR)
        backup_bytes, backup_count = storage.dir_stats(BACKUPS_DIR)
        log_bytes, log_count = storage.dir_stats(LOGS_DIR)
        self.storage_summary.setText(
            f"Data folder: {USER_DATA_ROOT}\n"
            f"Settings file: {CONFIG_FILE}\n"
            f"Conversations: {conv_count} file(s) · {storage.format_bytes(conv_bytes)}\n"
            f"Memory: {mem_count} file(s) · {storage.format_bytes(mem_bytes)}\n"
            f"Backups: {backup_count} file(s) · {storage.format_bytes(backup_bytes)}\n"
            f"Logs: {log_count} file(s) · {storage.format_bytes(log_bytes)}"
        )

    def _on_clear_conversations(self) -> None:
        if QMessageBox.question(
            self,
            "Delete all conversations",
            "Delete every saved conversation and start a fresh chat?\nThis cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        panel = getattr(self.parent(), "ai_panel", None)
        if panel is not None and hasattr(panel, "clear_all_conversations"):
            try:
                removed = panel.clear_all_conversations()
            except Exception as exc:  # noqa: BLE001
                logger.exception("Could not clear conversations")
                self.storage_status.setText(f"Could not delete conversations: {exc}")
                return
            if removed < 0:
                self.storage_status.setText(
                    "An AI response is still running. Wait for it to finish or cancel it first."
                )
                return
        else:
            removed = storage.clear_files(CONVERSATIONS_DIR, "*.json")
            try:
                from agent.compaction import checkpoint_dir

                storage.clear_directory(checkpoint_dir())
            except Exception:  # noqa: BLE001
                logger.debug("Could not clear saved context files", exc_info=True)
        self._refresh_storage_summary()
        self._refresh_backup_usage()
        self.storage_status.setText(f"Deleted {removed} conversation(s).")

    def _on_clear_memory(self) -> None:
        if QMessageBox.question(
            self,
            "Clear saved memory",
            "Forget every value stored by the AI (remember/recall) and all saved project references?\n"
            "This cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            from memory.json_store import get_json_store

            get_json_store().clear_global()
        except Exception as exc:  # noqa: BLE001
            logger.exception("Could not clear saved memory")
            self.storage_status.setText(f"Could not clear saved memory: {exc}")
            return
        self._refresh_storage_summary()
        self.storage_status.setText("Saved memory cleared.")

    # ── Updates ──────────────────────────────────────────────────────────
    def _build_updates_tab(self) -> QWidget:
        from app.version import APP_VERSION, GITHUB_RELEASES_PAGE, TAGLINE

        w = QWidget()
        form = QFormLayout(w)

        version_label = QLabel(f"<b>DevRoom v{APP_VERSION}</b> &nbsp;·&nbsp; {TAGLINE}")
        version_label.setTextFormat(Qt.TextFormat.RichText)
        form.addRow("Installed version:", version_label)

        self.auto_update = QCheckBox("Install updates automatically (silent)")
        self.auto_update.setChecked(self._config.get_bool("auto_update", True))
        self.auto_update.setToolTip(
            "When DevRoom starts it checks GitHub Releases in the background.\n"
            "A newer version is downloaded, verified (SHA-256) and installed\n"
            "silently the next time the app closes — no prompts, no UAC."
        )
        form.addRow(self.auto_update)

        self.update_channel = QComboBox()
        self.update_channel.addItem("Stable (released versions)", "stable")
        self.update_channel.addItem("Beta (includes pre-releases)", "beta")
        self.update_channel.setToolTip(
            "Stable only installs normal releases. Beta also considers GitHub pre-releases."
        )
        form.addRow("Update channel:", self.update_channel)

        self.verify_signature = QCheckBox(
            "Require a valid Windows Authenticode signature on downloaded updates"
        )
        self.verify_signature.setToolTip(
            "Extra safety: refuse an update installer whose Authenticode signature is not valid. "
            "SHA-256 checksum verification is always enforced."
        )
        form.addRow(self.verify_signature)

        note = QLabel(
            "Updates are downloaded from\n"
            f"{GITHUB_RELEASES_PAGE}\n"
            "on startup and verified before they are installed. After an update,\n"
            "the release notes are shown once on the first launch of the new version.\n"
            "Manual update: Check for Update → Update Now! shows download progress,\n"
            "then closes DevRoom, installs silently and restarts automatically.\n"
            "Run DevRoom with --no-update-check to disable the startup check for one session."
        )
        note.setWordWrap(True)
        note.setObjectName("noteLabel")
        note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("How it works:", note)

        check_row = QHBoxLayout()
        self.check_updates_btn = QPushButton("Check for Updates")
        set_icon(self.check_updates_btn, "cloud-download", "teal", 14)
        self.check_updates_btn.clicked.connect(self._on_check_updates_now)
        check_row.addWidget(self.check_updates_btn)

        self.update_now_btn = QPushButton("Update Now!")
        self.update_now_btn.setObjectName("primary")
        set_icon(self.update_now_btn, "play", "on-accent", 14)
        self.update_now_btn.setToolTip(
            "Download the new version with a progress bar, then install it silently "
            "without any setup wizard and restart DevRoom."
        )
        self.update_now_btn.clicked.connect(self._on_update_now)
        self.update_now_btn.setEnabled(False)
        self.update_now_btn.setVisible(False)
        check_row.addWidget(self.update_now_btn)

        self.remind_later_btn = QPushButton("Remind Me Later")
        self.remind_later_btn.setToolTip("Hide this update for 24 hours; DevRoom will remind you again later.")
        self.remind_later_btn.clicked.connect(self._on_remind_later)
        self.remind_later_btn.setVisible(False)
        check_row.addWidget(self.remind_later_btn)

        self.skip_version_btn = QPushButton("Skip This Version")
        self.skip_version_btn.setToolTip("Do not offer this version again (you can still install it manually).")
        self.skip_version_btn.clicked.connect(self._on_skip_version)
        self.skip_version_btn.setVisible(False)
        check_row.addWidget(self.skip_version_btn)

        self.show_changelog_btn = QPushButton("What's new in this version")
        set_icon(self.show_changelog_btn, "sparkles", "accent", 14)
        self.show_changelog_btn.clicked.connect(self._on_show_current_changelog)
        self.show_changelog_btn.setEnabled(bool(self._current_notes()))
        check_row.addWidget(self.show_changelog_btn)
        check_row.addStretch()
        form.addRow("Updates:", check_row)

        self.update_status = QLabel("")
        self.update_status.setWordWrap(True)
        self.update_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("", self.update_status)

        self.update_security_label = QLabel("")
        self.update_security_label.setWordWrap(True)
        self.update_security_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.update_security_label.setStyleSheet("color: #a6adc8; font-size: 11px;")
        self.update_security_label.setVisible(False)
        form.addRow("", self.update_security_label)

        self.update_notes_btn = QPushButton("What's new in this update")
        self.update_notes_btn.setCheckable(True)
        self.update_notes_btn.setVisible(False)
        self.update_notes_btn.toggled.connect(self._on_toggle_update_notes)
        form.addRow("", self.update_notes_btn)

        self.update_notes_view = QTextBrowser()
        self.update_notes_view.setOpenExternalLinks(True)
        self.update_notes_view.setMaximumHeight(190)
        self.update_notes_view.setStyleSheet("QTextBrowser { padding: 6px 10px; border-radius: 6px; }")
        self.update_notes_view.setVisible(False)
        form.addRow("", self.update_notes_view)

        self.update_stage_label = QLabel("")
        self.update_stage_label.setObjectName("noteLabel")
        self.update_stage_label.setWordWrap(True)
        self.update_stage_label.setVisible(False)
        form.addRow("", self.update_stage_label)

        progress_row = QHBoxLayout()
        self.update_progress = QProgressBar()
        self.update_progress.setRange(0, 100)
        self.update_progress.setValue(0)
        self.update_progress.setTextVisible(True)
        self.update_progress.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.update_progress.setMinimumHeight(26)
        self.update_progress.setFormat("Downloading update… %p%")
        self.update_progress.setVisible(False)
        self.update_progress.setStyleSheet(self._update_progress_style(installing=False))
        progress_row.addWidget(self.update_progress, 1)

        self.cancel_update_btn = QPushButton("Cancel")
        self.cancel_update_btn.setToolTip("Cancel the download; the partial file is kept so you can resume later.")
        self.cancel_update_btn.clicked.connect(self._on_cancel_update)
        self.cancel_update_btn.setVisible(False)
        progress_row.addWidget(self.cancel_update_btn)
        form.addRow("", progress_row)

        actions_row = QHBoxLayout()
        self.retry_update_btn = QPushButton("Try Again")
        self.retry_update_btn.clicked.connect(self._on_update_now)
        self.retry_update_btn.setVisible(False)
        actions_row.addWidget(self.retry_update_btn)
        self.view_update_log_btn = QPushButton("View Update Log")
        self.view_update_log_btn.clicked.connect(self._on_open_update_log)
        self.view_update_log_btn.setVisible(False)
        actions_row.addWidget(self.view_update_log_btn)
        actions_row.addStretch()
        form.addRow("", actions_row)

        self.verify_signature.toggled.connect(lambda _c: self._refresh_update_security_label())
        return w

    def _update_progress_style(self, *, installing: bool) -> str:
        colors = active_colors()
        text_color = colors["on_accent"] if installing else colors["text"]
        return (
            "QProgressBar {"
            f" background-color: {colors['base']}; color: {text_color};"
            f" border: 1px solid {colors['border']}; border-radius: 6px;"
            " min-height: 26px; font-size: 12px; font-weight: 600;"
            " text-align: center;"
            "}"
            "QProgressBar::chunk {"
            f" background-color: {colors['accent']}; border-radius: 5px;"
            "}"
        )

    def _reset_update_progress(self) -> None:
        self.update_progress.setRange(0, 100)
        self.update_progress.setValue(0)
        self.update_progress.setFormat("Downloading update… %p%")
        self.update_progress.setVisible(False)
        self.update_progress.setStyleSheet(self._update_progress_style(installing=False))
        self.update_stage_label.setText("")
        self.update_stage_label.setVisible(False)
        self.cancel_update_btn.setVisible(False)
        self.cancel_update_btn.setEnabled(True)
        self._update_download_started = 0.0

    def _set_update_controls_enabled(self, enabled: bool) -> None:
        for widget in (
            self.check_updates_btn,
            self.auto_update,
            self.update_channel,
            self.verify_signature,
        ):
            widget.setEnabled(enabled)
        self.show_changelog_btn.setEnabled(enabled and bool(self._current_notes()))
        if enabled:
            self.check_updates_btn.setEnabled(True)
            # The Update Now! button is only usable while a release is offered.
            self.update_now_btn.setEnabled(self._available_release is not None)
            self.remind_later_btn.setEnabled(not self._update_available_mandatory)
            self.skip_version_btn.setEnabled(not self._update_available_mandatory)
        else:
            self.update_now_btn.setEnabled(False)
            self.remind_later_btn.setEnabled(False)
            self.skip_version_btn.setEnabled(False)

    def _on_toggle_update_notes(self, checked: bool) -> None:
        has_notes = bool(self.update_notes_view.toPlainText().strip())
        self.update_notes_view.setVisible(bool(checked) and has_notes)

    def _update_log_path(self) -> Path:
        try:
            from app.updater.installer import INSTALL_LOG

            return Path(INSTALL_LOG)
        except Exception:  # noqa: BLE001
            return LOGS_DIR / "updater-install.log"

    def _on_open_update_log(self) -> None:
        log_path = self._update_log_path()
        target = log_path if log_path.exists() else log_path.parent
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _refresh_update_security_label(self, pending: object = None) -> None:
        release = self._available_release
        parts: list[str] = []
        color = "#a6adc8"
        if isinstance(pending, dict):
            sha = str(pending.get("sha256") or "")
            parts.append(f"SHA-256 verified: {sha[:16]}…" if sha else "SHA-256 checksum verified")
            signature = pending.get("signature")
            if isinstance(signature, dict) and signature.get("supported"):
                if signature.get("ok"):
                    signer = str(signature.get("signer") or "").strip()
                    short_signer = signer.split(",")[0] if signer else "valid signature"
                    parts.append(f"Authenticode: Valid ({short_signer})")
                    color = "#a6e3a1"
                else:
                    parts.append(f"Authenticode: {signature.get('status') or 'Not signed'}")
                    color = "#f9e2af"
            elif isinstance(signature, dict):
                parts.append("Authenticode: not available on this platform")
            else:
                parts.append("Authenticode: not checked")
        elif release is not None:
            parts.append("SHA-256 checksum verification is always enforced")
            if self.verify_signature.isChecked():
                parts.append("Windows Authenticode signature required")
            else:
                parts.append("Authenticode signature will be inspected after download")
            if getattr(release, "delta_name", None):
                size = getattr(release, "delta_size", 0) or 0
                delta_txt = f" ({size / 1048576:.1f} MB)" if size else ""
                parts.append(f"Delta patch available{delta_txt}; verified full installer is used for the silent update")
        if parts:
            self.update_security_label.setText("Security: " + " · ".join(parts))
            self.update_security_label.setStyleSheet(f"color: {color}; font-size: 11px;")
            self.update_security_label.setVisible(True)
        else:
            self.update_security_label.setText("")
            self.update_security_label.setVisible(False)

    def _current_notes(self) -> str:
        try:
            from app.updater import notes_for_current_version

            return notes_for_current_version()
        except Exception:  # noqa: BLE001
            return ""

    def _on_show_current_changelog(self) -> None:
        from app.version import APP_VERSION, GITHUB_RELEASES_PAGE
        from app.updater import show_changelog_dialog

        notes = self._current_notes()
        if notes:
            show_changelog_dialog(self, APP_VERSION, notes, GITHUB_RELEASES_PAGE)

    def _package_update_prefs(self) -> tuple[bool, bool, float]:
        """Return ``(skipped, snoozed, snooze_until)`` for the offered release."""
        release = self._available_release
        try:
            from app.updater.versioning import version_key

            cfg = get_config()
            target = version_key(getattr(release, "version", ""))
            skipped = bool(target) and (
                version_key(cfg.get("skipped_update_version", "")) == target
            )
            snooze_version = version_key(cfg.get("update_snooze_version", ""))
            try:
                until = float(cfg.get("update_snooze_until", 0.0) or 0.0)
            except (TypeError, ValueError):
                until = 0.0
            snoozed = bool(target) and snooze_version == target and until > time.time()
            return skipped, snoozed, until
        except Exception:  # noqa: BLE001
            return False, False, 0.0

    def _clear_update_deferral(self) -> None:
        try:
            from app.updater.versioning import version_key

            cfg = get_config()
            version = version_key(self._update_download_version)
            if version and version_key(cfg.get("skipped_update_version", "")) == version:
                cfg.set("skipped_update_version", "")
            if version and version_key(cfg.get("update_snooze_version", "")) == version:
                cfg.set("update_snooze_version", "")
                cfg.set("update_snooze_until", 0.0)
        except Exception:  # noqa: BLE001
            logger.debug("Could not clear update deferral", exc_info=True)

    def _on_check_updates_now(self) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        from app.updater import check_now
        from app.version import APP_VERSION, GITHUB_RELEASES_PAGE

        if self._update_busy or self._update_installing:
            return
        self._available_release = None
        self._available_etag = None
        self._update_available_skipped = False
        self._update_available_mandatory = False
        for btn in (
            self.update_now_btn,
            self.remind_later_btn,
            self.skip_version_btn,
            self.update_notes_btn,
            self.retry_update_btn,
            self.view_update_log_btn,
        ):
            btn.setVisible(False)
        self.update_now_btn.setEnabled(False)
        self.update_now_btn.setText("Update Now!")
        self.update_notes_btn.setChecked(False)
        self.update_notes_view.setVisible(False)
        self.update_notes_view.clear()
        self.update_security_label.setVisible(False)
        self.update_security_label.clear()
        self._reset_update_progress()

        self.check_updates_btn.setEnabled(False)
        self.update_status.setStyleSheet("color: #a6adc8; font-size: 11px;")
        self.update_status.setText("Checking GitHub for the latest release…")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            QApplication.processEvents()
            response = check_now(timeout=10.0)
        finally:
            QApplication.restoreOverrideCursor()
            self.check_updates_btn.setEnabled(True)

        if response.status == "update" and response.release is not None:
            rel = response.release
            self._available_release = rel
            self._available_etag = response.etag
            self._update_available_mandatory = bool(getattr(rel, "mandatory", False))
            skipped, snoozed, until = self._package_update_prefs()
            self._update_available_skipped = skipped
            size = f" ({rel.installer_size / 1048576:.1f} MB)" if rel.installer_size else ""
            if skipped:
                self.update_status.setStyleSheet("color: #f9e2af; font-size: 11px;")
                self.update_status.setText(
                    f"DevRoom v{rel.version}{size} was skipped. "
                    "Click “Install Anyway” to download and install it, or wait for a newer release."
                )
                self.update_now_btn.setText("Install Anyway")
                self.update_now_btn.setVisible(True)
                self.update_now_btn.setEnabled(True)
            elif snoozed:
                until_txt = time.strftime("%Y-%m-%d %H:%M", time.localtime(until))
                self.update_status.setStyleSheet("color: #a6e3a1; font-size: 11px;")
                self.update_status.setText(
                    f"Update available: DevRoom v{rel.version}{size}. "
                    f"Reminder is snoozed until {until_txt}; you can still click “Update Now!”."
                )
                self.update_now_btn.setText("Update Now!")
                self.update_now_btn.setVisible(True)
                self.update_now_btn.setEnabled(True)
            else:
                mandatory_txt = (
                    " This is a required update." if self._update_available_mandatory else ""
                )
                self.update_status.setStyleSheet("color: #a6e3a1; font-size: 11px;")
                self.update_status.setText(
                    f"Update available: DevRoom v{rel.version}{size}.{mandatory_txt} "
                    "Click “Update Now!” to download it with progress and install silently."
                )
                self.update_now_btn.setText("Update Now!")
                self.update_now_btn.setVisible(True)
                self.update_now_btn.setEnabled(True)
                if not self._update_available_mandatory:
                    self.remind_later_btn.setVisible(True)
                    self.remind_later_btn.setEnabled(True)
                    self.skip_version_btn.setVisible(True)
                    self.skip_version_btn.setEnabled(True)
            notes = str(getattr(rel, "notes", "") or "").strip()
            if notes:
                self.update_notes_btn.setText(f"What's new in v{rel.version}")
                self.update_notes_view.setMarkdown(notes)
                self.update_notes_btn.setVisible(True)
            self._refresh_update_security_label()
        elif response.status in ("latest", "not_modified"):
            self.update_status.setStyleSheet("color: #a6e3a1; font-size: 11px;")
            self.update_status.setText(
                f"You are running the latest version (v{APP_VERSION}).  {GITHUB_RELEASES_PAGE}"
            )
        else:
            self.update_status.setStyleSheet("color: #f9e2af; font-size: 11px;")
            self.update_status.setText(
                "Could not check for updates right now (offline or GitHub unreachable). "
                f"Try again later.  {response.error}"
            )
            self.view_update_log_btn.setVisible(True)

    def _on_update_now(self) -> None:
        release = self._available_release
        if (
            release is None
            or self._update_busy
            or self._update_installing
            or self._update_worker is not None
        ):
            return
        self._update_busy = True
        self._update_installing = False
        self._update_download_version = str(getattr(release, "version", "") or "")
        self._update_download_total = int(getattr(release, "installer_size", 0) or 0)
        self._clear_update_deferral()
        self._update_available_skipped = False
        self.update_now_btn.setText("Update Now!")
        self._update_download_started = time.monotonic()
        self._set_update_controls_enabled(False)
        for btn in (self.update_now_btn, self.remind_later_btn, self.skip_version_btn):
            btn.setVisible(False)
        self.retry_update_btn.setVisible(False)
        self.view_update_log_btn.setVisible(False)
        self.cancel_update_btn.setEnabled(True)
        self.cancel_update_btn.setVisible(True)

        self.update_status.setStyleSheet("color: #a6adc8; font-size: 11px;")
        self.update_status.setText(
            f"Preparing download of DevRoom v{self._update_download_version}…"
        )
        self.update_stage_label.setText("● Preparing download…")
        self.update_stage_label.setVisible(True)
        self.update_progress.setStyleSheet(self._update_progress_style(installing=False))
        self.update_progress.setRange(0, 0)  # busy until Content-Length is known
        self.update_progress.setFormat("Preparing download…")
        self.update_progress.setValue(0)
        self.update_progress.setVisible(True)

        worker = _UpdateDownloadWorker(release, self._available_etag, self)
        worker.progress.connect(self._on_update_download_progress)
        worker.stage.connect(self._on_update_stage)
        worker.finished_ok.connect(self._on_update_download_ok)
        worker.failed.connect(self._on_update_download_failed)
        worker.cancelled.connect(self._on_update_cancelled)
        worker.finished.connect(self._on_update_worker_finished)
        self._update_worker = worker
        worker.start()

    def _on_update_stage(self, text: str) -> None:
        if not self._update_busy or self._update_installing:
            return
        stage = str(text or "").strip()
        if not stage:
            return
        if stage.startswith("Downloading"):
            self.update_stage_label.setText("● Downloading update…")
        elif stage.startswith("Verifying") or stage.startswith("Checking"):
            self.update_stage_label.setText(f"● {stage}")
        elif stage.startswith("Preparing"):
            self.update_stage_label.setText("● Preparing silent installer…")
        else:
            self.update_stage_label.setText(f"● {stage}")
        self.update_stage_label.setVisible(True)
        if not stage.startswith("Downloading"):
            self.update_status.setText(
                f"DevRoom v{self._update_download_version}: {stage}"
            )

    def _on_cancel_update(self) -> None:
        worker = self._update_worker
        if worker is None or not self._update_busy:
            return
        self.cancel_update_btn.setEnabled(False)
        self.update_stage_label.setText("● Cancelling download…")
        self.update_status.setText("Cancelling the update download…")
        worker.cancel()

    def _on_update_download_progress(self, downloaded: int, total: int) -> None:
        if not self._update_busy or self._update_installing:
            return
        version = self._update_download_version
        done_bytes = max(0, int(downloaded))
        done_mb = done_bytes / 1048576
        effective_total = int(total or 0) or int(self._update_download_total or 0)
        elapsed = max(0.001, time.monotonic() - (self._update_download_started or time.monotonic()))
        speed_mb = (done_bytes / 1048576) / elapsed if done_bytes > 0 else 0.0
        if effective_total > 0:
            pct = max(0, min(100, int(done_bytes * 100 / effective_total)))
            if self.update_progress.maximum() != 100:
                self.update_progress.setRange(0, 100)
            self.update_progress.setFormat("Downloading update… %p%")
            self.update_progress.setValue(pct)
            remaining = max(0, effective_total - done_bytes)
            eta_txt = ""
            if speed_mb > 0 and remaining > 0:
                seconds = int(max(1, remaining / 1048576 / speed_mb))
                eta_txt = f" · ~{seconds}s left" if seconds < 120 else f" · ~{seconds // 60}m {seconds % 60}s left"
            speed_txt = f" · {speed_mb:.2f} MB/s" if speed_mb > 0 else ""
            self.update_status.setText(
                f"Downloading DevRoom v{version}… {done_mb:.1f} / "
                f"{effective_total / 1048576:.1f} MB{speed_txt}{eta_txt}"
            )
        else:
            speed_txt = f" · {speed_mb:.2f} MB/s" if speed_mb > 0 else ""
            self.update_status.setText(
                f"Downloading DevRoom v{version}… {done_mb:.1f} MB{speed_txt}"
            )
        if self.cancel_update_btn.isVisible():
            self.update_stage_label.setText("● Downloading update…")

    def _on_update_download_ok(self, pending: object) -> None:
        if not self._update_busy or self._update_installing:
            return
        self._update_installing = True
        version = self._update_download_version
        if isinstance(pending, dict) and pending.get("version"):
            version = str(pending.get("version"))
            self._update_download_version = version
        self.cancel_update_btn.setVisible(False)
        self.update_stage_label.setText("● Step 4 of 4 · Starting silent installer…")
        self.update_stage_label.setVisible(True)
        self.update_progress.setStyleSheet(self._update_progress_style(installing=True))
        self.update_progress.setRange(0, 100)
        self.update_progress.setValue(100)
        self.update_progress.setFormat("Installing new version, please wait.")
        self.update_progress.setVisible(True)
        self.update_status.setStyleSheet("color: #a6e3a1; font-size: 11px;")
        self.update_status.setText(
            f"DevRoom v{version} downloaded and verified. Installing silently — "
            "DevRoom will restart automatically."
        )
        self._refresh_update_security_label(pending)
        # Let the full bar and its "Installing…" caption stay readable for a
        # moment, then start the hidden installer and close the app so it can
        # replace the running files.
        QTimer.singleShot(1500, self._finish_manual_update)

    def _on_update_cancelled(self) -> None:
        if self._update_installing:
            return
        self._update_busy = False
        self.cancel_update_btn.setVisible(False)
        self.update_stage_label.setText("Download cancelled — partial file kept for resume.")
        self.update_stage_label.setVisible(True)
        self.update_progress.setVisible(False)
        self.update_status.setStyleSheet("color: #a6adc8; font-size: 11px;")
        self.update_status.setText(
            "Download cancelled. The partial file is kept, so clicking “Update Now!” "
            "will resume from where it stopped."
        )
        self._set_update_controls_enabled(True)
        self.retry_update_btn.setVisible(False)
        self.view_update_log_btn.setVisible(False)
        self.update_now_btn.setVisible(self._available_release is not None)
        self.update_now_btn.setEnabled(self._available_release is not None)
        if (
            self._available_release is not None
            and not self._update_available_skipped
            and not self._update_available_mandatory
        ):
            self.remind_later_btn.setVisible(True)
            self.skip_version_btn.setVisible(True)

    def _on_update_download_failed(self, message: str) -> None:
        if self._update_installing:
            return
        self._update_busy = False
        self.cancel_update_btn.setVisible(False)
        self.update_progress.setVisible(False)
        self.update_stage_label.setText("Download failed.")
        self.update_stage_label.setVisible(True)
        self.update_status.setStyleSheet("color: #f9e2af; font-size: 11px;")
        detail = f"  {message}" if message else ""
        self.update_status.setText(
            "The update could not be downloaded or verified. "
            f"Check your connection and try again.{detail}"
        )
        self._set_update_controls_enabled(True)
        self.update_now_btn.setVisible(self._available_release is not None)
        self.update_now_btn.setEnabled(self._available_release is not None)
        self.retry_update_btn.setVisible(self._available_release is not None)
        self.retry_update_btn.setEnabled(self._available_release is not None)
        self.view_update_log_btn.setVisible(True)
        if (
            not self._update_available_skipped
            and not self._update_available_mandatory
            and not self.update_now_btn.isHidden()
        ):
            self.remind_later_btn.setVisible(True)
            self.skip_version_btn.setVisible(True)

    def _on_update_worker_finished(self) -> None:
        worker = self.sender()
        if worker is self._update_worker:
            self._update_worker = None
            worker.deleteLater()

    def _on_remind_later(self) -> None:
        release = self._available_release
        if release is None:
            return
        until = time.time() + 24 * 3600
        try:
            from app.updater.versioning import version_key

            cfg = get_config()
            cfg.set("update_snooze_version", version_key(getattr(release, "version", "")))
            cfg.set("update_snooze_until", until)
        except Exception:  # noqa: BLE001
            logger.exception("Could not save update reminder")
        for btn in (self.update_now_btn, self.remind_later_btn, self.skip_version_btn, self.retry_update_btn):
            btn.setVisible(False)
        until_txt = time.strftime("%Y-%m-%d %H:%M", time.localtime(until))
        self.update_status.setStyleSheet("color: #a6adc8; font-size: 11px;")
        self.update_status.setText(
            f"Reminder snoozed until {until_txt}. DevRoom will not auto-download "
            f"v{getattr(release, 'version', '')} in the meantime; click “Check for Updates” anytime."
        )

    def _on_skip_version(self) -> None:
        release = self._available_release
        if release is None:
            return
        try:
            from app.updater.versioning import version_key

            get_config().set(
                "skipped_update_version", version_key(getattr(release, "version", ""))
            )
        except Exception:  # noqa: BLE001
            logger.exception("Could not save skipped update version")
        self._update_available_skipped = True
        for btn in (self.update_now_btn, self.remind_later_btn, self.skip_version_btn, self.retry_update_btn):
            btn.setVisible(False)
        self.update_status.setStyleSheet("color: #a6adc8; font-size: 11px;")
        self.update_status.setText(
            f"DevRoom v{getattr(release, 'version', '')} skipped. It will not be offered "
            "or auto-downloaded again; click “Check for Updates” later to install anyway or "
            "wait for a newer version."
        )

    def _on_update_unsaved(self, names: list[str]) -> None:
        """Abort the restart inline (no popup) when new files are still unsaved."""
        self._update_installing = False
        self._update_busy = False
        self.update_progress.setStyleSheet(self._update_progress_style(installing=False))
        self.update_progress.setRange(0, 100)
        self.update_progress.setValue(100)
        self.update_progress.setFormat("Save unsaved files, then try again.")
        self.update_progress.setVisible(True)
        self.update_stage_label.setText("Restart paused — unsaved new files need saving.")
        self.update_stage_label.setVisible(True)
        self.update_status.setStyleSheet("color: #f9e2af; font-size: 11px;")
        listed = ", ".join(str(n) for n in names[:4])
        more = f" (+{len(names) - 4} more)" if len(names) > 4 else ""
        self.update_status.setText(
            f"Update cannot restart yet because these new files are unsaved: {listed}{more}. "
            "Existing modified files were auto-saved. Save the new files, then click “Try Again”."
        )
        self._set_update_controls_enabled(True)
        self.retry_update_btn.setVisible(True)
        self.view_update_log_btn.setVisible(False)

    def _finish_manual_update(self) -> None:
        from PySide6.QtWidgets import QDialog

        from app.updater import apply_update_now

        if not self._update_installing:
            return
        parent = self.parent()
        prepare = getattr(parent, "prepare_for_update_restart", None)
        if callable(prepare):
            try:
                unsaved = list(prepare() or [])
            except Exception:  # noqa: BLE001
                logger.exception("Could not auto-save editors before update restart")
                unsaved = []
            if unsaved:
                self._on_update_unsaved(unsaved)
                return
        try:
            started = bool(apply_update_now())
        except Exception as exc:  # noqa: BLE001
            logger.exception("Could not start the silent update installer")
            self._on_update_install_failed(str(exc))
            return
        if not started:
            self._on_update_install_failed("")
            return

        # Start the hidden installer helper first; now leave the modal dialog
        # and close DevRoom so the helper can replace files and relaunch it.
        QDialog.accept(self)

        def _shutdown() -> None:
            try:
                if parent is not None and hasattr(parent, "close"):
                    parent.close()
            except Exception:  # noqa: BLE001
                logger.exception("Could not close main window for update")
            app = QApplication.instance()
            if app is not None:
                app.quit()

        QTimer.singleShot(200, _shutdown)

    def _on_update_install_failed(self, message: str) -> None:
        self._update_installing = False
        self._update_busy = False
        self.update_progress.setStyleSheet(self._update_progress_style(installing=False))
        self.update_progress.setFormat("Update install could not start.")
        self.update_progress.setRange(0, 100)
        self.update_progress.setValue(100)
        self.update_progress.setVisible(True)
        self.update_stage_label.setText("Silent install could not start.")
        self.update_stage_label.setVisible(True)
        self.update_status.setStyleSheet("color: #f9e2af; font-size: 11px;")
        detail = f"  {message}" if message else ""
        self.update_status.setText(
            "The silent installer could not be started. The update stays downloaded "
            f"and will be installed on the next exit, or try again.{detail}"
        )
        self._set_update_controls_enabled(True)
        self.update_now_btn.setVisible(self._available_release is not None)
        self.update_now_btn.setEnabled(self._available_release is not None)
        self.retry_update_btn.setVisible(self._available_release is not None)
        self.retry_update_btn.setEnabled(self._available_release is not None)
        self.view_update_log_btn.setVisible(True)
        if (
            not self._update_available_skipped
            and not self._update_available_mandatory
            and not self.update_now_btn.isHidden()
        ):
            self.remind_later_btn.setVisible(True)
            self.skip_version_btn.setVisible(True)

    # ── look preview (UI tab) ───────────────────────────────────────────
    def _selected_theme_key(self) -> str:
        for key, card in self.theme_cards.items():
            if card.isChecked():
                return key
        return "dark"

    def _set_selected_theme(self, key: Any) -> None:
        key = str(key or "dark").strip().lower()
        if key not in self.theme_cards:
            resolved = normalize_theme(key)
            key = resolved if resolved in self.theme_cards else "dark"
        card = self.theme_cards[key]
        if not card.isChecked():
            card.setChecked(True)
        card.update()
        for other_key, other in self.theme_cards.items():
            if other_key != key:
                other.update()

    def _update_radius_label(self) -> None:
        if hasattr(self, "ui_radius_value"):
            self.ui_radius_value.setText(f"{int(self.ui_radius.value())} px")

    def _current_look(self) -> dict[str, Any]:
        """Appearance currently selected in the UI tab."""
        accent_index = self.ui_accent.currentIndex()
        accent = self.ui_accent.itemData(accent_index) if accent_index >= 0 else ""
        density_index = self.ui_density.currentIndex()
        density = self.ui_density.itemData(density_index) if density_index >= 0 else ""
        return {
            "theme": self._selected_theme_key(),
            "touch": self.touch_mode.isChecked(),
            "accent": str(accent or ""),
            "density": str(density or "comfortable"),
            "radius": int(self.ui_radius.value()),
            "ui_font_size": int(self.ui_font_size.value()),
        }

    def _apply_preview(self) -> None:
        """Apply the UI tab's appearance to the live application (not saved)."""
        app = QApplication.instance()
        if app is None:
            return
        apply_look(app, self._current_look())
        self._preview_dirty = True
        self._refresh_accent_icons()

    def _on_radius_changed(self, *_args: Any) -> None:
        self._update_radius_label()
        self._on_look_control_changed()

    def _on_look_control_changed(self, *_args: Any) -> None:
        if self._look_updating:
            return
        try:
            self._apply_preview()
        except Exception:  # noqa: BLE001
            logger.exception("Live theme preview failed")

    # ── load / save ──────────────────────────────────────────────────────
    def _apply_values(self, cfg: Any) -> None:
        """Populate every control from a config-like object."""
        # AI
        self._select_combo_data(self.ai_mode, cfg.get("ai_editor_mode"), AIEditorMode.CHAT.value)
        self._select_combo_data(self.tools_mode, cfg.get("tool_mode"), ToolMode.AUTO.value)
        self._select_combo_data(
            self.agent_permissions, cfg.get("agent_permission_mode", "trusted"), "trusted"
        )
        self._select_combo_data(
            self.shell_execution_mode,
            cfg.get("shell_execution_mode", "always_ask"),
            "always_ask",
        )
        self.rag_enabled.setChecked(cfg.get_bool("rag_enabled", True))
        self.inline_suggestions.setChecked(cfg.get_bool("inline_suggestions", True))
        self._set_spin(
            self.inline_ghost_delay,
            self._clamped_int(
                cfg,
                "inline_ghost_delay_ms",
                650,
                self.inline_ghost_delay.minimum(),
                self.inline_ghost_delay.maximum(),
            ),
        )
        self.inline_ghost_delay.setEnabled(self.inline_suggestions.isChecked())
        self.inline_debug.setChecked(cfg.get_bool("inline_debug", True))
        self.allow_web.setChecked(cfg.get_bool("allow_web_search", True))

        # Hardware backend
        self._select_combo_data(self.backend, cfg.get("backend"), Backend.AUTO.value)

        # UI tab (appearance selection only; live preview is triggered separately)
        self._look_updating = True
        try:
            self.touch_mode.setChecked(cfg.get_bool("touch_mode", False))
            self._set_selected_theme(cfg.get("theme", "dark"))
            self._select_combo_data(
                self.ui_accent, str(cfg.get("ui_accent") or ""), ""
            )
            self._select_combo_data(
                self.ui_density, str(cfg.get("ui_density") or "comfortable"), "comfortable"
            )
            self._set_spin(
                self.ui_radius,
                self._clamped_int(
                    cfg,
                    "ui_radius",
                    6,
                    self.ui_radius.minimum(),
                    self.ui_radius.maximum(),
                ),
            )
            self._update_radius_label()
            self._set_spin(
                self.ui_font_size,
                self._clamped_int(
                    cfg,
                    "ui_font_size",
                    DEFAULT_UI_FONT_SIZE,
                    self.ui_font_size.minimum(),
                    self.ui_font_size.maximum(),
                ),
            )
            self.font_family.setText(str(cfg.get("font_family") or ""))
            self._set_spin(
                self.font_size,
                self._clamped_int(cfg, "font_size", 11, self.font_size.minimum(), self.font_size.maximum()),
            )
        finally:
            self._look_updating = False

        # Editor
        self._set_spin(
            self.editor_tab_size,
            self._clamped_int(
                cfg, "editor_tab_size", 4, self.editor_tab_size.minimum(), self.editor_tab_size.maximum()
            ),
        )
        self.editor_auto_indent.setChecked(cfg.get_bool("editor_auto_indent", True))
        self.editor_auto_close_pairs.setChecked(cfg.get_bool("editor_auto_close_pairs", True))
        self.editor_word_wrap.setChecked(cfg.get_bool("editor_word_wrap", False))
        self.editor_diagnostics.setChecked(cfg.get_bool("editor_diagnostics", True))
        self.editor_trim_whitespace.setChecked(cfg.get_bool("editor_trim_trailing_whitespace", False))
        self.editor_auto_save.setChecked(cfg.get_bool("editor_auto_save", False))
        self._set_spin(
            self.editor_auto_save_interval,
            self._clamped_int(
                cfg,
                "editor_auto_save_interval",
                30,
                self.editor_auto_save_interval.minimum(),
                self.editor_auto_save_interval.maximum(),
            ),
        )
        self.editor_auto_save_interval.setEnabled(self.editor_auto_save.isChecked())

        # Terminal
        self.terminal_font_family.setText(str(cfg.get("terminal_font_family") or "Cascadia Code"))
        self._set_spin(
            self.terminal_font_size,
            self._clamped_int(
                cfg, "terminal_font_size", 10, self.terminal_font_size.minimum(), self.terminal_font_size.maximum()
            ),
        )
        self._set_spin(
            self.terminal_scrollback,
            self._clamped_int(
                cfg, "terminal_scrollback", 5000, self.terminal_scrollback.minimum(), self.terminal_scrollback.maximum()
            ),
        )
        self.terminal_shell.setText(str(cfg.get("terminal_shell") or ""))
        self.terminal_follow_workspace.setChecked(cfg.get_bool("terminal_follow_workspace", True))

        # Web & Search
        self._select_combo_data(self.search_engine, cfg.get("search_engine", "duckduckgo"), "duckduckgo")
        self._set_spin(
            self.web_search_max_results,
            self._clamped_int(
                cfg,
                "web_search_max_results",
                5,
                self.web_search_max_results.minimum(),
                self.web_search_max_results.maximum(),
            ),
        )
        self._set_spin(
            self.web_fetch_max_chars,
            self._clamped_int(
                cfg,
                "web_fetch_max_chars",
                8000,
                self.web_fetch_max_chars.minimum(),
                self.web_fetch_max_chars.maximum(),
            ),
        )
        self._set_spin(
            self.web_request_timeout,
            self._clamped_int(
                cfg,
                "web_request_timeout",
                12,
                self.web_request_timeout.minimum(),
                self.web_request_timeout.maximum(),
            ),
        )

        # Backups
        self.backups_enabled.setChecked(cfg.get_bool("backups_enabled", True))
        self._set_spin(
            self.backup_retention_days,
            self._clamped_int(
                cfg,
                "backup_retention_days",
                30,
                self.backup_retention_days.minimum(),
                self.backup_retention_days.maximum(),
            ),
        )
        self._set_spin(
            self.backup_max_total_mb,
            self._clamped_int(
                cfg,
                "backup_max_total_mb",
                500,
                self.backup_max_total_mb.minimum(),
                self.backup_max_total_mb.maximum(),
            ),
        )
        self._set_spin(
            self.backup_max_file_mb,
            self._clamped_int(
                cfg,
                "backup_max_file_mb",
                50,
                self.backup_max_file_mb.minimum(),
                self.backup_max_file_mb.maximum(),
            ),
        )
        self._update_backup_controls_enabled()

        # Updates
        self.auto_update.setChecked(cfg.get_bool("auto_update", True))
        self._select_combo_data(
            self.update_channel, cfg.get("update_channel", "stable"), "stable"
        )
        self.verify_signature.setChecked(cfg.get_bool("verify_update_signature", False))

    def _on_restore_defaults(self) -> None:
        if QMessageBox.question(
            self,
            "Restore defaults",
            "Reset every option in this dialog to its default value?\n"
            "Nothing is saved until you click Save.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        values = _Values(DEFAULTS)
        self._apply_values(values)
        try:
            load_settings = self.models_panel.load_settings
            load_settings.load_from_config(values)
            load_settings._config = self._config
            self.models_panel.load_server_settings_from_config(values)
        except Exception:  # noqa: BLE001
            logger.exception("Could not reset model load settings")
        self._refresh_backup_usage()
        self._refresh_storage_summary()
        try:
            # Preview the default look right away; Cancel still rolls it back.
            self._apply_preview()
        except Exception:  # noqa: BLE001
            logger.exception("Could not preview default appearance")
        self.storage_status.setText("Defaults restored in this dialog. Click Save to apply.")

    def _save_backend_setting(self) -> None:
        self._config.set("backend", self.backend.currentData(), save=False)

    def _on_save(self) -> None:
        self._save_backend_setting()
        self._config.update({
            "ai_editor_mode": self.ai_mode.currentData(),
            "tool_mode": self.tools_mode.currentData(),
            "agent_permission_mode": self.agent_permissions.currentData() or "trusted",
            "shell_execution_mode": self.shell_execution_mode.currentData() or "always_ask",
            "rag_enabled": self.rag_enabled.isChecked(),
            "inline_suggestions": self.inline_suggestions.isChecked(),
            "inline_debug": self.inline_debug.isChecked(),
            "inline_ghost_delay_ms": self.inline_ghost_delay.value(),
            "allow_web_search": self.allow_web.isChecked(),
            "confirm_file_ops": False,
            "confirm_shell_commands": False,
            "theme": self._selected_theme_key(),
            "touch_mode": self.touch_mode.isChecked(),
            "ui_accent": self.ui_accent.currentData() or "",
            "ui_density": self.ui_density.currentData() or "comfortable",
            "ui_radius": int(self.ui_radius.value()),
            "ui_font_size": int(self.ui_font_size.value()),
            "font_family": self.font_family.text().strip() or None,
            "font_size": self.font_size.value(),
            # Editor
            "editor_tab_size": self.editor_tab_size.value(),
            "editor_word_wrap": self.editor_word_wrap.isChecked(),
            "editor_auto_indent": self.editor_auto_indent.isChecked(),
            "editor_auto_close_pairs": self.editor_auto_close_pairs.isChecked(),
            "editor_trim_trailing_whitespace": self.editor_trim_whitespace.isChecked(),
            "editor_auto_save": self.editor_auto_save.isChecked(),
            "editor_auto_save_interval": self.editor_auto_save_interval.value(),
            "editor_diagnostics": self.editor_diagnostics.isChecked(),
            # Terminal
            "terminal_font_family": self.terminal_font_family.text().strip() or "Cascadia Code",
            "terminal_font_size": self.terminal_font_size.value(),
            "terminal_scrollback": self.terminal_scrollback.value(),
            "terminal_shell": self.terminal_shell.text().strip(),
            "terminal_follow_workspace": self.terminal_follow_workspace.isChecked(),
            # Web & Search
            "search_engine": self.search_engine.currentData(),
            "web_search_max_results": self.web_search_max_results.value(),
            "web_fetch_max_chars": self.web_fetch_max_chars.value(),
            "web_request_timeout": self.web_request_timeout.value(),
            # Backups
            "backups_enabled": self.backups_enabled.isChecked(),
            "backup_retention_days": self.backup_retention_days.value(),
            "backup_max_total_mb": self.backup_max_total_mb.value(),
            "backup_max_file_mb": self.backup_max_file_mb.value(),
            # Updates
            "auto_update": self.auto_update.isChecked(),
            "update_channel": self.update_channel.currentData() or "stable",
            "verify_update_signature": self.verify_signature.isChecked(),
        }, save=False)
        # Persist every model load setting (basic + advanced) from the Models tab.
        self.models_panel.apply_settings_to_config()
        try:
            self._apply_preview()  # commit the look that is already being previewed
        except Exception:  # noqa: BLE001
            logger.exception("Failed to apply theme")
        self.accept()

    # ── don't allow closing while a model or update is in progress ───────
    def _busy_guard(self) -> bool:
        if self._update_busy or self._update_installing:
            return True
        if self.models_panel.is_loading():
            QMessageBox.information(
                self,
                "Model is loading",
                "A model is currently loading. Please wait until it finishes before closing.",
            )
            return True
        return False

    def closeEvent(self, event) -> None:
        if self._busy_guard():
            event.ignore()
            return
        super().closeEvent(event)

    def accept(self) -> None:
        if self._busy_guard():
            return
        self._look_committed = True
        self._preview_dirty = False
        super().accept()

    def reject(self) -> None:
        if self._busy_guard():
            return
        # Roll back any live-previewed appearance when leaving without saving.
        if self._preview_dirty and not self._look_committed:
            try:
                app = QApplication.instance()
                if app is not None:
                    apply_look(app, self._initial_look)
            except Exception:  # noqa: BLE001
                logger.exception("Could not restore appearance after Cancel")
            self._preview_dirty = False
        super().reject()
