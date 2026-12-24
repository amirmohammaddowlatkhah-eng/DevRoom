"""Small painted primitives shared by Agent widgets."""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath
from PySide6.QtWidgets import QLabel, QSizePolicy, QWidget

from ui.common.icons import make_icon


class ElidedLabel(QLabel):
    """Single-line label that elides its text to the current width.

    ``QLabel`` does not support middle/right elision for plain text, which
    matters for long conversation titles and paths inside resizable panels.
    """

    def __init__(
        self,
        text: str = "",
        mode: Qt.TextElideMode = Qt.TextElideMode.ElideRight,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._full_text = text
        self._mode = mode
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(20)
        self.setText(text)

    def set_full_text(self, text: str) -> None:
        self._full_text = text or ""
        self._refresh()

    def full_text(self) -> str:
        return self._full_text

    def sizeHint(self) -> QSize:  # noqa: N802
        hint = super().sizeHint()
        return QSize(min(hint.width(), 240), hint.height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        hint = super().minimumSizeHint()
        return QSize(20, hint.height())

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._refresh()

    def _refresh(self) -> None:
        width = max(20, self.width())
        elided = self.fontMetrics().elidedText(self._full_text, self._mode, width)
        super().setText(elided)
        self.setToolTip(self._full_text if elided != self._full_text else "")


class StatusDot(QWidget):
    """A small status indicator with a soft halo."""

    def __init__(self, color: str = "#f5c27a", diameter: int = 8, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._diameter = diameter
        self._color = QColor(color)
        side = diameter + 4
        self.setFixedSize(side, side)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_color(self, color: str) -> None:
        candidate = QColor(color)
        if candidate.isValid() and candidate != self._color:
            self._color = candidate
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        center = QRectF(0, 0, self.width(), self.height()).center()
        radius = self._diameter / 2.0

        halo = QColor(self._color)
        halo.setAlpha(55)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(halo)
        painter.drawEllipse(center, radius + 2.6, radius + 2.6)

        painter.setBrush(self._color)
        painter.drawEllipse(center, radius, radius)
        painter.end()


class AgentAvatar(QWidget):
    """Gradient tile with the Agent spark glyph."""

    def __init__(self, size: int = 28, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        tile = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)

        gradient = QLinearGradient(tile.topLeft(), tile.bottomRight())
        gradient.setColorAt(0.0, QColor("#8ab4f8"))
        gradient.setColorAt(0.55, QColor("#a9a5ff"))
        gradient.setColorAt(1.0, QColor("#c6a0f6"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)
        radius = self._size * 0.32
        painter.drawRoundedRect(tile, radius, radius)

        glyph_size = max(12, int(round(self._size * 0.58)))
        pixmap = make_icon("sparkles", "#ffffff", glyph_size, 1.7).pixmap(glyph_size, glyph_size)
        x = (self._size - glyph_size) / 2.0
        y = (self._size - glyph_size) / 2.0
        painter.drawPixmap(int(round(x)), int(round(y)), pixmap)

        # Subtle top sheen.
        sheen = QPainterPath()
        sheen.addRoundedRect(tile.adjusted(1.0, 1.0, -1.0, -tile.height() * 0.45), radius, radius)
        painter.setBrush(QColor(255, 255, 255, 18))
        painter.drawPath(sheen)
        painter.end()
