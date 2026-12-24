"""
Team Voice & Video Panel for DevRoom Team.

Qt front-end for :class:`team.media.service.MediaService`:
- Join / leave multiple lightweight voice rooms and create new rooms on the fly
- Microphone mute / unmute, Deafen, Push-to-talk (hold the Talk button or Space)
- Noise gate, hand raise, adaptive video quality selector
- Camera streaming and screen sharing with live local preview + remote tiles
- Per-member local playback volume and speaking / muted / host-muted indicators
- Non-blocking UI: all network events are marshalled onto the Qt main thread

All state is read from ``MediaService`` snapshots and the ``team.voice.*``
events published on the core EventBus.
"""
from __future__ import annotations

import time
from typing import Callable, Optional

from PySide6.QtCore import QByteArray, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from core.events import Event, get_bus
from team.manager import TeamManager, get_team_manager
from team.media.service import (
    DEFAULT_ROOM_ID,
    MediaService,
    MemberMediaState,
    RoomSummary,
    effective_video_config,
    get_media_service,
    normalize_room_id,
    room_display_name,
)
from team.media.video import VIDEO_STREAM_CAMERA, VIDEO_STREAM_SCREEN
from team.permissions import Action
from ui.common.icons import set_combo_icon, set_icon, set_label_icon

_PANEL_TOPICS = (
    "team.state_changed",
    "team.voice.updated",
    "team.voice.notice",
    "team.voice.frame",
    "team.voice.local_preview",
    "team.member.joined",
    "team.member.left",
    "team.member.color_changed",
    "team.member.role_changed",
    "team.member.muted",
    "team.member.watch_changed",
    "team.member.kicked",
    "team.member.banned",
)


def _set_btn_icon(btn, name: str, color: Optional[str] = None, size: int = 14) -> None:
    """Apply a themed icon only when it actually changed (avoids registry churn)."""
    sig = (name, color, size)
    if getattr(btn, "_voice_icon_sig", None) == sig:
        return
    btn._voice_icon_sig = sig  # type: ignore[attr-defined]
    set_icon(btn, name, color, size)


def _set_btn_kind(btn, kind: str) -> None:
    """Switch a button's objectName style (``primary`` / ``danger`` / ``""``)."""
    if getattr(btn, "_voice_kind_sig", None) == kind:
        return
    btn._voice_kind_sig = kind  # type: ignore[attr-defined]
    btn.setObjectName(kind)
    try:
        btn.style().unpolish(btn)
        btn.style().polish(btn)
    except Exception:  # noqa: BLE001
        pass


def _decode_jpeg(data: bytes) -> Optional[QPixmap]:
    if not data:
        return None
    image = QImage.fromData(QByteArray(data))
    if image.isNull():
        return None
    return QPixmap.fromImage(image)


