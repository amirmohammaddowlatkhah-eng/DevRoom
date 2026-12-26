"""Global Command Palette (Ctrl+K) for DevRoom.

A VS Code-style quick launcher that searches, ranks and runs in one place:
- Application commands (every menu action + extra synonyms)
- Open editor tabs
- Team Voice controls & voice rooms (join/switch/leave, mute, camera, screen…)
- Local AI models (switch / unload) and recent projects
- Workspace files and Python symbols (classes / functions / methods)

Typing ``>`` limits the search to commands, ``@`` to symbols and ``:42`` jumps
to a line in the current editor.  Plain text searches everything with fuzzy,
recency-boosted ranking.  Project indexing happens on a background thread and
is bounded, so very large projects stay responsive.
"""
from __future__ import annotations

import heapq
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QKeyEvent,
    QPainter,
    QPen,
    QTextCharFormat,
    QTextLayout,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from core.project_index import (
    FileEntry,
    MatchResult,
    ProjectIndex,
    SymbolEntry,
    fuzzy_match,
    fuzzy_match_lower,
    scan_project,
)
from ui.common.file_icons import file_icon
from ui.common.icons import make_icon
from ui.theme_manager import active_touch_mode, is_light_theme

logger = logging.getLogger(__name__)

MAX_RECENT = 12

_DARK_COLORS = {
    "bg": "#1e2030",
    "surface": "#181926",
    "border": "#363a4f",
    "text": "#cad3f5",
    "muted": "#8b93b0",
    "selected": "#363a4f",
    "selected_text": "#f4dbd6",
    "hover": "#24273a",
    "accent": "#8aadf4",
    "badge": "#24273a",
    "shadow": "#000000",
}

_LIGHT_COLORS = {
    "bg": "#ffffff",
    "surface": "#eff1f5",
    "border": "#ccd0da",
    "text": "#1e293b",
    "muted": "#64748b",
    "selected": "#dbe7ff",
    "selected_text": "#0f172a",
    "hover": "#f1f5f9",
    "accent": "#1e66f5",
    "badge": "#eef2ff",
    "shadow": "#64748b",
}

_KIND_ORDER = {"command": 0, "tab": 1, "file": 2, "symbol": 3}


def _colors() -> dict[str, str]:
    """Command-palette colours derived from the active theme + accent override."""
    from ui.theme_manager import active_colors

    c = active_colors()
    return {
        "bg": c["base"],
        "surface": c["bg"],
        "border": c["border"],
        "text": c["text"],
        "muted": c["muted"],
        "selected": c["selection_bg"],
        "selected_text": c["selection_fg"],
        "hover": c["surface"],
        "accent": c["accent"],
        "badge": c["button"],
        "shadow": "#000000" if not is_light_theme() else c["dim"],
    }


# ── public data model ────────────────────────────────────────────────────────
@dataclass
class PaletteEntry:
    """One selectable command/result shown in the palette."""

    key: str
    title: str
    subtitle: str = ""
    category: str = ""
    kind: str = "command"  # "command" | "tab" | "file" | "symbol"
    icon: Optional[QIcon] = None
    shortcut: str = ""
    enabled: bool = True
    keywords: str = ""
    payload: Any = None
    on_run: Optional[Callable[[], None]] = None
    icon_name: str = ""
    icon_color: Optional[str] = None


@dataclass
class _Scored:
    entry: PaletteEntry
    score: int
    positions: tuple[int, ...] = ()
    icon: Optional[QIcon] = None


# ── scoring helpers ──────────────────────────────────────────────────────────
def _score_keywords(query: str, entry: PaletteEntry) -> Optional[tuple[int, tuple[int, ...]]]:
    """Score a single-token query against keywords / subtitle when title misses."""
    q = query.lower()
    best: Optional[tuple[int, tuple[int, ...]]] = None
    if entry.keywords:
        km = fuzzy_match(q, entry.keywords)
        if km is not None:
            best = (int(km.score * 0.72), ())
    if entry.subtitle:
        sm = fuzzy_match(q, entry.subtitle)
        if sm is not None:
            cand = (int(sm.score * 0.55), ())
            if best is None or cand[0] > best[0]:
                best = cand
    return best


def _score_command(query: str, entry: PaletteEntry) -> Optional[tuple[int, tuple[int, ...]]]:
    q = query.strip().lower()
    if not q:
        return 0, ()
    tokens = q.split()
    if len(tokens) == 1:
        m = fuzzy_match(q, entry.title)
        if m is not None:
            return m.score, m.positions
        return _score_keywords(q, entry)
    total = 0
    positions: set[int] = set()
    title_tokens = 0
    for tok in tokens:
        m = fuzzy_match(tok, entry.title)
        if m is not None:
            total += m.score
            positions.update(m.positions)
            title_tokens += 1
            continue
        kw = _score_keywords(tok, entry)
        if kw is None:
            return None
        total += kw[0]
    if title_tokens < len(tokens):
        total = int(total * 0.85)
    return total, tuple(sorted(positions))


