"""
Model Manager dialog & reusable panel for DevRoom.

Features
- Single configurable model library folder (default: %APPDATA%/DevRoom/models)
- Recursive discovery of .gguf models and shortcuts (.lnk / .link.json / symlink)
- Add models from anywhere on the PC (including other drives) by creating a
  shortcut inside the library folder (default or user-selected)
- Full llama-server load settings (basic + advanced) applied when loading
- Asynchronous model loading so the UI never freezes
"""
from __future__ import annotations

import html
import logging
import os
import subprocess
import time
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ai.client import (
    chat_completions_url,
    model_server_label,
    normalize_server_url,
    test_server_connection,
)
from ai.hardware import HardwareProfile, detect_hardware
from ai.load_progress import get_load_tracker, snapshot_lines
from ai.model_library import (
    ModelRecord,
    create_model_shortcut,
    ensure_models_dir,
    find_gguf_files_in_folder,
    remove_model_shortcut,
    resolve_models_dir,
    scan_models,
    set_models_dir,
)
from ai.optimizer import is_model_feasible
from ai.server_manager import get_server
from app.config import get_config
from app.constants import EventTopic, MODELS_DIR
from core.events import get_bus
from ui.common.icons import make_icon, set_icon, set_label_icon, set_tab_icon
from ui.widgets.model_load_settings import ModelLoadSettingsWidget

logger = logging.getLogger(__name__)


def _norm(path: Path | str) -> str:
    try:
        return os.path.normcase(os.path.abspath(str(path)))
    except Exception:  # noqa: BLE001
        return os.path.normcase(str(path))


class ModelLoadWorker(QThread):
    """Background worker to start llama-server without blocking UI."""

    loaded = Signal(str, int)   # (model_path, port)
    failed = Signal(str)

    def __init__(
        self,
        model_path: Path,
        hw: HardwareProfile,
        parent=None,
        params=None,
        backend=None,
    ) -> None:
        super().__init__(parent)
        self._model_path = model_path
        self._hw = hw
        self._params = params
        self._backend = backend

    def run(self) -> None:
        try:
            server = get_server()
            server.start(
                self._model_path,
                self._hw,
                backend=self._backend,
                params_override=self._params,
            )
            self.loaded.emit(str(self._model_path), server.port or 0)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Failed to start model server")
            self.failed.emit(str(exc))


