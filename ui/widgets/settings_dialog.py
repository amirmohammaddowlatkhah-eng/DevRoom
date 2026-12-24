"""
Settings dialog for DevRoom.
Tabs:
  - AI       : default mode, tool mode, inline toggles
  - Models   : full model manager (library folder, shortcuts, load settings,
               async load/unload, open folder, refresh)
  - Hardware : detected hardware + inference backend
  - UI       : theme, font, Touch Mode (large UI + on-screen code keyboard)
  - Backups  : backup toggle + info
"""
from __future__ import annotations

import logging

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ai.hardware import detect_hardware
from app.config import get_config
from app.constants import AIEditorMode, Backend, ToolMode
from ui.common.icons import set_combo_icon, set_icon, set_tab_icon
from ui.widgets.model_manager import ModelManagerPanel

logger = logging.getLogger(__name__)


class SettingsDialog(QDialog):
    """Full settings dialog with a dedicated Models tab (library + load settings)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("DevRoom Settings")
        self.setMinimumSize(960, 720)
        self._config = get_config()
        self._hw = detect_hardware()
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_ai_tab(), "AI")
        self.models_panel = ModelManagerPanel(self._config, self._hw, self)
        self.tabs.addTab(self.models_panel, "Models")
        self.tabs.addTab(self._build_hardware_tab(), "Hardware")
        self.tabs.addTab(self._build_ui_tab(), "UI")
        self.tabs.addTab(self._build_backup_tab(), "Backups")
        self.tabs.addTab(self._build_updates_tab(), "Updates")
        set_tab_icon(self.tabs, 0, "sparkles", "accent", 16)
        set_tab_icon(self.tabs, 1, "box", "teal", 16)
        set_tab_icon(self.tabs, 2, "cpu", "purple", 16)
        set_tab_icon(self.tabs, 3, "palette", "pink", 16)
        set_tab_icon(self.tabs, 4, "archive", "warn", 16)
        set_tab_icon(self.tabs, 5, "cloud-download", "teal", 16)
        layout.addWidget(self.tabs, stretch=1)

        btn_row = QHBoxLayout()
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

    def _build_ai_tab(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)

        self.ai_mode = QComboBox()
        self.ai_mode.addItem("Chat (explanation + code)", AIEditorMode.CHAT.value)
        self.ai_mode.addItem("Editor (code only)", AIEditorMode.EDITOR.value)
        set_combo_icon(self.ai_mode, 0, "message-circle", "accent", 14)
        set_combo_icon(self.ai_mode, 1, "code", "teal", 14)
        idx = self.ai_mode.findData(self._config.get("ai_editor_mode"))
        if idx >= 0:
            self.ai_mode.setCurrentIndex(idx)
        form.addRow("Default AI mode:", self.ai_mode)

        self.tools_mode = QComboBox()
        self.tools_mode.addItem("Auto (model decides)", ToolMode.AUTO.value)
        self.tools_mode.addItem("Manual (you select)", ToolMode.MANUAL.value)
        set_combo_icon(self.tools_mode, 0, "magic-wand", "purple", 14)
        set_combo_icon(self.tools_mode, 1, "hand", "warn", 14)
        idx = self.tools_mode.findData(self._config.get("tool_mode"))
        if idx >= 0:
            self.tools_mode.setCurrentIndex(idx)
        form.addRow("Tool selection:", self.tools_mode)

        self.inline_suggestions = QCheckBox("Enable inline code suggestions (ghost text)")
        self.inline_suggestions.setChecked(self._config.get_bool("inline_suggestions"))
        form.addRow(self.inline_suggestions)

        self.allow_web = QCheckBox("Allow AI to search the web (DuckDuckGo)")
        self.allow_web.setChecked(self._config.get_bool("allow_web_search"))
        form.addRow(self.allow_web)

        self.cmd_status_note = QLabel(
            "AI actions run autonomously — no confirmation prompts.\n"
            "CMD tool (cmd.exe), file tools, downloads and package installs are always allowed."
        )
        self.cmd_status_note.setWordWrap(True)
        self.cmd_status_note.setStyleSheet("color: #a6e3a1; font-size: 11px;")
        form.addRow("Permissions:", self.cmd_status_note)

        return w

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
        note.setStyleSheet("color: #a6adc8; font-size: 11px;")
        form.addRow(note)

        return w

    def _build_ui_tab(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)

        self.touch_mode = QCheckBox(
            "Enable Touch Mode (large touch-friendly UI + on-screen programming keyboard)"
        )
        self.touch_mode.setChecked(self._config.get_bool("touch_mode"))
        self.touch_mode.setToolTip(
            "Makes buttons, tabs, inputs, scrollbars and the file tree finger-friendly, "
            "and opens a custom programming keyboard whenever you tap a text input."
        )
        form.addRow(self.touch_mode)

        touch_note = QLabel(
            "In Touch Mode, tapping the editor or any text field pops up DevRoom's "
            "code keyboard with quick symbols, sticky Shift/Ctrl/Alt, arrows, Tab and Enter."
        )
        touch_note.setWordWrap(True)
        touch_note.setStyleSheet("color: #a6adc8; font-size: 11px;")
        form.addRow("", touch_note)

        self.theme = QComboBox()
        self.theme.addItem("Dark", "dark")
        self.theme.addItem("Light", "light")
        self.theme.addItem("Auto", "auto")
        set_combo_icon(self.theme, 0, "moon", "purple", 14)
        set_combo_icon(self.theme, 1, "sun", "warn", 14)
        set_combo_icon(self.theme, 2, "contrast", "accent", 14)
        idx = self.theme.findData(self._config.get("theme"))
        if idx >= 0:
            self.theme.setCurrentIndex(idx)
        form.addRow("Theme:", self.theme)

        self.font_family = QLineEdit(self._config.get("font_family") or "")
        self.font_family.setPlaceholderText("Auto-detect")
        form.addRow("Editor font family:", self.font_family)

        self.font_size = QSpinBox()
        self.font_size.setRange(8, 32)
        self.font_size.setValue(self._config.get_int("font_size", 11))
        form.addRow("Editor font size:", self.font_size)

        return w

    def _build_backup_tab(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)

        self.backups_enabled = QCheckBox("Enable automatic backups (30 days, 500 MB cap)")
        self.backups_enabled.setChecked(self._config.get_bool("backups_enabled"))
        form.addRow(self.backups_enabled)

        note = QLabel(
            "Backups are stored in %APPDATA%/DevRoom/backups.\n"
            "Any file modified or deleted (under 50 MB) is backed up."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #a6adc8; font-size: 11px;")
        form.addRow(note)

        return w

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

        note = QLabel(
            "Updates are downloaded from\n"
            f"{GITHUB_RELEASES_PAGE}\n"
            "on startup and verified before they are installed. After an update,\n"
            "the release notes are shown once on the first launch of the new version.\n"
            "Run DevRoom with --no-update-check to disable the check for one session."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #a6adc8; font-size: 11px;")
        note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("How it works:", note)

        check_row = QHBoxLayout()
        self.check_updates_btn = QPushButton("Check for updates now")
        set_icon(self.check_updates_btn, "cloud-download", "teal", 14)
        self.check_updates_btn.clicked.connect(self._on_check_updates_now)
        check_row.addWidget(self.check_updates_btn)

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

        return w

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

    def _on_check_updates_now(self) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        from app.updater import check_now
        from app.version import APP_VERSION, GITHUB_RELEASES_PAGE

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
            size = f" ({rel.installer_size / 1048576:.1f} MB)" if rel.installer_size else ""
            self.update_status.setStyleSheet("color: #a6e3a1; font-size: 11px;")
            self.update_status.setText(
                f"Update available: v{rel.version}{size}. It is downloaded silently in the background "
                "and installed when you close DevRoom; the release notes will be shown the next time it starts."
            )
            if self.auto_update.isChecked():
                try:
                    from app.updater import start_background_update

                    start_background_update()
                except Exception:  # noqa: BLE001
                    pass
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

    def _save_backend_setting(self) -> None:
        self._config.set("backend", self.backend.currentData(), save=False)

    def _on_save(self) -> None:
        self._save_backend_setting()
        self._config.update({
            "ai_editor_mode": self.ai_mode.currentData(),
            "tool_mode": self.tools_mode.currentData(),
            "inline_suggestions": self.inline_suggestions.isChecked(),
            "allow_web_search": self.allow_web.isChecked(),
            "confirm_file_ops": False,
            "confirm_shell_commands": False,
            "theme": self.theme.currentData(),
            "touch_mode": self.touch_mode.isChecked(),
            "font_family": self.font_family.text().strip() or None,
            "font_size": self.font_size.value(),
            "backups_enabled": self.backups_enabled.isChecked(),
            "auto_update": self.auto_update.isChecked(),
        }, save=False)
        # Persist every model load setting (basic + advanced) from the Models tab.
        self.models_panel.apply_settings_to_config()
        try:
            from PySide6.QtWidgets import QApplication
            from ui.theme_manager import apply_theme
            app = QApplication.instance()
            if app:
                apply_theme(
                    app,
                    self.theme.currentData(),
                    touch=self.touch_mode.isChecked(),
                )
        except Exception:  # noqa: BLE001
            logger.exception("Failed to apply theme")
        self.accept()

    # ── don't allow closing while llama-server is loading a model ────────
    def _busy_guard(self) -> bool:
        if self.models_panel.is_loading():
            QMessageBox.information(
                self,
                "Model is loading",
                "A model is currently loading. Please wait until it finishes before closing.",
            )
            return True
        return False

    def accept(self) -> None:
        if self._busy_guard():
            return
        super().accept()

    def reject(self) -> None:
        if self._busy_guard():
            return
        super().reject()
