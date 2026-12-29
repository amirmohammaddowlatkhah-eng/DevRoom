"""
Unified Inline AI System for DevRoom:
1. Automatic AI Ghost-Text Code Continuation (FIM prediction with Tab / Alt+Tab to accept)
2. VS Code Copilot-style Inline Chat & Edit Bar (Ctrl+I or floating selection badge) with Continue support
"""
from __future__ import annotations

import logging
import re
from typing import Optional

from PySide6.QtCore import QObject, QPoint, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QFont, QTextCursor
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ai.client import AIClientError, LlamaClient
from app.config import get_config
from ui.common.icons import set_icon, set_label_icon
from ui.widgets.editor import EditorWidget

logger = logging.getLogger(__name__)

_CODE_FENCE_RE = re.compile(r"```(?:python|py)?\n(.*?)```", re.DOTALL)
MAX_PREFIX_CHARS = 8_000
MAX_SUFFIX_CHARS = 2_000


def _clean_fim_completion(raw: str, prefix: str, suffix: str) -> str:
    """Strip markdown fences, trim echoed text, and reject redundant suggestions."""
    text = raw.strip("\r\n")
    if text.startswith("```python"):
        text = text[len("```python"):].lstrip("\r\n")
    elif text.startswith("```"):
        text = text[3:].lstrip("\r\n")
    if text.endswith("```"):
        text = text[:-3].rstrip("\r\n")

    if not text.strip():
        return ""

    last_line = prefix.rsplit("\n", 1)[-1] if prefix else ""
    stripped_last = last_line.rstrip()

    if stripped_last and text:
        # 1) Strip echoed tail of the current line:
        #    prefix "...pr" + completion "print"  -> "int"
        #    prefix "x = 1" + completion "x = 1 + 2" -> " + 2"
        max_k = min(len(stripped_last), len(text))
        for k in range(max_k, 0, -1):
            if stripped_last.endswith(text[:k]):
                text = text[k:]
                break

        if not text.strip():
            return ""

        # 2) Reject exact/partial repeats of text already on the current line
        #    (e.g. "print(obj['x'])" followed by "obj['x']").
        candidate = text.strip()
        if stripped_last.endswith(candidate):
            return ""
        if len(candidate) >= 3 and candidate in stripped_last:
            return ""

    if suffix and text:
        candidate = text.strip()
        # 3) Don't suggest code that already exists right after the cursor.
        if len(candidate) >= 3 and suffix.lstrip().startswith(candidate):
            return ""
        next_ch = suffix[0]
        if next_ch in (")", "]", "}", '"', "'") and text.endswith(next_ch):
            text = text[:-1]

    return text.rstrip("\r\n")


class _GhostSuggestionWorker(QThread):
    """Fetches real-time AI continuation at the cursor."""

    suggestion_ready = Signal(int, str)

    def __init__(self, client: LlamaClient, cursor_pos: int, prefix: str, suffix: str, parent=None) -> None:
        super().__init__(parent)
        self._client = client
        self._cursor_pos = cursor_pos
        self._prefix = prefix
        self._suffix = suffix

    def run(self) -> None:
        system_msg = (
            "You are a fast Python Fill-In-The-Middle (FIM) code completion engine. "
            "Predict ONLY the exact code that should be inserted at <CURSOR>. "
            "Rules:\n"
            "1. Output ONLY the new characters to insert at <CURSOR>; never repeat, quote or re-emit any code that already appears before <CURSOR>.\n"
            "2. Do not duplicate closing brackets or identifiers that are already present after <CURSOR>.\n"
            "3. If the current statement/line is already complete, output NOTHING (empty response).\n"
            "4. No markdown fences (```), no explanations.\n"
            "5. Keep it concise (1 to 3 lines max) and match the surrounding indentation."
        )
        user_msg = f"{self._prefix}<CURSOR>{self._suffix}"
        try:
            resp = self._client.chat(
                [{"role": "system", "content": system_msg}, {"role": "user", "content": user_msg}],
                temperature=0.1,
                max_tokens=96,
                timeout=30,
            )
            raw = resp.get("choices", [{}])[0].get("message", {}).get("content", "")
            cleaned = _clean_fim_completion(raw, self._prefix, self._suffix)
            if cleaned.strip():
                self.suggestion_ready.emit(self._cursor_pos, cleaned)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Ghost-text suggestion failed: %s", exc)