class _VideoView(QLabel):
    """Aspect-correct image label with a friendly text placeholder."""

    def __init__(self, placeholder: str = "No video", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._source: Optional[QPixmap] = None
        self._placeholder = placeholder
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedHeight(124)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setStyleSheet(
            "background-color: #11131f; border-radius: 5px; "
            "color: #6e738d; font-size: 11px;"
        )
        self.setText(placeholder)

    def show_placeholder(self, text: Optional[str] = None) -> None:
        if text is not None:
            self._placeholder = text
        if self._source is None:
            if self.text() != self._placeholder:
                self.setText(self._placeholder)

    def set_image(self, pixmap: Optional[QPixmap]) -> None:
        if pixmap is None or pixmap.isNull():
            self._source = None
            self.setText(self._placeholder)
            return
        self._source = pixmap
        if self.text():
            self.setText("")
        self._rescale()

    def clear_image(self, placeholder: Optional[str] = None) -> None:
        if placeholder is not None:
            self._placeholder = placeholder
        if self._source is not None:
            self.set_image(None)
        else:
            self.show_placeholder()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._rescale()

    def _rescale(self) -> None:
        if self._source is None:
            return
        target_w = self.width() - 8
        target_h = self.height() - 8
        if target_w <= 0 or target_h <= 0:
            return
        scaled = self._source.scaled(
            QSize(target_w, target_h),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        super().setPixmap(scaled)


class _FullscreenShareDialog(QDialog):
    """Borderless full-screen viewer for one shared screen stream."""

    def __init__(
        self,
        member_id: str,
        display_name: str,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.member_id = member_id
        self.setWindowTitle(f"{display_name} — Screen share")
        self.setModal(False)
        self.setWindowFlag(Qt.WindowType.Window, True)
        self.setStyleSheet("background-color: #000000;")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.view = _VideoView("Waiting for screen share…")
        self.view.setMinimumSize(640, 360)
        self.view.setFixedHeight(16777215)
        self.view.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self.view.setStyleSheet(
            "background-color: #000000; color: #8b93b0; font-size: 14px; border: none;"
        )
        layout.addWidget(self.view, stretch=1)

        bar = QHBoxLayout()
        bar.setContentsMargins(12, 6, 12, 8)
        hint = QLabel("Esc or F11 to exit fullscreen")
        hint.setStyleSheet("color: #8b93b0; font-size: 11px; background: transparent;")
        bar.addWidget(hint, stretch=1)
        close_btn = QPushButton("Close")
        _set_btn_icon(close_btn, "x", "danger", 14)
        close_btn.clicked.connect(self.close)
        bar.addWidget(close_btn)
        layout.addLayout(bar)
        self._frame_sig: Optional[tuple] = None

    def set_frame(self, data: bytes, sig: Optional[tuple] = None) -> None:
        if sig is not None and sig == self._frame_sig:
            return
        pixmap = _decode_jpeg(data)
        if pixmap is None:
            return
        self._frame_sig = sig
        self.view.set_image(pixmap)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            event.accept()
            return
        if event.key() == Qt.Key.Key_F11:
            if self.isFullScreen():
                self.showNormal()
            else:
                self.showFullScreen()
            event.accept()
            return
        super().keyPressEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self.isFullScreen():
            self.showFullScreen()


class _ParticipantTile(QFrame):
    """One participant card: live video/placeholder, name, status and volume."""

    def __init__(
        self,
        member_id: str,
        on_volume: Callable[[str, float], None],
        parent: Optional[QWidget] = None,
        on_fullscreen: Optional[Callable[[str], None]] = None,
    ) -> None:
        super().__init__(parent)
        self.member_id = member_id
        self._on_volume = on_volume
        self._on_fullscreen = on_fullscreen
        self._style_sig: Optional[tuple] = None
        self._name_sig: Optional[tuple] = None
        self._meta_sig: Optional[tuple] = None
        self._volume_sig: Optional[int] = None
        self._frame_sig: Optional[tuple] = None
        self._syncing_volume = False

        self.setObjectName("voiceTile")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)

        self.view = _VideoView("No video")
        layout.addWidget(self.view)

        self.fullscreen_btn = QPushButton("Fullscreen")
        _set_btn_icon(self.fullscreen_btn, "fullscreen", "teal", 12)
        self.fullscreen_btn.setStyleSheet("padding: 2px 6px; font-size: 10px;")
        self.fullscreen_btn.setToolTip("View this shared screen in fullscreen (one click)")
        self.fullscreen_btn.clicked.connect(self._on_fullscreen_clicked)
        self.fullscreen_btn.hide()
        layout.addWidget(self.fullscreen_btn)

        self.name_lbl = QLabel("")
        self.name_lbl.setWordWrap(True)
        self.name_lbl.setStyleSheet(
            "font-weight: bold; font-size: 11px; color: #cad3f5; background: transparent;"
        )
        layout.addWidget(self.name_lbl)

        self.meta_lbl = QLabel("")
        self.meta_lbl.setWordWrap(True)
        self.meta_lbl.setStyleSheet(
            "font-size: 10px; color: #8b93b0; background: transparent;"
        )
        layout.addWidget(self.meta_lbl)

        self.volume_row = QWidget()
        self.volume_row.setStyleSheet("background: transparent;")
        vr = QHBoxLayout(self.volume_row)
        vr.setContentsMargins(0, 0, 0, 0)
        vr.setSpacing(4)
        vol_icon = QLabel()
        set_label_icon(vol_icon, "volume", "muted", 12)
        vr.addWidget(vol_icon)
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, 200)
        self.volume_slider.setValue(100)
        self.volume_slider.setToolTip("Local playback volume for this member")
        self.volume_slider.valueChanged.connect(self._on_slider_changed)
        vr.addWidget(self.volume_slider, stretch=1)
        self.volume_pct = QLabel("100%")
        self.volume_pct.setStyleSheet(
            "font-size: 10px; color: #8b93b0; background: transparent;"
        )
        self.volume_pct.setFixedWidth(34)
        vr.addWidget(self.volume_pct)
        layout.addWidget(self.volume_row)
        self.volume_row.hide()

    def _on_slider_changed(self, value: int) -> None:
        self.volume_pct.setText(f"{value}%")
        if self._syncing_volume:
            return
        self._on_volume(self.member_id, value / 100.0)

    def _on_fullscreen_clicked(self) -> None:
        if self._on_fullscreen is not None:
            self._on_fullscreen(self.member_id)

    def apply_state(
        self,
        state: MemberMediaState,
        *,
        display_name: str,
        color: str,
        is_local: bool,
        host_muted: bool,
        watch_allowed: bool = True,
    ) -> None:
        name = f"{display_name}{' (You)' if is_local else ''}"
        name_sig = (name, color)
        if name_sig != self._name_sig:
            self._name_sig = name_sig
            self.name_lbl.setText(name)
            text_color = color if color else "#cad3f5"
            self.name_lbl.setStyleSheet(
                f"font-weight: bold; font-size: 11px; color: {text_color}; "
                "background: transparent;"
            )

        tags: list[str] = []
        if host_muted:
            tags.append("Host muted")
        elif state.mic_muted:
            tags.append("Mic muted")
        elif state.speaking:
            tags.append("Speaking…")
        else:
            tags.append("Mic on")
        if state.deafened:
            tags.append("Deafened")
        if not watch_allowed and not is_local:
            tags.append("Watch blocked")
        elif state.video_source == VIDEO_STREAM_CAMERA:
            tags.append("Camera")
        elif state.video_source == VIDEO_STREAM_SCREEN:
            tags.append("Screen share")
        if state.hand_raised:
            tags.append("✋ Hand raised")
        meta = " · ".join(tags)
        show_fs = bool(
            state.video_source == VIDEO_STREAM_SCREEN and (is_local or watch_allowed)
        )
        if show_fs != getattr(self, "_fs_visible", False):
            self._fs_visible = show_fs
            self.fullscreen_btn.setVisible(show_fs)
        if meta != self._meta_sig:
            self._meta_sig = meta
            self.meta_lbl.setText(meta)
            meta_color = "#eed49f" if state.hand_raised else "#8b93b0"
            self.meta_lbl.setStyleSheet(
                f"font-size: 10px; color: {meta_color}; background: transparent;"
            )

        emphasis = bool(state.speaking and not state.mic_muted)
        style_sig = (emphasis, bool(state.hand_raised))
        if style_sig != self._style_sig:
            self._style_sig = style_sig
            if emphasis:
                border = "2px solid #a6da95"
                bg = "#1e2030"
            elif state.hand_raised:
                border = "2px solid #eed49f"
                bg = "#181926"
            else:
                border = "1px solid #363a4f"
                bg = "#181926"
            self.setStyleSheet(
                f"QFrame#voiceTile {{ background-color: {bg}; "
                f"border: {border}; border-radius: 6px; }}"
            )

        self.volume_row.setVisible(not is_local)
        if not is_local:
            value = max(0, min(200, int(round(state.volume * 100))))
            if value != self.volume_slider.value():
                self._syncing_volume = True
                try:
                    self.volume_slider.setValue(value)
                finally:
                    self._syncing_volume = False
                self.volume_pct.setText(f"{value}%")

    def set_frame(self, data: bytes, sig: Optional[tuple] = None) -> bool:
        if sig is not None and sig == self._frame_sig:
            return False
        pixmap = _decode_jpeg(data)
        if pixmap is None:
            return False
        self._frame_sig = sig
        self.view.set_image(pixmap)
        return True

    def clear_frame(self, placeholder: str = "No video") -> None:
        self._frame_sig = None
        self.view.clear_image(placeholder)

    def show_placeholder(self, text: str) -> None:
        self.view.show_placeholder(text)


class TeamVoicePanel(QWidget):
    """Voice rooms, microphone controls, camera & screen sharing panel."""

    _refresh_signal = Signal()
    _notice_signal = Signal(str)
    _frame_signal = Signal(object)
    _local_preview_signal = Signal(object)

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        manager: Optional[TeamManager] = None,
        service: Optional[MediaService] = None,
    ) -> None:
        super().__init__(parent)
        self._manager = manager or get_team_manager()
        self._service = service or get_media_service()
        self._detached = False
        self._updating = False
        self._tiles: dict[str, _ParticipantTile] = {}
        self._tile_order: list[str] = []
        self._grid_cols = 0
        self._rooms_sig: Optional[tuple] = None
        self._local_preview: dict = {}
        self._diag_text = ""
        self._button_labels: dict[int, tuple] = {}
        self._last_notice = ""
        self._fullscreen_dialog: Optional[_FullscreenShareDialog] = None
        self._fullscreen_member = ""

        self._build_ui()

        self._refresh_signal.connect(self.refresh, Qt.ConnectionType.QueuedConnection)
        self._notice_signal.connect(self._show_notice, Qt.ConnectionType.QueuedConnection)
        self._frame_signal.connect(self._on_remote_frame_ui, Qt.ConnectionType.QueuedConnection)
        self._local_preview_signal.connect(
            self._on_local_preview_ui, Qt.ConnectionType.QueuedConnection
        )

        bus = get_bus()
        for topic in _PANEL_TOPICS:
            bus.subscribe(topic, self._on_bus_event)

        self._diag_timer = QTimer(self)
        self._diag_timer.setInterval(1000)
        self._diag_timer.timeout.connect(self._refresh_diag)
        self._diag_timer.start()

        self.refresh()

    # ── UI construction ──────────────────────────────────────────────────
    def _build_ui(self) -> None:
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        header = QHBoxLayout()
        title_icon = QLabel()
        set_label_icon(title_icon, "phone", "teal", 17)
        header.addWidget(title_icon)
        title = QLabel("Team Voice & Video")
        title.setStyleSheet("font-weight: bold; font-size: 13px; color: #cad3f5;")
        header.addWidget(title)
        header.addStretch()
        self.conn_lbl = QLabel("")
        self.conn_lbl.setStyleSheet(
            "color: #8b93b0; font-size: 10px; font-weight: bold;"
        )
        header.addWidget(self.conn_lbl)
        layout.addLayout(header)

        self.status_lbl = QLabel("")
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet("color: #a5adcb; font-size: 11px;")
        layout.addWidget(self.status_lbl)

        # Room selection / join bar
        room_row = QHBoxLayout()
        room_row.setSpacing(5)
        self.room_combo = QComboBox()
        self.room_combo.setToolTip("Choose a voice room to join")
        room_row.addWidget(self.room_combo, stretch=1)

        self.new_room_btn = QPushButton("New")
        _set_btn_icon(self.new_room_btn, "plus", "accent", 13)
        self.new_room_btn.setToolTip("Create and join a new voice room")
        self.new_room_btn.clicked.connect(self._on_new_room)
        room_row.addWidget(self.new_room_btn)

        self.join_btn = QPushButton("Join")
        _set_btn_icon(self.join_btn, "phone", "success", 14)
        self.join_btn.setToolTip("Join the selected voice room (16 kHz low-latency audio)")
        self.join_btn.clicked.connect(self._on_join_leave)
        room_row.addWidget(self.join_btn)
        layout.addLayout(room_row)

        # Notice / error banner
        self.notice_lbl = QLabel("")
        self.notice_lbl.setWordWrap(True)
        self.notice_lbl.setStyleSheet(
            "color: #eed49f; font-size: 11px; background-color: #181926; "
            "border: 1px solid #494d64; border-radius: 5px; padding: 4px 6px;"
        )
        self.notice_lbl.hide()
        layout.addWidget(self.notice_lbl)

        # Main controls
        controls = QFrame()
        controls.setObjectName("voiceControls")
        controls.setStyleSheet(
            "QFrame#voiceControls { background-color: #181926; "
            "border: 1px solid #363a4f; border-radius: 6px; }"
        )
        c_layout = QGridLayout(controls)
        c_layout.setContentsMargins(6, 6, 6, 6)
        c_layout.setSpacing(5)

        self.mic_btn = QPushButton("Mute")
        _set_btn_icon(self.mic_btn, "mic", "success", 14)
        self.mic_btn.setToolTip("Mute / unmute your microphone")
        self.mic_btn.clicked.connect(self._on_toggle_mic)
        c_layout.addWidget(self.mic_btn, 0, 0)

        self.deafen_btn = QPushButton("Deafen")
        self.deafen_btn.setCheckable(True)
        _set_btn_icon(self.deafen_btn, "headphones", None, 14)
        self.deafen_btn.setToolTip(
            "Deafen: silence all incoming audio and mute your microphone"
        )
        self.deafen_btn.toggled.connect(self._on_deafen_toggled)
        c_layout.addWidget(self.deafen_btn, 0, 1)

        self.hand_btn = QPushButton("Raise Hand")
        self.hand_btn.setCheckable(True)
        _set_btn_icon(self.hand_btn, "hand", "warn", 14)
        self.hand_btn.setToolTip("Raise / lower your hand for questions")
        self.hand_btn.toggled.connect(self._on_hand_toggled)
        c_layout.addWidget(self.hand_btn, 0, 2)

        self.cam_btn = QPushButton("Camera")
        _set_btn_icon(self.cam_btn, "video", "muted", 14)
        self.cam_btn.setToolTip("Start / stop sharing your camera")
        self.cam_btn.clicked.connect(self._on_toggle_camera)
        c_layout.addWidget(self.cam_btn, 1, 0)

        self.screen_btn = QPushButton("Share Screen")
        _set_btn_icon(self.screen_btn, "monitor", "muted", 14)
        self.screen_btn.setToolTip("Start / stop sharing your screen")
        self.screen_btn.clicked.connect(self._on_toggle_screen)
        c_layout.addWidget(self.screen_btn, 1, 1)

        self.ptt_talk_btn = QPushButton("Hold to Talk")
        _set_btn_icon(self.ptt_talk_btn, "radio", None, 14)
        self.ptt_talk_btn.setToolTip(
            "Push-to-talk: hold this button (or Space while this panel has focus)"
        )
        self.ptt_talk_btn.pressed.connect(self._on_ptt_pressed)
        self.ptt_talk_btn.released.connect(self._on_ptt_released)
        c_layout.addWidget(self.ptt_talk_btn, 1, 2)

        self.fullscreen_btn = QPushButton("Fullscreen Share")
        _set_btn_icon(self.fullscreen_btn, "fullscreen", "teal", 14)
        self.fullscreen_btn.setToolTip(
            "Open the active shared screen in a one-click fullscreen viewer"
        )
        self.fullscreen_btn.clicked.connect(self._on_fullscreen_any)
        self.fullscreen_btn.setEnabled(False)
        c_layout.addWidget(self.fullscreen_btn, 2, 0, 1, 3)
        layout.addWidget(controls)

        # Options row
        opts = QHBoxLayout()
        opts.setSpacing(6)
        self.ptt_chk = QCheckBox("Push-to-talk")
        self.ptt_chk.setToolTip("Only transmit while the Hold to Talk button is pressed")
        self.ptt_chk.toggled.connect(self._on_ptt_mode_toggled)
        opts.addWidget(self.ptt_chk)

        self.noise_chk = QCheckBox("Noise gate")
        self.noise_chk.setToolTip(
            "Mute outgoing audio below the voice threshold to cut background noise"
        )
        self.noise_chk.toggled.connect(self._on_noise_gate_toggled)
        opts.addWidget(self.noise_chk)
        opts.addStretch()

        q_lbl = QLabel("Video quality:")
        q_lbl.setStyleSheet("color: #8b93b0; font-size: 10px;")
        opts.addWidget(q_lbl)
        self.quality_combo = QComboBox()
        for idx, (mode, label, icon_name) in enumerate(
            (("auto", "Auto", "magic"), ("high", "High", "zap"), ("low", "Low", "feather"))
        ):
            self.quality_combo.addItem(label, mode)
            set_combo_icon(self.quality_combo, idx, icon_name, "accent", 12)
        self.quality_combo.setToolTip(
            "Auto lowers fps/resolution automatically as more people join the room"
        )
        self.quality_combo.currentIndexChanged.connect(self._on_quality_changed)
        opts.addWidget(self.quality_combo)
        layout.addLayout(opts)

        # Participants area
        self.empty_lbl = QLabel(
            "Join a voice room to start talking, share your camera or present your screen."
        )
        self.empty_lbl.setWordWrap(True)
        self.empty_lbl.setStyleSheet(
            "color: #8b93b0; font-size: 11px; padding: 8px 2px;"
        )
        layout.addWidget(self.empty_lbl)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.participants_widget = QWidget()
        self.participants_widget.setStyleSheet("background: transparent;")
        self.grid = QGridLayout(self.participants_widget)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(6)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(self.participants_widget)
        self.scroll.hide()
        layout.addWidget(self.scroll, stretch=1)

        self.diag_lbl = QLabel("")
        self.diag_lbl.setWordWrap(True)
        self.diag_lbl.setStyleSheet("color: #6e738d; font-size: 10px;")
        layout.addWidget(self.diag_lbl)

    # ── EventBus bridge (thread-safe) ────────────────────────────────────
    def _on_bus_event(self, event: Event) -> None:
        if self._detached:
            return
        topic = event.topic
        payload = event.payload or {}
        if topic == "team.voice.notice":
            self._notice_signal.emit(str(payload.get("message") or ""))
        elif topic == "team.voice.frame":
            self._frame_signal.emit(dict(payload))
        elif topic == "team.voice.local_preview":
            self._local_preview_signal.emit(dict(payload))
        else:
            self._refresh_signal.emit()

    def _show_notice(self, message: str) -> None:
        if self._detached:
            return
        text = str(message or "").strip()
        self._last_notice = text
        self.notice_lbl.setText(text)
        self.notice_lbl.setVisible(bool(text))

    # ── refresh / render ─────────────────────────────────────────────────
    @staticmethod
    def _set_text(btn, text: str) -> None:
        if btn.text() != text:
            btn.setText(text)

    def refresh(self) -> None:
        if self._detached:
            return
        try:
            self._refresh_impl()
        except RuntimeError:
            # Widget already deleted during application shutdown.
            self._detached = True

    def _refresh_impl(self) -> None:
        state = self._manager.state
        service = self._service
        active = state.is_active
        in_call = service.in_call
        local_id = state.local_member_id
        snap = service.local_snapshot()
        if not snap.video_source or self._local_preview.get("stream") != snap.video_source:
            self._local_preview = {}
        host_muted = service.host_muted if in_call else False
        watch_allowed = service.watch_allowed if in_call else True
        ptt_mode = service.ptt_mode if in_call else False
        ptt_active = service.ptt_active if in_call else False
        room_id = service.current_room if in_call else ""

        if not active:
            self.status_lbl.setText(
                "Offline — host or join a team session to start a voice room."
            )
            self.conn_lbl.setText("")
        elif in_call:
            count = len(service.participants())
            self.status_lbl.setText(
                f"In room: {room_display_name(room_id)} · {count} participant(s)"
            )
            self.conn_lbl.setText("● LIVE")
            self.conn_lbl.setStyleSheet(
                "color: #a6da95; font-size: 10px; font-weight: bold;"
            )
        else:
            self.status_lbl.setText(
                "Not in a call. Pick a room above and click Join."
            )
            self.conn_lbl.setText("IDLE")

        # ── Rooms combo (only rebuild when the list/counts changed) ─────
        rooms: list[RoomSummary] = service.rooms() if active else []
        if in_call and room_id and not any(r.room_id == room_id for r in rooms):
            rooms.append(
                RoomSummary(
                    room_id=room_id,
                    display_name=room_display_name(room_id),
                    participant_count=len(service.participants()),
                )
            )
        rooms_sig = (
            tuple((r.room_id, r.participant_count) for r in rooms),
            room_id if in_call else "",
            in_call,
        )
        if rooms_sig != self._rooms_sig:
            self._rooms_sig = rooms_sig
            prev_room = room_id if in_call else str(self.room_combo.currentData() or DEFAULT_ROOM_ID)
            self.room_combo.blockSignals(True)
            self.room_combo.clear()
            for idx, room in enumerate(rooms):
                self.room_combo.addItem(
                    f"{room.display_name} ({room.participant_count})", room.room_id
                )
                set_combo_icon(
                    self.room_combo,
                    idx,
                    "volume" if room.participant_count else "radio",
                    "teal" if room.participant_count else "muted",
                    13,
                )
            found = self.room_combo.findData(prev_room)
            if found >= 0:
                self.room_combo.setCurrentIndex(found)
            self.room_combo.blockSignals(False)
        self.room_combo.setEnabled(active and not in_call)
        self.new_room_btn.setEnabled(active)
        self.join_btn.setEnabled(active and (in_call or self._manager.can_local(Action.JOIN_VOICE)))
        if in_call:
            self._set_text(self.join_btn, "Leave")
            _set_btn_icon(self.join_btn, "phone", "danger", 14)
            _set_btn_kind(self.join_btn, "danger")
            self.join_btn.setToolTip("Leave the current voice room")
        else:
            self._set_text(self.join_btn, "Join")
            _set_btn_icon(self.join_btn, "phone", "success", 14)
            _set_btn_kind(self.join_btn, "primary")
            self.join_btn.setToolTip(
                "Join the selected voice room (16 kHz low-latency audio)"
            )

        # ── Control enablement ──────────────────────────────────────────
        can_voice = active and self._manager.can_local(Action.SEND_VOICE)
        can_camera = active and self._manager.can_local(Action.SEND_VIDEO)
        can_screen = active and self._manager.can_local(Action.SHARE_SCREEN)

        self._updating = True
        try:
            # Microphone
            mic_muted = bool(snap.mic_muted) or host_muted
            self.mic_btn.setEnabled(in_call and can_voice and not host_muted and not ptt_mode)
            if host_muted:
                self._set_text(self.mic_btn, "Host Muted")
                _set_btn_icon(self.mic_btn, "mic-off", "danger", 14)
                self.mic_btn.setToolTip("You are muted by the host.")
            elif ptt_mode:
                self._set_text(self.mic_btn, "Push-to-Talk")
                _set_btn_icon(self.mic_btn, "mic-off", "warn", 14)
                self.mic_btn.setToolTip("Push-to-talk is on — hold the Talk button to speak.")
            elif mic_muted:
                self._set_text(self.mic_btn, "Unmute")
                _set_btn_icon(self.mic_btn, "mic-off", "warn", 14)
                self.mic_btn.setToolTip("Unmute your microphone")
            else:
                self._set_text(self.mic_btn, "Mute")
                _set_btn_icon(self.mic_btn, "mic", "success", 14)
                self.mic_btn.setToolTip("Mute your microphone")

            # Deafen
            self.deafen_btn.setEnabled(in_call)
            self.deafen_btn.setChecked(bool(snap.deafened))
            if snap.deafened:
                self._set_text(self.deafen_btn, "Undeafen")
                _set_btn_icon(self.deafen_btn, "volume-x", "warn", 14)
            else:
                self._set_text(self.deafen_btn, "Deafen")
                _set_btn_icon(self.deafen_btn, "headphones", None, 14)

            # Hand raise
            self.hand_btn.setEnabled(in_call)
            self.hand_btn.setChecked(bool(snap.hand_raised))
            if snap.hand_raised:
                self._set_text(self.hand_btn, "Lower Hand")
            else:
                self._set_text(self.hand_btn, "Raise Hand")

            # Camera / screen share
            cam_active = snap.video_source == VIDEO_STREAM_CAMERA
            screen_active = snap.video_source == VIDEO_STREAM_SCREEN
            self.cam_btn.setEnabled(
                in_call and not host_muted and (can_camera or cam_active)
            )
            self.screen_btn.setEnabled(
                in_call and not host_muted and (can_screen or screen_active)
            )
            if cam_active:
                self._set_text(self.cam_btn, "Stop Camera")
                _set_btn_icon(self.cam_btn, "video", "success", 14)
                _set_btn_kind(self.cam_btn, "primary")
            else:
                self._set_text(self.cam_btn, "Camera")
                _set_btn_icon(self.cam_btn, "video", "muted", 14)
                _set_btn_kind(self.cam_btn, "")
            if screen_active:
                self._set_text(self.screen_btn, "Stop Share")
                _set_btn_icon(self.screen_btn, "monitor", "teal", 14)
                _set_btn_kind(self.screen_btn, "primary")
            else:
                self._set_text(self.screen_btn, "Share Screen")
                _set_btn_icon(self.screen_btn, "monitor", "muted", 14)
                _set_btn_kind(self.screen_btn, "")

            # Push-to-talk
            self.ptt_chk.setEnabled(in_call and can_voice and not host_muted)
            self.ptt_chk.setChecked(bool(ptt_mode))
            self.ptt_talk_btn.setEnabled(in_call and ptt_mode and not host_muted)
            if ptt_active:
                self._set_text(self.ptt_talk_btn, "Talking…")
                _set_btn_icon(self.ptt_talk_btn, "radio", "success", 14)
                _set_btn_kind(self.ptt_talk_btn, "primary")
            else:
                self._set_text(self.ptt_talk_btn, "Hold to Talk")
                _set_btn_icon(self.ptt_talk_btn, "radio", "muted" if not ptt_mode else "warn", 14)
                _set_btn_kind(self.ptt_talk_btn, "")

            # Noise gate & quality
            self.noise_chk.setEnabled(active)
            self.noise_chk.setChecked(bool(service.noise_gate_enabled))
            self.quality_combo.setEnabled(active)
            idx = self.quality_combo.findData(service.quality)
            if idx >= 0:
                self.quality_combo.setCurrentIndex(idx)
        finally:
            self._updating = False

        # ── Participants ─────────────────────────────────────────────────
        participants = service.participants() if in_call else []
        screen_sharers = [
            p.member_id
            for p in participants
            if p.video_source == VIDEO_STREAM_SCREEN
            and (p.member_id == local_id or watch_allowed)
        ]
        self.fullscreen_btn.setEnabled(bool(screen_sharers))
        self.fullscreen_btn.setToolTip(
            "Open the active shared screen in a one-click fullscreen viewer"
            if screen_sharers
            else "No shared screen is available to watch right now"
        )
        self._render_participants(participants, local_id, host_muted, watch_allowed)
        self._refresh_diag()

    def _render_participants(
        self,
        participants: list[MemberMediaState],
        local_id: str,
        host_muted_local: bool,
        watch_allowed: bool = True,
    ) -> None:
        ids = [p.member_id for p in participants]
        if ids != self._tile_order:
            self._rebuild_tiles(ids)

        if not participants:
            self.empty_lbl.show()
            self.scroll.hide()
            return
        self.empty_lbl.hide()
        self.scroll.show()

        state = self._manager.state
        service = self._service
        for p in participants:
            tile = self._tiles.get(p.member_id)
            if tile is None:
                continue
            is_local = p.member_id == local_id
            prof = state.get_member(p.member_id)
            display_name = (
                prof.display_name
                if prof is not None
                else ("You" if is_local else p.member_id)
            )
            color = prof.color if prof is not None else ""
            tile.apply_state(
                p,
                display_name=display_name,
                color=color,
                is_local=is_local,
                host_muted=host_muted_local if is_local else False,
                watch_allowed=watch_allowed,
            )

            if is_local:
                stream = p.video_source
                if stream:
                    preview = self._local_preview
                    if (
                        preview
                        and preview.get("stream") == stream
                        and isinstance(preview.get("data"), (bytes, bytearray))
                    ):
                        tile.set_frame(
                            bytes(preview["data"]),
                            sig=("local", stream, id(preview["data"])),
                        )
                    else:
                        tile.clear_frame(
                            "Opening camera…" if stream == VIDEO_STREAM_CAMERA
                            else "Preparing screen share…"
                        )
                else:
                    tile.clear_frame("Camera off")
            else:
                stream = p.video_source
                if not watch_allowed:
                    tile.clear_frame("Watch blocked by host")
                elif stream:
                    frame = service.latest_frame(p.member_id)
                    if frame is not None and frame.get("stream") == stream:
                        tile.set_frame(
                            frame["data"],
                            sig=("remote", stream, frame.get("ts")),
                        )
                    elif tile._frame_sig is None or tile._frame_sig[0] != "remote":
                        tile.clear_frame("Waiting for video…")
                else:
                    tile.clear_frame("No video")

        # Close the fullscreen viewer if that participant stopped sharing.
        if self._fullscreen_dialog is not None and self._fullscreen_member:
            target = next(
                (p for p in participants if p.member_id == self._fullscreen_member),
                None,
            )
            if target is None or target.video_source != VIDEO_STREAM_SCREEN:
                self._close_fullscreen()

    def _grid_column_count(self) -> int:
        return 1 if self.width() < 250 else 2

    def _rebuild_tiles(self, ids: list[str]) -> None:
        for tile in self._tiles.values():
            self.grid.removeWidget(tile)
            tile.deleteLater()
        self._tiles.clear()
        self._tile_order = list(ids)
        for mid in ids:
            self._tiles[mid] = _ParticipantTile(
                mid, self._on_member_volume, self, on_fullscreen=self._on_tile_fullscreen
            )
        self._grid_cols = self._grid_column_count()
        self._layout_tiles()

    def _layout_tiles(self) -> None:
        while self.grid.count():
            item = self.grid.takeAt(0)
            if item is not None and item.widget() is not None:
                item.widget().setParent(self.participants_widget)
        count = len(self._tile_order)
        cols = self._grid_cols or 2
        for idx, mid in enumerate(self._tile_order):
            tile = self._tiles.get(mid)
            if tile is None:
                continue
            if count == 1:
                self.grid.addWidget(tile, 0, 0, 1, cols)
            elif cols == 2 and idx == count - 1 and count % 2 == 1:
                self.grid.addWidget(tile, idx // 2, 0, 1, 2)
            else:
                self.grid.addWidget(tile, idx // cols, idx % cols)
        for col in range(cols):
            self.grid.setColumnStretch(col, 1)
        clear_col = cols
        self.grid.setColumnStretch(clear_col, 0)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._tile_order:
            cols = self._grid_column_count()
            if cols != self._grid_cols:
                self._grid_cols = cols
                self._layout_tiles()

    def _refresh_diag(self) -> None:
        if self._detached:
            return
        try:
            service = self._service
            state = self._manager.state
            parts: list[str] = []
            if state.is_active:
                if service.capture_error:
                    parts.append(f"Mic error: {service.capture_error}")
                elif service.capture_active:
                    parts.append("Mic: ready")
                else:
                    parts.append("Mic: idle")
                if service.playback_error:
                    parts.append(f"Speaker error: {service.playback_error}")
                elif service.playback_active:
                    parts.append("Speaker: ready")
                else:
                    parts.append("Speaker: idle")
            if service.in_call:
                snap = service.local_snapshot()
                count = max(1, len(service.participants()))
                cfg = effective_video_config(
                    service.quality, snap.video_source or VIDEO_STREAM_CAMERA, count
                )
                parts.append(
                    f"Video {cfg['max_width']}x{cfg['max_height']} @ {cfg['fps']} fps"
                )
                stats = service.stats()
                parts.append(
                    f"dropped A:{stats.get('audio_dropped', 0)} V:{stats.get('video_dropped', 0)}"
                )
            text = " · ".join(parts)
            if text != self._diag_text:
                self._diag_text = text
                self.diag_lbl.setText(text)
        except RuntimeError:
            self._detached = True

    # ── incoming frames (main thread) ────────────────────────────────────
    def _on_remote_frame_ui(self, payload: dict) -> None:
        if self._detached:
            return
        mid = str(payload.get("member_id") or "")
        data = payload.get("data")
        stream = str(payload.get("stream") or "")
        if not mid or not isinstance(data, (bytes, bytearray)):
            return
        tile = self._tiles.get(mid)
        if tile is None:
            return
        raw = bytes(data)
        tile.set_frame(raw, sig=("remote", stream, time.monotonic_ns()))
        dlg = self._fullscreen_dialog
        if (
            dlg is not None
            and self._fullscreen_member == mid
            and stream == VIDEO_STREAM_SCREEN
        ):
            dlg.set_frame(raw, sig=("remote", stream, time.monotonic_ns()))

    def _on_local_preview_ui(self, payload: dict) -> None:
        if self._detached:
            return
        if not payload.get("active"):
            self._local_preview = {}
            return
        stream = str(payload.get("stream") or "")
        data = payload.get("data")
        if stream not in (VIDEO_STREAM_CAMERA, VIDEO_STREAM_SCREEN):
            return
        if not isinstance(data, (bytes, bytearray)):
            return
        raw = bytes(data)
        self._local_preview = {"stream": stream, "data": raw}
        snap = self._service.local_snapshot()
        if not snap.room_id or snap.video_source != stream:
            return
        mid = snap.member_id or self._manager.state.local_member_id
        tile = self._tiles.get(mid)
        if tile is not None:
            tile.set_frame(raw, sig=("local", stream, time.monotonic_ns()))
        dlg = self._fullscreen_dialog
        if (
            dlg is not None
            and self._fullscreen_member == mid
            and stream == VIDEO_STREAM_SCREEN
        ):
            dlg.set_frame(raw, sig=("local", stream, time.monotonic_ns()))

    # ── fullscreen shared-screen viewer ──────────────────────────────────
    def _on_tile_fullscreen(self, member_id: str) -> None:
        self._open_fullscreen_for(member_id)

    def _on_fullscreen_any(self) -> None:
        if self._detached or not self._service.in_call:
            return
        local_id = self._manager.state.local_member_id
        watch_allowed = self._service.watch_allowed
        candidates = [
            p for p in self._service.participants()
            if p.video_source == VIDEO_STREAM_SCREEN
            and (p.member_id == local_id or watch_allowed)
        ]
        if not candidates:
            return
        # Prefer another member's share, otherwise open our own local preview.
        remote = [p for p in candidates if p.member_id != local_id]
        chosen = (remote or candidates)[0]
        self._open_fullscreen_for(chosen.member_id)

    def _open_fullscreen_for(self, member_id: str) -> None:
        if self._detached or not self._service.in_call or not member_id:
            return
        snap = self._service.local_snapshot()
        local_id = snap.member_id or self._manager.state.local_member_id
        prof = self._manager.state.get_member(member_id)
        if prof is not None:
            name = prof.display_name
        else:
            name = "Your screen" if member_id == local_id else member_id
        self._close_fullscreen()
        dlg = _FullscreenShareDialog(member_id, name, self)
        self._fullscreen_dialog = dlg
        self._fullscreen_member = member_id
        if member_id == local_id:
            preview = self._local_preview
            if (
                preview
                and preview.get("stream") == VIDEO_STREAM_SCREEN
                and isinstance(preview.get("data"), (bytes, bytearray))
            ):
                dlg.set_frame(bytes(preview["data"]), sig=("local", VIDEO_STREAM_SCREEN, id(preview["data"])))
        else:
            frame = self._service.latest_frame(member_id)
            if frame is not None and frame.get("stream") == VIDEO_STREAM_SCREEN:
                dlg.set_frame(frame["data"], sig=("remote", VIDEO_STREAM_SCREEN, frame.get("ts")))
        dlg.finished.connect(lambda _r=0: self._on_fullscreen_closed(dlg))
        dlg.show()

    def _on_fullscreen_closed(self, dlg) -> None:
        if self._fullscreen_dialog is dlg:
            self._fullscreen_dialog = None
            self._fullscreen_member = ""

    def _close_fullscreen(self) -> None:
        dlg = self._fullscreen_dialog
        self._fullscreen_dialog = None
        self._fullscreen_member = ""
        if dlg is not None:
            try:
                dlg.close()
                dlg.deleteLater()
            except RuntimeError:
                pass

    # ── user actions ─────────────────────────────────────────────────────
    def _on_join_leave(self) -> None:
        if self._detached:
            return
        if self._service.in_call:
            self._service.leave_room(notify=True)
        else:
            room = str(self.room_combo.currentData() or DEFAULT_ROOM_ID)
            ok, msg = self._service.join_room(room)
            if not ok:
                self._show_notice(msg)
        self.refresh()

    def _on_new_room(self) -> None:
        if self._detached or not self._manager.state.is_active:
            return
        name, ok = QInputDialog.getText(
            self,
            "Create / Join Voice Room",
            "Room name (e.g. backend, design-review):",
            text="",
        )
        if not ok or not name.strip():
            return
        room = normalize_room_id(name)
        joined, msg = self._service.join_room(room)
        if not joined:
            self._show_notice(msg)
        self.refresh()

    def _on_toggle_mic(self) -> None:
        if self._detached or not self._service.in_call:
            return
        if self._service.host_muted:
            self._show_notice("You are muted by the host.")
            return
        snap = self._service.local_snapshot()
        self._service.set_mic_muted(not snap.mic_muted)
        self.refresh()

    def _on_deafen_toggled(self, checked: bool) -> None:
        if self._updating or self._detached or not self._service.in_call:
            return
        self._service.set_deafened(checked)
        self.refresh()

    def _on_hand_toggled(self, checked: bool) -> None:
        if self._updating or self._detached or not self._service.in_call:
            return
        self._service.set_hand_raised(checked)
        self.refresh()

    def _on_toggle_camera(self) -> None:
        if self._detached or not self._service.in_call:
            return
        snap = self._service.local_snapshot()
        if snap.video_source == VIDEO_STREAM_CAMERA:
            ok, msg = self._service.set_video_source("")
        else:
            ok, msg = self._service.toggle_camera()
        if not ok:
            self._show_notice(msg)
        self.refresh()

    def _on_toggle_screen(self) -> None:
        if self._detached or not self._service.in_call:
            return
        snap = self._service.local_snapshot()
        if snap.video_source == VIDEO_STREAM_SCREEN:
            ok, msg = self._service.set_video_source("")
        else:
            ok, msg = self._service.toggle_screen()
        if not ok:
            self._show_notice(msg)
        self.refresh()

    def _on_ptt_mode_toggled(self, checked: bool) -> None:
        if self._updating or self._detached or not self._service.in_call:
            return
        self._service.set_ptt_mode(checked)
        self.refresh()

    def _on_ptt_pressed(self) -> None:
        if self._detached or not self._service.in_call or not self._service.ptt_mode:
            return
        self._service.set_ptt_active(True)
        self.refresh()

    def _on_ptt_released(self) -> None:
        if self._detached or not self._service.in_call or not self._service.ptt_mode:
            return
        self._service.set_ptt_active(False)
        self.refresh()

    def _on_noise_gate_toggled(self, checked: bool) -> None:
        if self._updating or self._detached:
            return
        self._service.set_noise_gate(checked)
        self.refresh()

    def _on_quality_changed(self, _index: int) -> None:
        if self._updating or self._detached:
            return
        mode = str(self.quality_combo.currentData() or "auto")
        self._service.set_quality(mode)
        self.refresh()

    def _on_member_volume(self, member_id: str, volume: float) -> None:
        if self._detached:
            return
        self._service.set_member_volume(member_id, volume)

    # ── keyboard push-to-talk (Space while panel has focus) ─────────────
    def keyPressEvent(self, event) -> None:  # noqa: N802
        if (
            event.key() == Qt.Key.Key_Space
            and not event.isAutoRepeat()
            and self._service.in_call
            and self._service.ptt_mode
        ):
            self._on_ptt_pressed()
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event) -> None:  # noqa: N802
        if (
            event.key() == Qt.Key.Key_Space
            and not event.isAutoRepeat()
            and self._service.in_call
            and self._service.ptt_mode
        ):
            self._on_ptt_released()
            event.accept()
            return
        super().keyReleaseEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        # Opening the Voice tab asks peers in calls to advertise their rooms
        # so active rooms appear in the picker without extra clicks.
        now = time.monotonic()
        if (
            not self._detached
            and self._manager.state.is_active
            and now - getattr(self, "_last_sync_at", 0.0) >= 2.0
        ):
            self._last_sync_at = now
            try:
                self._service.request_sync()
            except Exception:  # noqa: BLE001
                pass
            self.refresh()

    # ── lifecycle ────────────────────────────────────────────────────────
    def detach(self) -> None:
        """Unsubscribe from the EventBus (called when the main window closes)."""
        if self._detached:
            return
        self._detached = True
        try:
            self._close_fullscreen()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._diag_timer.stop()
        except Exception:  # noqa: BLE001
            pass
        bus = get_bus()
        for topic in _PANEL_TOPICS:
            try:
                bus.unsubscribe(topic, self._on_bus_event)
            except Exception:  # noqa: BLE001
                pass