def _score_file(query: str, entry: FileEntry) -> Optional[tuple[int, tuple[int, ...]]]:
    q = query.strip().lower()
    tokens = q.split()
    offset = len(entry.rel_path) - len(entry.name)
    if len(tokens) == 1:
        m = fuzzy_match_lower(q, entry.name_lower, entry.name)
        if m is not None:
            return int(m.score * 1.25) + 30, m.positions
        pm = fuzzy_match_lower(q, entry.path_lower, entry.rel_path)
        if pm is not None:
            pos = tuple(p - offset for p in pm.positions if p >= offset)
            return int(pm.score * 0.8), pos
        return None
    total = 0
    name_positions: set[int] = set()
    all_in_name = True
    for tok in tokens:
        m = fuzzy_match_lower(tok, entry.name_lower, entry.name)
        if m is not None:
            total += m.score
            name_positions.update(m.positions)
            continue
        all_in_name = False
        pm = fuzzy_match_lower(tok, entry.path_lower, entry.rel_path)
        if pm is None:
            return None
        total += int(pm.score * 0.8)
    total = int(total * 1.08)
    if not all_in_name:
        name_positions = {p for p in name_positions if p >= offset}
        name_positions = {p - offset for p in name_positions}
    return total, tuple(sorted(name_positions))


def _score_symbol(query: str, entry: SymbolEntry) -> Optional[tuple[int, tuple[int, ...]]]:
    q = query.strip().lower()
    tokens = q.split()
    if len(tokens) == 1:
        m = fuzzy_match_lower(q, entry.name_lower, entry.name)
        if m is not None:
            return int(m.score * 1.2) + 20, m.positions
        if entry.qual_lower and entry.qual_lower != entry.name_lower:
            qm = fuzzy_match_lower(q, entry.qual_lower, entry.qualname)
            if qm is not None:
                # Highlight the matching part inside the short symbol name.
                positions = tuple(p - (len(entry.qualname) - len(entry.name)) for p in qm.positions if p >= len(entry.qualname) - len(entry.name))
                return int(qm.score * 0.85), positions
        pm = fuzzy_match_lower(q, entry.path_lower, entry.rel_path)
        if pm is not None:
            return int(pm.score * 0.6), ()
        return None
    total = 0
    name_positions: set[int] = set()
    all_in_name = True
    for tok in tokens:
        m = fuzzy_match_lower(tok, entry.name_lower, entry.name)
        if m is not None:
            total += m.score
            name_positions.update(m.positions)
            continue
        all_in_name = False
        qm = fuzzy_match_lower(tok, entry.qual_lower, entry.qualname or entry.name) if entry.qual_lower else None
        if qm is not None:
            total += int(qm.score * 0.85)
            continue
        pm = fuzzy_match_lower(tok, entry.path_lower, entry.rel_path)
        if pm is None:
            return None
        total += int(pm.score * 0.6)
    if not all_in_name:
        name_positions = set()
    return int(total * 1.05), tuple(sorted(name_positions))


# ── background indexer ───────────────────────────────────────────────────────
class ProjectIndexWorker(QThread):
    """Scans a workspace for files + Python symbols without blocking the UI."""

    indexed = Signal(object)  # ProjectIndex

    def __init__(self, root: Path | str, parent=None) -> None:
        super().__init__(parent)
        self.root = Path(root).resolve()

    def run(self) -> None:  # noqa: D401
        try:
            index = scan_project(self.root, cancel=self.isInterruptionRequested)
        except Exception:  # noqa: BLE001
            logger.exception("Project index scan failed for %s", self.root)
            index = ProjectIndex(self.root)
            index.scanned = True
        if not self.isInterruptionRequested():
            self.indexed.emit(index)


# ── input widget ─────────────────────────────────────────────────────────────
class _PaletteInput(QLineEdit):
    """Search field that forwards navigation / accept / dismiss keys to the palette."""

    navigate = Signal(int)
    activate = Signal()
    dismiss = Signal()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        key = event.key()
        mods = event.modifiers()
        if key == Qt.Key.Key_Escape:
            self.dismiss.emit()
            event.accept()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.activate.emit()
            event.accept()
            return
        if key in (
            Qt.Key.Key_Down,
            Qt.Key.Key_Up,
            Qt.Key.Key_PageDown,
            Qt.Key.Key_PageUp,
        ):
            step = {
                Qt.Key.Key_Down: 1,
                Qt.Key.Key_Up: -1,
                Qt.Key.Key_PageDown: 8,
                Qt.Key.Key_PageUp: -8,
            }[key]
            self.navigate.emit(step)
            event.accept()
            return
        if key == Qt.Key.Key_Tab:
            self.navigate.emit(-1 if mods & Qt.KeyboardModifier.ShiftModifier else 1)
            event.accept()
            return
        if key == Qt.Key.Key_Backtab:
            self.navigate.emit(-1)
            event.accept()
            return
        super().keyPressEvent(event)


