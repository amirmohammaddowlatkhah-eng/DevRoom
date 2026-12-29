"""
Comprehensive llama-server load settings panel for DevRoom.

Beginner-friendly "Basic" tab plus advanced offload/memory, architecture/RoPE,
template/multimodal, speculative decoding, sampling, logging and server tabs.
Every field maps 1:1 to a LlamaParams field (ai/optimizer.py) and a config key
persisted in %APPDATA%/DevRoom/config.json.
"""
from __future__ import annotations

import html
import logging
import os
import subprocess
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ai import tune_cache
from ai.load_plan import resolve_load_plan
from ui.common.icons import set_icon, set_tab_icon
from ai.gguf import GgufInfo, guess_quantization, inspect_gguf
from ai.hardware import HardwareProfile, refresh_hardware_memory
from ai.model_library import find_draft_candidates, find_mmproj_candidates
from ai.optimizer import (
    AUTO_HARDWARE_FIELDS,
    LEARNED_EXTRA_FIELDS,
    LlamaParams,
    architecture_profile,
    auto_tune_details,
    ensure_context_extrapolation,
    estimate_context_memory,
    hardware_tuned_params,
    learned_auto_params,
    max_context_for_memory,
    preset_params_from_params,
    resolve_context_coverage,
    suggested_architecture_params,
    summarize_auto_tune,
    usable_memory_for_context,
)

logger = logging.getLogger(__name__)

_CACHE_TYPES = ["f16", "f32", "bf16", "q8_0", "q4_0", "q4_1", "q5_0", "q5_1", "iq4_nl", "f8_e4m3"]

_BUILTIN_TEMPLATES = [
    "bailing", "bailing-think", "bailing2", "chatglm3", "chatglm4", "chatml",
    "command-r", "deepseek", "deepseek-ocr", "deepseek2", "deepseek3",
    "exaone-moe", "exaone3", "exaone4", "falcon3", "gemma", "gigachat",
    "glmedge", "gpt-oss", "granite", "granite-4.0", "granite-4.1", "grok-2",
    "hunyuan-dense", "hunyuan-moe", "hunyuan-vl", "kimi-k2", "llama2",
    "llama2-sys", "llama2-sys-bos", "llama2-sys-strip", "llama3", "llama4",
    "megrez", "minicpm", "mistral-v1", "mistral-v3", "mistral-v3-tekken",
    "mistral-v7", "mistral-v7-tekken", "monarch", "openchat", "orion",
    "pangu-embedded", "phi3", "phi4", "rwkv-world", "seed_oss", "smolvlm",
    "solar-open", "vicuna", "vicuna-orca", "yandex", "zephyr",
]