class ModelManagerPanel(QWidget):
    """Library browser + full load settings, reusable in dialogs/panels."""

    model_loaded = Signal(str, int)
    model_unloaded = Signal()

    def __init__(self, config=None, hw: Optional[HardwareProfile] = None, parent=None) -> None:
        super().__init__(parent)
        self._config = config if config is not None else get_config()
        self._hw = hw if hw is not None else detect_hardware()
        self._records: list[ModelRecord] = []
        self._by_key: dict[str, ModelRecord] = {}
        self._loader: Optional[ModelLoadWorker] = None
        self._busy = False
        self._load_seen_active = False
        self._load_attempt_ids: set[int] = set()
        self._load_started_at = 0.0
        self._load_model_path = ""
        self._load_progress_timer = QTimer(self)
        self._load_progress_timer.setInterval(200)
        self._load_progress_timer.timeout.connect(self._poll_load_progress)
        self._build_ui()
        self.refresh()

    # ── UI construction ──────────────────────────────────────────────────
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        gpu_summary = ", ".join(
            f"{g.name} ({g.vram_gb:.1f}GB"
            + (f", {g.free_vram_gb:.1f}GB free" if g.free_vram_gb > 0 else "")
            + ")"
            for g in self._hw.gpus
        ) or "No GPU detected"
        hw_text = (
            f"RAM: {self._hw.total_ram_gb:.1f} GB  ·  "
            f"CPU: {self._hw.cpu_cores} cores / {self._hw.cpu_threads} threads  ·  "
            f"GPU: {gpu_summary}  ·  "
            f"Recommended backend: {self._hw.recommended_backend().value.upper()}"
        )
        hw_label = QLabel(hw_text)
        hw_label.setWordWrap(True)
        hw_label.setStyleSheet(
            "background-color: #181825; border: 1px solid #313244; "
            "border-radius: 6px; padding: 8px; color: #cdd6f4;"
        )
        root.addWidget(hw_label)

        # ── AI server backend: local bundled vs external OpenAI-compatible ──
        server_box = QGroupBox("AI server backend")
        server_layout = QVBoxLayout(server_box)
        server_layout.setSpacing(6)
        self.server_status_label = QLabel("")
        self.server_status_label.setWordWrap(True)
        self.server_status_label.setTextFormat(Qt.TextFormat.PlainText)
        server_layout.addWidget(self.server_status_label)

        server_form = QFormLayout()
        server_form.setContentsMargins(0, 0, 0, 0)
        self.server_url_edit = QLineEdit()
        self.server_url_edit.setPlaceholderText(
            "Empty = bundled local llama-server. Example: http://127.0.0.1:1234 or https://api.openai.com/v1"
        )
        self.server_url_edit.setToolTip(
            "URL of an external OpenAI-compatible server. Leave empty to use DevRoom's "
            "bundled local llama-server and Model Manager load settings.\n"
            "When set, DevRoom does not start llama-server and sends all AI requests to "
            "this URL (the /v1/chat/completions path is added automatically)."
        )
        server_form.addRow("Model server URL:", self.server_url_edit)
        self.server_api_key_edit = QLineEdit()
        self.server_api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.server_api_key_edit.setPlaceholderText("Optional API key (sent as Authorization: Bearer …)")
        self.server_api_key_edit.setToolTip(
            "Optional bearer token for the external server. Leave empty when no key is required."
        )
        server_form.addRow("API key:", self.server_api_key_edit)
        server_layout.addLayout(server_form)

        test_row = QHBoxLayout()
        test_row.setSpacing(6)
        self.test_server_btn = QPushButton("Test Connection")
        set_icon(self.test_server_btn, "wifi", "accent", 14)
        self.test_server_btn.setToolTip(
            "Send a simple test request to the URL above and show whether it works."
        )
        self.test_server_btn.clicked.connect(self._on_test_connection)
        test_row.addWidget(self.test_server_btn)
        test_row.addStretch(1)
        server_layout.addLayout(test_row)

        self.server_test_label = QLabel("")
        self.server_test_label.setWordWrap(True)
        self.server_test_label.setTextFormat(Qt.TextFormat.PlainText)
        server_layout.addWidget(self.server_test_label)
        root.addWidget(server_box)

        self.server_url_edit.textChanged.connect(self._refresh_server_status)
        self.load_server_settings_from_config()

        # ── Library folder box ──────────────────────────────────────────
        lib_box = QGroupBox("Model library folder (all your models in one place)")
        lib_layout = QVBoxLayout(lib_box)
        lib_layout.setSpacing(6)
        lib_row = QHBoxLayout()
        lib_row.setSpacing(6)
        lib_icon = QLabel()
        set_label_icon(lib_icon, "folder", "accent", 16)
        lib_row.addWidget(lib_icon)
        self.library_path_edit = QLineEdit()
        self.library_path_edit.setReadOnly(True)
        self.library_path_edit.setToolTip(
            "Every .gguf file in this folder (and its subfolders) is detected automatically.\n"
            f"Default folder: {MODELS_DIR}"
        )
        lib_row.addWidget(self.library_path_edit, stretch=1)
        self.change_folder_btn = QPushButton("Change Folder…")
        set_icon(self.change_folder_btn, "folder", "accent", 14)
        self.change_folder_btn.setToolTip(
            "Choose any folder on any drive as your single model library."
        )
        self.change_folder_btn.clicked.connect(self._on_change_folder)
        lib_row.addWidget(self.change_folder_btn)
        self.use_default_btn = QPushButton("Use Default")
        set_icon(self.use_default_btn, "rotate-ccw", None, 14)
        self.use_default_btn.setToolTip(f"Use the default folder: {MODELS_DIR}")
        self.use_default_btn.clicked.connect(self._on_use_default_folder)
        lib_row.addWidget(self.use_default_btn)
        self.open_folder_btn = QPushButton("Open Folder")
        set_icon(self.open_folder_btn, "folder-open", "accent", 14)
        self.open_folder_btn.setToolTip("Open the model library folder in Explorer.")
        self.open_folder_btn.clicked.connect(self._on_open_folder)
        lib_row.addWidget(self.open_folder_btn)
        self.refresh_btn = QPushButton("Refresh")
        set_icon(self.refresh_btn, "refresh", None, 14)
        self.refresh_btn.setToolTip("Rescan the library folder for models and shortcuts.")
        self.refresh_btn.clicked.connect(lambda: self.refresh())
        lib_row.addWidget(self.refresh_btn)
        lib_layout.addLayout(lib_row)
        hint = QLabel(
            "Put all your .gguf files in this folder (subfolders are scanned too), "
            "or use “Add Model from PC…” to pick models from anywhere on your computer / any drive — "
            "DevRoom creates a shortcut for them right inside this folder."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #8a91b0; font-size: 11px;")
        lib_layout.addWidget(hint)
        root.addWidget(lib_box)

        # Prominent selected-model banner (visible on every tab).
        self.selected_model_label = QLabel("")
        self.selected_model_label.setWordWrap(True)
        self.selected_model_label.setTextFormat(Qt.TextFormat.RichText)
        self.selected_model_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.selected_model_label.setStyleSheet(
            "background-color: #1e1e2e; border: 1px solid #a6da95; border-radius: 6px; "
            "padding: 9px; color: #cdd6f4; font-size: 13px;"
        )
        self.selected_model_label.setText("Your selected model is: none yet.")
        root.addWidget(self.selected_model_label)

        # ── Inner tabs: Models | Load Settings ──────────────────────────
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_models_tab(), "Models")
        self.load_settings = ModelLoadSettingsWidget(self._config, self._hw, self)
        self.tabs.addTab(self.load_settings, "Load Settings")
        set_tab_icon(self.tabs, 0, "database", "teal", 16)
        set_tab_icon(self.tabs, 1, "sliders", "accent", 16)
        root.addWidget(self.tabs, stretch=1)

    def _build_models_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        self.summary_label = QLabel("")
        self.summary_label.setWordWrap(True)
        self.summary_label.setStyleSheet("color: #a6adc8; font-size: 12px;")
        layout.addWidget(self.summary_label)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(6)
        self.tree.setHeaderLabels(["Model", "Size", "Params", "Quant", "Architecture", "Source"])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setMinimumHeight(170)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2, 3, 4, 5):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.itemSelectionChanged.connect(self._on_selection_changed)
        layout.addWidget(self.tree, stretch=1)

        self.detail_label = QLabel("")
        self.detail_label.setWordWrap(True)
        self.detail_label.setTextFormat(Qt.TextFormat.RichText)
        self.detail_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.detail_label.setStyleSheet(
            "background-color: #181825; border: 1px solid #313244; border-radius: 6px; "
            "padding: 8px; color: #cdd6f4;"
        )
        layout.addWidget(self.detail_label)

        # Live model-load banner: real total size + GPU offload while loading.
        self.load_progress = QProgressBar()
        self.load_progress.setRange(0, 100)
        self.load_progress.setValue(0)
        self.load_progress.setTextVisible(False)
        self.load_progress.setFixedHeight(8)
        self.load_progress.setVisible(False)
        layout.addWidget(self.load_progress)

        self.load_status_label = QLabel("")
        self.load_status_label.setWordWrap(True)
        self.load_status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.load_status_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.load_status_label.setStyleSheet(
            "background-color: #1e1e2e; border: 1px solid #45475a; border-radius: 6px; "
            "padding: 7px; color: #cdd6f4; font-size: 12px;"
        )
        self.load_status_label.setVisible(False)
        layout.addWidget(self.load_status_label)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self.load_btn = QPushButton("Load Selected Model")
        self.load_btn.setObjectName("primary")
        set_icon(self.load_btn, "play", "on-accent", 14)
        self.load_btn.clicked.connect(self._on_load)
        self.load_btn.setEnabled(False)
        btn_row.addWidget(self.load_btn)

        self.unload_btn = QPushButton("Unload")
        set_icon(self.unload_btn, "stop-circle", "danger", 14)
        self.unload_btn.setToolTip("Stop llama-server and unload the current model.")
        self.unload_btn.clicked.connect(self._on_unload)
        btn_row.addWidget(self.unload_btn)

        btn_row.addSpacing(10)

        self.add_model_btn = QPushButton("Add Model from PC…")
        set_icon(self.add_model_btn, "plus", "success", 14)
        self.add_model_btn.setToolTip(
            "Pick one or more .gguf files from anywhere on your computer (any drive). "
            "A shortcut is created in the library folder and the model is detected automatically."
        )
        self.add_model_btn.clicked.connect(self._on_add_model)
        btn_row.addWidget(self.add_model_btn)

        self.add_folder_btn = QPushButton("Add Folder…")
        set_icon(self.add_folder_btn, "folder-plus", "accent", 14)
        self.add_folder_btn.setToolTip(
            "Pick any folder on any drive and link every .gguf model inside it "
            "(including subfolders). Shortcuts are created in the library folder and "
            "the original files are left untouched."
        )
        self.add_folder_btn.clicked.connect(self._on_add_folder)
        btn_row.addWidget(self.add_folder_btn)

        self.remove_link_btn = QPushButton("Remove Shortcut")
        set_icon(self.remove_link_btn, "unlink", "danger", 14)
        self.remove_link_btn.setToolTip(
            "Remove the selected model's shortcut from the library. The original file is NOT deleted."
        )
        self.remove_link_btn.clicked.connect(self._on_remove_shortcut)
        self.remove_link_btn.setEnabled(False)
        btn_row.addWidget(self.remove_link_btn)

        self.open_containing_btn = QPushButton("Show Model File")
        set_icon(self.open_containing_btn, "external-link", "accent", 14)
        self.open_containing_btn.setToolTip("Open the folder that contains the selected model's real file.")
        self.open_containing_btn.clicked.connect(self._on_open_containing_folder)
        self.open_containing_btn.setEnabled(False)
        btn_row.addWidget(self.open_containing_btn)

        btn_row.addStretch(1)
        layout.addLayout(btn_row)
        return page

    # ── server backend (local vs external) ───────────────────────────────
    def load_server_settings_from_config(self, cfg=None) -> None:
        """Populate the URL / API key fields from config (or a values object)."""
        source = cfg if cfg is not None else self._config
        try:
            url = str(source.get("model_server_url", "") or "")
        except Exception:  # noqa: BLE001
            url = ""
        try:
            key = str(source.get("model_server_api_key", "") or "")
        except Exception:  # noqa: BLE001
            key = ""
        self.server_url_edit.blockSignals(True)
        self.server_url_edit.setText(url)
        self.server_url_edit.blockSignals(False)
        self.server_api_key_edit.setText(key)
        self.server_test_label.setText("")
        self._refresh_server_status()

    def _current_external_url(self) -> str:
        return normalize_server_url(self.server_url_edit.text())

    def _refresh_server_status(self, *_args) -> None:
        url = self._current_external_url()
        if getattr(self, "server_status_label", None) is None:
            return
        if url:
            label = model_server_label(url)
            self.server_status_label.setText(
                f"● AI backend: External server — {url}\n"
                f"Requests go to {chat_completions_url(url)}; the bundled local "
                "llama-server is not started."
            )
            self.server_status_label.setStyleSheet(
                "background-color: #1e1e2e; border: 1px solid #89b4fa; border-radius: 6px; "
                "padding: 8px; color: #cdd6f4; font-size: 12px;"
            )
            self.server_status_label.setToolTip(f"External server: {label}")
        else:
            self.server_status_label.setText(
                "● AI backend: Local (bundled llama-server)\n"
                "Select a model below and click Load Selected Model; requests stay on this PC."
            )
            self.server_status_label.setStyleSheet(
                "background-color: #1e1e2e; border: 1px solid #a6da95; border-radius: 6px; "
                "padding: 8px; color: #cdd6f4; font-size: 12px;"
            )
            self.server_status_label.setToolTip("Using the bundled local llama-server.")
        if hasattr(self, "load_btn"):
            self._update_buttons()

    def _on_test_connection(self) -> None:
        url = self._current_external_url()
        if not url:
            self.server_test_label.setText(
                "Enter a server URL first (leave empty to use the bundled local llama-server)."
            )
            self.server_test_label.setStyleSheet("color: #f9e2af; font-size: 11px;")
            return
        api_key = self.server_api_key_edit.text().strip()
        self.server_test_label.setText(f"Testing {chat_completions_url(url)} …")
        self.server_test_label.setStyleSheet("color: #a6adc8; font-size: 11px;")
        self.test_server_btn.setEnabled(False)
        try:
            ok, message = test_server_connection(url, api_key=api_key, timeout=15.0)
        except Exception as exc:  # noqa: BLE001
            ok, message = False, f"Connection failed: {exc}"
        finally:
            self.test_server_btn.setEnabled(True)
        self.server_test_label.setText(("✓ " if ok else "✗ ") + message)
        self.server_test_label.setStyleSheet(
            f"color: {'#a6da95' if ok else '#ed8796'}; font-size: 11px;"
        )

    # ── helpers ──────────────────────────────────────────────────────────
    def current_dir(self) -> Path:
        return resolve_models_dir(self._config)

    def is_loading(self) -> bool:
        return self._loader is not None and self._loader.isRunning()

    def selected_record(self) -> Optional[ModelRecord]:
        item = self.tree.currentItem()
        if item is None:
            return None
        key = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(key, str):
            return None
        return self._by_key.get(key)

    def _is_active(self, rec: ModelRecord) -> bool:
        active = self._config.get("active_model")
        if not active:
            return False
        raw = str(active)
        try:
            ap = Path(raw).expanduser()
            if _norm(ap) == _norm(rec.path):
                return True
            # Legacy config stored only the file name.
            if ap.parent == Path(".") and ap.name.lower() == rec.path.name.lower():
                return True
        except Exception:  # noqa: BLE001
            return False
        return False

    def _find_active_record(self) -> Optional[ModelRecord]:
        for rec in self._records:
            if self._is_active(rec):
                return rec
        return None

    def _select_path(self, path: Optional[Path]) -> bool:
        if path is None:
            self.tree.setCurrentItem(None)
            return False
        key = _norm(path)
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            if item.data(0, Qt.ItemDataRole.UserRole) == key:
                self.tree.setCurrentItem(item)
                return True
        return False

    @staticmethod
    def _open_in_explorer(path: Path) -> None:
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(path)])

    # ── refresh / listing ────────────────────────────────────────────────
    def refresh(self, select_path: Optional[Path] = None) -> None:
        lib = ensure_models_dir(None, self._config)
        self.library_path_edit.setText(str(lib))
        self.library_path_edit.setToolTip(
            "Every .gguf file in this folder (and its subfolders) is detected automatically.\n"
            f"Default folder: {MODELS_DIR}"
        )

        prev_path = select_path
        if prev_path is None:
            prev = self.selected_record()
            if prev is not None:
                prev_path = prev.path

        try:
            self._records = scan_models(lib)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to scan models folder %s", lib)
            self._records = []
        self._by_key = {_norm(r.path): r for r in self._records}

        self.tree.blockSignals(True)
        self.tree.clear()
        for rec in self._records:
            active = self._is_active(rec)
            item = QTreeWidgetItem([
                ("● " if active else "") + rec.name,
                (f"{rec.size_gb:.2f} GB" if rec.size_gb >= 1.0 else f"{rec.size_mb:.0f} MB"),
                f"~{rec.params_b:.1f}B",
                rec.quant or "—",
                rec.architecture or "—",
                "Shortcut" if rec.is_link else "Library",
            ])
            item.setIcon(5, make_icon(
                "link" if rec.is_link else "file", "accent" if rec.is_link else None, 14
            ))
            key = _norm(rec.path)
            item.setData(0, Qt.ItemDataRole.UserRole, key)
            item.setToolTip(0, str(rec.path))
            item.setToolTip(5, f"Library entry: {rec.library_path}")
            self.tree.addTopLevelItem(item)
        self.tree.blockSignals(False)

        total_gb = sum(r.size_gb for r in self._records)
        n_links = sum(1 for r in self._records if r.is_link)
        if self._records:
            self.summary_label.setText(
                f"{len(self._records)} model(s)  ·  {total_gb:.1f} GB total  ·  "
                f"{n_links} shortcut(s)  ·  Select a model, configure settings in “Load Settings”, then load it."
            )
        else:
            self.summary_label.setText(
                "No models found yet. Put .gguf files in the library folder, or click "
                "“Add Model from PC…” to link models from anywhere on your computer."
            )

        # Restore / choose selection.
        target = prev_path
        if target is None:
            active_rec = self._find_active_record()
            if active_rec is not None:
                target = active_rec.path
        if target is None and self._records:
            target = self._records[0].path
        selected = self._select_path(target)
        if not selected:
            self.tree.setCurrentItem(None)
        self._on_selection_changed()

    # ── selection / details ──────────────────────────────────────────────
    def _detail_html(self, rec: Optional[ModelRecord], extra_html: str = "") -> str:
        if rec is None:
            return (
                "Select a model from the list to see its details, or add models from "
                "anywhere on your computer with “Add Model from PC…”."
            )
        esc = html.escape
        ok, reason = is_model_feasible(rec.path, self._hw)
        size_str = f"{rec.size_gb:.2f} GB" if rec.size_gb >= 1.0 else f"{rec.size_mb:.0f} MB"
        meta = [
            f"Architecture: {esc(rec.architecture or 'unknown')}",
            f"Quant: {esc(rec.quant or 'unknown')}",
            f"~{rec.params_b:.1f}B params",
            size_str,
        ]
        g = rec.gguf
        if g is not None and g.is_valid:
            if g.context_length:
                meta.append(f"train context {g.context_length:,}")
            if g.block_count:
                meta.append(f"{g.block_count} layers")
            if g.expert_count:
                meta.append(f"MoE: {g.expert_count} experts")
        lines = []
        title = f"<b>{esc(rec.name)}</b>"
        if self._is_active(rec):
            title += "  <span style='color:#a6da95'>● active</span>"
        lines.append(title)
        lines.append(f"<span style='color:#a6adc8'>File:</span> {esc(str(rec.path))}")
        if rec.is_link:
            lines.append(
                f"<span style='color:#a6adc8'>Shortcut in library:</span> {esc(str(rec.library_path))}"
            )
            lines.append("<span style='color:#f5a97f'>🔗 Linked model — the original file stays where it is; only a shortcut lives in the library.</span>")
        lines.append(" · ".join(meta))
        if ok:
            backend = self._hw.recommended_backend().value.upper()
            lines.append(f"<span style='color:#a6da95'>✅ Ready to load on {backend}.</span>")
        else:
            lines.append(f"<span style='color:#ed8796'>⚠️ {esc(reason)}</span>")
        if extra_html:
            lines.append(extra_html)
        return "<br>".join(lines)

    def _update_selected_model_banner(self, rec: Optional[ModelRecord]) -> None:
        if rec is None:
            self.selected_model_label.setText(
                "Your selected model is: <b>none</b> — select a model from the list."
            )
        else:
            self.selected_model_label.setText(
                f"Your selected model is <b>{html.escape(rec.name)}</b>. "
                "<span style='color:#a6adc8;'>The Load Settings tab below is now "
                "configured for this model.</span>"
            )

    def _on_selection_changed(self) -> None:
        rec = self.selected_record()
        self._update_selected_model_banner(rec)
        self.detail_label.setText(self._detail_html(rec))
        if not self._busy:
            self.load_progress.setVisible(False)
            self.load_status_label.setVisible(False)
        self.load_settings.set_model_info(rec.path if rec is not None else None,
                                          is_link=bool(rec and rec.is_link))
        self._update_buttons()

    def _show_load_snapshot(self, snap) -> None:
        lines = snapshot_lines(snap)
        parts = [lines["size"], lines["gpu"], lines["cpu"], lines["phase"]]
        if lines["note"]:
            parts.append(lines["note"])
        self.load_status_label.setText("\n".join(parts))
        self.load_status_label.setVisible(True)
        self.load_progress.setVisible(True)
        self.load_progress.setRange(0, 100)
        self.load_progress.setValue(max(0, min(100, int(snap.progress or 0))))

    def _poll_load_progress(self) -> None:
        if not self._busy:
            return
        snap = get_load_tracker().snapshot()
        if snap.active:
            self._load_seen_active = True
            self._load_attempt_ids.add(snap.load_id)
            self._show_load_snapshot(snap)
        elif self._load_seen_active:
            # The attempt finished (ready or failed); fallback attempts restart
            # as active on the next poll while the worker is still running.
            self._load_seen_active = False
            self._show_load_snapshot(snap)
            self.load_progress.setVisible(False)

    def _update_buttons(self) -> None:
        rec = self.selected_record()
        feasible = False
        if rec is not None:
            feasible, _ = is_model_feasible(rec.path, self._hw)
        busy = self._busy
        external = bool(self._current_external_url())
        self.load_btn.setEnabled(bool(feasible) and not busy and not external)
        self.unload_btn.setEnabled(not busy and not external)
        self.remove_link_btn.setEnabled(bool(rec and rec.is_link) and not busy)
        self.open_containing_btn.setEnabled(rec is not None)
        self.add_model_btn.setEnabled(not busy)
        self.add_folder_btn.setEnabled(not busy)
        self.change_folder_btn.setEnabled(not busy)
        self.use_default_btn.setEnabled(not busy)
        self.refresh_btn.setEnabled(not busy)
        self.open_folder_btn.setEnabled(not busy)
        self.tabs.setTabEnabled(0, not busy)
        self.tree.setEnabled(not busy)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._update_buttons()

    # ── library folder actions ───────────────────────────────────────────
    def _on_change_folder(self) -> None:
        start = self.current_dir()
        chosen = QFileDialog.getExistingDirectory(
            self,
            "Select model library folder",
            str(start) if start.exists() else str(Path.home()),
        )
        if not chosen:
            return
        try:
            new_dir = set_models_dir(chosen, self._config)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Could not set models folder")
            QMessageBox.critical(self, "Could not change folder", str(exc))
            return
        self.refresh()
        self.summary_label.setText(
            f"✓ Library folder changed to: {new_dir}  —  add models with “Add Model from PC…” "
            "or copy .gguf files into it."
        )

    def _on_use_default_folder(self) -> None:
        try:
            new_dir = set_models_dir(None, self._config)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Could not reset models folder")
            QMessageBox.critical(self, "Could not reset folder", str(exc))
            return
        self.refresh()
        self.summary_label.setText(f"✓ Using the default library folder: {new_dir}")

    def _on_open_folder(self) -> None:
        lib = ensure_models_dir(None, self._config)
        try:
            self._open_in_explorer(lib)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Could not open models folder")
            QMessageBox.warning(self, "Could not open folder", str(exc))

    def _on_open_containing_folder(self) -> None:
        rec = self.selected_record()
        if rec is None:
            return
        try:
            self._open_in_explorer(rec.path.parent)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Could not open model folder")
            QMessageBox.warning(self, "Could not open folder", str(exc))

    # ── add / remove shortcuts ───────────────────────────────────────────
    def _on_add_model(self) -> None:
        lib = ensure_models_dir(None, self._config)
        start = self._config.get("last_model_browse_dir")
        if not start or not Path(str(start)).exists():
            start = str(Path.home())
        paths, _sel = QFileDialog.getOpenFileNames(
            self,
            "Add GGUF model(s) from your computer (any drive)",
            str(start),
            "GGUF models (*.gguf *.GGUF);;All files (*)",
        )
        if not paths:
            return
        try:
            self._config.set("last_model_browse_dir", str(Path(paths[0]).parent), save=False)
        except Exception:  # noqa: BLE001
            pass

        linked = 0
        already = 0
        errors: list[str] = []
        first_target: Optional[Path] = None
        for raw in paths:
            try:
                _entry, created = create_model_shortcut(lib, raw)
                try:
                    target = Path(raw).expanduser().resolve()
                except OSError:
                    target = Path(raw).expanduser()
                if first_target is None:
                    first_target = target
                if created:
                    linked += 1
                else:
                    already += 1
            except Exception as exc:  # noqa: BLE001
                errors.append(f"• {Path(raw).name}: {exc}")

        self.refresh(select_path=first_target)
        parts: list[str] = []
        if linked:
            parts.append(
                f"✓ {linked} model(s) linked from your PC.\nShortcut(s) created in:\n{lib}"
            )
        if already:
            parts.append(f"ℹ️ {already} file(s) were already inside the library folder.")
        if errors:
            parts.append("⚠️ Some files could not be added:\n" + "\n".join(errors))
        if parts:
            QMessageBox.information(self, "Add model to library", "\n\n".join(parts))

    def _on_add_folder(self) -> None:
        """Link every .gguf model found in a folder (and its subfolders) to the library."""
        lib = ensure_models_dir(None, self._config)
        start = self._config.get("last_model_browse_dir")
        if not start or not Path(str(start)).exists():
            start = str(Path.home())
        chosen = QFileDialog.getExistingDirectory(
            self,
            "Add all GGUF models from a folder (any drive)",
            str(start),
        )
        if not chosen:
            return
        try:
            self._config.set("last_model_browse_dir", chosen, save=False)
        except Exception:  # noqa: BLE001
            pass

        folder = Path(chosen)
        found = find_gguf_files_in_folder(folder)
        if not found:
            QMessageBox.information(
                self,
                "Add folder to library",
                f"No usable .gguf model files were found in:\n{folder}\n\n"
                "Projector files (mmproj) and extra split shards are skipped automatically.",
            )
            return

        linked = 0
        already = 0
        errors: list[str] = []
        first_target: Optional[Path] = None
        for raw in found:
            try:
                _entry, created = create_model_shortcut(lib, raw)
                if first_target is None:
                    first_target = raw
                if created:
                    linked += 1
                else:
                    already += 1
            except Exception as exc:  # noqa: BLE001
                errors.append(f"• {raw.name}: {exc}")

        self.refresh(select_path=first_target)
        parts = [f"Found {len(found)} model file(s) in {folder}."]
        if linked:
            parts.append(f"✓ {linked} model(s) linked from your PC.\nShortcut(s) created in:\n{lib}")
        if already:
            parts.append(f"ℹ️ {already} file(s) were already inside the library folder.")
        if errors:
            parts.append("⚠️ Some files could not be added:\n" + "\n".join(errors))
        QMessageBox.information(self, "Add folder to library", "\n\n".join(parts))

    def _on_remove_shortcut(self) -> None:
        rec = self.selected_record()
        if rec is None or not rec.is_link:
            return
        answer = QMessageBox.question(
            self,
            "Remove shortcut",
            "Remove this shortcut from the model library?\n\n"
            f"Shortcut: {rec.library_path.name}\n"
            f"Original model: {rec.path}\n\n"
            "The original model file will NOT be deleted.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if remove_model_shortcut(rec):
            self.refresh()
            self.summary_label.setText(self.summary_label.text() + "  ·  Shortcut removed.")
        else:
            QMessageBox.warning(
                self,
                "Could not remove shortcut",
                f"DevRoom could not remove:\n{rec.library_path}",
            )

    # ── load / unload ────────────────────────────────────────────────────
    def _on_load(self) -> None:
        rec = self.selected_record()
        if rec is None or self._busy:
            return
        external_url = self._current_external_url()
        if external_url:
            # External OpenAI-compatible server: never start the local
            # llama-server process for this panel.
            self.load_status_label.setText(
                f"External model server is configured ({external_url}). "
                "The local llama-server is not started; click Test Connection "
                "above to verify the server, or clear the URL to use local models."
            )
            self.load_status_label.setVisible(True)
            self.load_progress.setVisible(False)
            return
        ok, reason = is_model_feasible(rec.path, self._hw)
        if not ok:
            QMessageBox.warning(self, "Model too large", reason)
            return

        # Persist every load setting so the running server always matches the UI
        # (and the values survive restarts even if the dialog is closed later).
        try:
            self._config.update(self.load_settings.to_config_dict())
        except Exception:  # noqa: BLE001
            logger.exception("Could not persist load settings")
        params = self.load_settings.params()

        self._set_busy(True)
        self.detail_label.setText(
            self._detail_html(
                rec,
                "<span style='color:#f9e2af'>⏳ Starting llama-server, please wait… "
                "(first load of a large model can take a while)</span>",
            )
        )
        self._load_seen_active = False
        self._load_attempt_ids.clear()
        self._load_started_at = time.time()
        self._load_model_path = str(rec.path)
        self.load_status_label.setText(
            "Preparing llama-server with the active load settings…\n"
            "Total model size and GPU offload will appear as soon as the effective "
            "settings are resolved."
        )
        self.load_status_label.setVisible(True)
        self.load_progress.setRange(0, 0)
        self.load_progress.setVisible(True)
        self._load_progress_timer.start()

        worker = ModelLoadWorker(rec.path, self._hw, parent=self, params=params)
        worker.loaded.connect(self._on_load_success)
        worker.failed.connect(self._on_load_failed)
        worker.finished.connect(self._on_worker_finished)
        self._loader = worker
        worker.start()

    def _current_attempt_snapshot(self):
        snap = get_load_tracker().snapshot()
        if snap.load_id in self._load_attempt_ids:
            return snap
        # Very fast loads or early failures can finish before the first poll.
        if (
            snap.model_path == self._load_model_path
            and snap.finished_at
            and snap.finished_at >= self._load_started_at
        ):
            return snap
        return None

    def _on_worker_finished(self) -> None:
        self._load_progress_timer.stop()
        self._loader = None
        if self._busy:
            self._set_busy(False)

    def _on_load_success(self, model_name: str, port: int) -> None:
        path = Path(model_name)
        self._config.set("active_model", str(path))
        actual_n_ctx = 0
        requested_n_ctx = 0
        context_warning = ""
        fallback_used = False
        try:
            srv = get_server()
            fallback_used = bool(srv.fallback_used)
            actual_n_ctx = int(getattr(srv, "actual_n_ctx", 0) or 0)
            requested_n_ctx = int(getattr(srv, "requested_n_ctx", 0) or 0)
            context_warning = str(getattr(srv, "context_warning", "") or "")
        except Exception:  # noqa: BLE001
            pass
        get_bus().publish(
            EventTopic.MODEL_LOADED,
            {
                "model_name": str(path),
                "port": port,
                "actual_n_ctx": actual_n_ctx,
                "requested_n_ctx": requested_n_ctx,
                "context_warning": context_warning,
            },
            source="model_manager",
        )
        self._loader = None
        self._set_busy(False)
        fallback_note = ""
        if fallback_used:
            fallback_note = (
                " <span style='color:#f9e2af'>(automatic safer fallback settings were "
                "applied and saved for next time)</span>"
            )
        context_note = ""
        if context_warning:
            context_note = (
                f"<br><span style='color:#ed8796'>⚠ {context_warning}</span>"
            )
        self.refresh(select_path=path)
        # Reflect any learned/fallback settings back into the Load Settings tab.
        try:
            if self.load_settings.is_auto_optimize():
                self.load_settings.apply_auto_for_model(path, refresh_memory=False)
        except Exception:  # noqa: BLE001
            logger.debug("Could not refresh auto settings after load", exc_info=True)
        rec = self.selected_record()
        self.detail_label.setText(
            self._detail_html(
                rec,
                f"<span style='color:#a6da95'>✅ Model loaded successfully on port {port}"
                f"{fallback_note}. The AI assistant is now connected.</span>{context_note}",
            )
        )
        snap = self._current_attempt_snapshot()
        if snap is not None:
            self._show_load_snapshot(snap)
            self.load_progress.setVisible(False)
        self.model_loaded.emit(str(path), port)

    def _on_load_failed(self, err: str) -> None:
        self._loader = None
        self._set_busy(False)
        self._load_progress_timer.stop()
        rec = self.selected_record()
        self.detail_label.setText(
            self._detail_html(
                rec,
                "<span style='color:#ed8796'>❌ Failed to load the model with the current settings.</span>",
            )
        )
        snap = self._current_attempt_snapshot()
        if snap is not None and (snap.error or snap.phase):
            self._show_load_snapshot(snap)
        else:
            self.load_status_label.setText(
                "❌ llama-server could not start.\n" + str(err).strip()[:1500]
            )
            self.load_status_label.setVisible(True)
        self.load_progress.setVisible(False)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle("Failed to load model")
        box.setText("llama-server could not start with the current settings.")
        box.setInformativeText(
            "Review the Load Settings (offload, context size, architecture options) and try again. "
            "Technical details are shown below."
        )
        box.setDetailedText(str(err))
        box.exec()

    def _on_unload(self) -> None:
        if self._busy:
            return
        self._load_progress_timer.stop()
        self.load_progress.setVisible(False)
        self.load_status_label.setVisible(False)
        try:
            get_server().stop()
        except Exception as exc:  # noqa: BLE001
            logger.exception("Error unloading model")
            QMessageBox.warning(self, "Unload failed", str(exc))
        try:
            self._config.set("active_model", None)
            get_bus().publish(EventTopic.MODEL_UNLOADED, {}, source="model_manager")
        except Exception:  # noqa: BLE001
            logger.exception("Error publishing model unloaded event")
        self.refresh()
        rec = self.selected_record()
        self.detail_label.setText(
            self._detail_html(rec, "<span style='color:#a6adc8'>■ Model unloaded.</span>")
        )
        self.model_unloaded.emit()

    def apply_settings_to_config(self) -> None:
        """Persist all load-setting widgets and server backend into config.json."""
        try:
            values = dict(self.load_settings.to_config_dict())
            values["model_server_url"] = self._current_external_url()
            values["model_server_api_key"] = self.server_api_key_edit.text().strip()
            self._config.update(values)
        except Exception:  # noqa: BLE001
            logger.exception("Could not persist load settings")


class ModelManagerDialog(QDialog):
    """Standalone dialog wrapping ModelManagerPanel."""

    def __init__(self, parent=None, config=None, hw: Optional[HardwareProfile] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("DevRoom Model Manager")
        self.setMinimumSize(980, 720)
        layout = QVBoxLayout(self)
        self.panel = ModelManagerPanel(config=config, hw=hw, parent=self)
        layout.addWidget(self.panel, stretch=1)
        row = QHBoxLayout()
        row.addStretch(1)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        row.addWidget(close_btn)
        layout.addLayout(row)

    def _busy_guard(self) -> bool:
        if self.panel.is_loading():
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
        self.panel.apply_settings_to_config()
        super().accept()

    def reject(self) -> None:
        if self._busy_guard():
            return
        super().reject()
