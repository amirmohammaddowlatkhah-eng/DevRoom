"""Dialogs for onboarding, system dashboard/diagnostics and the Model Hub."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)


class OnboardingDialog(QDialog):
    """First-run setup guide: hardware summary, recommendations and disk space."""

    def __init__(self, parent=None, config: Any = None, hw: Any = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("DevRoom — First-run setup")
        self.resize(640, 560)
        self._config = config
        from app.onboarding import plan_onboarding

        plan = plan_onboarding(hw=hw, config=config)
        self._plan = plan

        layout = QVBoxLayout(self)
        title = QLabel("<b>Welcome to DevRoom!</b> Let's check your machine and pick a model.")
        title.setWordWrap(True)
        layout.addWidget(title)

        hw_info = plan.get("hardware") or {}
        lines = [
            f"RAM: {hw_info.get('ram_gb', 0)} GB (usable for models: {hw_info.get('usable_ram_gb', 0)} GB)",
            f"VRAM: {hw_info.get('vram_gb', 0)} GB" + (
                f" — {hw_info.get('gpu_name')}" if hw_info.get("gpu_name") else ""
            ),
            f"Recommended backend: {str(hw_info.get('backend') or 'auto').upper()}",
            f"Models folder: {plan.get('models_dir')}",
            f"Disk free: {plan.get('disk_free_gb', 0)} GB · downloaded models: "
            f"{plan.get('model_count', 0)} ({plan.get('models_size_gb', 0)} GB)",
        ]
        if hw_info.get("error"):
            lines.append(f"Hardware detection note: {hw_info['error']}")
        summary = QLabel("\n".join(lines))
        summary.setWordWrap(True)
        summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(summary)

        layout.addWidget(QLabel("<b>Recommended models for this machine</b>"))
        self._models = QListWidget()
        for entry in plan.get("suggestions") or []:
            fits = entry.get("min_vram_gb", 0) <= hw_info.get("vram_gb", 0) or (
                entry.get("min_ram_gb", 0) <= hw_info.get("ram_gb", 0)
            )
            star = "✓" if fits else "~"
            tags = ", ".join(entry.get("capabilities") or [])
            self._models.addItem(
                f"{star} {entry.get('name')} — ~{entry.get('size_gb')} GB · "
                f"needs ≥{entry.get('min_ram_gb')} GB RAM / ≥{entry.get('min_vram_gb')} GB VRAM · [{tags}]"
            )
        layout.addWidget(self._models, 1)

        note = QLabel(
            "Next steps: open the Model Manager to download/open a GGUF model, then load it. "
            "The Load Settings tab auto-tunes context size, GPU offload and memory for you."
        )
        note.setWordWrap(True)
        layout.addWidget(note)

        row = QHBoxLayout()
        row.addStretch(1)
        copy_btn = QPushButton("Copy summary")
        copy_btn.clicked.connect(self._copy_summary)
        row.addWidget(copy_btn)
        done_btn = QPushButton("Finish setup")
        done_btn.setDefault(True)
        done_btn.clicked.connect(self._finish)
        row.addWidget(done_btn)
        layout.addLayout(row)

    def _copy_summary(self) -> None:
        try:
            from PySide6.QtWidgets import QApplication

            text = json.dumps(self._plan, indent=2, ensure_ascii=False, default=str)
            QApplication.clipboard().setText(text)
        except Exception:  # noqa: BLE001
            pass

    def _finish(self) -> None:
        try:
            from app.onboarding import mark_onboarding_completed

            mark_onboarding_completed(self._config)
        except Exception:  # noqa: BLE001
            pass
        self.accept()


class SystemDashboardDialog(QDialog):
    """Live system/server/diagnostics view with one-click bundle export."""

    def __init__(self, parent=None, client: Any = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("DevRoom — System Dashboard & Diagnostics")
        self.resize(760, 620)
        self._client = client

        layout = QVBoxLayout(self)
        self._text = QPlainTextEdit()
        self._text.setReadOnly(True)
        layout.addWidget(self._text, 1)

        row = QHBoxLayout()
        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self.refresh)
        row.addWidget(refresh_btn)
        bench_btn = QPushButton("Quick benchmark")
        bench_btn.setEnabled(client is not None)
        bench_btn.setToolTip("Runs a tiny generation and records tokens/second.")
        bench_btn.clicked.connect(self._benchmark)
        row.addWidget(bench_btn)
        row.addStretch(1)
        export_btn = QPushButton("Export diagnostics bundle…")
        export_btn.clicked.connect(self._export)
        row.addWidget(export_btn)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        row.addWidget(close_btn)
        layout.addLayout(row)
        self.refresh()

    def refresh(self) -> None:
        from app.system_status import collect_system_status

        try:
            status = collect_system_status()
            self._text.setPlainText(json.dumps(status, indent=2, ensure_ascii=False, default=str))
        except Exception as exc:  # noqa: BLE001
            self._text.setPlainText(f"Could not collect system status: {exc}")

    def _benchmark(self) -> None:
        if self._client is None:
            return
        try:
            from ai.benchmark import run_benchmark

            result = run_benchmark(self._client, runs=1)
            if result.ok:
                QMessageBox.information(
                    self,
                    "Quick benchmark",
                    f"{result.total_tokens} tokens in {result.seconds:.2f}s "
                    f"→ {result.tokens_per_second:.1f} tokens/s",
                )
            else:
                QMessageBox.warning(self, "Quick benchmark", result.error or "Benchmark failed.")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Quick benchmark", str(exc))
        self.refresh()

    def _export(self) -> None:
        from app.system_status import collect_diagnostics_bundle

        try:
            path = collect_diagnostics_bundle()
            QMessageBox.information(
                self,
                "Diagnostics bundle",
                f"Saved a redacted diagnostics bundle:\n{path}\n\n"
                "Review it before sharing publicly.",
            )
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Diagnostics bundle", f"Could not export: {exc}")


class _ModelDownloadWorker(QThread):
    """Background resumable download with SHA-256 verification."""

    progress = Signal(int, int)
    finished_ok = Signal(str)
    failed = Signal(str)

    def __init__(self, url: str, dest: Any, sha256: str = "", parent=None) -> None:
        super().__init__(parent)
        self._url = url
        self._dest = dest
        self._sha = sha256.strip() or None

    def run(self) -> None:  # noqa: D401 - QThread entry
        try:
            from ai.model_download import download_with_resume

            path = download_with_resume(
                self._url,
                self._dest,
                expected_sha256=self._sha,
                progress=lambda done, total: self.progress.emit(int(done), int(total)),
            )
            self.finished_ok.emit(str(path))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class ModelHubDialog(QDialog):
    """Catalog of suggested local models tagged by capability and size.

    Selecting a model fills its Hugging Face GGUF URL; the download runs in the
    background and resumes a ``.part`` file if interrupted.  The optional
    SHA-256 field verifies the file before it is moved to its final name.
    """

    def __init__(self, parent=None, hw: Any = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("DevRoom — Model Hub")
        self.resize(780, 640)
        self._hw = hw
        self._entries: dict[str, Any] = {}
        self._worker: Any = None
        self._dest_path: Any = None

        layout = QVBoxLayout(self)
        info = QLabel(
            "Curated local GGUF models with capability tags and RAM/VRAM needs. "
            "★ marks models recommended for this machine. No account or API key needed."
        )
        info.setWordWrap(True)
        layout.addWidget(info)

        self._list = QListWidget()
        layout.addWidget(self._list, 1)

        self._detail = QLabel("Select a model to see its details and download it.")
        self._detail.setWordWrap(True)
        self._detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self._detail)

        form = QFormLayout()
        self._url = QLineEdit()
        self._url.setPlaceholderText("https://…/model.gguf")
        form.addRow("Download URL:", self._url)
        self._sha = QLineEdit()
        self._sha.setPlaceholderText("Optional expected SHA-256 (recommended)")
        form.addRow("SHA-256:", self._sha)
        layout.addLayout(form)

        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setFormat("%p% — %v / %m bytes")
        layout.addWidget(self._progress)
        self._status = QLabel("")
        self._status.setWordWrap(True)
        layout.addWidget(self._status)

        row = QHBoxLayout()
        self._download_btn = QPushButton("Download selected model")
        self._download_btn.clicked.connect(self._start_download)
        row.addWidget(self._download_btn)
        row.addStretch(1)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        row.addWidget(close_btn)
        layout.addLayout(row)

        self._list.currentItemChanged.connect(self._on_selection_changed)
        self._populate()

    def _populate(self) -> None:
        from ai.model_hub import list_hub_models, suggest_for_hardware

        suggested: set[str] = set()
        if self._hw is not None:
            try:
                suggested = {e.id for e in suggest_for_hardware(self._hw, limit=5)}
            except Exception:  # noqa: BLE001
                suggested = set()
        self._entries = {}
        self._list.clear()
        for entry in list_hub_models():
            self._entries[entry.id] = entry
            star = "★ " if entry.id in suggested else "  "
            tags = ", ".join(entry.capabilities)
            self._list.addItem(
                f"{star}{entry.name} — ~{entry.size_gb} GB · [{tags}] · "
                f"needs ≥{entry.min_ram_gb} GB RAM / ≥{entry.min_vram_gb} GB VRAM"
            )
        if self._list.count():
            self._list.setCurrentRow(0)

    def refresh(self, hw: Any = None) -> None:
        if hw is not None:
            self._hw = hw
        self._populate()

    def _on_selection_changed(self, *_args) -> None:
        item = self._list.currentItem()
        if item is None:
            return
        try:
            from ai.model_hub import list_hub_models

            entry = list_hub_models()[self._list.row(item)]
        except Exception:  # noqa: BLE001
            return
        self._detail.setText(
            f"<b>{entry.name}</b><br>"
            f"{entry.description}<br>"
            f"Size ~{entry.size_gb} GB · quantization {entry.quantization} · "
            f"{entry.params_b}B params · capabilities: {', '.join(entry.capabilities)}"
        )
        self._url.setText(entry.url)

    def _target_dir(self):
        from ai.model_library import ensure_models_dir
        from app.config import get_config

        try:
            return ensure_models_dir(None, get_config())
        except Exception:  # noqa: BLE001
            from app.constants import MODELS_DIR

            MODELS_DIR.mkdir(parents=True, exist_ok=True)
            return MODELS_DIR

    def _start_download(self) -> None:
        from urllib.parse import unquote, urlparse

        if self._worker is not None and self._worker.isRunning():
            return
        url = self._url.text().strip()
        if not url:
            QMessageBox.warning(self, "Model Hub", "Select a model or enter a download URL first.")
            return
        name = unquote(Path(urlparse(url).path).name) or "model.gguf"
        if not name.lower().endswith(".gguf"):
            QMessageBox.warning(self, "Model Hub", "The download URL must point to a .gguf file.")
            return
        folder = self._target_dir()
        dest = Path(folder) / name
        self._dest_path = dest
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._status.setText(f"Downloading {name} → {folder} (resumable, verified)…")
        self._download_btn.setEnabled(False)
        self._worker = _ModelDownloadWorker(url, dest, self._sha.text(), self)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished_ok.connect(self._on_done)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_progress(self, done: int, total: int) -> None:
        if total > 0:
            self._progress.setRange(0, 100)
            self._progress.setValue(int(min(100, done * 100 / total)))
            self._progress.setFormat("%p% — %v / %m bytes")
            self._progress.setToolTip(f"{done / (1024 * 1024):.1f} / {total / (1024 * 1024):.1f} MB")
        else:
            self._progress.setRange(0, 0)

    def _on_done(self, path: str) -> None:
        self._progress.setRange(0, 100)
        self._progress.setValue(100)
        self._download_btn.setEnabled(True)
        self._status.setText(f"Saved to {path}")
        QMessageBox.information(
            self,
            "Model Hub",
            f"Download complete and verified:\n{path}\n\n"
            "Open Model Manager to load it; Load Settings will auto-tune context and offload.",
        )

    def _on_failed(self, error: str) -> None:
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._download_btn.setEnabled(True)
        self._status.setText(f"Download failed: {error}")
        QMessageBox.warning(
            self,
            "Model Hub",
            f"Download failed:\n{error}\n\n"
            "The partial .part file is kept, so pressing Download again resumes "
            "from where it stopped.",
        )


class TeamSharedChatsDialog(QDialog):
    """Browse AI chats shared with the team, import one, or remove a share."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("DevRoom — Team Shared Chats")
        self.resize(760, 560)
        self.imported_any = False
        self._entries: list[dict[str, Any]] = []

        layout = QVBoxLayout(self)
        info = QLabel(
            "AI conversations shared in this team workspace. Importing a chat copies it "
            "into your own AI chat history as “[Team] …”."
        )
        info.setWordWrap(True)
        layout.addWidget(info)

        self._list = QListWidget()
        self._list.currentRowChanged.connect(self._on_row_changed)
        layout.addWidget(self._list, 1)

        self._preview = QPlainTextEdit()
        self._preview.setReadOnly(True)
        self._preview.setMaximumHeight(190)
        layout.addWidget(self._preview)

        row = QHBoxLayout()
        import_btn = QPushButton("Import to My Chats")
        import_btn.clicked.connect(self._import_selected)
        row.addWidget(import_btn)
        remove_btn = QPushButton("Remove Share")
        remove_btn.clicked.connect(self._remove_selected)
        row.addWidget(remove_btn)
        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self.refresh)
        row.addWidget(refresh_btn)
        row.addStretch(1)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        row.addWidget(close_btn)
        layout.addLayout(row)
        self.refresh()

    def refresh(self) -> None:
        from team.session_share import list_shared_sessions

        try:
            self._entries = list_shared_sessions()
        except Exception:  # noqa: BLE001
            self._entries = []
        self._list.clear()
        for entry in self._entries:
            who = entry.get("shared_by") or "Team member"
            count = len(entry.get("messages") or [])
            self._list.addItem(f"{entry.get('title') or 'Shared chat'} — {who} · {count} message(s)")
        if self._entries:
            self._list.setCurrentRow(0)
        else:
            self._preview.setPlainText("No chats have been shared yet.")

    def _selected(self) -> dict[str, Any] | None:
        row = self._list.currentRow()
        if 0 <= row < len(self._entries):
            return self._entries[row]
        return None

    def _on_row_changed(self, _row: int) -> None:
        entry = self._selected()
        if entry is None:
            self._preview.setPlainText("No chats have been shared yet.")
            return
        lines = []
        for msg in entry.get("messages") or []:
            role = str(msg.get("role") or "user").upper()
            lines.append(f"{role}: {msg.get('content') or ''}")
        self._preview.setPlainText("\n\n".join(lines))

    def _import_selected(self) -> None:
        from team.session_share import import_shared_session

        entry = self._selected()
        if entry is None:
            return
        conv_id = import_shared_session(str(entry.get("id") or ""))
        if conv_id:
            self.imported_any = True
            QMessageBox.information(
                self,
                "Team Shared Chats",
                "Imported into your AI chat history as a “[Team]” conversation.",
            )
        else:
            QMessageBox.warning(self, "Team Shared Chats", "Could not import this chat.")

    def _remove_selected(self) -> None:
        from team.session_share import get_session_share_service

        entry = self._selected()
        if entry is None:
            return
        try:
            get_session_share_service().unshare(str(entry.get("id") or ""))
        except Exception:  # noqa: BLE001
            pass
        self.refresh()
