"""Markdown transcript rendering: prose labels and copyable code blocks."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont, QFontMetrics, QTextOption
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ui.agent.formatting import markdown_to_html, parse_markdown
from ui.common.icons import set_icon


class CodeBlock(QFrame):
    """Fenced code block with a language label and one-click copy."""

    def __init__(self, language: str, code: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.language = (language or "").strip().lower()
        self.code = code.rstrip("\n")
        self.setObjectName("codeBlock")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._copy_timer = QTimer(self)
        self._copy_timer.setSingleShot(True)
        self._copy_timer.timeout.connect(self._reset_copy_button)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QFrame()
        header.setObjectName("codeHeader")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(12, 5, 7, 5)
        header_layout.setSpacing(6)

        self.language_label = QLabel(self.language.upper() if self.language else "CODE")
        self.language_label.setObjectName("codeLang")
        header_layout.addWidget(self.language_label)
        header_layout.addStretch(1)

        self.copy_button = QPushButton("Copy")
        self.copy_button.setObjectName("codeCopyButton")
        set_icon(self.copy_button, "copy", "muted", 13)
        self.copy_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_button.setToolTip("Copy code to clipboard")
        self.copy_button.clicked.connect(self._copy_to_clipboard)
        header_layout.addWidget(self.copy_button)
        layout.addWidget(header)

        self.code_view = QPlainTextEdit()
        self.code_view.setObjectName("codeText")
        self.code_view.setReadOnly(True)
        self.code_view.setPlainText(self.code)
        self.code_view.setFrameShape(QFrame.Shape.NoFrame)
        self.code_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.code_view.setWordWrapMode(QTextOption.WrapMode.NoWrap)
        self.code_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.code_view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.code_view.setTabStopDistance(QFontMetrics(self._code_font()).horizontalAdvance(" ") * 4)
        self.code_view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.code_view.setCursor(Qt.CursorShape.ArrowCursor)

        line_count = max(2, min(18, len(self.code.splitlines()) or 1))
        line_height = QFontMetrics(self._code_font()).lineSpacing()
        self.code_view.setFixedHeight(line_count * line_height + 28)
        layout.addWidget(self.code_view)

    @staticmethod
    def _code_font() -> QFont:
        font = QFont("Cascadia Code", 10)
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setFixedPitch(True)
        return font

    # ── Actions ──────────────────────────────────────────────────────────
    def _copy_to_clipboard(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.code)
        self.copy_button.setText("Copied")
        set_icon(self.copy_button, "check", "success", 13)
        self._copy_timer.start(1400)

    def _reset_copy_button(self) -> None:
        self.copy_button.setText("Copy")
        set_icon(self.copy_button, "copy", "muted", 13)


class MarkdownContent(QWidget):
    """Renders parsed markdown blocks as a vertical stack of widgets."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setStyleSheet("background: transparent;")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(9)
        self._blocks = []

    def set_markdown(self, text: str) -> None:
        self._clear()
        self._blocks = parse_markdown(text)
        for block in self._blocks:
            if block.kind == "code":
                self._layout.addWidget(CodeBlock(block.language, block.content))
                continue
            html = markdown_to_html(block.content)
            if not html:
                continue
            label = QLabel()
            label.setObjectName("assistantText")
            label.setTextFormat(Qt.TextFormat.RichText)
            label.setText(html)
            label.setWordWrap(True)
            label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
                | Qt.TextInteractionFlag.LinksAccessibleByMouse
            )
            label.setOpenExternalLinks(True)
            label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            self._layout.addWidget(label)

    def block_count(self) -> int:
        return len(self._blocks)

    def _clear(self) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
            del item
        self._blocks = []