class _InlineEditWorker(QThread):
    """Background worker that processes inline Ctrl+I AI edit/question requests."""

    finished_ok = Signal(str, str, bool)  # (code_or_empty, explanation_or_answer, was_truncated)
    failed = Signal(str)

    def __init__(
        self,
        client: LlamaClient,
        instruction: str,
        selected_code: str,
        surrounding_code: str,
        partial_so_far: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._instruction = instruction
        self._selected = selected_code
        self._surrounding = surrounding_code
        self._partial_so_far = partial_so_far

    def run(self) -> None:
        system = (
            "You are an inline AI coding assistant inside a Python IDE.\n"
            "If the user asks to modify, refactor, fix, or generate code, return the replacement "
            "Python code inside a single ```python ... ``` block preserving exact indentation.\n"
            "If the user asks a question about the selected code, answer concisely in plain text."
        )
        base_ctx = (
            f"Selected code:\n```python\n{self._selected}\n```\n\n"
            if self._selected.strip()
            else ""
        ) + f"File context:\n```python\n{self._surrounding[:6000]}\n```"

        if self._partial_so_far.strip():
            user = (
                f"Instruction: {self._instruction}\n\n"
                f"Your previous response stopped early. Here is what was generated so far:\n"
                f"```\n{self._partial_so_far}\n```\n\n"
                f"Continue cleanly from where it stopped without repeating earlier lines.\n\n{base_ctx}"
            )
        else:
            user = f"Instruction: {self._instruction}\n\n{base_ctx}"

        try:
            resp = self._client.chat(
                [{"role": "system", "content": system}, {"role": "user", "content": user}],
                temperature=0.15,
                max_tokens=1536,
            )
            choice = (resp.get("choices") or [{}])[0]
            finish_reason = (choice.get("finish_reason") or "").strip().lower()
            reply = (choice.get("message", {}).get("content") or "").strip()

            m = _CODE_FENCE_RE.search(reply)
            if m:
                code = m.group(1).strip("\r\n")
                prose = _CODE_FENCE_RE.sub("", reply).strip()
            else:
                # Handle unclosed ```python fence when output hits token limit
                unclosed = re.search(r"```(?:python|py)?[ \t]*\r?\n(.*)", reply, re.DOTALL)
                if unclosed:
                    code = unclosed.group(1).strip("\r\n")
                    prose = reply[:unclosed.start()].strip()
                else:
                    code = ""
                    prose = reply

            self.finished_ok.emit(code, prose, finish_reason == "length")
        except AIClientError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class _FloatingSelectionBadge(QPushButton):
    """Subtle floating '✨ Ask AI (Ctrl+I)' pill shown when text is selected."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__("Ask AI (Ctrl+I)", parent)
        set_icon(self, "sparkles", "accent", 13)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(
            "QPushButton {"
            "  background-color: #24273a;"
            "  color: #8aadf4;"
            "  border: 1px solid #494d64;"
            "  border-radius: 12px;"
            "  padding: 4px 10px;"
            "  font-size: 11px;"
            "  font-weight: bold;"
            "}"
            "QPushButton:hover {"
            "  background-color: #363a4f;"
            "  border-color: #8aadf4;"
            "}"
        )
        self.hide()


class _InlineAIPopup(QFrame):
    """VS Code-style inline prompt bar with diff preview, Continue, and Accept/Discard."""

    def __init__(self, editor: EditorWidget) -> None:
        super().__init__(editor.viewport())
        self._editor = editor
        self._client: Optional[LlamaClient] = None
        self._worker: Optional[_InlineEditWorker] = None
        self._sel_start = 0
        self._sel_end = 0
        self._sel_text = ""
        self._request_gen = 0
        self._proposed_code = ""
        self._last_prose = ""
        self._last_instruction = ""
        self._build_ui()
        self.hide()

    def _build_ui(self) -> None:
        self.setFixedWidth(540)
        self.setStyleSheet(
            "_InlineAIPopup {"
            "  background-color: #181926;"
            "  border: 1px solid #8aadf4;"
            "  border-radius: 10px;"
            "}"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        top_row = QHBoxLayout()
        top_row.setSpacing(6)

        badge_icon = QLabel()
        badge_icon.setStyleSheet("background: transparent;")
        set_label_icon(badge_icon, "sparkles", "purple", 15)
        top_row.addWidget(badge_icon)
        badge = QLabel("AI")
        badge.setStyleSheet("color: #c6a0f6; font-weight: bold; font-size: 12px; background: transparent;")
        top_row.addWidget(badge)

        self.prompt_input = QLineEdit()
        self.prompt_input.setPlaceholderText("Ask AI to edit selection or explain… (Enter to run, Esc to close)")
        self.prompt_input.setStyleSheet(
            "QLineEdit {"
            "  background-color: #24273a;"
            "  color: #cad3f5;"
            "  border: 1px solid #363a4f;"
            "  border-radius: 6px;"
            "  padding: 5px 8px;"
            "}"
            "QLineEdit:focus { border-color: #8aadf4; }"
        )
        self.prompt_input.returnPressed.connect(self._on_submit)
        top_row.addWidget(self.prompt_input, stretch=1)

        self.run_btn = QPushButton("Run")
        set_icon(self.run_btn, "play", "#181926", 13)
        self.run_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.run_btn.setStyleSheet(
            "QPushButton { background-color: #8aadf4; color: #181926; font-weight: bold; "
            "border-radius: 6px; padding: 5px 12px; }"
            "QPushButton:hover { background-color: #b7bdf8; }"
        )
        self.run_btn.clicked.connect(self._on_submit)
        top_row.addWidget(self.run_btn)

        close_btn = QPushButton("")
        set_icon(close_btn, "x", "muted", 13)
        close_btn.setFixedWidth(26)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #a5adcb; border: none; font-weight: bold; }"
            "QPushButton:hover { color: #ed8796; }"
        )
        close_btn.clicked.connect(self.close_popup)
        top_row.addWidget(close_btn)
        layout.addLayout(top_row)

        self.answer_label = QLabel("")
        self.answer_label.setWordWrap(True)
        self.answer_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.answer_label.setStyleSheet("color: #cad3f5; font-size: 12px; background: transparent;")
        self.answer_label.hide()
        layout.addWidget(self.answer_label)

        self.preview_box = QPlainTextEdit()
        self.preview_box.setReadOnly(True)
        self.preview_box.setFont(QFont("Cascadia Code", 10))
        self.preview_box.setMaximumHeight(170)
        self.preview_box.setStyleSheet(
            "QPlainTextEdit { background-color: #1e2030; color: #a6da95; "
            "border: 1px solid #363a4f; border-radius: 6px; padding: 6px; }"
        )
        self.preview_box.hide()
        layout.addWidget(self.preview_box)

        # Action row: Continue (when truncated) + Accept + Discard
        self.action_row = QWidget()
        self.action_row.setStyleSheet("background: transparent;")
        act_layout = QHBoxLayout(self.action_row)
        act_layout.setContentsMargins(0, 0, 0, 0)
        act_layout.setSpacing(6)

        self.trunc_hint = QLabel("Stopped early")
        self.trunc_hint.setStyleSheet("color: #f9e2af; font-size: 11px; background: transparent;")
        self.trunc_hint.hide()
        act_layout.addWidget(self.trunc_hint)

        self.continue_btn = QPushButton("Continue")
        set_icon(self.continue_btn, "play", "#181926", 13)
        self.continue_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.continue_btn.setStyleSheet(
            "QPushButton { background-color: #f9e2af; color: #181926; font-weight: bold; "
            "border-radius: 6px; padding: 4px 10px; }"
            "QPushButton:hover { background-color: #fab387; }"
        )
        self.continue_btn.clicked.connect(self._on_continue)
        self.continue_btn.hide()
        act_layout.addWidget(self.continue_btn)

        act_layout.addStretch()

        self.accept_btn = QPushButton("Accept Change")
        set_icon(self.accept_btn, "check", "#181926", 13)
        self.accept_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.accept_btn.setStyleSheet(
            "QPushButton { background-color: #a6da95; color: #181926; font-weight: bold; "
            "border-radius: 6px; padding: 4px 12px; }"
            "QPushButton:hover { background-color: #8bd5ca; }"
        )
        self.accept_btn.clicked.connect(self._on_accept)
        self.accept_btn.hide()
        act_layout.addWidget(self.accept_btn)

        discard_btn = QPushButton("Discard")
        set_icon(discard_btn, "trash", None, 13)
        discard_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        discard_btn.setStyleSheet(
            "QPushButton { background-color: #363a4f; color: #cad3f5; "
            "border-radius: 6px; padding: 4px 10px; }"
            "QPushButton:hover { background-color: #ed8796; color: #181926; }"
        )
        discard_btn.clicked.connect(self.close_popup)
        act_layout.addWidget(discard_btn)

        self.action_row.hide()
        layout.addWidget(self.action_row)

    def set_client(self, client: Optional[LlamaClient]) -> None:
        self._client = client

    def open_at_selection(self) -> None:
        self._retire_worker()
        cursor = self._editor.textCursor()
        self._sel_start = cursor.selectionStart()
        self._sel_end = cursor.selectionEnd()
        self._sel_text = self._editor.toPlainText()[self._sel_start:self._sel_end]
        self._proposed_code = ""
        self._last_prose = ""
        self._last_instruction = ""

        self.answer_label.hide()
        self.preview_box.hide()
        self.action_row.hide()
        self.trunc_hint.hide()
        self.continue_btn.hide()
        self.accept_btn.hide()
        self.prompt_input.clear()

        crect = self._editor.cursorRect()
        x = max(12, min(crect.left(), self._editor.viewport().width() - self.width() - 16))
        y = max(12, crect.top() - 56)
        if y + 60 > self._editor.viewport().height():
            y = max(12, self._editor.viewport().height() - 120)

        self.move(QPoint(x, y))
        self.adjustSize()
        self.show()
        self.raise_()
        self.prompt_input.setFocus()

    def _retire_worker(self) -> None:
        """Invalidate any in-flight request and detach its worker safely."""
        self._request_gen += 1
        worker = self._worker
        self._worker = None
        if worker is not None and worker.isRunning():
            _retire_thread(worker)

    def close_popup(self) -> None:
        self._retire_worker()
        self.hide()
        self._editor.setFocus()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close_popup()
            return
        super().keyPressEvent(event)

    def _on_submit(self) -> None:
        instruction = self.prompt_input.text().strip()
        if not instruction:
            return
        self._last_instruction = instruction
        self._proposed_code = ""
        self._last_prose = ""
        self._start_worker(partial_so_far="")

    def _on_continue(self) -> None:
        if not self._last_instruction:
            return
        partial = self._proposed_code or self._last_prose
        self._start_worker(partial_so_far=partial)

    def _start_worker(self, partial_so_far: str) -> None:
        if not self._client:
            self.answer_label.setText("Load an AI model first in AI → Settings → Models.")
            self.answer_label.show()
            self.adjustSize()
            return
        if self._worker is not None and self._worker.isRunning():
            return

        self.run_btn.setEnabled(False)
        self.continue_btn.setEnabled(False)
        self.answer_label.setText("Continuing…" if partial_so_far else "Thinking…")
        self.answer_label.show()
        self.adjustSize()

        full_text = self._editor.toPlainText()
        selected = full_text[self._sel_start:self._sel_end]
        self._request_gen += 1
        gen = self._request_gen

        worker = _InlineEditWorker(
            self._client,
            self._last_instruction,
            selected,
            full_text,
            partial_so_far=partial_so_far,
            parent=self,
        )
        self._worker = worker

        def _ok(code, prose, trunc, prev_code=self._proposed_code, prev_prose=self._last_prose):
            if gen != self._request_gen:
                return
            self._on_result(code, prose, trunc, prev_code, prev_prose)

        def _err(err):
            if gen != self._request_gen:
                return
            self._on_error(err)

        worker.finished_ok.connect(_ok)
        worker.failed.connect(_err)
        worker.start()

    def _on_result(
        self,
        code: str,
        prose: str,
        truncated: bool,
        prev_code: str,
        prev_prose: str,
    ) -> None:
        self.run_btn.setEnabled(True)
        self.continue_btn.setEnabled(True)

        merged_prose = f"{prev_prose}\n\n{prose}".strip() if (prev_prose and prose) else (prose or prev_prose)
        self._last_prose = merged_prose

        if merged_prose:
            self.answer_label.setText(merged_prose)
            self.answer_label.show()
        else:
            self.answer_label.hide()

        if prev_code and code:
            merged_code = f"{prev_code}\n{code}".strip()
        else:
            merged_code = code or prev_code

        if merged_code:
            self._proposed_code = merged_code
            self.preview_box.setPlainText(merged_code)
            self.preview_box.show()
            self.accept_btn.show()
        else:
            self.preview_box.hide()
            self.accept_btn.hide()

        if truncated:
            self.trunc_hint.show()
            self.continue_btn.show()
            self.action_row.show()
        else:
            self.trunc_hint.hide()
            self.continue_btn.hide()
            if merged_code:
                self.action_row.show()
            else:
                self.action_row.hide()

        self.adjustSize()

    def _on_error(self, err: str) -> None:
        self.run_btn.setEnabled(True)
        self.continue_btn.setEnabled(True)
        self.answer_label.setText(f"Error: {err}")
        self.answer_label.show()
        self.adjustSize()

    def _on_accept(self) -> None:
        if not self._proposed_code:
            return
        current_text = self._editor.toPlainText()
        if current_text[self._sel_start:self._sel_end] != self._sel_text:
            self.answer_label.setText(
                "The document changed since this edit was generated. Re-run the AI edit."
            )
            self.answer_label.show()
            self.adjustSize()
            return
        cursor = self._editor.textCursor()
        cursor.beginEditBlock()
        cursor.setPosition(self._sel_start)
        cursor.setPosition(self._sel_end, QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(self._proposed_code)
        cursor.endEditBlock()
        self._editor.setTextCursor(cursor)
        self.close_popup()


_ORPHANED_THREADS: list[QThread] = []


def _retire_thread(worker: QThread) -> None:
    """Keep a still-running QThread alive until it finishes (avoids Qt crash on tab close)."""
    worker.setParent(None)
    _ORPHANED_THREADS.append(worker)

    def _cleanup() -> None:
        try:
            _ORPHANED_THREADS.remove(worker)
        except ValueError:
            pass
        worker.deleteLater()

    worker.finished.connect(_cleanup)
    if worker.isFinished():
        _cleanup()


class InlineAssistant(QObject):
    """Combines AI Ghost-Text continuation with Ctrl+I inline edit bar."""

    def __init__(self, editor: EditorWidget, client: Optional[LlamaClient] = None) -> None:
        super().__init__(editor)
        self._editor = editor
        self._client = client
        self._ghost_worker: Optional[_GhostSuggestionWorker] = None
        self._ghost_pending = False
        self._shutting_down = False

        self._ghost_timer = QTimer(self)
        self._ghost_timer.setSingleShot(True)
        self._ghost_timer.setInterval(650)
        self._ghost_timer.timeout.connect(self._request_ghost_suggestion)
        self.apply_settings()

        self._badge = _FloatingSelectionBadge(editor.viewport())
        self._popup = _InlineAIPopup(editor)
        self._popup.set_client(client)

        self._badge.clicked.connect(self._open_popup)
        self._editor.inline_ai_requested.connect(self._open_popup)
        self._editor.selectionChanged.connect(self._on_selection_changed)
        self._editor.textChanged.connect(self._on_text_changed)

    def set_client(self, client: Optional[LlamaClient]) -> None:
        self._client = client
        self._popup.set_client(client)
        if client is None:
            self._ghost_timer.stop()
            self._ghost_pending = False
            self._editor.clear_ghost_text()

    def apply_settings(self) -> None:
        """Re-read the ghost-text delay from Settings and apply it live."""
        try:
            delay = int(get_config().get_int("inline_ghost_delay_ms", 650) or 650)
        except Exception:  # noqa: BLE001
            delay = 650
        self._ghost_timer.setInterval(max(150, min(5000, delay)))
        if not get_config().get_bool("inline_suggestions", True):
            self._ghost_timer.stop()
            self._ghost_pending = False
            self._editor.clear_ghost_text()

    def _on_text_changed(self) -> None:
        if self._shutting_down:
            return
        if not self._client or not get_config().get_bool("inline_suggestions", True):
            self._ghost_timer.stop()
            self._ghost_pending = False
            self._editor.clear_ghost_text()
            return
        if self._popup.isVisible() or self._editor.isReadOnly():
            return
        self._editor.clear_ghost_text()
        self._ghost_timer.start()

    def _request_ghost_suggestion(self) -> None:
        if self._shutting_down:
            return
        if not self._client or self._editor.isReadOnly() or self._popup.isVisible():
            return
        if self._ghost_worker and self._ghost_worker.isRunning():
            # A request from an older edit is still in flight; retry once it finishes
            # so the suggestion matches the latest text/cursor position.
            self._ghost_pending = True
            return

        text = self._editor.toPlainText()
        if len(text.strip()) < 3:
            return

        cursor = self._editor.textCursor()
        if cursor.hasSelection():
            return
        pos = cursor.position()

        prefix = text[max(0, pos - MAX_PREFIX_CHARS):pos]
        suffix = text[pos:pos + MAX_SUFFIX_CHARS]

        worker = _GhostSuggestionWorker(self._client, pos, prefix, suffix, parent=self)
        worker.suggestion_ready.connect(self._on_ghost_ready)
        worker.finished.connect(lambda w=worker: self._on_ghost_worker_finished(w))
        self._ghost_worker = worker
        worker.start()

    def _on_ghost_worker_finished(self, worker: _GhostSuggestionWorker) -> None:
        if self._ghost_worker is worker:
            self._ghost_worker = None
        worker.deleteLater()
        if self._shutting_down:
            return
        if self._ghost_pending:
            self._ghost_pending = False
            if self._client and not self._editor.isReadOnly() and not self._popup.isVisible():
                self._ghost_timer.start()

    def _on_ghost_ready(self, original_pos: int, suggestion: str) -> None:
        if self._shutting_down:
            return
        if self._editor.isReadOnly():
            return
        if self._editor.textCursor().position() != original_pos:
            return
        if suggestion:
            self._editor.show_ghost_text(suggestion)

    def shutdown(self) -> None:
        """Stop timers/workers cleanly before the editor widget is destroyed."""
        if self._shutting_down:
            return
        self._shutting_down = True
        self._ghost_pending = False
        self._ghost_timer.stop()

        for signal, slot in (
            (self._editor.inline_ai_requested, self._open_popup),
            (self._editor.selectionChanged, self._on_selection_changed),
            (self._editor.textChanged, self._on_text_changed),
        ):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

        for worker in (self._ghost_worker, getattr(self._popup, "_worker", None)):
            if worker is None:
                continue
            if worker is self._ghost_worker:
                self._ghost_worker = None
            try:
                worker.suggestion_ready.disconnect()
            except (RuntimeError, TypeError, AttributeError):
                pass
            try:
                worker.finished.disconnect()
            except (RuntimeError, TypeError):
                pass
            try:
                worker.finished_ok.disconnect()
                worker.failed.disconnect()
            except (RuntimeError, TypeError, AttributeError):
                pass
            if worker.isRunning():
                worker.requestInterruption()
                if not worker.wait(1500):
                    _retire_thread(worker)
                    continue
            worker.deleteLater()

    def _on_selection_changed(self) -> None:
        sel = self._editor.selected_text()
        if not sel.strip() or self._popup.isVisible():
            self._badge.hide()
            return

        crect = self._editor.cursorRect()
        x = max(8, min(crect.right() + 8, self._editor.viewport().width() - 140))
        y = max(6, crect.top() - 28)
        self._badge.move(QPoint(x, y))
        self._badge.show()
        self._badge.raise_()

    def _open_popup(self) -> None:
        self._badge.hide()
        self._editor.clear_ghost_text()
        self._popup.open_at_selection()