# ── result row delegate ──────────────────────────────────────────────────────
class _ResultDelegate(QStyledItemDelegate):
    """Paints an icon, highlighted fuzzy-matched title, subtitle and badge."""

    def __init__(self, palette: "CommandPalette") -> None:
        super().__init__(palette.list)
        self._palette = palette

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:  # noqa: N802
        return QSize(120, self._palette._row_height())

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index,
    ) -> None:
        pal = self._palette
        c = _colors()
        scored = pal._row_at(index.row())
        touch = active_touch_mode()

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = option.rect.adjusted(6, 2, -6, -2)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)

        if selected:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(c["selected"]))
            painter.drawRoundedRect(QRectF(rect), 8.0, 8.0)
            painter.setBrush(QColor(c["accent"]))
            strip = QRectF(rect.left() + 3, rect.top() + 8, 3, max(4, rect.height() - 16))
            painter.drawRoundedRect(strip, 1.5, 1.5)
        elif bool(option.state & QStyle.StateFlag.State_MouseOver):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(c["hover"]))
            painter.drawRoundedRect(QRectF(rect), 8.0, 8.0)

        if scored is None:
            font = QFont(option.font)
            painter.setFont(font)
            painter.setPen(QColor(c["muted"]))
            painter.drawText(
                QRectF(rect.adjusted(14, 0, -14, 0)),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                "No matching commands, files or symbols",
            )
            painter.restore()
            return

        entry = scored.entry
        enabled = entry.enabled
        text_color = QColor(c["selected_text"] if selected and enabled else c["text"])
        if not enabled:
            text_color = QColor(c["muted"])
        muted_color = QColor(c["muted"])
        accent_color = QColor(c["accent"])

        # Icon
        icon_size = 21 if touch else 18
        left = rect.left() + (15 if touch else 11)
        icon_rect = QRect(
            int(left),
            int(rect.center().y() - icon_size / 2),
            icon_size,
            icon_size,
        )
        icon = scored.icon if scored.icon is not None else pal._icon_for(entry, None)
        if icon is not None and not icon.isNull():
            if enabled:
                icon.paint(painter, icon_rect)
            else:
                pix = icon.pixmap(icon_size, icon_size, QIcon.Mode.Disabled)
                painter.drawPixmap(icon_rect, pix)

        text_x = icon_rect.right() + 11
        right_edge = rect.right() - (13 if touch else 11)
        base_pt = option.font.pointSizeF()
        if base_pt <= 0:
            base_pt = 10.0
        title_font = QFont(option.font)
        title_font.setPointSizeF(base_pt * (1.22 if touch else 1.08))
        title_font.setWeight(
            QFont.Weight.DemiBold if selected and enabled else QFont.Weight.Medium
        )
        sub_font = QFont(option.font)
        sub_font.setPointSizeF(base_pt * (0.98 if touch else 0.88))
        fm_title = QFontMetrics(title_font)
        fm_sub = QFontMetrics(sub_font)

        # Right badge: keyboard shortcut (boxed) or category (plain muted text).
        badge_text = entry.shortcut or entry.category
        badge_w = 0
        if badge_text:
            badge_fm = QFontMetrics(sub_font)
            tw = badge_fm.horizontalAdvance(badge_text)
            if entry.shortcut:
                badge_h = 23 if touch else 19
                badge_w = tw + 16
                badge_rect = QRectF(
                    right_edge - badge_w,
                    rect.center().y() - badge_h / 2,
                    badge_w,
                    badge_h,
                )
                painter.setPen(QPen(QColor(c["border"]), 1))
                painter.setBrush(QColor(c["badge"]))
                painter.drawRoundedRect(badge_rect, 5.0, 5.0)
                painter.setFont(sub_font)
                painter.setPen(muted_color)
                painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, badge_text)
            else:
                max_w = 105
                shown = badge_text if tw <= max_w else fm_sub.elidedText(
                    badge_text, Qt.TextElideMode.ElideRight, max_w
                )
                badge_w = min(tw, max_w)
                painter.setFont(sub_font)
                painter.setPen(muted_color)
                painter.drawText(
                    QRectF(right_edge - badge_w, rect.top(), badge_w, rect.height()),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    shown,
                )
            badge_w += 12

        avail_w = max(40, int(right_edge - badge_w - text_x))
        title_elided = fm_title.elidedText(entry.title, Qt.TextElideMode.ElideRight, avail_w)
        subtitle_text = entry.subtitle or ""
        subtitle_elided = (
            fm_sub.elidedText(subtitle_text, Qt.TextElideMode.ElideRight, avail_w)
            if subtitle_text
            else ""
        )
        has_sub = bool(subtitle_elided)
        gap = 1
        total_h = fm_title.height() + (gap + fm_sub.height() if has_sub else 0)
        top_y = rect.top() + max(2, (rect.height() - total_h) // 2)

        # Title with highlighted match characters.
        layout = QTextLayout(title_elided, title_font)
        formats = []
        if scored.positions and title_elided == entry.title:
            wanted = set(scored.positions)
            ranges: list[tuple[int, int]] = []
            start: Optional[int] = None
            for i in range(len(entry.title)):
                if i in wanted:
                    if start is None:
                        start = i
                elif start is not None:
                    ranges.append((start, i - start))
                    start = None
            if start is not None:
                ranges.append((start, len(entry.title) - start))
            for start_i, length in ranges:
                fmt = QTextLayout.FormatRange()
                fmt.start = start_i
                fmt.length = length
                cf = QTextCharFormat()
                cf.setForeground(accent_color if enabled else muted_color)
                cf.setFontWeight(QFont.Weight.Bold)
                fmt.format = cf
                formats.append(fmt)
        layout.setFormats(formats)
        layout.beginLayout()
        line = layout.createLine()
        if line.isValid():
            line.setLineWidth(float(avail_w))
            line.setPosition(QPointF(0.0, 0.0))
        layout.endLayout()
        painter.setPen(text_color)
        layout.draw(painter, QPointF(text_x, top_y))

        if has_sub:
            painter.setFont(sub_font)
            painter.setPen(muted_color)
            sub_y = top_y + fm_title.height() + gap
            painter.drawText(
                QRectF(text_x, sub_y, avail_w, fm_sub.height()),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                subtitle_elided,
            )
        painter.restore()


# ── palette dialog ───────────────────────────────────────────────────────────
class CommandPalette(QDialog):
    """Frameless popup command palette with live fuzzy search."""

    entry_triggered = Signal(object)  # PaletteEntry (emitted after the popup closes)

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        commands_provider: Optional[Callable[[], list[PaletteEntry]]] = None,
        files_provider: Optional[Callable[[], list[FileEntry]]] = None,
        symbols_provider: Optional[Callable[[], list[SymbolEntry]]] = None,
        root_provider: Optional[Callable[[], Optional[Path]]] = None,
        open_file: Optional[Callable[[str], None]] = None,
        open_symbol: Optional[Callable[[SymbolEntry], None]] = None,
        line_jump: Optional[Callable[[int], None]] = None,
        recent_provider: Optional[Callable[[], list[str]]] = None,
        record_usage: Optional[Callable[[str], None]] = None,
        max_results: int = 80,
        max_file_results: int = 24,
        max_symbol_results: int = 14,
        result_debounce_ms: int = 35,
    ) -> None:
        flags = Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint
        super().__init__(parent, flags)
        self.setObjectName("commandPalette")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowTitle("Command Palette")

        self._commands_provider = commands_provider or (lambda: [])
        self._files_provider = files_provider or (lambda: [])
        self._symbols_provider = symbols_provider or (lambda: [])
        self._root_provider = root_provider or (lambda: None)
        self._open_file = open_file
        self._open_symbol = open_symbol
        self._line_jump = line_jump
        self._recent_provider = recent_provider
        self._record_usage = record_usage

        self._max_results = max(1, int(max_results))
        self._max_file_results = max(1, int(max_file_results))
        self._max_symbol_results = max(1, int(max_symbol_results))

        self._commands: list[PaletteEntry] = []
        self._recent: list[str] = []
        self._results: list[Optional[_Scored]] = []
        self._enabled_count = 0
        self._mode = "all"

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(max(0, int(result_debounce_ms)))
        self._debounce.timeout.connect(self._rebuild_results)

        self._build_ui()

    # ── UI construction ──────────────────────────────────────────────────
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 20)
        outer.setSpacing(0)

        self.frame = QFrame(self)
        self.frame.setObjectName("cpFrame")
        outer.addWidget(self.frame)

        try:
            platform = QApplication.platformName()
        except Exception:  # noqa: BLE001
            platform = ""
        if platform != "offscreen":
            shadow = QGraphicsDropShadowEffect(self.frame)
            shadow.setBlurRadius(38)
            shadow.setOffset(0, 10)
            shadow.setColor(QColor(0, 0, 0, 70 if is_light_theme() else 150))
            self.frame.setGraphicsEffect(shadow)

        lay = QVBoxLayout(self.frame)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.input = _PaletteInput(self.frame)
        self.input.setObjectName("cpInput")
        self.input.setPlaceholderText(
            "Search commands, files & symbols…   > commands   @ symbols   : line"
        )
        self.input.setClearButtonEnabled(True)
        self.input.setAccessibleName("Command palette search")
        try:
            self.input.addAction(
                make_icon("search", "muted", 16),
                QLineEdit.ActionPosition.LeadingPosition,
            )
        except Exception:  # noqa: BLE001
            pass
        lay.addWidget(self.input)

        self.list = QListWidget(self.frame)
        self.list.setObjectName("cpList")
        self.list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list.setMouseTracking(True)
        self.list.setUniformItemSizes(True)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self._delegate = _ResultDelegate(self)
        self.list.setItemDelegate(self._delegate)
        lay.addWidget(self.list)

        footer = QHBoxLayout()
        footer.setContentsMargins(14, 0, 14, 6)
        footer.setSpacing(8)
        self.hint_label = QLabel(
            "↑↓ Navigate   ↵ Run   Tab Next   Esc Close", self.frame
        )
        self.hint_label.setObjectName("cpHint")
        self.count_label = QLabel("", self.frame)
        self.count_label.setObjectName("cpCount")
        self.count_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        footer.addWidget(self.hint_label, 1)
        footer.addWidget(self.count_label)
        lay.addLayout(footer)

        self.input.textChanged.connect(self._on_text_changed)
        self.input.navigate.connect(self.move_selection)
        self.input.activate.connect(self.activate_current)
        self.input.dismiss.connect(self.dismiss)
        self.list.currentRowChanged.connect(self._on_current_row_changed)
        self.list.itemClicked.connect(self._on_item_clicked)

    def _apply_style(self) -> None:
        c = _colors()
        touch = active_touch_mode()
        radius = 14 if touch else 12
        input_h = 54 if touch else 46
        qss = f"""
            QDialog#commandPalette {{ background: transparent; }}
            QFrame#cpFrame {{
                background-color: {c['bg']};
                border: 1px solid {c['border']};
                border-radius: {radius}px;
            }}
            QLineEdit#cpInput {{
                background-color: {c['surface']};
                color: {c['text']};
                border: none;
                border-bottom: 1px solid {c['border']};
                border-top-left-radius: {radius}px;
                border-top-right-radius: {radius}px;
                border-bottom-left-radius: 0px;
                border-bottom-right-radius: 0px;
                padding: 0px 10px;
                font-size: {'17px' if touch else '15px'};
            }}
            QLineEdit#cpInput:focus {{ border-bottom: 1px solid {c['accent']}; }}
            QListWidget#cpList {{
                background: transparent;
                border: none;
                outline: none;
                padding: 0px;
            }}
            QLabel#cpHint, QLabel#cpCount {{
                background: transparent;
                color: {c['muted']};
                font-size: {'12px' if touch else '11px'};
                padding: 0px;
            }}
        """
        self.setStyleSheet(qss)
        self.input.setFixedHeight(input_h)

    # ── chrome metrics / geometry ────────────────────────────────────────
    def _row_height(self) -> int:
        return 58 if active_touch_mode() else 46

    def _update_geometry(self) -> None:
        touch = active_touch_mode()
        input_h = 54 if touch else 46
        footer_h = 38 if touch else 30
        rows_max = 6 if touch else 8
        row_h = self._row_height()
        rows = min(max(len(self._results), 3), rows_max)
        list_h = rows * row_h + 8
        parent = self.parentWidget()
        win_w = 1280
        if parent is not None:
            w = parent.window().width()
            if w > 0:
                win_w = w
        frame_w = min(780 if not touch else 860, max(360, int(win_w * 0.54)))
        if parent is not None:
            frame_w = min(frame_w, max(260, parent.window().width() - 36))
        total_w = int(frame_w + 36)
        total_h = int(36 + input_h + list_h + footer_h)
        self.list.setFixedHeight(list_h)
        self.setFixedSize(total_w, total_h)

    def _position_window(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        window = parent.window()
        geo = window.frameGeometry()
        if geo.width() <= 0:
            return
        x = geo.x() + (geo.width() - self.width()) // 2
        y = geo.y() + (96 if active_touch_mode() else 82) - 16
        try:
            screen = QApplication.screenAt(geo.center()) or QApplication.primaryScreen()
            if screen is not None:
                avail = screen.availableGeometry()
                x = max(avail.left() + 8, min(x, avail.right() - self.width() - 8))
                y = max(avail.top() + 8, min(y, avail.bottom() - self.height() - 8))
        except Exception:  # noqa: BLE001
            pass
        self.move(int(x), int(y))

    # ── open / close lifecycle ───────────────────────────────────────────
    def open_palette(self, prefix: str = "") -> None:
        """Refresh command sources, show the palette near the top and focus it."""
        self._apply_style()
        try:
            self._commands = list(self._commands_provider() or [])
        except Exception:  # noqa: BLE001
            logger.exception("Command palette command provider failed")
            self._commands = []
        self._recent = self._read_recent()
        self._debounce.stop()
        self.input.blockSignals(True)
        self.input.setText(prefix or "")
        self.input.setCursorPosition(len(prefix or ""))
        self.input.blockSignals(False)
        self._rebuild_results()
        self._position_window()
        self.show()
        self.raise_()
        self.activateWindow()
        self.input.setFocus(Qt.FocusReason.PopupFocusReason)

    def dismiss(self) -> None:
        self._debounce.stop()
        self.hide()

    def _read_recent(self) -> list[str]:
        try:
            raw = self._recent_provider() if self._recent_provider is not None else []
        except Exception:  # noqa: BLE001
            logger.debug("Command palette recent provider failed", exc_info=True)
            raw = []
        out: list[str] = []
        for item in raw or []:
            key = str(item)
            if key and key not in out:
                out.append(key)
            if len(out) >= MAX_RECENT:
                break
        return out

    def _record_local_use(self, key: str) -> None:
        if key in self._recent:
            self._recent.remove(key)
        self._recent.insert(0, key)
        del self._recent[MAX_RECENT:]

    # ── query parsing / result refresh ───────────────────────────────────
    @staticmethod
    def _parse_query(raw: str) -> tuple[str, str]:
        q = (raw or "").strip()
        if q.startswith(">"):
            return "commands", q[1:].strip()
        if q.startswith("@"):
            return "symbols", q[1:].strip()
        if q.startswith(":"):
            return "line", q[1:].strip()
        return "all", q

    def _on_text_changed(self, _text: str) -> None:
        self._debounce.start()

    def set_query(self, text: str) -> None:
        """Set the query and rebuild results immediately (used by tests too)."""
        self._debounce.stop()
        self.input.blockSignals(True)
        self.input.setText(text)
        self.input.setCursorPosition(len(text))
        self.input.blockSignals(False)
        self._rebuild_results()

    def notify_sources_changed(self) -> None:
        """Rebuild results when files/symbols/commands changed while open."""
        if not self.isVisible():
            return
        current_key: Optional[str] = None
        row = self.list.currentRow()
        if 0 <= row < len(self._results) and self._results[row] is not None:
            current_key = self._results[row].entry.key
        self._debounce.stop()
        self._rebuild_results()
        if current_key:
            for i, sc in enumerate(self._results):
                if sc is not None and sc.entry.key == current_key:
                    self.list.setCurrentRow(i)
                    break

    @staticmethod
    def _safe_call(fn: Callable, default):
        try:
            return fn()
        except Exception:  # noqa: BLE001
            logger.debug("Command palette provider failed", exc_info=True)
            return default

    def _icon_for(self, entry: PaletteEntry, root: Optional[Path]) -> Optional[QIcon]:
        if entry.icon is not None:
            return entry.icon
        size = 21 if active_touch_mode() else 18
        if entry.icon_name:
            return make_icon(entry.icon_name, entry.icon_color, size)
        defaults = {
            "command": ("cmd", "accent"),
            "tab": ("files", "accent"),
            "file": ("file-search", None),
            "symbol": ("function", "accent"),
        }
        name, color = defaults.get(entry.kind, ("cmd", "accent"))
        return make_icon(name, color, size)

    def _file_scored(
        self,
        f: FileEntry,
        root: Optional[Path],
        *,
        score: int = 0,
        positions: tuple[int, ...] = (),
    ) -> _Scored:
        subtitle = f.rel_path.rsplit("/", 1)[0] if "/" in f.rel_path else "project root"
        entry = PaletteEntry(
            key=f"file:{f.rel_path}",
            title=f.name,
            subtitle=subtitle,
            category="Files",
            kind="file",
            payload=f.rel_path,
            on_run=lambda rel=f.rel_path: self._run_open_file(rel),
        )
        icon: Optional[QIcon] = None
        if root is not None:
            try:
                icon = file_icon(
                    Path(root) / f.rel_path,
                    21 if active_touch_mode() else 18,
                )
            except Exception:  # noqa: BLE001
                icon = None
        if icon is None or icon.isNull():
            icon = self._icon_for(entry, root)
        return _Scored(entry, int(score), positions, icon)

    def _symbol_scored(
        self,
        sym: SymbolEntry,
        root: Optional[Path],
        *,
        score: int = 0,
        positions: tuple[int, ...] = (),
    ) -> _Scored:
        is_class = sym.kind == "class"
        icon = make_icon(
            "box" if is_class else "function",
            "purple" if is_class else "accent",
            21 if active_touch_mode() else 18,
        )
        label = {"class": "class", "function": "def", "method": "method"}.get(
            sym.kind, sym.kind
        )
        entry = PaletteEntry(
            key=f"sym:{sym.rel_path}:{sym.line}:{sym.name}",
            title=sym.name,
            subtitle=f"{label} · {sym.rel_path}:{sym.line}",
            category="Symbols",
            kind="symbol",
            icon=icon,
            keywords=f"{sym.qualname or sym.name} {sym.rel_path} {sym.kind}",
            payload=sym,
            on_run=lambda item=sym: self._run_open_symbol(item),
        )
        return _Scored(entry, int(score), positions, icon)

    def _rebuild_results(self) -> None:
        self._debounce.stop()
        mode, query = self._parse_query(self.input.text())
        self._mode = mode
        root = (
            self._safe_call(self._root_provider, None)
            if mode in ("all", "files", "symbols")
            else None
        )
        recent_order = {key: i for i, key in enumerate(self._recent)}
        scored: list[_Scored] = []

        if mode == "line":
            if query.isdigit() and int(query) > 0:
                line_no = int(query)
                entry = PaletteEntry(
                    key=f"line:{line_no}",
                    title=f"Go to Line {line_no}",
                    subtitle="Jump to a line in the current editor",
                    category="Editor",
                    kind="command",
                    icon_name="hash",
                    icon_color="accent",
                    keywords="line goto jump",
                    payload=line_no,
                    on_run=lambda n=line_no: self._run_line_jump(n),
                )
                scored.append(
                    _Scored(entry, 1000, (), self._icon_for(entry, root))
                )
            else:
                entry = PaletteEntry(
                    key="line:hint",
                    title="Go to line…",
                    subtitle="Type a line number after ':' (for example :42)",
                    category="Editor",
                    kind="command",
                    enabled=False,
                    icon_name="hash",
                    icon_color="muted",
                )
                scored.append(_Scored(entry, 0, (), self._icon_for(entry, root)))
            self._set_results(scored)
            return

        if query:
            # Commands / tabs / voice / models / projects
            if mode in ("all", "commands"):
                for entry in self._commands:
                    res = _score_command(query, entry)
                    if res is None:
                        continue
                    score, positions = res
                    rec = recent_order.get(entry.key)
                    if rec is not None:
                        score += 120 - min(rec, MAX_RECENT) * 8
                    if not entry.enabled:
                        score -= 60
                    scored.append(
                        _Scored(
                            entry,
                            int(score),
                            positions,
                            self._icon_for(entry, root),
                        )
                    )

            # Workspace files
            if mode in ("all", "files"):
                files = self._safe_call(self._files_provider, []) or []
                if files:
                    limit = (
                        self._max_file_results
                        if mode == "files"
                        else min(self._max_file_results, 22)
                    )
                    cand: list[tuple[int, tuple[int, ...], FileEntry]] = []
                    for f in files:
                        res = _score_file(query, f)
                        if res is None:
                            continue
                        score, positions = res
                        rec = recent_order.get(f"file:{f.rel_path}")
                        if rec is not None:
                            score += 110 - min(rec, MAX_RECENT) * 8
                        cand.append((score, positions, f))
                    for score, positions, f in heapq.nlargest(
                        limit, cand, key=lambda item: (item[0], -len(item[2].rel_path))
                    ):
                        scored.append(
                            self._file_scored(f, root, score=score, positions=positions)
                        )

            # Python symbols
            if mode in ("all", "symbols"):
                symbols = self._safe_call(self._symbols_provider, []) or []
                if symbols:
                    cand_s: list[tuple[int, tuple[int, ...], SymbolEntry]] = []
                    for sym in symbols:
                        res = _score_symbol(query, sym)
                        if res is None:
                            continue
                        score, positions = res
                        rec = recent_order.get(
                            f"sym:{sym.rel_path}:{sym.line}:{sym.name}"
                        )
                        if rec is not None:
                            score += 100 - min(rec, MAX_RECENT) * 8
                        cand_s.append((score, positions, sym))
                    for score, positions, sym in heapq.nlargest(
                        self._max_symbol_results, cand_s, key=lambda item: item[0]
                    ):
                        scored.append(
                            self._symbol_scored(
                                sym, root, score=score, positions=positions
                            )
                        )

            scored.sort(
                key=lambda s: (
                    -s.score,
                    0 if s.entry.enabled else 1,
                    _KIND_ORDER.get(s.entry.kind, 5),
                    s.entry.title.lower(),
                )
            )
            scored = scored[: self._max_results]
        else:
            # Empty query: recent commands first, then commands/tabs, then some files.
            if mode in ("all", "commands"):
                commands = self._commands

                def _empty_key(pair: tuple[int, PaletteEntry]):
                    idx, e = pair
                    rec = recent_order.get(e.key)
                    return (
                        0 if rec is not None else 1,
                        rec if rec is not None else 0,
                        0 if e.enabled else 1,
                        _KIND_ORDER.get(e.kind, 5),
                        idx,
                    )

                ordered = sorted(enumerate(commands), key=_empty_key)
                cap = self._max_results
                if mode == "all":
                    cap = max(1, self._max_results - 12)
                for _idx, entry in ordered[:cap]:
                    scored.append(
                        _Scored(entry, 0, (), self._icon_for(entry, root))
                    )
            if mode in ("all", "files"):
                files = self._safe_call(self._files_provider, []) or []
                limit = self._max_file_results if mode == "files" else 12
                for f in files[:limit]:
                    scored.append(self._file_scored(f, root))
            elif mode == "symbols":
                symbols = self._safe_call(self._symbols_provider, []) or []
                for sym in symbols[: min(20, self._max_results)]:
                    scored.append(self._symbol_scored(sym, root))

        self._set_results(scored)

    def _run_line_jump(self, line_no: int) -> None:
        if self._line_jump is not None:
            self._line_jump(int(line_no))

    def _run_open_file(self, rel_path: str) -> None:
        if self._open_file is not None:
            self._open_file(rel_path)

    def _run_open_symbol(self, sym: SymbolEntry) -> None:
        if self._open_symbol is not None:
            self._open_symbol(sym)

    # ── result list management ───────────────────────────────────────────
    def _set_results(self, scored: list[_Scored]) -> None:
        self._results = []
        self.list.clear()
        self._enabled_count = 0
        if not scored:
            self._results = [None]
            item = QListWidgetItem()
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            item.setSizeHint(QSize(10, self._row_height()))
            self.list.addItem(item)
            self.list.setCurrentRow(-1)
            self.count_label.setText("0 results")
            self._update_geometry()
            return
        for sc in scored:
            if sc.icon is None:
                sc.icon = self._icon_for(sc.entry, None)
            self._results.append(sc)
            if sc.entry.enabled:
                self._enabled_count += 1
            item = QListWidgetItem()
            item.setSizeHint(QSize(10, self._row_height()))
            self.list.addItem(item)
        first = next(
            (
                i
                for i, sc in enumerate(self._results)
                if sc is not None and sc.entry.enabled
            ),
            None,
        )
        if first is not None:
            self.list.setCurrentRow(first)
            self.list.scrollToItem(self.list.item(first))
        else:
            self.list.setCurrentRow(-1)
            self.count_label.setText(f"0 / {len(self._results)}")
        self._update_geometry()

    def _on_current_row_changed(self, row: int) -> None:
        if not self._results or self._results[0] is None and len(self._results) == 1:
            self.count_label.setText("0 results")
            return
        total = len(self._results)
        if row < 0:
            self.count_label.setText(f"0 / {total}")
        else:
            self.count_label.setText(f"{row + 1} / {total}")

    def _row_at(self, row: int) -> Optional[_Scored]:
        if 0 <= row < len(self._results):
            return self._results[row]
        return None

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        self._activate_row(self.list.row(item))

    # ── keyboard / mouse activation ──────────────────────────────────────
    def move_selection(self, delta: int) -> None:
        n = len(self._results)
        if n <= 0 or delta == 0:
            return
        step = 1 if delta > 0 else -1
        idx = self.list.currentRow()
        if idx < 0 or idx >= n:
            idx = 0 if step > 0 else n - 1
            remaining = 1
        else:
            remaining = abs(int(delta))
        guard = 0
        for _ in range(max(1, remaining)):
            for _ in range(n + 1):
                idx = (idx + step) % n
                guard += 1
                sc = self._results[idx]
                if sc is not None and sc.entry.enabled:
                    break
                if guard > 2 * n:
                    return
        sc = self._results[idx]
        if sc is not None and sc.entry.enabled:
            self.list.setCurrentRow(idx)
            self.list.scrollToItem(self.list.item(idx))

    def current_entry(self) -> Optional[PaletteEntry]:
        row = self.list.currentRow()
        sc = self._row_at(row)
        return sc.entry if sc is not None else None

    def results(self) -> list[PaletteEntry]:
        """All currently displayed entries (excluding the empty placeholder)."""
        return [sc.entry for sc in self._results if sc is not None]

    def activate_current(self) -> bool:
        row = self.list.currentRow()
        if not (0 <= row < len(self._results)) or self._results[row] is None:
            for i, sc in enumerate(self._results):
                if sc is not None and sc.entry.enabled:
                    return self._activate_row(i)
            return False
        return self._activate_row(row)

    def _activate_row(self, row: int) -> bool:
        if not (0 <= row < len(self._results)):
            return False
        sc = self._results[row]
        if sc is None or not sc.entry.enabled:
            return False
        entry = sc.entry
        self._debounce.stop()
        key = entry.key
        self._record_local_use(key)
        if self._record_usage is not None:
            try:
                self._record_usage(key)
            except Exception:  # noqa: BLE001
                logger.debug("Command palette usage recorder failed", exc_info=True)
        self.hide()
        # Emit after the popup is fully hidden so triggered dialogs can open safely.
        QTimer.singleShot(0, lambda e=entry: self.entry_triggered.emit(e))
        return True

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.dismiss()
            event.accept()
            return
        super().keyPressEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._debounce.stop()
        super().hideEvent(event)