class ModelLoadSettingsWidget(QWidget):
    """All model load options, grouped into focused tabs with a CLI preview."""

    auto_optimize_toggled = Signal(bool)

    def __init__(self, config, hw: HardwareProfile, parent=None) -> None:
        super().__init__(parent)
        self._config = config
        self._hw = hw
        self._gguf_info: Optional[GgufInfo] = None
        self._model_path: Optional[Path] = None
        self._model_is_link: bool = False
        self._auto_mmproj: str = ""
        # Per-field locks (pins) that exempt a field from auto-optimize/presets.
        self._lock_buttons: dict[str, QToolButton] = {}
        self._pinned: set[str] = set()
        self._suppress_override_write: bool = False
        self._suppress_preset_toggle: bool = False
        # True after the user edited the context while auto-optimize was off, so
        # turning auto-optimize back on can pin that manual value before tuning.
        self._manual_context_pending: bool = False
        self._last_auto_details = None
        self._build_ui()
        self.load_from_config(config)

    # ── widget helpers ───────────────────────────────────────────────────
    def _spin(
        self,
        lo: int,
        hi: int,
        *,
        special: Optional[str] = None,
        step: int = 1,
        suffix: str = "",
        tip: str = "",
    ) -> QSpinBox:
        w = QSpinBox()
        w.setRange(lo, hi)
        w.setSingleStep(step)
        if special is not None:
            w.setSpecialValueText(special)
        if suffix:
            w.setSuffix(suffix)
        if tip:
            w.setToolTip(tip)
        return w

    def _double(
        self,
        lo: float,
        hi: float,
        *,
        special: Optional[str] = None,
        decimals: int = 3,
        step: float = 0.1,
        tip: str = "",
    ) -> QDoubleSpinBox:
        w = QDoubleSpinBox()
        w.setDecimals(decimals)
        w.setRange(lo, hi)
        w.setSingleStep(step)
        if special is not None:
            w.setSpecialValueText(special)
        if tip:
            w.setToolTip(tip)
        return w

    def _combo(self, items: list[tuple[str, Any]], tip: str = "", *, editable: bool = False) -> QComboBox:
        w = QComboBox()
        w.setEditable(editable)
        for label, data in items:
            w.addItem(label, data)
        if tip:
            w.setToolTip(tip)
        return w

    def _line(self, placeholder: str = "", tip: str = "") -> QLineEdit:
        w = QLineEdit()
        w.setPlaceholderText(placeholder)
        if tip:
            w.setToolTip(tip)
        return w

    def _check(self, text: str, tip: str = "") -> QCheckBox:
        w = QCheckBox(text)
        if tip:
            w.setToolTip(tip)
        return w

    def _lockable(self, widget: QWidget, name: str) -> QWidget:
        """Wrap an auto-managed field with a small lock (pin) toggle."""
        container = QWidget()
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addWidget(widget, stretch=1)
        btn = QToolButton()
        set_icon(btn, "unlock", "muted", 14)
        btn.setCheckable(True)
        btn.setAutoRaise(True)
        btn.setToolTip(
            "Lock (pin) this field so auto-optimize and architecture presets stop "
            "changing it. The locked value is saved per model."
        )
        btn.setFixedWidth(28)
        btn.toggled.connect(lambda checked, n=name: self._on_lock_toggled(n, checked))
        row.addWidget(btn)
        self._lock_buttons[name] = btn

        def _edited(*_args, n=name) -> None:
            self._on_auto_field_edited(n)
            if n in ("n_ctx", "rope_scaling", "rope_scale"):
                self._update_context_status()

        if isinstance(widget, (QSpinBox, QDoubleSpinBox)):
            widget.valueChanged.connect(_edited)
        elif isinstance(widget, QComboBox):
            widget.currentIndexChanged.connect(_edited)
        elif isinstance(widget, QCheckBox):
            widget.toggled.connect(_edited)
        elif isinstance(widget, QLineEdit):
            widget.textChanged.connect(_edited)
        return container

    def _path_row(
        self,
        line: QLineEdit,
        title: str,
        filters: str,
        *,
        directory: bool = False,
    ) -> QWidget:
        container = QWidget()
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addWidget(line, stretch=1)
        btn = QPushButton("…")
        btn.setFixedWidth(30)
        btn.setToolTip(f"Browse: {title}")

        def _browse() -> None:
            start = line.text().strip()
            if start and Path(start).parent.exists():
                start_dir = str(Path(start).parent)
            elif start and Path(start).exists():
                start_dir = str(Path(start))
            else:
                last = self._config.get("last_model_browse_dir") if self._config else None
                start_dir = str(last) if last and Path(str(last)).exists() else str(Path.home())
            if directory:
                path = QFileDialog.getExistingDirectory(self, title, start_dir)
            else:
                path, _sel = QFileDialog.getOpenFileName(self, title, start_dir, filters)
            if path:
                line.setText(path)
                try:
                    parent = str(Path(path).parent)
                    if self._config is not None:
                        self._config.set("last_model_browse_dir", parent, save=False)
                except Exception:  # noqa: BLE001
                    pass

        btn.clicked.connect(_browse)
        row.addWidget(btn)
        return container

    def _device_row(self, line: QLineEdit) -> QWidget:
        """Line edit + button that asks llama-server for its available devices."""
        container = QWidget()
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addWidget(line, stretch=1)
        btn = QPushButton("Detect")
        btn.setFixedWidth(60)
        btn.setToolTip("Run llama-server --list-devices and show the available devices.")
        btn.clicked.connect(self._show_available_devices)
        row.addWidget(btn)
        return container

    def _show_available_devices(self) -> None:
        from ai.server_manager import _exe_for_backend
        from app.constants import Backend

        candidates: list[Path] = []
        try:
            preferred = _exe_for_backend(self._hw.recommended_backend())
            if preferred is not None:
                candidates.append(preferred)
        except Exception:  # noqa: BLE001
            pass
        for backend in (Backend.CUDA, Backend.VULKAN, Backend.CPU):
            try:
                exe = _exe_for_backend(backend)
            except Exception:  # noqa: BLE001
                exe = None
            if exe is not None and exe not in candidates:
                candidates.append(exe)
        if not candidates:
            QMessageBox.warning(self, "Device detection", "No llama-server binary was found in 'resources'.")
            return
        flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
        last_err = ""
        for exe in candidates:
            try:
                out = subprocess.check_output(
                    [str(exe), "--list-devices"],
                    stderr=subprocess.STDOUT,
                    timeout=15,
                    text=True,
                    creationflags=flags,
                )
            except Exception as exc:  # noqa: BLE001
                last_err = str(exc)
                continue
            text = (out or "").strip() or "No devices reported."
            QMessageBox.information(
                self,
                f"Available devices ({exe.parent.name})",
                f"{text}\n\nUse these names in the device field, e.g. Vulkan0 or CUDA0 "
                "(comma separated for several GPUs, or 'none' to keep the model on CPU).",
            )
            return
        QMessageBox.warning(
            self,
            "Device detection failed",
            f"Could not query llama-server --list-devices.\n\n{last_err}",
        )

    @staticmethod
    def _form(parent: QWidget) -> QFormLayout:
        form = QFormLayout(parent)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        return form

    @staticmethod
    def _hint(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("color: #8a91b0; font-size: 11px;")
        return lbl

    # ── UI construction ──────────────────────────────────────────────────
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        # Clear target banner: always shows which model these settings apply to.
        self.target_model_label = QLabel("")
        self.target_model_label.setWordWrap(True)
        self.target_model_label.setTextFormat(Qt.TextFormat.RichText)
        self.target_model_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.target_model_label.setStyleSheet(
            "background-color: #181825; border: 1px solid #313244; border-radius: 6px; "
            "padding: 8px; color: #cdd6f4; font-size: 12px;"
        )
        root.addWidget(self.target_model_label)
        self._update_target_model_label()

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_basic_tab(), "Basic")
        self.tabs.addTab(self._build_offload_tab(), "Offload && Memory")
        self.tabs.addTab(self._build_architecture_tab(), "Architecture && Context")
        self.tabs.addTab(self._build_model_tab(), "Template && Multimodal")
        self.tabs.addTab(self._build_speculative_tab(), "Speculative")
        self.tabs.addTab(self._build_sampling_tab(), "Sampling")
        self.tabs.addTab(self._build_advanced_tab(), "Advanced / Server")
        for index, (icon_name, color_role) in enumerate((
            ("sliders", "accent"),
            ("layers", "teal"),
            ("cpu", "purple"),
            ("layout", "pink"),
            ("zap", "warn"),
            ("activity", "success"),
            ("server", "muted"),
        )):
            set_tab_icon(self.tabs, index, icon_name, color_role, 15)
        root.addWidget(self.tabs, stretch=1)

        # Bottom action bar
        bar = QHBoxLayout()
        bar.setContentsMargins(4, 2, 4, 2)
        bar.setSpacing(6)

        self.reset_defaults_btn = QPushButton("Reset Defaults")
        set_icon(self.reset_defaults_btn, "rotate-ccw", None, 14)
        self.reset_defaults_btn.setToolTip("Reset every load setting on this page to its default value.")
        self.reset_defaults_btn.clicked.connect(self.reset_defaults)
        bar.addWidget(self.reset_defaults_btn)

        self.bar_preset_btn = QPushButton("Architecture Preset")
        set_icon(self.bar_preset_btn, "sparkles", "purple", 14)
        self.bar_preset_btn.setToolTip(
            "Apply recommended options for the selected model's architecture "
            "(MoE CPU offload, reasoning format, embedding mode, vision projector, ...)."
        )
        self.bar_preset_btn.clicked.connect(self.apply_architecture_preset)
        self.bar_preset_btn.setEnabled(False)
        bar.addWidget(self.bar_preset_btn)

        bar.addSpacing(8)
        self.save_model_preset_chk = QCheckBox("Save settings for this model")
        self.save_model_preset_chk.setToolTip(
            "Save every load setting on these tabs as the default preset for the "
            "selected model. Whenever this model is loaded (from the Models tab or "
            "the Command Palette), these saved settings are used automatically."
        )
        self.save_model_preset_chk.setEnabled(False)
        self.save_model_preset_chk.toggled.connect(self._on_save_preset_toggled)
        bar.addWidget(self.save_model_preset_chk)

        bar.addStretch(1)

        self.preview_btn = QPushButton("Preview CLI")
        set_icon(self.preview_btn, "terminal", "accent", 14)
        self.preview_btn.setToolTip("Show the exact llama-server command line generated from these settings.")
        self.preview_btn.clicked.connect(self._show_command_preview)
        bar.addWidget(self.preview_btn)

        self.copy_btn = QPushButton("Copy CLI")
        set_icon(self.copy_btn, "copy", None, 14)
        self.copy_btn.setToolTip("Copy the generated llama-server command line to the clipboard.")
        self.copy_btn.clicked.connect(self._copy_command)
        bar.addWidget(self.copy_btn)
        root.addLayout(bar)

    def _scroll_tab(self, content: QWidget) -> QScrollArea:
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setWidget(content)
        return area

    def _page(self) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(8)
        return page, outer

    # ── Basic ────────────────────────────────────────────────────────────
    def _build_basic_tab(self) -> QWidget:
        page, outer = self._page()

        self.auto_opt_chk = QCheckBox("Auto-optimize settings for your hardware & model (recommended)")
        self.auto_opt_chk.setToolTip(
            "Automatically picks the best context size, GPU layer offload, CPU threads, "
            "batch sizes, Flash Attention, KV cache precision, MoE CPU offload and "
            "multi-GPU split for the selected model on your detected hardware "
            "(using real free VRAM/RAM and the Vulkan backend for AMD GPUs).\n"
            "Use the lock button next to a field to pin it manually while the rest stays "
            "auto-managed. Uncheck to edit every field manually."
        )
        self.auto_opt_chk.toggled.connect(self._on_auto_opt_toggled)
        outer.addWidget(self.auto_opt_chk)
        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        self.auto_opt_status = QLabel("")
        self.auto_opt_status.setWordWrap(True)
        self.auto_opt_status.setStyleSheet(
            "color: #a6da95; font-size: 11px; margin-left: 22px;"
        )
        status_row.addWidget(self.auto_opt_status, stretch=1)
        self.reset_to_auto_btn = QPushButton("Reset to Auto")
        set_icon(self.reset_to_auto_btn, "rotate-ccw", None, 13)
        self.reset_to_auto_btn.setToolTip(
            "Release every locked field for this model and re-apply automatic tuning."
        )
        self.reset_to_auto_btn.clicked.connect(self.reset_to_auto)
        status_row.addWidget(self.reset_to_auto_btn)
        outer.addLayout(status_row)

        self.auto_explain_label = QLabel("")
        self.auto_explain_label.setWordWrap(True)
        self.auto_explain_label.setTextFormat(Qt.TextFormat.PlainText)
        self.auto_explain_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.auto_explain_label.setStyleSheet(
            "background-color: #181825; border: 1px solid #313244; border-radius: 6px; "
            "padding: 6px; color: #cdd6f4; font-size: 11px;"
        )
        self.auto_explain_label.hide()
        outer.addWidget(self.auto_explain_label)

        box = QGroupBox("Core performance")
        form = self._form(box)
        self.n_ctx = self._spin(
            0, 131072, special="From model", step=512,
            tip="Prompt context length (-c). 0 = take from model metadata. "
                "Editing this field automatically locks your value so auto-optimize "
                "keeps it for this model.",
        )
        form.addRow("Context size (-c):", self._lockable(self.n_ctx, "n_ctx"))
        self.ctx_extrap_label = QLabel("")
        self.ctx_extrap_label.setWordWrap(True)
        self.ctx_extrap_label.setStyleSheet("color: #8a91b0; font-size: 11px;")
        self.ctx_extrap_label.hide()
        form.addRow(self.ctx_extrap_label)
        self.fit_ctx_btn = QPushButton("Fit context to available memory")
        self.fit_ctx_btn.setToolTip(
            "Set the context size to the largest value that should fit in the "
            "available GPU/RAM memory (leaves a safety margin for weights and "
            "compute buffers). It locks the field so auto-tune keeps your choice."
        )
        self.fit_ctx_btn.clicked.connect(self._fit_context_to_memory)
        form.addRow(self.fit_ctx_btn)

        self.n_gpu_layers = self._spin(
            -1, 999, special="Auto (llama.cpp)",
            tip="Layers to offload to GPU (-ngl). -1 = auto (llama.cpp decides), 999 = all layers.",
        )
        form.addRow("GPU layers (-ngl):", self._lockable(self.n_gpu_layers, "n_gpu_layers"))

        self.n_threads = self._spin(
            0, 256, special="Auto", tip="CPU threads for generation (-t). 0 = auto.",
        )
        form.addRow("CPU threads (-t):", self._lockable(self.n_threads, "n_threads"))

        self.n_threads_batch = self._spin(
            0, 256, special="Same as -t", tip="CPU threads for prompt processing (-tb).",
        )
        form.addRow("Batch threads (-tb):", self._lockable(self.n_threads_batch, "n_threads_batch"))

        self.n_batch = self._spin(
            1, 65536, step=64, tip="Logical maximum batch size (-b).",
        )
        form.addRow("Logical batch (-b):", self._lockable(self.n_batch, "n_batch"))

        self.n_ubatch = self._spin(
            1, 65536, step=64, tip="Physical maximum batch size (-ub).",
        )
        form.addRow("Physical batch (-ub):", self._lockable(self.n_ubatch, "n_ubatch"))

        self.n_parallel = self._spin(
            -1, 128, special="Auto", tip="Number of parallel server slots (-np). -1 = auto.",
        )
        form.addRow("Parallel slots (-np):", self.n_parallel)

        self.flash_attn = self._combo(
            [("Auto", "auto"), ("On", "on"), ("Off", "off")],
            tip="Flash Attention mode (-fa). 'Auto' lets llama.cpp decide.",
        )
        form.addRow("Flash Attention:", self._lockable(self.flash_attn, "flash_attn"))

        self.load_mode = self._combo(
            [
                ("Auto", "auto"),
                ("No special mode (none)", "none"),
                ("Memory-map (mmap)", "mmap"),
                ("Lock in RAM (mlock)", "mlock"),
                ("mmap + mlock", "mmap+mlock"),
                ("Direct I/O (dio)", "dio"),
            ],
            tip="How model weights are loaded into memory (-lm).",
        )
        form.addRow("Load mode (-lm):", self.load_mode)

        self.lazy_mode = self._combo(
            [
                ("Auto (on for tensors > 4 GiB)", "auto"),
                ("On (read rows on demand, needs mmap)", "on"),
                ("Off (keep all tensors resident)", "off"),
            ],
            tip="On-demand reading of certain tensors (-lzm).",
        )
        form.addRow("Lazy load (-lzm):", self.lazy_mode)

        self.fit = self._combo(
            [("On (auto-fit unset arguments)", "on"), ("Off", "off")],
            tip="Whether llama.cpp adjusts unset arguments to fit in device memory (--fit).",
        )
        form.addRow("Memory auto-fit:", self.fit)

        self.fit_target = self._line(
            "e.g. 1024  or  1024,2048",
            tip="Target free-memory margin per device in MiB for --fit (-fitt).",
        )
        form.addRow("Fit target (-fitt):", self.fit_target)

        self.fit_ctx = self._spin(
            0, 131072, special="Default (4096)", step=512,
            tip="Minimum context size that --fit may reduce to (-fitc).",
        )
        form.addRow("Fit min context (-fitc):", self.fit_ctx)

        self.jinja = self._check(
            "Use Jinja chat template engine (--jinja)",
            tip="Recommended for modern models. Disable only for legacy chat templates.",
        )
        form.addRow(self.jinja)

        outer.addWidget(box)
        outer.addWidget(self._hint(
            "Tip: use the Architecture & Context tab for per-architecture presets, "
            "RoPE/YaRN scaling and context caching, and the Offload & Memory tab for "
            "multi-GPU, MoE offload, KV cache types and CPU affinity."
        ))
        outer.addStretch(1)
        return self._scroll_tab(page)

    # ── Offload & Memory ─────────────────────────────────────────────────
    def _build_offload_tab(self) -> QWidget:
        page, outer = self._page()

        offload_box = QGroupBox("GPU offload & multi-GPU")
        form = self._form(offload_box)
        self.split_mode = self._combo(
            [
                ("Layer (pipelined, default)", "layer"),
                ("None (single GPU)", "none"),
                ("Row (parallelized)", "row"),
                ("Tensor (experimental)", "tensor"),
            ],
            tip="How the model is split across multiple GPUs (-sm).",
        )
        form.addRow("Split mode (-sm):", self.split_mode)

        self.tensor_split = self._line(
            "e.g. 3,1  or  0.6,0.4",
            tip="Proportional split per GPU (-ts), comma separated.",
        )
        form.addRow("Tensor split (-ts):", self._lockable(self.tensor_split, "tensor_split"))

        self.main_gpu = self._spin(
            0, 64, tip="Main GPU index (-mg) used with split-mode none/row.",
        )
        form.addRow("Main GPU (-mg):", self.main_gpu)

        self.device = self._line(
            "e.g. CUDA0,CUDA1 or Vulkan0 or none",
            tip="Comma-separated devices to use for offloading (-dev). "
                "Click Detect to ask llama-server --list-devices for the exact names.",
        )
        form.addRow("Devices (-dev):", self._device_row(self.device))

        self.rpc = self._line(
            "e.g. 192.168.1.10:50052,192.168.1.11:50052",
            tip="Comma-separated RPC backend servers (--rpc).",
        )
        form.addRow("RPC servers (--rpc):", self.rpc)

        self.numa = self._combo(
            [("Disabled", ""), ("Distribute", "distribute"), ("Isolate", "isolate"), ("numactl", "numactl")],
            tip="NUMA optimization mode (--numa).",
        )
        form.addRow("NUMA:", self.numa)

        self.op_offload = self._check(
            "Offload host tensor operations to GPU (--op-offload)",
            tip="Disable if you see GPU driver / numerical issues.",
        )
        form.addRow(self.op_offload)

        self.repack = self._check(
            "Enable weight repacking (--repack)",
            tip="Faster CPU inference for some quantizations; disable to save memory.",
        )
        form.addRow(self.repack)

        self.no_host = self._check(
            "Bypass host buffer (--no-host)",
            tip="Allows extra buffers to be used (advanced).",
        )
        form.addRow(self.no_host)

        self.check_tensors = self._check(
            "Check model tensors for invalid values on load (--check-tensors)",
            tip="Slow; useful for diagnosing corrupt model files.",
        )
        form.addRow(self.check_tensors)
        outer.addWidget(offload_box)

        kv_box = QGroupBox("KV cache & memory")
        kv_form = self._form(kv_box)
        self.kv_offload = self._check(
            "Offload KV cache to GPU (-kvo)",
            tip="Uncheck (-nkvo) to keep the KV cache in system RAM.",
        )
        kv_form.addRow(self.kv_offload)

        self.cache_type_k = self._combo([(c, c) for c in _CACHE_TYPES], tip="KV cache K type (-ctk).")
        kv_form.addRow("Cache type K (-ctk):", self._lockable(self.cache_type_k, "cache_type_k"))
        self.cache_type_v = self._combo([(c, c) for c in _CACHE_TYPES], tip="KV cache V type (-ctv).")
        kv_form.addRow("Cache type V (-ctv):", self._lockable(self.cache_type_v, "cache_type_v"))

        self.swa_full = self._check(
            "Use full-size sliding-window attention cache (--swa-full)",
            tip="Useful for Gemma 2/3 and other SWA models when context is long.",
        )
        kv_form.addRow(self._lockable(self.swa_full, "swa_full"))

        self.kv_unified = self._combo(
            [("Auto", "auto"), ("Enabled (single unified KV buffer)", "on"), ("Disabled (per-slot KV)", "off")],
            tip="Whether to share one unified KV buffer across all sequences (--kv-unified).",
        )
        kv_form.addRow("Unified KV buffer:", self.kv_unified)

        self.kv_unified_per_slot = self._spin(
            0, 1048576, special="Default", step=512,
            tip="Context limit per parallel slot with a shared KV pool (--kv-unified-per-slot).",
        )
        kv_form.addRow("KV per slot:", self.kv_unified_per_slot)

        self.ctx_checkpoints = self._spin(
            0, 4096, special="Default (32)",
            tip="Max context checkpoints kept per slot (--ctx-checkpoints).",
        )
        kv_form.addRow("Context checkpoints:", self.ctx_checkpoints)

        self.checkpoint_min_step = self._spin(
            -1, 1000000, special="Default (8192)", step=64,
            tip="Minimum spacing between context checkpoints in tokens (--checkpoint-min-step). "
                "0 = no minimum.",
        )
        kv_form.addRow("Checkpoint min step:", self.checkpoint_min_step)

        self.cache_ram = self._spin(
            -2, 1048576, special="Default (8192)", step=256, suffix=" MiB",
            tip="Maximum prompt cache in MiB (--cache-ram). -1 = no limit, 0 = disabled.",
        )
        kv_form.addRow("Prompt cache RAM:", self.cache_ram)

        self.cache_idle_slots = self._check(
            "Save idle slots to prompt cache (--cache-idle-slots)",
            tip="When unchecked, passes --no-cache-idle-slots.",
        )
        kv_form.addRow(self.cache_idle_slots)
        outer.addWidget(kv_box)

        moe_box = QGroupBox("Mixture-of-Experts (MoE) & layer offload")
        moe_form = self._form(moe_box)
        self.cpu_moe = self._check(
            "Keep ALL MoE expert weights on CPU (-cmoe)",
            tip="Only affects MoE architectures (DeepSeek, Qwen-MoE, Mixtral, ...).",
        )
        moe_form.addRow(self._lockable(self.cpu_moe, "cpu_moe"))

        self.n_cpu_moe = self._spin(
            0, 512, tip="Keep expert weights of the first N layers on CPU (-ncmoe).",
        )
        moe_form.addRow("CPU expert layers (-ncmoe):", self._lockable(self.n_cpu_moe, "n_cpu_moe"))

        self.n_cpu_ffn = self._spin(
            0, 512,
            tip="Keep dense FFN weights of the first N layers on CPU (-ncffn). Dense models only.",
        )
        moe_form.addRow("CPU dense FFN layers (-ncffn):", self.n_cpu_ffn)

        self.moe_cache_mib = self._spin(
            0, 1048576, step=64, suffix=" MiB",
            tip="GPU cache size for CPU-resident MoE experts (--moe-cache-mib).",
        )
        moe_form.addRow("MoE GPU cache:", self._lockable(self.moe_cache_mib, "moe_cache_mib"))

        self.moe_cache_cpu_share = self._double(
            0.0, 1.0, special="Disabled (0)", decimals=2, step=0.05,
            tip="Share of MoE cache misses computed on CPU instead of uploaded "
                "(--moe-cache-cpu-share), 0..1.",
        )
        moe_form.addRow("MoE cache CPU share:", self.moe_cache_cpu_share)

        self.override_tensor = self._line(
            "e.g. blk\\.\\d+\\.ffn_(up|down|gate)_exps\\.weight=CPU",
            tip="Override buffer type per tensor regex (-ot). Advanced MoE/offload tuning.",
        )
        moe_form.addRow("Override tensor (-ot):", self.override_tensor)
        outer.addWidget(moe_box)
        outer.addStretch(1)
        return self._scroll_tab(page)

    # ── Architecture & Context ───────────────────────────────────────────
    def _build_architecture_tab(self) -> QWidget:
        page, outer = self._page()

        arch_box = QGroupBox("Detected model architecture")
        arch_layout = QVBoxLayout(arch_box)
        self.arch_info_label = QLabel("Select a model to inspect its GGUF metadata.")
        self.arch_info_label.setWordWrap(True)
        self.arch_info_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.arch_info_label.setStyleSheet(
            "background-color: #181825; border: 1px solid #313244; border-radius: 6px; "
            "padding: 8px; color: #cdd6f4;"
        )
        arch_layout.addWidget(self.arch_info_label)
        arch_btns = QHBoxLayout()
        self.arch_preset_btn = QPushButton("Apply Architecture Preset")
        set_icon(self.arch_preset_btn, "sparkles", "purple", 14)
        self.arch_preset_btn.setToolTip(
            "Apply recommended options for the detected architecture "
            "(MoE CPU offload, reasoning format, embedding mode, vision projector, ...)."
        )
        self.arch_preset_btn.clicked.connect(self.apply_architecture_preset)
        self.arch_preset_btn.setEnabled(False)
        arch_btns.addWidget(self.arch_preset_btn)
        self.arch_preset_status = QLabel("")
        self.arch_preset_status.setWordWrap(True)
        self.arch_preset_status.setStyleSheet("color: #a6da95; font-size: 11px;")
        arch_btns.addWidget(self.arch_preset_status, stretch=1)
        arch_layout.addLayout(arch_btns)
        self.auto_arch_preset_chk = QCheckBox(
            "Apply the architecture preset automatically whenever a model is selected"
        )
        self.auto_arch_preset_chk.setToolTip(
            "When enabled, selecting a model immediately applies its recommended "
            "architecture options (MoE CPU offload, reasoning format, embedding mode, "
            "vision projector, model-recommended sampling, ...). You can still edit any "
            "field afterwards."
        )
        arch_layout.addWidget(self.auto_arch_preset_chk)
        outer.addWidget(arch_box)

        rope_box = QGroupBox("RoPE / YaRN context extension")
        rope_form = self._form(rope_box)
        self.auto_yarn_context = self._check(
            "Auto-extend context with YaRN when the selected size exceeds the model's native limit",
            tip="When enabled (default), choosing a context larger than the model's "
            "training context turns on YaRN with the smallest scale that covers it, "
            "so llama-server really uses the full selected size. Manual RoPE choices "
            "(None / Linear) are never overridden. When disabled, a too-large context "
            "is capped by llama-server at the native limit unless you configure YaRN yourself.",
        )
        self.auto_yarn_context.toggled.connect(lambda *_: self._update_context_status())
        rope_form.addRow(self.auto_yarn_context)
        self.rope_scaling = self._combo(
            [("From model", ""), ("None", "none"), ("Linear", "linear"), ("YaRN", "yarn")],
            tip="RoPE frequency scaling method (--rope-scaling).",
        )
        rope_form.addRow("RoPE scaling:", self.rope_scaling)
        self.rope_scale = self._double(
            0.0, 1000.0, special="Auto", decimals=3, step=0.1,
            tip="RoPE context scaling factor (--rope-scale).",
        )
        rope_form.addRow("RoPE scale:", self.rope_scale)
        self.rope_freq_base = self._double(
            0.0, 100000000.0, special="Auto", decimals=1, step=1000.0,
            tip="RoPE base frequency (--rope-freq-base).",
        )
        rope_form.addRow("RoPE freq base:", self.rope_freq_base)
        self.rope_freq_scale = self._double(
            0.0, 1000.0, special="Auto", decimals=4, step=0.05,
            tip="RoPE frequency scaling factor (--rope-freq-scale).",
        )
        rope_form.addRow("RoPE freq scale:", self.rope_freq_scale)
        self.yarn_orig_ctx = self._spin(
            0, 131072, special="From model", step=512,
            tip="YaRN original training context size (--yarn-orig-ctx).",
        )
        rope_form.addRow("YaRN orig ctx:", self.yarn_orig_ctx)
        self.yarn_ext_factor = self._double(
            -1.0, 100.0, special="Auto", decimals=2,
            tip="YaRN extrapolation mix factor (--yarn-ext-factor). 0.0 = full interpolation.",
        )
        rope_form.addRow("YaRN ext factor:", self.yarn_ext_factor)
        self.yarn_attn_factor = self._double(
            -1.0, 100.0, special="Auto", decimals=2,
            tip="YaRN attention magnitude scale (--yarn-attn-factor).",
        )
        rope_form.addRow("YaRN attn factor:", self.yarn_attn_factor)
        self.yarn_beta_slow = self._double(
            -1.0, 100.0, special="Auto", decimals=3, step=0.01,
            tip="YaRN high correction dim / beta slow (--yarn-beta-slow).",
        )
        rope_form.addRow("YaRN beta slow:", self.yarn_beta_slow)
        self.yarn_beta_fast = self._double(
            -1.0, 100.0, special="Auto", decimals=3, step=0.01,
            tip="YaRN low correction dim / beta fast (--yarn-beta-fast).",
        )
        rope_form.addRow("YaRN beta fast:", self.yarn_beta_fast)
        self.rope_scaling.currentIndexChanged.connect(lambda *_: self._update_context_status())
        self.rope_scale.valueChanged.connect(lambda *_: self._update_context_status())
        self.cache_type_k.currentIndexChanged.connect(lambda *_: self._update_context_status())
        self.cache_type_v.currentIndexChanged.connect(lambda *_: self._update_context_status())
        outer.addWidget(rope_box)

        ctx_box = QGroupBox("Context cache")
        ctx_form = self._form(ctx_box)
        self.context_shift = self._check(
            "Enable context shift on infinite generation (--context-shift)",
            tip="Shifts the context window when generation exceeds the context size.",
        )
        ctx_form.addRow(self.context_shift)
        self.cache_prompt = self._check(
            "Enable prompt caching (--cache-prompt)",
            tip="Reuse cached prompt prefixes between requests (enabled by default).",
        )
        ctx_form.addRow(self.cache_prompt)
        self.cache_reuse = self._spin(
            0, 4096, step=16, tip="Minimum chunk size to reuse from cache (--cache-reuse). 0 = off.",
        )
        ctx_form.addRow("Cache reuse (--cache-reuse):", self.cache_reuse)
        self.lookup_cache_static = self._line(
            "path to a static lookup cache file (optional)",
            tip="Static lookup cache file for lookup decoding (-lcs); not updated by generation.",
        )
        ctx_form.addRow(
            "Static lookup cache (-lcs):",
            self._path_row(self.lookup_cache_static, "Select static lookup cache file", "Cache files (*.bin *.cache);;All files (*)"),
        )
        self.lookup_cache_dynamic = self._line(
            "path to a dynamic lookup cache file (optional)",
            tip="Dynamic lookup cache file for lookup decoding (-lcd); updated by generation.",
        )
        ctx_form.addRow(
            "Dynamic lookup cache (-lcd):",
            self._path_row(self.lookup_cache_dynamic, "Select dynamic lookup cache file", "Cache files (*.bin *.cache);;All files (*)"),
        )
        outer.addWidget(ctx_box)
        outer.addStretch(1)
        return self._scroll_tab(page)

    # ── Template & Multimodal ────────────────────────────────────────────
    def _build_model_tab(self) -> QWidget:
        page, outer = self._page()

        reason_box = QGroupBox("Reasoning / thinking")
        rform = self._form(reason_box)
        self.reasoning = self._combo(
            [("Auto (detect from template)", "auto"), ("On", "on"), ("Off", "off")],
            tip="Enable/disable thinking/reasoning in chat templates (--reasoning).",
        )
        rform.addRow("Reasoning:", self.reasoning)
        self.reasoning_format = self._combo(
            [("Auto", "auto"), ("None (leave in content)", "none"),
             ("DeepSeek (reasoning_content)", "deepseek"),
             ("DeepSeek legacy (tags + reasoning_content)", "deepseek-legacy")],
            tip="How thought tags are parsed from model output (--reasoning-format).",
        )
        rform.addRow("Reasoning format:", self.reasoning_format)
        self.reasoning_effort = self._combo(
            [("Default (from template)", ""), ("Minimal", "minimal"), ("Low", "low"),
             ("Medium", "medium"), ("High", "high"), ("Extra high", "xhigh"), ("Max", "max")],
            tip="Reasoning effort level passed to the chat template (--reasoning-effort).",
        )
        rform.addRow("Reasoning effort:", self.reasoning_effort)
        self.reasoning_budget = self._spin(
            -1, 1000000, special="Unlimited",
            tip="Token budget for thinking (--reasoning-budget). -1 = unlimited, 0 = immediate end.",
        )
        rform.addRow("Reasoning budget:", self.reasoning_budget)
        self.reasoning_budget_message = self._line(
            "optional message injected when the reasoning budget runs out",
            tip="Message appended before the end-of-thinking tag when budget is exhausted "
                "(--reasoning-budget-message).",
        )
        rform.addRow("Budget message:", self.reasoning_budget_message)
        self.reasoning_preserve = self._check(
            "Preserve reasoning trace in full history (--reasoning-preserve)",
            tip="Uncheck to pass --no-reasoning-preserve.",
        )
        rform.addRow(self.reasoning_preserve)
        outer.addWidget(reason_box)

        tpl_box = QGroupBox("Chat template")
        tform = self._form(tpl_box)
        self.chat_template = self._line(
            "built-in template name (e.g. chatml, llama3) or inline Jinja template",
            tip="Custom Jinja chat template or built-in template name (--chat-template).",
        )
        tform.addRow("Chat template:", self.chat_template)
        builtin_row = QWidget()
        b_row = QHBoxLayout(builtin_row)
        b_row.setContentsMargins(0, 0, 0, 0)
        b_row.setSpacing(4)
        self.builtin_template = QComboBox()
        self.builtin_template.addItem("Choose a built-in template…", "")
        for name in _BUILTIN_TEMPLATES:
            self.builtin_template.addItem(name, name)
        self.builtin_template.setToolTip("Pick a built-in llama.cpp chat template to insert above.")
        self.builtin_template.activated.connect(self._on_builtin_template_picked)
        b_row.addWidget(self.builtin_template, stretch=1)
        clear_btn = QPushButton("Clear")
        clear_btn.setToolTip("Clear the chat template field.")
        clear_btn.clicked.connect(lambda: self.chat_template.setText(""))
        b_row.addWidget(clear_btn)
        tform.addRow("Built-in picker:", builtin_row)

        self.chat_template_file = self._line("path to .jinja template file")
        tform.addRow(
            "Template file:",
            self._path_row(self.chat_template_file, "Select chat template file", "Templates (*.jinja *.j2 *.txt);;All files (*)"),
        )
        self.chat_template_kwargs = self._line(
            'JSON object, e.g. {"enable_thinking": false}',
            tip="Additional parameters for the JSON chat template parser (--chat-template-kwargs).",
        )
        tform.addRow("Template kwargs:", self.chat_template_kwargs)
        self.skip_chat_parsing = self._check(
            "Skip chat parsing / force pure content parser (--skip-chat-parsing)",
            tip="Everything (including reasoning and tool calls) is returned in content.",
        )
        tform.addRow(self.skip_chat_parsing)
        self.prefill_assistant = self._check(
            "Prefill assistant response when last message is from assistant (default)",
            tip="Uncheck to pass --no-prefill-assistant (treat last assistant message as full message).",
        )
        tform.addRow(self.prefill_assistant)
        self.special = self._check(
            "Allow special tokens in output (--special)",
            tip="Enable special-token output; useful for raw completion / FIM workflows.",
        )
        tform.addRow(self.special)
        self.spm_infill = self._check(
            "Use Suffix/Prefix/Middle infill pattern (--spm-infill)",
            tip="Some FIM models (e.g. DeepSeek, Qwen code models) prefer SPM over PSM.",
        )
        tform.addRow(self.spm_infill)
        outer.addWidget(tpl_box)

        cons_box = QGroupBox("Constrained output (grammar / JSON schema / stop prompt)")
        cform = self._form(cons_box)
        self.reverse_prompt = self._line(
            "text at which generation stops (optional)",
            tip="Halt generation at PROMPT and return control (-r, --reverse-prompt).",
        )
        cform.addRow("Stop prompt (-r):", self.reverse_prompt)
        self.grammar = self._line(
            "BNF-like grammar, e.g. root ::= \"yes\" | \"no\"",
            tip="BNF-like grammar constraining generations (--grammar).",
        )
        cform.addRow("Grammar (--grammar):", self.grammar)
        self.grammar_file = self._line(
            "path to a .gbnf grammar file (optional)",
            tip="Read the BNF-like grammar from a file (--grammar-file).",
        )
        cform.addRow(
            "Grammar file:",
            self._path_row(self.grammar_file, "Select grammar file", "Grammar files (*.gbnf *.bnf *.txt);;All files (*)"),
        )
        self.json_schema = self._line(
            'JSON schema, e.g. {"type": "object", "properties": {...}}',
            tip="JSON schema constraining generations (-j, --json-schema).",
        )
        cform.addRow("JSON schema (-j):", self.json_schema)
        self.json_schema_file = self._line(
            "path to a .json schema file (optional)",
            tip="Read the JSON schema from a file (-jf, --json-schema-file).",
        )
        cform.addRow(
            "JSON schema file:",
            self._path_row(self.json_schema_file, "Select JSON schema file", "JSON files (*.json);;All files (*)"),
        )
        outer.addWidget(cons_box)

        emb_box = QGroupBox("Embeddings, reranking & pooling")
        eform = self._form(emb_box)
        self.embedding = self._check(
            "Embeddings-only mode (--embedding)",
            tip="Only for dedicated embedding models; disables text generation.",
        )
        eform.addRow(self.embedding)
        self.rerank = self._check(
            "Enable reranking endpoint (--rerank)",
            tip="For dedicated reranker models.",
        )
        eform.addRow(self.rerank)
        self.pooling = self._combo(
            [("From model", ""), ("None", "none"), ("Mean", "mean"), ("CLS", "cls"),
             ("Last", "last"), ("Rank", "rank")],
            tip="Pooling type for embeddings (--pooling).",
        )
        eform.addRow("Pooling:", self.pooling)
        self.embd_normalize = self._spin(
            -99, 100, special="Default (2)",
            tip="Embedding normalization (--embd-normalize): -1 none, 0 max-abs, 1 taxicab, 2 euclidean, >2 p-norm.",
        )
        eform.addRow("Embedding normalize:", self.embd_normalize)
        outer.addWidget(emb_box)

        mm_box = QGroupBox("Multimodal (vision / audio projector)")
        mm_form = self._form(mm_box)
        self.mmproj = self._line(
            "path to mmproj-*.gguf (vision projector)",
            tip="Multimodal projector for vision-capable models (-mm).",
        )
        mm_form.addRow(
            "Multimodal projector:",
            self._path_row(self.mmproj, "Select multimodal projector", "GGUF models (*.gguf);;All files (*)"),
        )
        self.mmproj_offload = self._check(
            "Offload multimodal projector to GPU (--mmproj-offload)",
            tip="Uncheck to pass --no-mmproj-offload.",
        )
        mm_form.addRow(self.mmproj_offload)
        self.mmproj_auto = self._check(
            "Auto-use multimodal projector when available (--mmproj-auto)",
            tip="Enabled by default. Uncheck to pass --no-mmproj and disable multimodal support.",
        )
        mm_form.addRow(self.mmproj_auto)
        self.mmproj_device = self._line(
            "e.g. CUDA0  or  none",
            tip="Device used for the multimodal projector (-mmdev, --mmproj-device).",
        )
        mm_form.addRow("Projector device:", self._device_row(self.mmproj_device))
        self.mmproj_url = self._line(
            "https://… direct URL to a projector file (optional)",
            tip="Download/use a multimodal projector from a URL (-mmu, --mmproj-url).",
        )
        mm_form.addRow("Projector URL:", self.mmproj_url)
        self.image_min_tokens = self._spin(
            0, 100000, special="Model default",
            tip="Minimum tokens per image for vision models with dynamic resolution (--image-min-tokens).",
        )
        mm_form.addRow("Image min tokens:", self.image_min_tokens)
        self.image_max_tokens = self._spin(
            0, 100000, special="Model default",
            tip="Maximum tokens per image for vision models with dynamic resolution (--image-max-tokens).",
        )
        mm_form.addRow("Image max tokens:", self.image_max_tokens)
        self.mtmd_batch_max_tokens = self._spin(
            0, 100000, special="Default (1024)",
            tip="Maximum image tokens per batch when encoding images (--mtmd-batch-max-tokens).",
        )
        mm_form.addRow("Image batch max tokens:", self.mtmd_batch_max_tokens)
        self.video_fps = self._double(
            0.0, 120.0, special="Default (4.0)", decimals=1, step=0.5,
            tip="Target video frame rate for video input (--video-fps).",
        )
        mm_form.addRow("Video FPS:", self.video_fps)
        self.video_timestamp_interval = self._spin(
            0, 600000, special="Default (5000)", step=500, suffix=" ms",
            tip="Interval in milliseconds between text timestamps for video input "
                "(--video-timestamp-interval).",
        )
        mm_form.addRow("Video timestamp interval:", self.video_timestamp_interval)
        self.video_ffmpeg_dir = self._line(
            "folder containing ffmpeg.exe and ffprobe.exe (optional)",
            tip="Directory with ffmpeg/ffprobe for video decoding (--video-ffmpeg-dir). "
                "Empty = search PATH.",
        )
        mm_form.addRow(
            "FFmpeg folder:",
            self._path_row(self.video_ffmpeg_dir, "Select ffmpeg folder", "", directory=True),
        )
        self.tts_lang = self._line(
            "ISO 639-1 language code, e.g. en (TTS models only)",
            tip="Language for audio generation with TTS-capable models (--tts-lang).",
        )
        mm_form.addRow("TTS language:", self.tts_lang)
        self.tts_voice = self._line(
            "voice name (model-dependent, TTS models only)",
            tip="Voice for audio generation with TTS-capable models (--tts-voice).",
        )
        mm_form.addRow("TTS voice:", self.tts_voice)
        outer.addWidget(mm_box)

        adapter_box = QGroupBox("Adapters, control vectors, shards & overrides")
        aform = self._form(adapter_box)
        self.lora = self._line(
            "path to LoRA adapter(s), comma separated",
            tip="LoRA adapter path(s) (--lora).",
        )
        aform.addRow(
            "LoRA adapter:",
            self._path_row(self.lora, "Select LoRA adapter", "GGUF/adapters (*.gguf *.bin *.safetensors);;All files (*)"),
        )
        self.lora_scaled = self._line(
            "path/to/adapter.gguf:0.8,other.gguf:0.5",
            tip="LoRA adapters with explicit scaling factors (--lora-scaled).",
        )
        aform.addRow("LoRA scaled:", self.lora_scaled)
        self.lora_init_without_apply = self._check(
            "Load LoRA adapters without applying them (--lora-init-without-apply)",
            tip="Apply later via POST /lora-adapters.",
        )
        aform.addRow(self.lora_init_without_apply)
        self.control_vector = self._line("path to control vector file(s), comma separated",
                                         tip="Add a control vector (--control-vector).")
        aform.addRow("Control vector:", self.control_vector)
        self.control_vector_scaled = self._line("path/to/vector:1.0,...",
                                                tip="Control vector with explicit scaling (--control-vector-scaled).")
        aform.addRow("Control vector scaled:", self.control_vector_scaled)
        self.control_vector_layer_range = self._line(
            "START END  (e.g. 0 24)",
            tip="Inclusive layer range to apply the control vector(s) to (--control-vector-layer-range).",
        )
        aform.addRow("CV layer range:", self.control_vector_layer_range)
        self.shard = self._line(
            "extra GGUF shard files, comma separated (may live on other drives)",
            tip="Extra GGUF shards for the model (--shard / --ple).",
        )
        aform.addRow("Extra shards:", self.shard)
        self.override_kv = self._line(
            "e.g. tokenizer.ggml.add_bos_token=bool:false",
            tip="Override model metadata key (--override-kv), comma separated.",
        )
        aform.addRow("Override KV metadata:", self.override_kv)
        self.alias = self._line(
            "API model name alias (optional)",
            tip="Model alias for the OpenAI-compatible API (-a).",
        )
        aform.addRow("API alias (-a):", self.alias)
        outer.addWidget(adapter_box)
        outer.addStretch(1)
        return self._scroll_tab(page)

    # ── Speculative decoding ─────────────────────────────────────────────
    def _build_speculative_tab(self) -> QWidget:
        page, outer = self._page()

        spec_box = QGroupBox("Speculative decoding (draft model)")
        sform = self._form(spec_box)
        self.spec_default = self._check(
            "Enable default speculative decoding config (--spec-default)",
            tip="Lets llama.cpp pick its default speculative decoding configuration.",
        )
        sform.addRow(self.spec_default)
        self.spec_type = self._combo(
            [
                ("", ""),
                ("ngram-simple", "ngram-simple"),
                ("ngram-mod", "ngram-mod"),
                ("ngram-map-k", "ngram-map-k"),
                ("ngram-map-k4v", "ngram-map-k4v"),
                ("ngram-cache", "ngram-cache"),
                ("draft-simple", "draft-simple"),
                ("draft-mtp", "draft-mtp"),
                ("draft-eagle3", "draft-eagle3"),
                ("draft-dflash", "draft-dflash"),
                ("draft-dspark", "draft-dspark"),
                ("draft-lilicorr", "draft-lilicorr"),
            ],
            tip="Comma-separated speculative decoding types (--spec-type). Leave empty for default (none).",
            editable=True,
        )
        if self.spec_type.lineEdit() is not None:
            self.spec_type.lineEdit().setPlaceholderText("empty = none, or e.g. ngram-simple,ngram-map-k")
        sform.addRow("Spec type (--spec-type):", self.spec_type)

        self.spec_draft_model = self._line(
            "path to draft model .gguf",
            tip="Small draft model used for speculative decoding (-md, --spec-draft-model).",
        )
        sform.addRow(
            "Draft model (-md):",
            self._path_row(self.spec_draft_model, "Select draft model", "GGUF models (*.gguf);;All files (*)"),
        )
        self.spec_draft_ngl = self._spin(
            -1, 999, special="Auto",
            tip="Layers of the draft model to offload to GPU (-ngld). -1 = auto, 999 = all.",
        )
        sform.addRow("Draft GPU layers (-ngld):", self.spec_draft_ngl)
        self.spec_draft_device = self._line(
            "e.g. CUDA0  or  none  (default: follows -dev)",
            tip="Devices used for the draft model (-devd, --spec-draft-device).",
        )
        sform.addRow("Draft devices:", self.spec_draft_device)
        self.spec_draft_threads = self._spin(
            0, 256, special="Same as main",
            tip="CPU threads for draft generation (-td).",
        )
        sform.addRow("Draft threads (-td):", self.spec_draft_threads)
        self.spec_draft_threads_batch = self._spin(
            0, 256, special="Same as draft",
            tip="CPU threads for draft prompt processing (-tbd).",
        )
        sform.addRow("Draft batch threads (-tbd):", self.spec_draft_threads_batch)
        self.spec_draft_n_max = self._spin(
            -1, 256, special="Default (3)",
            tip="Number of tokens to draft per step (--spec-draft-n-max).",
        )
        sform.addRow("Draft tokens max:", self.spec_draft_n_max)
        self.spec_draft_n_min = self._spin(
            -1, 256, special="Default (0)",
            tip="Minimum number of draft tokens to use (--spec-draft-n-min).",
        )
        sform.addRow("Draft tokens min:", self.spec_draft_n_min)
        self.spec_draft_n_ubatch = self._spin(
            0, 65536, special="Same as -ub", step=64,
            tip="Physical max batch size of the draft context (--spec-draft-n-ubatch).",
        )
        sform.addRow("Draft physical batch:", self.spec_draft_n_ubatch)
        self.spec_draft_sampling = self._combo(
            [("Default (greedy)", ""), ("Greedy", "greedy"), ("Probabilistic", "probabilistic")],
            tip="How the draft is sampled (--spec-draft-sampling).",
        )
        sform.addRow("Draft sampling:", self.spec_draft_sampling)
        self.spec_draft_cpu_moe = self._check(
            "Keep draft model MoE experts on CPU (-cmoed)",
            tip="Only for MoE draft models.",
        )
        sform.addRow(self.spec_draft_cpu_moe)
        self.spec_draft_n_cpu_moe = self._spin(
            0, 512, tip="Keep draft MoE experts of the first N layers on CPU (-ncmoed).",
        )
        sform.addRow("Draft CPU expert layers:", self.spec_draft_n_cpu_moe)
        self.spec_draft_override_tensor = self._line(
            "tensor regex=BUFFER,...",
            tip="Override tensor buffer type for the draft model (-otd).",
        )
        sform.addRow("Draft override tensor:", self.spec_draft_override_tensor)
        draft_cache_items = [("Default (f16)", "")] + [(c, c) for c in _CACHE_TYPES]
        self.spec_draft_cache_type_k = self._combo(draft_cache_items, tip="Draft KV cache K type (-ctkd).")
        sform.addRow("Draft cache type K:", self.spec_draft_cache_type_k)
        self.spec_draft_cache_type_v = self._combo(draft_cache_items, tip="Draft KV cache V type (-ctvd).")
        sform.addRow("Draft cache type V:", self.spec_draft_cache_type_v)
        self.spec_draft_cpu_mask = self._line(
            "hex bitmask, e.g. 0x0000ffff",
            tip="CPU affinity mask for the draft model (-Cd, --cpu-mask-draft).",
        )
        sform.addRow("Draft CPU mask (-Cd):", self.spec_draft_cpu_mask)
        self.spec_draft_cpu_range = self._line(
            "range, e.g. 0-7",
            tip="CPU affinity range for the draft model (-Crd, --cpu-range-draft).",
        )
        sform.addRow("Draft CPU range (-Crd):", self.spec_draft_cpu_range)
        self.spec_draft_cpu_strict = self._combo(
            [("Default", ""), ("0 (off)", "0"), ("1 (strict)", "1")],
            tip="Strict CPU placement for the draft model (--cpu-strict-draft).",
        )
        sform.addRow("Draft CPU strict:", self.spec_draft_cpu_strict)
        self.spec_draft_prio = self._spin(
            0, 3, tip="Draft thread priority (--spec-draft-prio): 0 normal, 1 medium, 2 high, 3 realtime.",
        )
        sform.addRow("Draft priority:", self.spec_draft_prio)
        self.spec_draft_poll = self._spin(
            -1, 1, special="Default (follows --poll)",
            tip="Use polling to wait for draft model work (--spec-draft-poll): 0 = off, 1 = on, -1 = same as --poll.",
        )
        sform.addRow("Draft poll level:", self.spec_draft_poll)
        self.spec_draft_cpu_mask_batch = self._line(
            "batch CPU bitmask for the draft model",
            tip="CPU affinity mask for draft batch processing (-Cbd, --cpu-mask-batch-draft).",
        )
        sform.addRow("Draft batch CPU mask (-Cbd):", self.spec_draft_cpu_mask_batch)
        self.spec_draft_cpu_strict_batch = self._combo(
            [("Default", ""), ("0 (off)", "0"), ("1 (strict)", "1")],
            tip="Strict CPU placement for draft batch processing (--cpu-strict-batch-draft).",
        )
        sform.addRow("Draft batch CPU strict:", self.spec_draft_cpu_strict_batch)
        self.spec_draft_prio_batch = self._spin(
            0, 3, tip="Draft batch processing priority (--spec-draft-prio-batch): 0 normal, 1 medium, 2 high, 3 realtime.",
        )
        sform.addRow("Draft batch priority:", self.spec_draft_prio_batch)
        self.spec_draft_poll_batch = self._spin(
            -1, 1, special="Default (follows draft poll)",
            tip="Use polling to wait for draft batch work (--spec-draft-poll-batch): 0 = off, 1 = on.",
        )
        sform.addRow("Draft batch poll level:", self.spec_draft_poll_batch)
        self.spec_draft_p_split = self._double(
            -1.0, 1.0, special="Default (0.10)", decimals=3, step=0.01,
            tip="Speculative decoding split probability (--spec-draft-p-split).",
        )
        sform.addRow("Draft p-split:", self.spec_draft_p_split)
        self.spec_draft_p_min = self._double(
            -1.0, 1.0, special="Default (0.00)", decimals=3, step=0.01,
            tip="Minimum speculative decoding probability, greedy mode (--spec-draft-p-min).",
        )
        sform.addRow("Draft p-min:", self.spec_draft_p_min)
        self.spec_draft_backend_sampling = self._check(
            "Offload draft sampling to the backend (--spec-draft-backend-sampling)",
            tip="Enabled by default. Uncheck to pass --no-spec-draft-backend-sampling.",
        )
        sform.addRow(self.spec_draft_backend_sampling)
        outer.addWidget(spec_box)

        ng_box = QGroupBox("N-gram speculative decoding tuning (0 = llama.cpp default)")
        ng_form = self._form(ng_box)
        self.spec_ngram_simple_size_n = self._spin(0, 65536, special="Default", tip="--spec-ngram-simple-size-n (default 12)")
        ng_form.addRow("ngram-simple size N:", self.spec_ngram_simple_size_n)
        self.spec_ngram_simple_size_m = self._spin(0, 65536, special="Default", tip="--spec-ngram-simple-size-m (default 48)")
        ng_form.addRow("ngram-simple size M:", self.spec_ngram_simple_size_m)
        self.spec_ngram_simple_min_hits = self._spin(0, 65536, special="Default", tip="--spec-ngram-simple-min-hits (default 1)")
        ng_form.addRow("ngram-simple min hits:", self.spec_ngram_simple_min_hits)
        self.spec_ngram_mod_n_min = self._spin(0, 65536, special="Default", tip="--spec-ngram-mod-n-min (default 48)")
        ng_form.addRow("ngram-mod N min:", self.spec_ngram_mod_n_min)
        self.spec_ngram_mod_n_max = self._spin(0, 65536, special="Default", tip="--spec-ngram-mod-n-max (default 64)")
        ng_form.addRow("ngram-mod N max:", self.spec_ngram_mod_n_max)
        self.spec_ngram_mod_n_match = self._spin(0, 65536, special="Default", tip="--spec-ngram-mod-n-match (default 24)")
        ng_form.addRow("ngram-mod match len:", self.spec_ngram_mod_n_match)
        self.spec_ngram_map_k_size_n = self._spin(0, 65536, special="Default", tip="--spec-ngram-map-k-size-n (default 12)")
        ng_form.addRow("ngram-map-k size N:", self.spec_ngram_map_k_size_n)
        self.spec_ngram_map_k_size_m = self._spin(0, 65536, special="Default", tip="--spec-ngram-map-k-size-m (default 48)")
        ng_form.addRow("ngram-map-k size M:", self.spec_ngram_map_k_size_m)
        self.spec_ngram_map_k_min_hits = self._spin(0, 65536, special="Default", tip="--spec-ngram-map-k-min-hits (default 1)")
        ng_form.addRow("ngram-map-k min hits:", self.spec_ngram_map_k_min_hits)
        self.spec_ngram_map_k4v_size_n = self._spin(0, 65536, special="Default", tip="--spec-ngram-map-k4v-size-n (default 12)")
        ng_form.addRow("ngram-map-k4v size N:", self.spec_ngram_map_k4v_size_n)
        self.spec_ngram_map_k4v_size_m = self._spin(0, 65536, special="Default", tip="--spec-ngram-map-k4v-size-m (default 48)")
        ng_form.addRow("ngram-map-k4v size M:", self.spec_ngram_map_k4v_size_m)
        self.spec_ngram_map_k4v_min_hits = self._spin(0, 65536, special="Default", tip="--spec-ngram-map-k4v-min-hits (default 1)")
        ng_form.addRow("ngram-map-k4v min hits:", self.spec_ngram_map_k4v_min_hits)
        self.spec_synth_len = self._spin(
            -1, 65536, special="Disabled",
            tip="Benchmarking only: target mean synthetic acceptance length including the target token (--spec-synth-len).",
        )
        ng_form.addRow("Synthetic length:", self.spec_synth_len)
        self.spec_synth_rates = self._line(
            "comma-separated probabilities, e.g. 0.9,0.7,0.5",
            tip="Benchmarking only: unconditional per-position synthetic acceptance rates (--spec-synth-rates).",
        )
        ng_form.addRow("Synthetic rates:", self.spec_synth_rates)
        outer.addWidget(ng_box)
        outer.addWidget(self._hint(
            "Tip: n-gram speculative decoding (e.g. spec type 'ngram-simple') needs no draft model "
            "and can speed up code editing / long repetitive prompts."
        ))
        outer.addStretch(1)
        return self._scroll_tab(page)

    # ── Sampling defaults ────────────────────────────────────────────────
    def _build_sampling_tab(self) -> QWidget:
        page, outer = self._page()

        box = QGroupBox("Default sampling parameters (used when a request does not override them)")
        form = self._form(box)
        self.seed = self._spin(-1, 2147483647, special="Random", tip="RNG seed (-s). -1 = random.")
        form.addRow("Seed (-s):", self.seed)
        self.temperature = self._double(-1.0, 5.0, special="Default (0.80)", decimals=2, step=0.05, tip="Temperature (--temp).")
        form.addRow("Temperature:", self._lockable(self.temperature, "temperature"))
        self.top_k = self._spin(-1, 100000, special="Default (40)", tip="Top-K sampling (--top-k). 0 = disabled.")
        form.addRow("Top-K (--top-k):", self._lockable(self.top_k, "top_k"))
        self.top_p = self._double(-1.0, 1.0, special="Default (0.95)", decimals=3, step=0.05, tip="Top-P sampling (--top-p).")
        form.addRow("Top-P (--top-p):", self._lockable(self.top_p, "top_p"))
        self.min_p = self._double(-1.0, 1.0, special="Default (0.05)", decimals=3, step=0.01, tip="Min-P sampling (--min-p).")
        form.addRow("Min-P (--min-p):", self.min_p)
        self.top_nsigma = self._double(-99.0, 100.0, special="Default (disabled)", decimals=2, step=0.1, tip="Top-N-sigma sampling (--top-nsigma).")
        form.addRow("Top-N-sigma:", self.top_nsigma)
        self.typical_p = self._double(-1.0, 1.0, special="Default (1.00)", decimals=3, step=0.05, tip="Locally typical sampling (--typical).")
        form.addRow("Typical P:", self.typical_p)
        self.xtc_probability = self._double(-1.0, 1.0, special="Default (0.00)", decimals=2, step=0.05, tip="XTC probability (--xtc-probability).")
        form.addRow("XTC probability:", self.xtc_probability)
        self.xtc_threshold = self._double(-1.0, 1.0, special="Default (0.10)", decimals=2, step=0.05, tip="XTC threshold (--xtc-threshold).")
        form.addRow("XTC threshold:", self.xtc_threshold)
        self.repeat_last_n = self._spin(-1, 100000, special="Default (64)", tip="Last N tokens to consider for repetition penalty (--repeat-last-n). 0 = disabled.")
        form.addRow("Repeat last N:", self.repeat_last_n)
        self.repeat_penalty = self._double(-1.0, 10.0, special="Default (1.00)", decimals=2, step=0.05, tip="Repetition penalty (--repeat-penalty). 1.0 = disabled.")
        form.addRow("Repeat penalty:", self.repeat_penalty)
        self.presence_penalty = self._double(-1.0, 10.0, special="Default (0.00)", decimals=2, step=0.05, tip="Presence penalty (--presence-penalty).")
        form.addRow("Presence penalty:", self.presence_penalty)
        self.frequency_penalty = self._double(-1.0, 10.0, special="Default (0.00)", decimals=2, step=0.05, tip="Frequency penalty (--frequency-penalty).")
        form.addRow("Frequency penalty:", self.frequency_penalty)
        self.dry_multiplier = self._double(-1.0, 100.0, special="Default (0.00)", decimals=2, step=0.05, tip="DRY repetition penalty multiplier (--dry-multiplier). 0 = disabled.")
        form.addRow("DRY multiplier:", self.dry_multiplier)
        self.dry_base = self._double(-1.0, 100.0, special="Default (1.75)", decimals=2, step=0.05, tip="DRY sampling base value (--dry-base).")
        form.addRow("DRY base:", self.dry_base)
        self.dry_allowed_length = self._spin(-1, 100000, special="Default (2)", tip="DRY allowed repetition length before penalty (--dry-allowed-length).")
        form.addRow("DRY allowed length:", self.dry_allowed_length)
        self.dry_penalty_last_n = self._spin(-1, 1000000, special="Default (64)", tip="DRY penalty window of last N tokens (--dry-penalty-last-n). 0 = disable.")
        form.addRow("DRY penalty last N:", self.dry_penalty_last_n)
        self.dry_sequence_breaker = self._line(
            'custom breakers, e.g. "\\n:,"  or  none to clear defaults',
            tip="Override the default DRY sequence breakers (\\n, :, \", *, \\\\) (--dry-sequence-breaker).",
        )
        form.addRow("DRY sequence breakers:", self.dry_sequence_breaker)
        self.adaptive_target = self._double(
            -99.0, 1.0, special="Default (disabled)", decimals=2, step=0.05,
            tip="Adaptive-p target probability; tokens near this probability are preferred (--adaptive-target).",
        )
        form.addRow("Adaptive-p target:", self.adaptive_target)
        self.adaptive_decay = self._double(
            -1.0, 0.99, special="Default (0.90)", decimals=2, step=0.01,
            tip="Adaptive-p decay rate toward the target (--adaptive-decay).",
        )
        form.addRow("Adaptive-p decay:", self.adaptive_decay)
        self.dynatemp_range = self._double(-1.0, 10.0, special="Default (0.00)", decimals=2, step=0.05, tip="Dynamic temperature range (--dynatemp-range).")
        form.addRow("Dynatemp range:", self.dynatemp_range)
        self.dynatemp_exp = self._double(-1.0, 10.0, special="Default (1.00)", decimals=2, step=0.05, tip="Dynamic temperature exponent (--dynatemp-exp).")
        form.addRow("Dynatemp exponent:", self.dynatemp_exp)
        self.mirostat = self._spin(-1, 2, special="Default (off)", tip="Mirostat sampling (--mirostat): 0 off, 1, 2.")
        form.addRow("Mirostat:", self.mirostat)
        self.mirostat_lr = self._double(-1.0, 10.0, special="Default (0.10)", decimals=2, step=0.01, tip="Mirostat learning rate (--mirostat-lr).")
        form.addRow("Mirostat LR:", self.mirostat_lr)
        self.mirostat_ent = self._double(-1.0, 100.0, special="Default (5.00)", decimals=2, step=0.1, tip="Mirostat target entropy (--mirostat-ent).")
        form.addRow("Mirostat entropy:", self.mirostat_ent)
        self.ignore_eos = self._check("Ignore end-of-stream token and keep generating (--ignore-eos)")
        form.addRow(self.ignore_eos)
        self.samplers = self._line(
            "penalties;dry;top_n_sigma;top_k;typ_p;top_p;min_p;xtc;temperature",
            tip="Sampler chain order separated by ';' (--samplers).",
        )
        form.addRow("Samplers order:", self.samplers)
        self.logit_bias = self._line(
            "e.g. 15043+1, 15043-1  (TOKEN_ID+BIAS or TOKEN_ID-BIAS)",
            tip="Logit biases applied at load time (-l, --logit-bias). Separate multiple entries with commas.",
        )
        form.addRow("Logit bias (-l):", self.logit_bias)
        self.backend_sampling = self._check(
            "Enable backend sampling (-bs, experimental)",
            tip="Offloads the sampler chain to the backend for faster sampling on supported devices.",
        )
        form.addRow(self.backend_sampling)
        outer.addWidget(box)
        outer.addWidget(self._hint(
            "Leave fields at 'Default' to use llama.cpp's own defaults. These are startup defaults "
            "only; DevRoom's chat client still sends its own temperature per request."
        ))
        outer.addStretch(1)
        return self._scroll_tab(page)

    # ── Advanced / Server ────────────────────────────────────────────────
    def _build_advanced_tab(self) -> QWidget:
        page, outer = self._page()

        server_box = QGroupBox("Server & limits")
        form = self._form(server_box)
        self.host = self._line("127.0.0.1", tip="Bind address (--host).")
        form.addRow("Host (--host):", self.host)
        self.port = self._spin(
            0, 65535, special="Auto (free port)",
            tip="Server port (--port). 0 = automatically pick a free port.",
        )
        form.addRow("Port (--port):", self.port)
        self.reuse_port = self._check(
            "Allow multiple sockets to bind to the same port (--reuse-port)",
        )
        form.addRow(self.reuse_port)
        self.n_predict = self._spin(
            -1, 1000000, special="Unlimited",
            tip="Max tokens to predict per request (-n). -1 = unlimited.",
        )
        form.addRow("Predict limit (-n):", self.n_predict)
        self.n_keep = self._spin(
            0, 1000000, step=16,
            tip="Tokens to keep from the initial prompt (--keep).",
        )
        form.addRow("Keep tokens (--keep):", self.n_keep)
        self.timeout = self._spin(
            0, 86400, suffix=" s", step=30,
            tip="Server read/write timeout in seconds (--timeout).",
        )
        form.addRow("Server timeout (--timeout):", self.timeout)
        self.threads_http = self._spin(
            -1, 256, special="Auto",
            tip="HTTP worker threads (--threads-http).",
        )
        form.addRow("HTTP threads (--threads-http):", self.threads_http)
        self.sse_ping_interval = self._spin(
            -2, 3600, special="Default (30)", suffix=" s",
            tip="Server SSE ping interval in seconds (--sse-ping-interval). -1 = disabled.",
        )
        form.addRow("SSE ping interval:", self.sse_ping_interval)
        self.slot_prompt_similarity = self._double(
            -1.0, 1.0, special="Default (0.10)", decimals=2, step=0.05,
            tip="How much a prompt must match a slot's prompt to reuse it (--slot-prompt-similarity). 0 = disabled.",
        )
        form.addRow("Slot prompt similarity:", self.slot_prompt_similarity)
        self.slot_save_path = self._line("folder for saving slot KV caches (optional)")
        form.addRow(
            "Slot save path:",
            self._path_row(self.slot_save_path, "Select slot save folder", "", directory=True),
        )
        self.sleep_idle_seconds = self._spin(
            -1, 86400, special="Disabled", suffix=" s",
            tip="Seconds of idleness before the server sleeps (--sleep-idle-seconds). -1 = disabled.",
        )
        form.addRow("Sleep when idle:", self.sleep_idle_seconds)
        self.cont_batching = self._check(
            "Continuous (dynamic) batching (--cont-batching)",
            tip="Uncheck to pass --no-cont-batching.",
        )
        form.addRow(self.cont_batching)
        self.warmup = self._check(
            "Perform warmup with an empty run on startup (--warmup)",
            tip="Uncheck to pass --no-warmup (faster startup).",
        )
        form.addRow(self.warmup)
        self.slots_endpoint = self._check(
            "Expose slots monitoring endpoint (--slots)",
            tip="Uncheck to pass --no-slots.",
        )
        form.addRow(self.slots_endpoint)
        self.metrics = self._check("Enable Prometheus metrics endpoint (--metrics)")
        form.addRow(self.metrics)
        self.props = self._check("Allow changing global properties via POST /props (--props)")
        form.addRow(self.props)
        self.tags = self._line(
            "comma separated tags, e.g. coding,local,fast",
            tip="Informational model tags exposed by the API (--tags).",
        )
        form.addRow("Tags (--tags):", self.tags)
        self.webui = self._check(
            "Enable built-in Llama Chat web UI at http://host:port/ (--ui)",
            tip="Enabled by default. Uncheck to pass --no-ui and serve only the API.",
        )
        form.addRow(self.webui)
        self.ui_config = self._line(
            'JSON object, e.g. {"theme": "dark"}',
            tip="Default settings for the built-in web UI as a JSON object (--ui-config).",
        )
        form.addRow("Web UI config JSON:", self.ui_config)
        self.ui_config_file = self._line(
            "path to a JSON file with web UI defaults (optional)",
            tip="Read default web UI settings from a JSON file (--ui-config-file).",
        )
        form.addRow(
            "Web UI config file:",
            self._path_row(self.ui_config_file, "Select web UI config file", "JSON files (*.json);;All files (*)"),
        )
        outer.addWidget(server_box)

        security_box = QGroupBox("Security, CORS, static content & media (advanced)")
        sec_form = self._form(security_box)
        self.api_key = self._line(
            "API key(s), comma separated (optional)",
            tip="Require an API key for all requests (--api-key). Leave empty for no auth on localhost.",
        )
        sec_form.addRow("API key:", self.api_key)
        self.api_key_file = self._line(
            "path to a file with one API key per line (optional)",
            tip="Read API keys from a file, '#' starts a comment (--api-key-file).",
        )
        sec_form.addRow(
            "API key file:",
            self._path_row(self.api_key_file, "Select API key file", "Text files (*.txt);;All files (*)"),
        )
        self.ssl_key_file = self._line("path to PEM private key (HTTPS)", tip="HTTPS private key file (--ssl-key-file).")
        sec_form.addRow(
            "SSL key file:",
            self._path_row(self.ssl_key_file, "Select SSL key file", "PEM files (*.pem *.key);;All files (*)"),
        )
        self.ssl_cert_file = self._line("path to PEM certificate (HTTPS)", tip="HTTPS certificate file (--ssl-cert-file).")
        sec_form.addRow(
            "SSL cert file:",
            self._path_row(self.ssl_cert_file, "Select SSL certificate file", "PEM files (*.pem *.crt);;All files (*)"),
        )
        self.path = self._line("folder with static files to serve (optional)", tip="Serve static files from this folder (--path).")
        sec_form.addRow(
            "Static files path:",
            self._path_row(self.path, "Select static files folder", "", directory=True),
        )
        self.api_prefix = self._line("e.g. /v1-api (default: empty)", tip="URL prefix for all API routes (--api-prefix).")
        sec_form.addRow("API prefix:", self.api_prefix)
        self.cors_origins = self._line(
            "comma separated origins, * for all, 'localhost' for same-origin only (default: *)",
            tip="Allowed CORS origins (--cors-origins).",
        )
        sec_form.addRow("CORS origins:", self.cors_origins)
        self.cors_methods = self._line(
            "default: GET, POST, DELETE, OPTIONS",
            tip="Allowed CORS methods (--cors-methods).",
        )
        sec_form.addRow("CORS methods:", self.cors_methods)
        self.cors_headers = self._line(
            "comma separated headers or * (default: *)",
            tip="Allowed CORS headers (--cors-headers).",
        )
        sec_form.addRow("CORS headers:", self.cors_headers)
        self.cors_credentials = self._check(
            "Allow CORS credentials (--cors-credentials)",
            tip="Enabled by default. Uncheck to pass --no-cors-credentials.",
        )
        sec_form.addRow(self.cors_credentials)
        self.media_path = self._line(
            "folder for local media files (images / audio / video, optional)",
            tip="Directory for loading local media files via file:// URLs (--media-path).",
        )
        sec_form.addRow(
            "Media path:",
            self._path_row(self.media_path, "Select media folder", "", directory=True),
        )
        self.media_allow_private_urls = self._check(
            "Allow http(s) media URLs pointing to local/private addresses (--media-allow-private-urls)",
            tip="Off by default for safety. Enable only when you trust the clients.",
        )
        sec_form.addRow(self.media_allow_private_urls)
        outer.addWidget(security_box)

        runtime_box = QGroupBox("Runtime behaviour")
        rt_form = self._form(runtime_box)
        self.escape = self._check(
            "Process escape sequences (\\n, \\t, \\', \\\", \\\\) in prompts (--escape)",
            tip="Enabled by default. Uncheck to pass --no-escape.",
        )
        rt_form.addRow(self.escape)
        self.perf = self._check(
            "Enable internal libllama performance timings (--perf)",
            tip="Adds per-stage timings to the response; slightly slower.",
        )
        rt_form.addRow(self.perf)
        outer.addWidget(runtime_box)

        cpu_box = QGroupBox("CPU affinity & scheduling (advanced)")
        cform = self._form(cpu_box)
        self.cpu_mask = self._line("hex bitmask, e.g. 0x0000ffff", tip="CPU affinity mask (-C, --cpu-mask).")
        cform.addRow("CPU mask (-C):", self.cpu_mask)
        self.cpu_range = self._line("range, e.g. 0-7", tip="CPU affinity range (-Cr, --cpu-range).")
        cform.addRow("CPU range (-Cr):", self.cpu_range)
        self.cpu_strict = self._combo(
            [("Default", ""), ("0 (off)", "0"), ("1 (strict)", "1")],
            tip="Use strict CPU placement (--cpu-strict).",
        )
        cform.addRow("CPU strict:", self.cpu_strict)
        self.prio = self._spin(-1, 3, tip="Process/thread priority (--prio): -1 low, 0 normal, 1 medium, 2 high, 3 realtime.")
        cform.addRow("Priority (--prio):", self.prio)
        self.poll = self._spin(-1, 100, special="Default (50)", tip="Polling level to wait for work (--poll), 0..100.")
        cform.addRow("Poll level (--poll):", self.poll)
        self.cpu_mask_batch = self._line("batch CPU bitmask", tip="CPU affinity mask for batch processing (-Cb).")
        cform.addRow("Batch CPU mask (-Cb):", self.cpu_mask_batch)
        self.cpu_range_batch = self._line("batch CPU range, e.g. 0-7", tip="CPU affinity range for batch processing (-Crb).")
        cform.addRow("Batch CPU range (-Crb):", self.cpu_range_batch)
        self.cpu_strict_batch = self._combo(
            [("Default", ""), ("0 (off)", "0"), ("1 (strict)", "1")],
            tip="Strict CPU placement for batch processing (--cpu-strict-batch).",
        )
        cform.addRow("Batch CPU strict:", self.cpu_strict_batch)
        self.prio_batch = self._spin(0, 3, tip="Priority for batch processing (--prio-batch): 0 normal, 1 medium, 2 high, 3 realtime.")
        cform.addRow("Batch priority:", self.prio_batch)
        self.poll_batch = self._spin(
            -1, 1, special="Default (same as --poll)",
            tip="Use polling to wait for batch work (--poll-batch): 0 = off, 1 = on, -1 = same as --poll.",
        )
        cform.addRow("Batch poll level:", self.poll_batch)
        outer.addWidget(cpu_box)

        log_box = QGroupBox("Logging & diagnostics")
        lform = self._form(log_box)
        self.log_file = self._line("optional llama-server log file path")
        lform.addRow(
            "Log file (--log-file):",
            self._path_row(self.log_file, "Select log file", "Log files (*.log *.txt);;All files (*)"),
        )
        self.log_prompts_dir = self._line(
            "folder to dump every prompt as a file (debugging, optional)",
            tip="Log prompts to this directory (--log-prompts-dir). Useful to debug chat templates.",
        )
        lform.addRow(
            "Prompt dump folder:",
            self._path_row(self.log_prompts_dir, "Select prompt log folder", "", directory=True),
        )
        self.log_disable = self._check("Disable logging (--log-disable)")
        lform.addRow(self.log_disable)
        self.log_jsonl = self._check("Log as JSON Lines to stdout (--log-jsonl)")
        lform.addRow(self.log_jsonl)
        self.log_colors = self._combo(
            [("Auto", "auto"), ("On", "on"), ("Off", "off")],
            tip="Colored log output (--log-colors).",
        )
        lform.addRow("Log colors:", self.log_colors)
        self.log_verbose = self._check("Verbose logging (-v, --log-verbose)")
        lform.addRow(self.log_verbose)
        self.log_verbosity = self._spin(
            -1, 5, special="Default (3)",
            tip="Log verbosity threshold (-lv): 0 generic, 1 error, 2 warning, 3 info, 4 trace, 5 debug.",
        )
        lform.addRow("Log verbosity (-lv):", self.log_verbosity)
        self.log_prefix = self._check("Enable prefix in log messages (--log-prefix)")
        lform.addRow(self.log_prefix)
        self.log_timestamps = self._check("Enable timestamps in log messages (--log-timestamps)")
        lform.addRow(self.log_timestamps)
        self.offline = self._check("Offline mode: use cache, prevent network access (--offline)")
        lform.addRow(self.offline)
        outer.addWidget(log_box)

        extra_box = QGroupBox("Extra llama-server arguments")
        extra_layout = QVBoxLayout(extra_box)
        self.extra_args = self._line(
            "--some-flag value --another-flag",
            tip="Appended verbatim (shell-style quoting supported) to the llama-server command.",
        )
        extra_layout.addWidget(self.extra_args)
        extra_layout.addWidget(self._hint(
            "Use this for new llama.cpp flags not exposed above. "
            "Example: --spec-type ngram-simple --spec-ngram-mod-n-max 64"
        ))
        outer.addWidget(extra_box)
        outer.addStretch(1)
        return self._scroll_tab(page)

    # ── config mapping ───────────────────────────────────────────────────
    _FIELD_WIDGETS: list[tuple[str, str]] = [
        # Core
        ("n_ctx", "n_ctx"),
        ("n_gpu_layers", "n_gpu_layers"),
        ("n_threads", "n_threads"),
        ("n_threads_batch", "n_threads_batch"),
        ("n_batch", "n_batch"),
        ("n_ubatch", "n_ubatch"),
        ("n_parallel", "n_parallel"),
        ("n_predict", "n_predict"),
        ("n_keep", "n_keep"),
        ("flash_attn", "flash_attn"),
        ("load_mode", "load_mode"),
        ("fit", "fit"),
        ("fit_target", "fit_target"),
        ("fit_ctx", "fit_ctx"),
        ("lazy_mode", "lazy_mode"),
        ("port", "port"),
        ("host", "host"),
        ("escape", "escape"),
        ("perf", "perf"),
        ("special", "special"),
        ("spm_infill", "spm_infill"),
        # CPU affinity & scheduling
        ("cpu_mask", "cpu_mask"),
        ("cpu_range", "cpu_range"),
        ("cpu_strict", "cpu_strict"),
        ("prio", "prio"),
        ("poll", "poll"),
        ("cpu_mask_batch", "cpu_mask_batch"),
        ("cpu_range_batch", "cpu_range_batch"),
        ("cpu_strict_batch", "cpu_strict_batch"),
        ("prio_batch", "prio_batch"),
        ("poll_batch", "poll_batch"),
        # Offload / memory
        ("split_mode", "split_mode"),
        ("tensor_split", "tensor_split"),
        ("main_gpu", "main_gpu"),
        ("device", "device"),
        ("rpc", "rpc"),
        ("numa", "numa"),
        ("op_offload", "op_offload"),
        ("repack", "repack"),
        ("no_host", "no_host"),
        ("check_tensors", "check_tensors"),
        ("kv_offload", "kv_offload"),
        ("cache_type_k", "cache_type_k"),
        ("cache_type_v", "cache_type_v"),
        ("swa_full", "swa_full"),
        ("kv_unified", "kv_unified"),
        ("kv_unified_per_slot", "kv_unified_per_slot"),
        ("ctx_checkpoints", "ctx_checkpoints"),
        ("checkpoint_min_step", "checkpoint_min_step"),
        ("cache_ram", "cache_ram"),
        ("cache_idle_slots", "cache_idle_slots"),
        ("cont_batching", "cont_batching"),
        ("warmup", "warmup"),
        ("slots_endpoint", "slots_endpoint"),
        ("metrics", "metrics"),
        ("props", "props"),
        ("slot_prompt_similarity", "slot_prompt_similarity"),
        ("slot_save_path", "slot_save_path"),
        ("sleep_idle_seconds", "sleep_idle_seconds"),
        ("sse_ping_interval", "sse_ping_interval"),
        ("timeout", "timeout"),
        ("threads_http", "threads_http"),
        ("reuse_port", "reuse_port"),
        ("tags", "tags"),
        # Security / CORS / Web UI / media
        ("api_key", "api_key"),
        ("api_key_file", "api_key_file"),
        ("ssl_key_file", "ssl_key_file"),
        ("ssl_cert_file", "ssl_cert_file"),
        ("path", "path"),
        ("api_prefix", "api_prefix"),
        ("cors_origins", "cors_origins"),
        ("cors_methods", "cors_methods"),
        ("cors_headers", "cors_headers"),
        ("cors_credentials", "cors_credentials"),
        ("webui", "webui"),
        ("ui_config", "ui_config"),
        ("ui_config_file", "ui_config_file"),
        ("media_path", "media_path"),
        ("media_allow_private_urls", "media_allow_private_urls"),
        ("cpu_moe", "cpu_moe"),
        ("n_cpu_moe", "n_cpu_moe"),
        ("n_cpu_ffn", "n_cpu_ffn"),
        ("moe_cache_mib", "moe_cache_mib"),
        ("moe_cache_cpu_share", "moe_cache_cpu_share"),
        ("override_tensor", "override_tensor"),
        # RoPE / context
        ("rope_scaling", "rope_scaling"),
        ("auto_yarn_context", "auto_yarn_context"),
        ("rope_scale", "rope_scale"),
        ("rope_freq_base", "rope_freq_base"),
        ("rope_freq_scale", "rope_freq_scale"),
        ("yarn_orig_ctx", "yarn_orig_ctx"),
        ("yarn_ext_factor", "yarn_ext_factor"),
        ("yarn_attn_factor", "yarn_attn_factor"),
        ("yarn_beta_slow", "yarn_beta_slow"),
        ("yarn_beta_fast", "yarn_beta_fast"),
        ("context_shift", "context_shift"),
        ("cache_prompt", "cache_prompt"),
        ("cache_reuse", "cache_reuse"),
        ("lookup_cache_static", "lookup_cache_static"),
        ("lookup_cache_dynamic", "lookup_cache_dynamic"),
        # Template & multimodal
        ("jinja", "jinja"),
        ("reasoning", "reasoning"),
        ("reasoning_format", "reasoning_format"),
        ("reasoning_effort", "reasoning_effort"),
        ("reasoning_budget", "reasoning_budget"),
        ("reasoning_budget_message", "reasoning_budget_message"),
        ("reasoning_preserve", "reasoning_preserve"),
        ("chat_template", "chat_template"),
        ("chat_template_file", "chat_template_file"),
        ("chat_template_kwargs", "chat_template_kwargs"),
        ("skip_chat_parsing", "skip_chat_parsing"),
        ("prefill_assistant", "prefill_assistant"),
        ("embedding", "embedding"),
        ("rerank", "rerank"),
        ("pooling", "pooling"),
        ("embd_normalize", "embd_normalize"),
        ("mmproj", "mmproj"),
        ("mmproj_offload", "mmproj_offload"),
        ("mmproj_device", "mmproj_device"),
        ("mmproj_url", "mmproj_url"),
        ("mmproj_auto", "mmproj_auto"),
        ("image_min_tokens", "image_min_tokens"),
        ("image_max_tokens", "image_max_tokens"),
        ("mtmd_batch_max_tokens", "mtmd_batch_max_tokens"),
        ("video_fps", "video_fps"),
        ("video_timestamp_interval", "video_timestamp_interval"),
        ("video_ffmpeg_dir", "video_ffmpeg_dir"),
        ("tts_lang", "tts_lang"),
        ("tts_voice", "tts_voice"),
        ("reverse_prompt", "reverse_prompt"),
        ("grammar", "grammar"),
        ("grammar_file", "grammar_file"),
        ("json_schema", "json_schema"),
        ("json_schema_file", "json_schema_file"),
        ("lora", "lora"),
        ("lora_scaled", "lora_scaled"),
        ("lora_init_without_apply", "lora_init_without_apply"),
        ("control_vector", "control_vector"),
        ("control_vector_scaled", "control_vector_scaled"),
        ("control_vector_layer_range", "control_vector_layer_range"),
        ("shard", "shard"),
        ("override_kv", "override_kv"),
        ("alias", "alias"),
        # Speculative
        ("spec_default", "spec_default"),
        ("spec_synth_len", "spec_synth_len"),
        ("spec_synth_rates", "spec_synth_rates"),
        ("spec_type", "spec_type"),
        ("spec_draft_model", "spec_draft_model"),
        ("spec_draft_ngl", "spec_draft_ngl"),
        ("spec_draft_device", "spec_draft_device"),
        ("spec_draft_threads", "spec_draft_threads"),
        ("spec_draft_threads_batch", "spec_draft_threads_batch"),
        ("spec_draft_n_max", "spec_draft_n_max"),
        ("spec_draft_n_min", "spec_draft_n_min"),
        ("spec_draft_n_ubatch", "spec_draft_n_ubatch"),
        ("spec_draft_sampling", "spec_draft_sampling"),
        ("spec_draft_cpu_moe", "spec_draft_cpu_moe"),
        ("spec_draft_n_cpu_moe", "spec_draft_n_cpu_moe"),
        ("spec_draft_override_tensor", "spec_draft_override_tensor"),
        ("spec_draft_cache_type_k", "spec_draft_cache_type_k"),
        ("spec_draft_cache_type_v", "spec_draft_cache_type_v"),
        ("spec_draft_cpu_mask", "spec_draft_cpu_mask"),
        ("spec_draft_cpu_range", "spec_draft_cpu_range"),
        ("spec_draft_cpu_strict", "spec_draft_cpu_strict"),
        ("spec_draft_prio", "spec_draft_prio"),
        ("spec_draft_poll", "spec_draft_poll"),
        ("spec_draft_cpu_mask_batch", "spec_draft_cpu_mask_batch"),
        ("spec_draft_cpu_strict_batch", "spec_draft_cpu_strict_batch"),
        ("spec_draft_prio_batch", "spec_draft_prio_batch"),
        ("spec_draft_poll_batch", "spec_draft_poll_batch"),
        ("spec_draft_p_split", "spec_draft_p_split"),
        ("spec_draft_p_min", "spec_draft_p_min"),
        ("spec_draft_backend_sampling", "spec_draft_backend_sampling"),
        ("spec_ngram_simple_size_n", "spec_ngram_simple_size_n"),
        ("spec_ngram_simple_size_m", "spec_ngram_simple_size_m"),
        ("spec_ngram_simple_min_hits", "spec_ngram_simple_min_hits"),
        ("spec_ngram_mod_n_min", "spec_ngram_mod_n_min"),
        ("spec_ngram_mod_n_max", "spec_ngram_mod_n_max"),
        ("spec_ngram_mod_n_match", "spec_ngram_mod_n_match"),
        ("spec_ngram_map_k_size_n", "spec_ngram_map_k_size_n"),
        ("spec_ngram_map_k_size_m", "spec_ngram_map_k_size_m"),
        ("spec_ngram_map_k_min_hits", "spec_ngram_map_k_min_hits"),
        ("spec_ngram_map_k4v_size_n", "spec_ngram_map_k4v_size_n"),
        ("spec_ngram_map_k4v_size_m", "spec_ngram_map_k4v_size_m"),
        ("spec_ngram_map_k4v_min_hits", "spec_ngram_map_k4v_min_hits"),
        # Logging
        ("log_file", "log_file"),
        ("log_prompts_dir", "log_prompts_dir"),
        ("log_disable", "log_disable"),
        ("log_jsonl", "log_jsonl"),
        ("log_colors", "log_colors"),
        ("log_verbose", "log_verbose"),
        ("log_verbosity", "log_verbosity"),
        ("log_prefix", "log_prefix"),
        ("log_timestamps", "log_timestamps"),
        ("offline", "offline"),
        # Sampling
        ("seed", "seed"),
        ("temperature", "temperature"),
        ("top_k", "top_k"),
        ("top_p", "top_p"),
        ("min_p", "min_p"),
        ("top_nsigma", "top_nsigma"),
        ("typical_p", "typical_p"),
        ("xtc_probability", "xtc_probability"),
        ("xtc_threshold", "xtc_threshold"),
        ("repeat_last_n", "repeat_last_n"),
        ("repeat_penalty", "repeat_penalty"),
        ("presence_penalty", "presence_penalty"),
        ("frequency_penalty", "frequency_penalty"),
        ("dry_multiplier", "dry_multiplier"),
        ("dry_base", "dry_base"),
        ("dry_allowed_length", "dry_allowed_length"),
        ("dry_penalty_last_n", "dry_penalty_last_n"),
        ("dry_sequence_breaker", "dry_sequence_breaker"),
        ("adaptive_target", "adaptive_target"),
        ("adaptive_decay", "adaptive_decay"),
        ("dynatemp_range", "dynatemp_range"),
        ("dynatemp_exp", "dynatemp_exp"),
        ("mirostat", "mirostat"),
        ("mirostat_lr", "mirostat_lr"),
        ("mirostat_ent", "mirostat_ent"),
        ("ignore_eos", "ignore_eos"),
        ("samplers", "samplers"),
        ("logit_bias", "logit_bias"),
        ("backend_sampling", "backend_sampling"),
        # Extra
        ("extra_args", "extra_args"),
    ]

    _AUTO_WIDGETS = AUTO_HARDWARE_FIELDS
    _EXTRA_LOCK_FIELDS: tuple[str, ...] = ("temperature", "top_k", "top_p")

    def _set_widget_value(self, attr: str, value: Any) -> None:
        w = getattr(self, attr)
        if isinstance(w, QSpinBox):
            try:
                ival = int(value)
            except (TypeError, ValueError):
                ival = w.minimum()
            w.setValue(max(w.minimum(), min(w.maximum(), ival)))
        elif isinstance(w, QDoubleSpinBox):
            try:
                fval = float(value)
            except (TypeError, ValueError):
                fval = w.minimum()
            w.setValue(max(w.minimum(), min(w.maximum(), fval)))
        elif isinstance(w, QComboBox):
            idx = w.findData(value)
            if idx < 0 and isinstance(value, str):
                idx = w.findText(value)
            if idx >= 0:
                w.setCurrentIndex(idx)
            elif w.isEditable():
                w.setEditText("" if value is None else str(value))
            else:
                w.setCurrentIndex(0)
        elif isinstance(w, QCheckBox):
            w.setChecked(bool(value))
        elif isinstance(w, QLineEdit):
            w.setText("" if value is None else str(value))

    def _get_widget_value(self, attr: str) -> Any:
        w = getattr(self, attr)
        if isinstance(w, QSpinBox):
            return w.value()
        if isinstance(w, QDoubleSpinBox):
            return round(w.value(), 6)
        if isinstance(w, QComboBox):
            if w.isEditable():
                return w.currentText().strip()
            return w.currentData()
        if isinstance(w, QCheckBox):
            return w.isChecked()
        if isinstance(w, QLineEdit):
            return w.text().strip()
        return None

    def load_from_config(self, cfg) -> None:
        self._config = cfg
        self._manual_context_pending = False
        defaults = getattr(LlamaParams, "__dataclass_fields__", {})
        prev = self._suppress_override_write
        self._suppress_override_write = True
        try:
            for attr, key in self._FIELD_WIDGETS:
                val = cfg.get(key) if cfg is not None else None
                if val is None:
                    f = defaults.get(key)
                    val = f.default if f is not None else None
                self._set_widget_value(attr, val)
        finally:
            self._suppress_override_write = prev
        # API key may live in the secret store instead of config.json.
        try:
            if not self.api_key.text().strip():
                from app.secrets import get_secret

                secret = get_secret("llama_api_key", "")
                if secret:
                    prev = self._suppress_override_write
                    self._suppress_override_write = True
                    try:
                        self.api_key.setText(secret)
                    finally:
                        self._suppress_override_write = prev
        except Exception:  # noqa: BLE001
            pass
        self._load_pins_for(self._model_path)
        self._sync_save_preset_checkbox()
        auto = bool(cfg.get_bool("auto_optimize", True)) if cfg is not None else True
        self.auto_opt_chk.setChecked(auto)
        self._on_auto_opt_toggled(self.auto_opt_chk.isChecked())
        auto_arch = bool(cfg.get_bool("auto_arch_preset", True)) if cfg is not None else True
        self.auto_arch_preset_chk.setChecked(auto_arch)

    def to_config_dict(self) -> dict[str, Any]:
        data = {key: self._get_widget_value(attr) for attr, key in self._FIELD_WIDGETS}
        data["auto_optimize"] = self.auto_opt_chk.isChecked()
        data["auto_arch_preset"] = self.auto_arch_preset_chk.isChecked()
        # Keep the API key out of plaintext config.json when secure storage works.
        api_key = str(data.get("api_key") or "").strip()
        if api_key:
            try:
                from app.secrets import set_secret

                if set_secret("llama_api_key", api_key):
                    data["api_key"] = ""
            except Exception:  # noqa: BLE001
                pass
        if self._model_path is None:
            data["auto_pinned_fields"] = sorted(self._pinned)
        else:
            # Per-model pinned values live in the tune cache, not in the global
            # config. Do not write the widget's override value back into the
            # shared config key: otherwise editing/locking a context (or using
            # "Fit context") for one model overwrites the global pin value and
            # leaks that custom context into other models and palette loads.
            try:
                overrides = tune_cache.get_model_overrides(self._model_path) or {}
            except Exception:  # noqa: BLE001
                overrides = {}
            for key in list(overrides.keys()):
                if key in data:
                    data.pop(key, None)
            # A saved per-model preset is likewise private to this model. While
            # its checkbox is ticked, refresh the snapshot from current widgets;
            # never leak those values into the shared global config keys.
            try:
                if self.save_model_preset_chk.isChecked():
                    self.save_preset_for_model()
                preset = tune_cache.get_model_preset(self._model_path) or {}
            except Exception:  # noqa: BLE001
                preset = {}
            for key in list(preset.keys()):
                if key in data:
                    data.pop(key, None)
            # Persist the effective runtime context/RoPE values from the single
            # source of truth (resolve_load_plan) so config.json reflects what
            # llama-server will really receive.
            try:
                plan = resolve_load_plan(
                    self._raw_params(),
                    self._model_path,
                    hw=self._hw,
                    info=self._gguf_info,
                )
                effective = plan.effective_n_ctx
                if effective > 0:
                    data["effective_context_size"] = int(effective)
                    data["effective_rope_scaling"] = (
                        "yarn"
                        if plan.coverage.mode in ("auto_yarn", "yarn")
                        else data.get("rope_scaling", "")
                    )
                    data["effective_rope_scale"] = float(plan.rope_scale)
            except Exception:  # noqa: BLE001
                pass
        return data

    def _raw_params(self) -> LlamaParams:
        return LlamaParams(**{key: self._get_widget_value(attr) for attr, key in self._FIELD_WIDGETS})

    def resolved_load_plan(self):
        """Pure load plan for the current widget state (None without a model)."""
        if self._model_path is None:
            return None
        return resolve_load_plan(
            self._raw_params(),
            self._model_path,
            hw=self._hw,
            info=self._gguf_info,
        )

    def params(self) -> LlamaParams:
        params = self._raw_params()
        if self._model_path is not None:
            try:
                params = resolve_load_plan(
                    params,
                    self._model_path,
                    hw=self._hw,
                    info=self._gguf_info,
                ).resolved_params
            except Exception:  # noqa: BLE001
                try:
                    ensure_context_extrapolation(params, self._model_path)
                except Exception:  # noqa: BLE001
                    pass
        return params

    def apply_params_overrides(self, values: dict[str, Any]) -> None:
        prev = self._suppress_override_write
        self._suppress_override_write = True
        try:
            for key, value in values.items():
                if hasattr(self, key):
                    self._set_widget_value(key, value)
        finally:
            self._suppress_override_write = prev
        self._update_context_status()

    def reset_defaults(self) -> None:
        """Reset every field to its LlamaParams default (does not save by itself)."""
        cfg = self._config
        self.load_from_config(None)
        self._config = cfg
        self.arch_preset_status.setText("")
        if self._gguf_info is not None and self._model_path is not None:
            self._refresh_arch_info()
            if self.auto_arch_preset_chk.isChecked():
                self.apply_architecture_preset()

    # ── per-model saved settings preset ──────────────────────────────────
    def _sync_save_preset_checkbox(self) -> None:
        if not hasattr(self, "save_model_preset_chk"):
            return
        has_model = self._model_path is not None
        has_preset = False
        if has_model:
            try:
                has_preset = bool(tune_cache.has_model_preset(self._model_path))
            except Exception:  # noqa: BLE001
                has_preset = False
        self._suppress_preset_toggle = True
        try:
            self.save_model_preset_chk.setEnabled(has_model)
            self.save_model_preset_chk.setChecked(bool(has_preset))
        finally:
            self._suppress_preset_toggle = False

    def _on_save_preset_toggled(self, checked: bool) -> None:
        if getattr(self, "_suppress_preset_toggle", False):
            return
        if self._model_path is None:
            self._sync_save_preset_checkbox()
            return
        try:
            if checked:
                self.save_preset_for_model()
            else:
                tune_cache.clear_model_preset(self._model_path)
        except Exception:  # noqa: BLE001
            logger.debug("Could not update model preset", exc_info=True)
            self._sync_save_preset_checkbox()

    def save_preset_for_model(self) -> bool:
        """Snapshot every current load setting as this model's saved preset."""
        if self._model_path is None:
            return False
        try:
            snapshot = preset_params_from_params(self._raw_params())
            tune_cache.store_model_preset(self._model_path, snapshot)
            return True
        except Exception:  # noqa: BLE001
            logger.debug("Could not save model preset", exc_info=True)
            return False

    def _apply_saved_preset_to_widgets(self) -> bool:
        if self._model_path is None:
            return False
        try:
            saved = tune_cache.get_model_preset(self._model_path)
        except Exception:  # noqa: BLE001
            saved = {}
        if not saved:
            return False
        # Per-model pins/locks always win over the saved preset.
        saved = {name: value for name, value in saved.items() if name not in self._pinned}
        if not saved:
            return False
        self.apply_params_overrides(saved)
        return True

    # ── per-field pins (locks) ───────────────────────────────────────────
    def _on_lock_toggled(self, name: str, checked: bool) -> None:
        if self._suppress_override_write:
            return
        btn = self._lock_buttons.get(name)
        if btn is not None:
            set_icon(btn, "lock" if checked else "unlock", "warn" if checked else "muted", 14)
        if checked:
            self._pinned.add(name)
        else:
            self._pinned.discard(name)
        value = self._get_widget_value(name) if hasattr(self, name) else None
        if self._model_path is not None:
            try:
                if checked:
                    tune_cache.set_model_override(self._model_path, name, value)
                else:
                    tune_cache.remove_model_override(self._model_path, name)
            except Exception:  # noqa: BLE001
                pass
            if not checked:
                # A lock may have been inherited from the global pin list;
                # unlocking the field here must release that pin too.
                try:
                    raw = self._config.get("auto_pinned_fields") if self._config is not None else None
                    if isinstance(raw, (list, tuple, set)) and name in {str(n) for n in raw}:
                        rest = sorted({str(n) for n in raw if n and str(n) != name})
                        self._config.set("auto_pinned_fields", rest, save=False)
                except Exception:  # noqa: BLE001
                    pass
        else:
            try:
                if self._config is not None:
                    self._config.set("auto_pinned_fields", sorted(self._pinned), save=False)
            except Exception:  # noqa: BLE001
                pass
        self._update_auto_field_enabled()
        if self.auto_opt_chk.isChecked() and self._model_path is not None:
            self.apply_auto_for_model(self._model_path, refresh_memory=False)

    def _pin_field(self, name: str, value: Any) -> None:
        """Lock *name* at *value* without triggering another auto-tune pass."""
        if not hasattr(self, name):
            return
        self._pinned.add(name)
        btn = self._lock_buttons.get(name)
        if btn is not None:
            prev = self._suppress_override_write
            self._suppress_override_write = True
            try:
                btn.setChecked(True)
            finally:
                self._suppress_override_write = prev
            set_icon(btn, "lock", "warn", 14)
        if self._model_path is not None:
            try:
                tune_cache.set_model_override(self._model_path, name, value)
            except Exception:  # noqa: BLE001
                pass
        elif self._config is not None:
            try:
                self._config.set("auto_pinned_fields", sorted(self._pinned), save=False)
                self._config.set(name, value, save=False)
            except Exception:  # noqa: BLE001
                pass
        self._update_auto_field_enabled()

    def _on_auto_field_edited(self, name: str) -> None:
        if self._suppress_override_write:
            return
        if name == "n_ctx":
            # A manually entered context is an explicit choice: never let
            # auto-optimize overwrite it. With auto-optimize on, lock it
            # automatically; with auto-optimize off, remember it in case the
            # user switches auto-optimize back on before loading.
            value = self._get_widget_value(name)
            if self.auto_opt_chk.isChecked():
                self._manual_context_pending = False
                if name not in self._pinned:
                    self._pin_field(name, value)
                    return
            else:
                self._manual_context_pending = True
        if name not in self._pinned:
            return
        value = self._get_widget_value(name)
        if self._model_path is not None:
            try:
                tune_cache.set_model_override(self._model_path, name, value)
            except Exception:  # noqa: BLE001
                pass
        elif self._config is not None:
            # Global pin edited before choosing a model: remember the manual
            # value in config so selecting a model keeps it locked and visible.
            try:
                self._config.set(name, value, save=False)
            except Exception:  # noqa: BLE001
                pass

    def _update_auto_field_enabled(self) -> None:
        auto = self.auto_opt_chk.isChecked() if hasattr(self, "auto_opt_chk") else False
        for name, btn in self._lock_buttons.items():
            w = getattr(self, name, None)
            if w is not None:
                # Context size stays editable even under auto-optimize: a manual
                # entry self-locks (see _on_auto_field_edited) instead of being
                # silently ignored/disabled.
                w.setEnabled(
                    name == "n_ctx" or (not auto) or (name in self._pinned)
                )
            btn.setEnabled(auto)

    def _apply_pin_button_states(self) -> None:
        prev = self._suppress_override_write
        self._suppress_override_write = True
        try:
            for name, btn in self._lock_buttons.items():
                pinned = name in self._pinned
                btn.setChecked(pinned)
                set_icon(btn, "lock" if pinned else "unlock", "warn" if pinned else "muted", 14)
        finally:
            self._suppress_override_write = prev

    def _load_pins_for(self, model_path: Optional[Path]) -> None:
        previous_pinned = set(self._pinned)
        self._pinned = set()
        values: dict[str, Any] = {}
        global_pins: set[str] = set()
        try:
            raw = self._config.get("auto_pinned_fields") if self._config is not None else None
        except Exception:  # noqa: BLE001
            raw = None
        if isinstance(raw, (list, tuple, set)):
            global_pins = {str(n) for n in raw if n}
        if model_path is not None:
            try:
                values = tune_cache.get_model_overrides(model_path) or {}
            except Exception:  # noqa: BLE001
                values = {}
            # Global pins apply to every model; per-model overrides win.
            self._pinned = {str(k) for k in values.keys()} | global_pins
        else:
            self._pinned = set(global_pins)
        prev = self._suppress_override_write
        self._suppress_override_write = True
        try:
            if model_path is not None:
                override_names = {str(k) for k in values.keys()}
                for name in sorted(global_pins - override_names):
                    if not hasattr(self, name) or self._config is None:
                        continue
                    try:
                        value = self._config.get(name)
                    except Exception:  # noqa: BLE001
                        value = None
                    if value is not None:
                        self._set_widget_value(name, value)
            for name, value in values.items():
                if hasattr(self, name):
                    self._set_widget_value(name, value)
            # A per-model pin from the previously selected model must not leak
            # its value into the newly selected model (or into the global
            # config when no model is selected): restore the shared config /
            # default value for fields that are no longer pinned.
            defaults = getattr(LlamaParams, "__dataclass_fields__", {})
            for name in sorted(previous_pinned - self._pinned):
                if not hasattr(self, name):
                    continue
                value = None
                if self._config is not None:
                    try:
                        value = self._config.get(name)
                    except Exception:  # noqa: BLE001
                        value = None
                if value is None:
                    f = defaults.get(name)
                    value = f.default if f is not None else None
                if value is not None:
                    self._set_widget_value(name, value)
        finally:
            self._suppress_override_write = prev
        self._apply_pin_button_states()
        self._update_auto_field_enabled()
        self._update_context_status()

    def reset_to_auto(self) -> None:
        """Release all locked fields for the current model and re-apply auto."""
        self._manual_context_pending = False
        if self._model_path is not None:
            try:
                tune_cache.clear_model_overrides(self._model_path)
            except Exception:  # noqa: BLE001
                pass
            try:
                tune_cache.clear_model_preset(self._model_path)
            except Exception:  # noqa: BLE001
                pass
        try:
            if self._config is not None:
                self._config.set("auto_pinned_fields", [], save=False)
        except Exception:  # noqa: BLE001
            pass
        self._sync_save_preset_checkbox()
        self._pinned = set()
        self._apply_pin_button_states()
        self._update_auto_field_enabled()
        self._update_context_status()
        if self._model_path is not None:
            if self.auto_opt_chk.isChecked():
                self.apply_auto_for_model(self._model_path)
                if self.auto_arch_preset_chk.isChecked():
                    self.apply_architecture_preset()
            else:
                self.auto_opt_status.setText(
                    "Locks cleared — manual values are kept (auto-optimize is off)."
                )
        else:
            self.auto_opt_status.setText(
                "Locks cleared. Select a model to auto-tune the best settings for your hardware."
            )

    # ── behavior ─────────────────────────────────────────────────────────
    def _on_auto_opt_toggled(self, checked: bool) -> None:
        # Auto-managed fields are driven by the optimizer while enabled;
        # locked (pinned) fields stay editable.
        if (
            checked
            and getattr(self, "_manual_context_pending", False)
            and hasattr(self, "n_ctx")
        ):
            # Keep a context the user entered while auto-optimize was off:
            # pin it before auto-tune runs so re-enabling auto cannot discard it.
            self._pin_field("n_ctx", self._get_widget_value("n_ctx"))
        self._manual_context_pending = False
        self._update_auto_field_enabled()
        if checked:
            if self._model_path is not None:
                self.apply_auto_for_model(self._model_path)
            else:
                self.auto_opt_status.setText(
                    "Select a model to auto-tune the best settings for your hardware."
                )
                self.auto_explain_label.setText("")
                self.auto_explain_label.hide()
        else:
            self.auto_opt_status.setText(
                "Auto-optimize is off — performance fields are editable."
            )
            self.auto_explain_label.setText("")
            self.auto_explain_label.hide()
        self.auto_optimize_toggled.emit(checked)

    def set_auto_optimize(self, enabled: bool) -> None:
        self.auto_opt_chk.setChecked(enabled)

    def is_auto_optimize(self) -> bool:
        return self.auto_opt_chk.isChecked()

    def apply_auto_for_model(self, model_path: Path | str, *, refresh_memory: bool = True) -> None:
        if not self.auto_opt_chk.isChecked():
            return
        self._manual_context_pending = False
        info = self._gguf_info if self._model_path is not None else None
        if refresh_memory:
            try:
                refresh_hardware_memory(self._hw, force=False, min_interval=10.0)
            except Exception:  # noqa: BLE001
                pass
        try:
            details = auto_tune_details(
                model_path, self._hw, info=info, config=self._config
            )
        except Exception:  # noqa: BLE001
            self.auto_opt_status.setText("")
            self.auto_explain_label.setText("")
            self.auto_explain_label.hide()
            return
        auto = details.params
        overrides = {
            name: getattr(auto, name)
            for name in AUTO_HARDWARE_FIELDS
            if hasattr(self, name) and name not in self._pinned
        }
        try:
            learned = learned_auto_params(model_path, self._hw)
        except Exception:  # noqa: BLE001
            learned = {}
        for name in LEARNED_EXTRA_FIELDS:
            if name in learned and name not in self._pinned and hasattr(self, name):
                overrides[name] = getattr(auto, name)
        self.apply_params_overrides(overrides)
        saved_preset = self._apply_saved_preset_to_widgets()
        self._last_auto_details = details
        status = details.summary or ""
        if details.source == "learned":
            status += "  ·  using last successful settings"
        if saved_preset:
            status += "  ·  using saved settings for this model"
        if self._pinned:
            status += "  ·  locked: " + ", ".join(sorted(self._pinned))
        self.auto_opt_status.setText(status)
        lines = list(details.explanation)
        if self._pinned:
            lines.append(
                "Locked fields (not auto-managed for this model): "
                + ", ".join(sorted(self._pinned))
            )
        if lines:
            self.auto_explain_label.setText("\n".join(lines))
            self.auto_explain_label.show()
        else:
            self.auto_explain_label.setText("")
            self.auto_explain_label.hide()

    def _on_builtin_template_picked(self, index: int) -> None:
        name = self.builtin_template.itemData(index)
        if name:
            self.chat_template.setText(str(name))

    def _fit_context_to_memory(self) -> None:
        """Pick the largest context that fits available memory and lock it in."""
        if self._model_path is None:
            return
        try:
            raw = self._raw_params()
            value = max_context_for_memory(
                self._model_path,
                self._hw,
                cache_type_k=raw.cache_type_k,
                cache_type_v=raw.cache_type_v,
                info=self._gguf_info,
                allow_extend=bool(self.auto_yarn_context.isChecked()),
            )
        except Exception:  # noqa: BLE001
            value = 0
        if value <= 0:
            self.ctx_extrap_label.setStyleSheet("color: #ed8796; font-size: 11px;")
            self.ctx_extrap_label.setText(
                "Could not estimate a safe context size for this model/hardware."
            )
            self.ctx_extrap_label.show()
            return
        if self.auto_opt_chk.isChecked() and "n_ctx" not in self._pinned:
            btn = self._lock_buttons.get("n_ctx")
            if btn is not None:
                btn.setChecked(True)
        self.n_ctx.setValue(int(value))
        if self.auto_opt_chk.isChecked() and self._model_path is not None and "n_ctx" in self._pinned:
            try:
                tune_cache.set_model_override(self._model_path, "n_ctx", int(value))
            except Exception:  # noqa: BLE001
                pass
        self._update_context_status()

    def _update_context_status(self) -> None:
        """Explain how the selected context relates to the model's native limit."""
        lbl = getattr(self, "ctx_extrap_label", None)
        if lbl is None:
            return
        train = 0
        if self._model_path is not None and self._gguf_info is not None:
            try:
                train = int(getattr(self._gguf_info, "context_length", 0) or 0)
            except (TypeError, ValueError):
                train = 0
        if self._model_path is None or train <= 0:
            lbl.setText("")
            lbl.hide()
            return
        try:
            raw = self._raw_params()
        except Exception:  # noqa: BLE001
            lbl.setText("")
            lbl.hide()
            return
        plan = resolve_load_plan(
            raw, self._model_path, hw=self._hw, info=self._gguf_info
        )
        cov = plan.coverage
        n_ctx = cov.requested_ctx
        effective = plan.effective_n_ctx if plan.effective_n_ctx > 0 else train
        cache_desc = f"{raw.cache_type_k}/{raw.cache_type_v}"
        try:
            mem = plan.memory
            if mem is None:
                raise ValueError("No memory estimate")
            mem_text = (
                f" Estimated KV cache: ~{mem.kv_gb:.2f} GB ({cache_desc}), "
                f"model weights: ~{mem.weights_gb:.2f} GB "
                f"(total ~{mem.total_gb:.2f} GB)."
            )
            available = plan.available_gb
            over_budget = available > 0 and mem.total_gb > available
        except Exception:  # noqa: BLE001
            mem_text = ""
            available = 0.0
            over_budget = False
        if over_budget:
            mem_text += (
                f" ⚠ This may not fit in the available ~{available:.1f} GB — lower the "
                "context/KV precision or free memory."
            )
        color = "#8a91b0"
        if cov.mode == "model_default":
            text = (
                f"Model native context: {train:,} tokens — 0 uses the model's default "
                f"({train:,} tokens).{mem_text}"
            )
        elif cov.mode == "native":
            text = (
                f"Model native context: {train:,} tokens — selected {n_ctx:,} fits directly."
                f"{mem_text}"
            )
        elif cov.mode == "auto_yarn":
            color = "#f9e2af"
            text = (
                f"⚠ Selected context {n_ctx:,} exceeds this model's native {train:,}-token "
                f"training context. Effective at load: {n_ctx:,} tokens via YaRN "
                f"×{cov.yarn_scale:g} (auto-enabled) so llama-server really uses the full "
                f"size (may use more memory and reduce output quality).{mem_text}"
            )
        elif cov.mode == "yarn":
            color = "#f9e2af"
            text = (
                f"⚠ Selected context {n_ctx:,} exceeds this model's native {train:,}-token "
                f"training context. Effective at load: {n_ctx:,} tokens via YaRN "
                f"×{cov.yarn_scale:g} (configured).{mem_text}"
            )
        elif cov.mode == "conflict":
            color = "#ed8796"
            text = (
                f"⚠ Selected context {n_ctx:,} exceeds this model's native {train:,}-token "
                f"context, but {cov.conflict_reason}; llama-server will cap it at about "
                f"{effective:,} tokens. Set RoPE scaling to YaRN (or From model) or enable "
                f"automatic YaRN to really use all {n_ctx:,} tokens.{mem_text}"
            )
        else:
            text = f"Selected context: {n_ctx:,} tokens.{mem_text}"
        if over_budget:
            color = "#ed8796"
        lbl.setStyleSheet(f"color: {color}; font-size: 11px;")
        lbl.setText(text)
        lbl.show()

    def _refresh_arch_info(self) -> None:
        """Render the architecture info block for the current model."""
        if self._model_path is None:
            self.arch_info_label.setText("Select a model to inspect its GGUF metadata.")
            self.arch_preset_btn.setEnabled(False)
            self.bar_preset_btn.setEnabled(False)
            self.arch_preset_status.setText("")
            self._update_context_status()
            if self.auto_opt_chk.isChecked():
                self.auto_opt_status.setText(
                    "Select a model to auto-tune the best settings for your hardware."
                )
            return
        model_path = self._model_path
        info = self._gguf_info or inspect_gguf(model_path)
        self._gguf_info = info
        profile = architecture_profile(info.architecture, info)
        size_mb = 0.0
        try:
            size_mb = model_path.stat().st_size / (1024 * 1024)
        except OSError:
            pass
        quant = guess_quantization(model_path, info)
        features = ", ".join(profile["features"]) or "—"
        lines = [
            f"<b>{profile['family']}</b>  ·  architecture: <code>{info.architecture}</code>",
            f"{size_mb:.0f} MB  ·  quant: {quant or 'unknown'}  ·  features: {features}",
        ]
        if info.is_valid:
            meta_bits = []
            if info.context_length:
                meta_bits.append(f"train context: {info.context_length:,}")
            if info.block_count:
                meta_bits.append(f"layers: {info.block_count}")
            if info.embedding_length:
                meta_bits.append(f"embed: {info.embedding_length}")
            if info.head_count:
                meta_bits.append(
                    f"heads: {info.head_count}" + (f"/{info.head_count_kv} KV" if info.head_count_kv else "")
                )
            if info.expert_count:
                meta_bits.append(
                    f"experts: {info.expert_count}" + (f" (top-{info.expert_used_count})" if info.expert_used_count else "")
                )
            key_len = getattr(info, "key_length", 0)
            val_len = getattr(info, "value_length", 0)
            if key_len:
                meta_bits.append(f"key/value dim: {key_len}/{val_len or key_len}")
            sliding = getattr(info, "sliding_window", 0)
            if sliding:
                meta_bits.append(f"sliding window: {sliding:,}")
            rope_base = getattr(info, "rope_freq_base", 0.0)
            if rope_base:
                meta_bits.append(f"RoPE base: {rope_base:g}")
            if meta_bits:
                lines.append("  ·  ".join(meta_bits))
            sampling_bits = []
            if getattr(info, "sampling_temp", 0.0):
                sampling_bits.append(f"temp={info.sampling_temp:g}")
            if getattr(info, "sampling_top_k", 0):
                sampling_bits.append(f"top_k={info.sampling_top_k}")
            if getattr(info, "sampling_top_p", 0.0):
                sampling_bits.append(f"top_p={info.sampling_top_p:g}")
            if sampling_bits:
                lines.append("Model-recommended sampling (GGUF metadata): " + ", ".join(sampling_bits))
        else:
            lines.append(f"⚠️ Could not read GGUF metadata: {info.error or 'unknown format'}")
        if self._model_is_link:
            lines.append(f"Linked model → {model_path}")
        candidates = find_mmproj_candidates(model_path)
        if candidates:
            lines.append(f"Projector found next to model: <code>{candidates[0].name}</code>")
        drafts = find_draft_candidates(model_path)
        if drafts:
            lines.append(
                f"Draft model found next to model: <code>{drafts[0].name}</code> "
                "(speculative decoding suggested automatically)"
            )
        for note in profile["notes"]:
            lines.append(f"• {note}")
        self.arch_info_label.setText("<br>".join(lines))
        self._update_context_status()

    def _update_target_model_label(self) -> None:
        if self._model_path is None:
            self.target_model_label.setText(
                "No model selected — pick a model in the Models tab; these load "
                "settings apply to the selected model."
            )
            return
        name = html.escape(self._model_path.name)
        path = html.escape(str(self._model_path))
        self.target_model_label.setText(
            f"Configuring load settings for: <b>{name}</b>"
            f"<br><span style='color:#a6adc8; font-size:11px;'>{path}</span>"
        )

    def _restore_fields_from_config(self, names) -> None:
        defaults = getattr(LlamaParams, "__dataclass_fields__", {})
        prev = self._suppress_override_write
        self._suppress_override_write = True
        try:
            for name in sorted({str(n) for n in names if n}):
                if not hasattr(self, name):
                    continue
                value = None
                if self._config is not None:
                    try:
                        value = self._config.get(name)
                    except Exception:  # noqa: BLE001
                        value = None
                if value is None:
                    f = defaults.get(name)
                    value = f.default if f is not None else None
                if value is not None:
                    self._set_widget_value(name, value)
        finally:
            self._suppress_override_write = prev

    def set_model_info(self, model_path: Optional[Path], is_link: bool = False) -> None:
        previous_path = self._model_path
        new_path = Path(model_path) if model_path is not None else None
        # Values from a previous model's saved preset must not linger in the
        # widgets when another model (or no model) is selected.
        if previous_path is not None and previous_path != new_path:
            try:
                previous_preset = tune_cache.get_model_preset(previous_path) or {}
            except Exception:  # noqa: BLE001
                previous_preset = {}
            if previous_preset:
                self._restore_fields_from_config(previous_preset.keys())
        self._model_path = new_path
        self._model_is_link = bool(is_link)
        self._manual_context_pending = False
        self._gguf_info = None
        self._update_target_model_label()
        if self._model_path is None:
            self._load_pins_for(None)
            self._refresh_arch_info()
            self.auto_explain_label.setText("")
            self.auto_explain_label.hide()
            self._sync_save_preset_checkbox()
            return

        self._gguf_info = inspect_gguf(self._model_path)
        profile = architecture_profile(self._gguf_info.architecture, self._gguf_info)
        self._sync_mmproj_for_model(profile)
        # Load this model's per-field locks (pinned overrides) before auto-tune.
        self._load_pins_for(self._model_path)
        self._refresh_arch_info()
        self.arch_preset_btn.setEnabled(True)
        self.bar_preset_btn.setEnabled(True)
        self.arch_preset_status.setText("")
        self.apply_auto_for_model(self._model_path)
        if self.auto_arch_preset_chk.isChecked():
            self.apply_architecture_preset()
        # A saved preset for this model wins over auto-tune and presets.
        self._apply_saved_preset_to_widgets()
        self._sync_save_preset_checkbox()

    def _sync_mmproj_for_model(self, profile: dict[str, Any]) -> None:
        """Keep the multimodal projector field in sync with the selected model.

        - Vision models: auto-fill a sibling mmproj-*.gguf when the field is empty,
          or replace a projector that belongs to a different model's folder.
        - Non-vision models: drop a projector that was auto-filled for another
          model (otherwise loading the new model with a foreign projector fails).
        """
        if self._model_path is None:
            return
        current = self.mmproj.text().strip()
        current_path = Path(current) if current else None
        candidates = find_mmproj_candidates(self._model_path) if profile["is_vision"] else []
        model_dir = self._model_path.parent

        def _in_model_dir(p: Optional[Path]) -> bool:
            if p is None:
                return False
            try:
                return os.path.normcase(str(p.resolve().parent)) == os.path.normcase(str(model_dir.resolve()))
            except OSError:
                return os.path.normcase(str(p.parent)) == os.path.normcase(str(model_dir))

        previous_auto = self._auto_mmproj.strip()
        is_previous_auto = bool(previous_auto and current and os.path.normcase(current) == os.path.normcase(previous_auto))
        if profile["is_vision"]:
            if candidates:
                if not current or is_previous_auto or (current_path is not None and not _in_model_dir(current_path)):
                    self.mmproj.setText(str(candidates[0]))
                    self._auto_mmproj = str(candidates[0])
            elif is_previous_auto or (current_path is not None and not current_path.exists()):
                self.mmproj.setText("")
                self._auto_mmproj = ""
        else:
            if is_previous_auto or (current_path is not None and not _in_model_dir(current_path)):
                self.mmproj.setText("")
                self._auto_mmproj = ""

    def apply_architecture_preset(self) -> None:
        if self._model_path is None:
            return
        info = self._gguf_info or inspect_gguf(self._model_path)
        self._gguf_info = info
        arch = info.architecture
        overrides = suggested_architecture_params(
            arch, info, self._hw, self._model_path, config=self._config
        )
        profile = architecture_profile(arch, info)
        if profile["is_vision"] and not str(overrides.get("mmproj", "")).strip():
            if not self.mmproj.text().strip():
                candidates = find_mmproj_candidates(self._model_path)
                if candidates:
                    overrides["mmproj"] = str(candidates[0])
        # Respect per-field locks: pinned fields are never overwritten by presets.
        overrides = {k: v for k, v in overrides.items() if k not in self._pinned}
        if overrides:
            self.apply_params_overrides(overrides)
            parts = []
            for k, v in overrides.items():
                if k == "mmproj":
                    parts.append(f"mmproj={Path(str(v)).name}")
                else:
                    parts.append(f"{k}={v}")
            self.arch_preset_status.setText("Applied: " + ", ".join(parts))
            self._refresh_arch_info()
        else:
            self.arch_preset_status.setText(
                "No special overrides needed — standard settings are already optimal for this architecture."
            )

    # ── CLI preview ──────────────────────────────────────────────────────
    def preview_command(self) -> str:
        model_str = str(self._model_path) if self._model_path else "<model.gguf>"
        try:
            plan = self.resolved_load_plan() if self._model_path else None
            if plan is not None and plan.cli_args:
                args = list(plan.cli_args)
            elif plan is not None and plan.resolved_params is not None:
                args = plan.resolved_params.to_cli_args(model_str)
            else:
                args = self.params().to_cli_args(model_str)
        except Exception as exc:  # noqa: BLE001
            return f"<error building command: {exc}>"
        return "llama-server.exe " + subprocess.list2cmdline(args)

    def _copy_command(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self.preview_command())
        self.copy_btn.setText("Copied!")
        QTimer.singleShot(1500, lambda: self.copy_btn.setText("Copy CLI"))

    def _show_command_preview(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("llama-server command preview")
        dlg.resize(820, 360)
        lay = QVBoxLayout(dlg)
        lay.addWidget(self._hint(
            "This is the exact command DevRoom will run when loading the selected model. "
            "Port is chosen automatically when set to Auto."
        ))
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        view.setPlainText(self.preview_command())
        lay.addWidget(view, stretch=1)
        row = QHBoxLayout()
        copy_btn = QPushButton("Copy")
        set_icon(copy_btn, "copy", None, 14)
        copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(view.toPlainText()))
        row.addWidget(copy_btn)
        row.addStretch(1)
        close_btn = QPushButton("Close")
        set_icon(close_btn, "x", None, 14)
        close_btn.clicked.connect(dlg.accept)
        row.addWidget(close_btn)
        lay.addLayout(row)
        dlg.exec()
