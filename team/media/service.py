"""
Team Voice & Video service for DevRoom Team.

Sits on top of the existing LAN TCP relay and adds:
- Multiple lightweight voice rooms (default "general", discoverable on the fly)
- Live microphone streaming (16 kHz mono PCM, 20 ms frames) with jitter-buffered mixing
- Push-to-talk, noise-gate / voice activity detection, speaking indicators
- Per-member local volume, deafen, hand raise, host-mute enforcement
- Camera streaming and screen sharing (throttled JPEG frames)
- Adaptive quality for larger calls ("auto" lowers fps/resolution as the room grows)
- Non-blocking, drop-oldest media sender so audio never stalls the UI thread

Public API is intentionally UI-agnostic; the Qt panel in ``ui/team/voice_panel.py``
subscribes to the ``team.voice.*`` events published on the core EventBus.
"""
from __future__ import annotations

import base64
import logging
import queue
import re
import threading
import time
from dataclasses import dataclass, replace
from typing import Any, Callable, Optional

from core.events import Event, get_bus
from team.manager import TeamManager, get_team_manager
from team.media.audio import (
    AUDIO_FRAME_BYTES,
    AUDIO_SAMPLE_RATE,
    AudioBackend,
    create_default_audio_backend,
    rms_dbfs,
)
from team.media.video import (
    MAX_VIDEO_FRAME_BYTES,
    VIDEO_STREAM_CAMERA,
    VIDEO_STREAM_SCREEN,
    VideoBackend,
    create_default_video_backend,
)
from team.permissions import Action
from team.protocol import (
    MAX_AUDIO_FRAME_B64,
    MAX_VIDEO_FRAME_B64,
    MessageEnvelope,
    MessageType,
    create_message,
)
from team.session import TeamConnectionMode

logger = logging.getLogger(__name__)

DEFAULT_ROOM_ID = "general"
VAD_HOLD_SEC = 0.35
REMOTE_AUDIO_HOLD_SEC = 0.45
VAD_DEFAULT_THRESHOLD_DB = -55.0
NOISE_GATE_DEFAULT_DB = -45.0

# Quality presets. "auto" additionally scales down for larger rooms.
QUALITY_PRESETS: dict[str, dict[str, Any]] = {
    "low": {
        "camera_fps": 2.0,
        "camera_width": 240,
        "camera_height": 180,
        "camera_quality": 42,
        "screen_fps": 0.8,
        "screen_width": 854,
        "screen_height": 480,
        "screen_quality": 42,
    },
    "auto": {
        "camera_fps": 4.0,
        "camera_width": 320,
        "camera_height": 240,
        "camera_quality": 55,
        "screen_fps": 1.5,
        "screen_width": 1152,
        "screen_height": 720,
        "screen_quality": 52,
    },
    "high": {
        "camera_fps": 6.0,
        "camera_width": 480,
        "camera_height": 360,
        "camera_quality": 65,
        "screen_fps": 2.5,
        "screen_width": 1600,
        "screen_height": 900,
        "screen_quality": 68,
    },
}

_ROOM_SLUG_RE = re.compile(r"[^a-z0-9_-]+")


def _clean_incoming_room(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return ""
    clean = _ROOM_SLUG_RE.sub("-", raw).strip("-")
    return clean[:40]


def normalize_room_id(value: Any) -> str:
    """Normalize a user-entered room name to a short slug (default: general)."""
    return _clean_incoming_room(value) or DEFAULT_ROOM_ID


def room_display_name(room_id: str) -> str:
    """Turn a room slug such as ``code-review`` into ``Code Review``."""
    clean = _clean_incoming_room(room_id) or DEFAULT_ROOM_ID
    words = [p for p in clean.replace("_", "-").split("-") if p]
    return " ".join(w.capitalize() for w in words) or "General"


def effective_video_config(
    quality: str,
    stream: str,
    participant_count: int,
) -> dict[str, Any]:
    """Resolve fps / resolution / JPEG quality for the active stream.

    In ``auto`` mode larger rooms automatically trade frame rate and resolution
    for bandwidth so the LAN relay stays responsive for everyone.
    """
    preset = QUALITY_PRESETS.get(quality) or QUALITY_PRESETS["auto"]
    is_screen = stream == VIDEO_STREAM_SCREEN
    fps = float(preset["screen_fps" if is_screen else "camera_fps"])
    width = int(preset["screen_width" if is_screen else "camera_width"])
    height = int(preset["screen_height" if is_screen else "camera_height"])
    q = int(preset["screen_quality" if is_screen else "camera_quality"])
    count = max(1, int(participant_count))
    if quality != "low" and quality != "high" and count > 3:
        scale = 2 if count <= 6 else 3
        fps = fps / scale
        factor = 0.8 if count <= 6 else 0.65
        width = max(160, int(width * factor))
        height = max(90, int(height * factor))
    fps = max(0.5, round(fps, 2))
    return {"fps": fps, "max_width": width, "max_height": height, "quality": q}


@dataclass
class MemberMediaState:
    """Voice/video state for one participant (local or remote)."""

    member_id: str
    room_id: str = ""
    mic_muted: bool = True
    deafened: bool = False
    video_source: str = ""  # "" | "camera" | "screen"
    speaking: bool = False
    hand_raised: bool = False
    joined_at: float = 0.0
    volume: float = 1.0  # local-only volume for remote members (0.0 .. 2.0)
    last_frame_at: float = 0.0


@dataclass(frozen=True)
class RoomSummary:
    room_id: str
    display_name: str
    participant_count: int = 0


def _create_main_invoker():
    """Create a main-thread dispatch helper when a Qt app is running."""
    try:
        from PySide6.QtCore import QCoreApplication

        if QCoreApplication.instance() is None:
            return None
        from PySide6.QtCore import QObject, Qt, Signal, Slot

        class _MainThreadInvoker(QObject):
            invoke = Signal(object)

            def __init__(self) -> None:
                super().__init__()
                self.invoke.connect(self._run, Qt.ConnectionType.QueuedConnection)

            @Slot(object)
            def _run(self, fn) -> None:
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    logger.exception("Media main-thread dispatch failed")

        return _MainThreadInvoker()
    except Exception:  # noqa: BLE001
        return None


class MediaService:
    """Coordinates local audio/video capture, peer state, and LAN media relay."""

    def __init__(
        self,
        manager: Optional[TeamManager] = None,
        *,
        audio: Optional[AudioBackend] = None,
        video: Optional[VideoBackend] = None,
    ) -> None:
        self._manager = manager or get_team_manager()
        self._audio: AudioBackend = audio if audio is not None else create_default_audio_backend()
        self._video: VideoBackend = video if video is not None else create_default_video_backend()
        self._lock = threading.RLock()
        self._shutdown = False
        self._invoker = _create_main_invoker()

        # Local + remote call state
        self._local = MemberMediaState(member_id="", room_id="", mic_muted=True)
        self._remote: dict[str, MemberMediaState] = {}
        self._latest_frames: dict[str, dict[str, Any]] = {}
        self._remote_audio_hold: dict[str, float] = {}
        self._last_state_sig: Optional[tuple] = None

        # Local controls & preferences (preferences persist across calls)
        self._ptt_mode = False
        self._ptt_active = False
        self._vad_hold_until = 0.0
        self._noise_gate_enabled = False
        self._noise_gate_db = NOISE_GATE_DEFAULT_DB
        self._quality = "auto"

        # Capture / playback / video status
        self._capture_active = False
        self._playback_active = False
        self._capture_error = ""
        self._playback_error = ""
        self._video_error = ""
        self._last_notice = ""

        # Frame sequencing & stats
        self._audio_seq = 0
        self._video_seq = 0
        self._stats: dict[str, int] = {
            "audio_queued": 0,
            "audio_sent": 0,
            "audio_dropped": 0,
            "video_queued": 0,
            "video_sent": 0,
            "video_dropped": 0,
        }

        # Non-blocking media sender (audio gets priority; frames are dropped when backed up)
        self._audio_q: "queue.Queue[tuple[MessageType, dict[str, Any], bytes]]" = queue.Queue(maxsize=16)
        self._video_q: "queue.Queue[tuple[MessageType, dict[str, Any], bytes]]" = queue.Queue(maxsize=2)
        self._wake = threading.Event()
        self._stop_worker = threading.Event()
        self._sender_thread = threading.Thread(
            target=self._send_loop,
            name="DevRoom-Team-MediaSend",
            daemon=True,
        )
        self._sender_thread.start()

        self._stop_house = threading.Event()
        self._housekeeper_thread = threading.Thread(
            target=self._housekeeping_loop,
            name="DevRoom-Team-MediaHousekeeping",
            daemon=True,
        )
        self._housekeeper_thread.start()

        self._manager.add_message_listener(self._on_network_message)
        self._bus_handler = self._on_bus_event
        get_bus().subscribe("team.state_changed", self._bus_handler)

    # ── public read API ──────────────────────────────────────────────────
    @property
    def in_call(self) -> bool:
        with self._lock:
            return bool(self._local.room_id)

    @property
    def current_room(self) -> str:
        with self._lock:
            return self._local.room_id

    @property
    def ptt_mode(self) -> bool:
        with self._lock:
            return self._ptt_mode

    @property
    def ptt_active(self) -> bool:
        with self._lock:
            return self._ptt_active

    @property
    def noise_gate_enabled(self) -> bool:
        with self._lock:
            return self._noise_gate_enabled

    @property
    def noise_gate_db(self) -> float:
        with self._lock:
            return self._noise_gate_db

    @property
    def quality(self) -> str:
        with self._lock:
            return self._quality

    @property
    def host_muted(self) -> bool:
        with self._lock:
            return self._host_muted_locked()

    @property
    def watch_allowed(self) -> bool:
        with self._lock:
            return self._local_watch_allowed_locked()

    @property
    def capture_active(self) -> bool:
        with self._lock:
            return self._capture_active

    @property
    def playback_active(self) -> bool:
        with self._lock:
            return self._playback_active

    @property
    def capture_error(self) -> str:
        with self._lock:
            return self._capture_error

    @property
    def playback_error(self) -> str:
        with self._lock:
            return self._playback_error

    @property
    def video_error(self) -> str:
        with self._lock:
            return self._video_error

    @property
    def last_notice(self) -> str:
        with self._lock:
            return self._last_notice

    def local_snapshot(self) -> MemberMediaState:
        with self._lock:
            return self._local_public_locked()

    def remote_state(self, member_id: str) -> Optional[MemberMediaState]:
        with self._lock:
            rs = self._remote.get(member_id)
            return replace(rs) if rs is not None else None

    def participants(self, room_id: Optional[str] = None) -> list[MemberMediaState]:
        """Participants of the local room (or a specific room), local member first."""
        with self._lock:
            if room_id is None:
                target = self._local.room_id
            else:
                target = _clean_incoming_room(room_id)
            if not target:
                return []
            result: list[MemberMediaState] = []
            if self._local.room_id == target:
                result.append(self._local_public_locked())
            remotes = [
                replace(rs)
                for rs in self._remote.values()
                if rs.room_id == target
            ]
            remotes.sort(key=lambda s: (s.joined_at, s.member_id))
            result.extend(remotes)
            return result

    def rooms(self) -> list[RoomSummary]:
        """All known voice rooms including empty ones (default room always listed)."""
        with self._lock:
            counts: dict[str, int] = {}
            if self._local.room_id:
                counts[self._local.room_id] = counts.get(self._local.room_id, 0) + 1
            for rs in self._remote.values():
                if rs.room_id:
                    counts[rs.room_id] = counts.get(rs.room_id, 0) + 1
            ids = set(counts) | {DEFAULT_ROOM_ID}
            ordered = [DEFAULT_ROOM_ID] + sorted(r for r in ids if r != DEFAULT_ROOM_ID)
            return [
                RoomSummary(room_id=r, display_name=room_display_name(r), participant_count=counts.get(r, 0))
                for r in ordered
            ]

    def latest_frame(self, member_id: str) -> Optional[dict[str, Any]]:
        """Latest JPEG frame received from a remote member (for rebuilding tiles)."""
        with self._lock:
            frame = self._latest_frames.get(member_id)
            if frame is None:
                return None
            return {
                "data": bytes(frame["data"]),
                "stream": frame["stream"],
                "width": frame["width"],
                "height": frame["height"],
                "ts": frame["ts"],
            }

    def stats(self) -> dict[str, int]:
        with self._lock:
            return dict(self._stats)

    # ── internal helpers ─────────────────────────────────────────────────
    def _host_muted_locked(self) -> bool:
        local_id = self._local.member_id or self._manager.state.local_member_id
        if not local_id:
            return False
        prof = self._manager.state.get_member(local_id)
        return bool(prof.muted) if prof is not None else False

    def _local_watch_allowed_locked(self) -> bool:
        """Host-controlled permission to watch others' camera/screen streams."""
        local_id = self._local.member_id or self._manager.state.local_member_id
        if not local_id:
            return True
        prof = self._manager.state.get_member(local_id)
        return bool(getattr(prof, "watch_allowed", True)) if prof is not None else True

    def _advertised_mic_muted_locked(self) -> bool:
        if self._host_muted_locked():
            return True
        if self._local.mic_muted and not (self._ptt_mode and self._ptt_active):
            return True
        return False

    def _is_transmitting_locked(self) -> bool:
        if not self._local.room_id:
            return False
        if self._host_muted_locked():
            return False
        return (not self._local.mic_muted) or (self._ptt_mode and self._ptt_active)

    def _local_public_locked(self) -> MemberMediaState:
        snap = replace(self._local)
        snap.mic_muted = self._advertised_mic_muted_locked()
        return snap

    def _local_state_payload_locked(self, action: str) -> dict[str, Any]:
        return {
            "action": action,
            "room_id": self._local.room_id,
            "mic_muted": self._advertised_mic_muted_locked(),
            "deafened": bool(self._local.deafened),
            "video_source": self._local.video_source,
            "speaking": bool(self._local.speaking),
            "hand_raised": bool(self._local.hand_raised),
        }

    def _state_signature_locked(self) -> tuple:
        return (
            self._local.room_id,
            self._advertised_mic_muted_locked(),
            bool(self._local.deafened),
            self._local.video_source,
            bool(self._local.speaking),
            bool(self._local.hand_raised),
        )

    def _effective_video_config_locked(self) -> dict[str, Any]:
        stream = self._local.video_source or VIDEO_STREAM_CAMERA
        count = 1
        if self._local.room_id:
            count += sum(1 for rs in self._remote.values() if rs.room_id == self._local.room_id)
        return effective_video_config(self._quality, stream, count)

    def _apply_video_config(self) -> None:
        with self._lock:
            if self._shutdown or not self._local.room_id:
                return
            cfg = self._effective_video_config_locked()
        try:
            self._video.update_config(**cfg)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to update video config")

    def _dispatch_main(self, fn: Callable[[], None]) -> None:
        invoker = self._invoker
        if invoker is not None:
            try:
                from PySide6.QtCore import QCoreApplication, QThread

                app = QCoreApplication.instance()
                if app is not None and QThread.currentThread() != app.thread():
                    invoker.invoke.emit(fn)
                    return
            except Exception:  # noqa: BLE001
                pass
        fn()

    def _publish_updated(self) -> None:
        with self._lock:
            payload = {"in_call": bool(self._local.room_id), "room_id": self._local.room_id}
        get_bus().publish("team.voice.updated", payload, source="team.media")

    def _notice(self, message: str) -> None:
        text = str(message or "").strip()
        if not text:
            return
        with self._lock:
            self._last_notice = text
        get_bus().publish("team.voice.notice", {"message": text}, source="team.media")

    def _send_control(self, msg_type: MessageType, payload: dict[str, Any]) -> bool:
        state = self._manager.state
        if state.mode not in (TeamConnectionMode.HOSTING, TeamConnectionMode.CLIENT):
            return False
        local_id = state.local_member_id
        if not local_id:
            return False
        env = create_message(msg_type, local_id, payload)
        try:
            return bool(self._manager.send_message(env))
        except Exception:  # noqa: BLE001
            logger.exception("Failed to send media control message")
            return False

    def _send_my_state(self, force: bool = False) -> bool:
        with self._lock:
            if not self._local.room_id:
                return False
            sig = self._state_signature_locked()
            if not force and sig == self._last_state_sig:
                return False
            self._last_state_sig = sig
            payload = self._local_state_payload_locked("state")
        return self._send_control(MessageType.VOICE_ROOM, payload)

    def _safe_video_stop(self) -> None:
        try:
            self._video.stop_camera()
        except Exception:  # noqa: BLE001
            logger.exception("Failed to stop camera")
        try:
            self._video.stop_screen()
        except Exception:  # noqa: BLE001
            logger.exception("Failed to stop screen share")

    def _safe_audio_stop(self) -> None:
        try:
            self._audio.stop_capture()
        except Exception:  # noqa: BLE001
            logger.exception("Failed to stop microphone capture")
        try:
            self._audio.stop_playback()
        except Exception:  # noqa: BLE001
            logger.exception("Failed to stop audio playback")

    def _drain_frame_queues(self) -> None:
        for q in (self._audio_q, self._video_q):
            while True:
                try:
                    q.get_nowait()
                except queue.Empty:
                    break

    # ── network state sync ───────────────────────────────────────────────
    def request_sync(self) -> None:
        """Ask peers in voice rooms to advertise their state (room discovery)."""
        if self._shutdown:
            return
        with self._lock:
            room = self._local.room_id
        self._send_control(MessageType.VOICE_ROOM, {"action": "sync", "room_id": room})

    def _on_bus_event(self, event: Event) -> None:
        if event.topic != "team.state_changed":
            return
        if self._shutdown:
            return
        mode = str(event.payload.get("mode") or "")
        if mode not in (TeamConnectionMode.HOSTING.value, TeamConnectionMode.CLIENT.value):
            sess = self._manager.state.session
            sid = sess.session_id if sess is not None else ""
            with self._lock:
                needs_leave = bool(self._local.room_id)
            if needs_leave:
                self._dispatch_main(lambda sid=sid: self._force_leave_for_state(sid))
            return
        with self._lock:
            local_id = self._manager.state.local_member_id
            if local_id and not self._local.room_id:
                self._local.member_id = local_id
        self._prune_stale_members()

    def _force_leave_for_state(self, expected_sid: str) -> None:
        if self._shutdown:
            return
        state = self._manager.state
        current_sid = state.session.session_id if state.session is not None else ""
        if state.mode in (TeamConnectionMode.HOSTING, TeamConnectionMode.CLIENT) and expected_sid and current_sid == expected_sid:
            return
        self.leave_room(notify=state.mode in (TeamConnectionMode.HOSTING, TeamConnectionMode.CLIENT))

    def _prune_stale_members(self) -> None:
        active_ids = {m.member_id for m in self._manager.state.members()}
        removed: list[str] = []
        with self._lock:
            if self._shutdown:
                return
            for mid in list(self._remote.keys()):
                if mid not in active_ids:
                    self._remote.pop(mid, None)
                    self._remote_audio_hold.pop(mid, None)
                    self._latest_frames.pop(mid, None)
                    removed.append(mid)
        if removed:
            for mid in removed:
                self._audio.remove_member(mid)
            self._apply_video_config()
            self._publish_updated()

    # ── local call controls ──────────────────────────────────────────────
    def join_room(self, room_id: str = DEFAULT_ROOM_ID) -> tuple[bool, str]:
        room = normalize_room_id(room_id)
        state = self._manager.state
        if self._shutdown:
            return False, "Voice service is shut down."
        if state.mode not in (TeamConnectionMode.HOSTING, TeamConnectionMode.CLIENT):
            msg = "Join a team session first."
            self._notice(msg)
            return False, msg
        if not self._manager.can_local(Action.JOIN_VOICE):
            msg = "Your role does not allow joining voice rooms."
            self._notice(msg)
            return False, msg

        if self.in_call:
            self.leave_room(notify=True)

        local_id = state.local_member_id
        prof = state.get_member(local_id) if local_id else None
        host_muted = bool(prof.muted) if prof is not None else False
        now = time.time()
        with self._lock:
            if self._shutdown:
                return False, "Voice service is shut down."
            self._remote.clear()
            self._remote_audio_hold.clear()
            self._latest_frames.clear()
            self._local = MemberMediaState(
                member_id=local_id,
                room_id=room,
                mic_muted=bool(host_muted),
                deafened=False,
                video_source="",
                speaking=False,
                hand_raised=False,
                joined_at=now,
            )
            self._ptt_active = False
            self._ptt_mode = False
            self._vad_hold_until = 0.0
            self._last_state_sig = None
            self._capture_error = ""
            self._playback_error = ""
            self._video_error = ""
            self._capture_active = False
            self._playback_active = False

        # Start audio output/input on the caller's (main) thread.
        ok_pb, msg_pb = self._audio.start_playback()
        ok_cap, msg_cap = self._audio.start_capture(self.ingest_audio_frame)
        notices: list[str] = []
        with self._lock:
            self._playback_active = bool(ok_pb)
            self._capture_active = bool(ok_cap)
            if not ok_pb:
                self._playback_error = msg_pb or "Audio output is unavailable."
                notices.append(f"Speaker unavailable: {self._playback_error}")
            if not ok_cap:
                self._capture_error = msg_cap or "Microphone is unavailable."
                self._local.mic_muted = True
                notices.append(f"Microphone unavailable — listen-only mode ({self._capture_error})")
            if host_muted:
                notices.append("You are muted by the host.")
            payload = self._local_state_payload_locked("join")
            self._last_state_sig = self._state_signature_locked()

        self._send_control(MessageType.VOICE_ROOM, payload)
        self._apply_video_config()
        self._publish_updated()
        for message in notices:
            self._notice(message)
        summary = f"Joined voice room '{room_display_name(room)}'."
        return True, notices[0] if notices else summary

    def leave_room(self, *, notify: bool = True, reason: str = "") -> None:
        with self._lock:
            was_in = bool(self._local.room_id)
            if not was_in:
                return
            room = self._local.room_id
            local_id = self._local.member_id or self._manager.state.local_member_id
            self._remote.clear()
            self._remote_audio_hold.clear()
            self._latest_frames.clear()
            self._local = MemberMediaState(member_id=local_id, room_id="", mic_muted=True)
            self._ptt_mode = False
            self._ptt_active = False
            self._vad_hold_until = 0.0
            self._last_state_sig = None
            self._capture_active = False
            self._playback_active = False
            self._capture_error = ""
            self._playback_error = ""
            self._video_error = ""
            self._drain_frame_queues()
        self._safe_video_stop()
        self._safe_audio_stop()
        if notify and self._manager.state.mode in (TeamConnectionMode.HOSTING, TeamConnectionMode.CLIENT):
            self._send_control(MessageType.VOICE_ROOM, {"action": "leave", "room_id": room})
        self._publish_updated()

    def set_mic_muted(self, muted: bool) -> bool:
        muted = bool(muted)
        start_capture = False
        host_denied = False
        with self._lock:
            if self._shutdown or not self._local.room_id:
                return False
            if not muted:
                if self._host_muted_locked():
                    host_denied = True
                else:
                    self._ptt_mode = False
                    self._ptt_active = False
                    if not self._capture_active:
                        start_capture = True
            if not host_denied:
                self._local.mic_muted = muted
                if muted:
                    self._ptt_active = False
                    self._local.speaking = False
                    self._vad_hold_until = 0.0
        if host_denied:
            self._notice("You are muted by the host.")
            return False
        if start_capture:
            ok, msg = self._audio.start_capture(self.ingest_audio_frame)
            with self._lock:
                self._capture_active = bool(ok)
                self._capture_error = "" if ok else (msg or "Microphone is unavailable.")
                if not ok:
                    self._local.mic_muted = True
            if not ok:
                self._notice(f"Microphone unavailable: {self._capture_error}")
                self._publish_updated()
                return False
        self._send_my_state()
        self._publish_updated()
        return True

    def set_ptt_mode(self, enabled: bool) -> None:
        with self._lock:
            if not self._local.room_id:
                return
            self._ptt_mode = bool(enabled)
            self._ptt_active = False
            self._local.speaking = False
            self._vad_hold_until = 0.0
            if self._ptt_mode:
                self._local.mic_muted = True
            elif not self._host_muted_locked():
                self._local.mic_muted = False
        self._send_my_state()
        self._publish_updated()

    def set_ptt_active(self, active: bool) -> bool:
        active = bool(active)
        retry_capture = False
        host_denied = False
        accept = False
        with self._lock:
            if self._shutdown or not self._local.room_id or not self._ptt_mode:
                return False
            if active and self._host_muted_locked():
                host_denied = True
            else:
                if active and not self._capture_active:
                    retry_capture = True
                self._ptt_active = active
                accept = True
                if not active:
                    self._local.speaking = False
                    self._vad_hold_until = 0.0
        if host_denied:
            self._notice("You are muted by the host.")
            return False
        if not accept:
            return False
        if retry_capture:
            ok, msg = self._audio.start_capture(self.ingest_audio_frame)
            with self._lock:
                self._capture_active = bool(ok)
                self._capture_error = "" if ok else (msg or "Microphone is unavailable.")
                if not ok:
                    self._ptt_active = False
            if not ok:
                self._notice(f"Microphone unavailable: {self._capture_error}")
                self._publish_updated()
                return False
        self._send_my_state()
        self._publish_updated()
        return True

    def set_deafened(self, deafened: bool) -> None:
        deafened = bool(deafened)
        remote_ids: list[str] = []
        with self._lock:
            if not self._local.room_id:
                return
            self._local.deafened = deafened
            if deafened:
                self._local.mic_muted = True
                self._ptt_mode = False
                self._ptt_active = False
                self._local.speaking = False
                self._vad_hold_until = 0.0
                for rs in self._remote.values():
                    rs.speaking = False
                self._remote_audio_hold.clear()
                remote_ids = [mid for mid, rs in self._remote.items() if rs.room_id == self._local.room_id]
        if deafened:
            for mid in remote_ids:
                self._audio.clear_member(mid)
        self._send_my_state()
        self._publish_updated()

    def set_hand_raised(self, raised: bool) -> None:
        with self._lock:
            if not self._local.room_id:
                return
            self._local.hand_raised = bool(raised)
        self._send_my_state()
        self._publish_updated()

    def set_noise_gate(self, enabled: bool, threshold_db: Optional[float] = None) -> None:
        with self._lock:
            self._noise_gate_enabled = bool(enabled)
            if threshold_db is not None:
                self._noise_gate_db = max(-80.0, min(-10.0, float(threshold_db)))
        self._publish_updated()

    def set_quality(self, mode: str) -> None:
        mode = mode if mode in QUALITY_PRESETS else "auto"
        with self._lock:
            self._quality = mode
            if self._shutdown or not self._local.room_id:
                return
            cfg = self._effective_video_config_locked()
        try:
            self._video.update_config(**cfg)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to update video config")
        self._publish_updated()

    def set_member_volume(self, member_id: str, volume: float) -> None:
        vol = max(0.0, min(2.0, float(volume)))
        with self._lock:
            rs = self._remote.get(member_id)
            if rs is None:
                return
            rs.volume = vol
        try:
            self._audio.set_member_volume(member_id, vol)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to set member volume")
        self._publish_updated()

    def set_video_source(self, source: str) -> tuple[bool, str]:
        source = source if source in (VIDEO_STREAM_CAMERA, VIDEO_STREAM_SCREEN) else ""
        with self._lock:
            if self._shutdown or not self._local.room_id:
                msg = "Join a voice room first."
                room_missing = True
                host_denied = False
                same_source = False
            else:
                room_missing = False
                if self._local.video_source == source:
                    same_source = True
                    host_denied = False
                else:
                    same_source = False
                    # Disabling a stream is always allowed, even while host-muted.
                    host_denied = bool(source) and self._host_muted_locked()
        if room_missing:
            msg = "Join a voice room first."
            self._notice(msg)
            return False, msg
        if same_source:
            return True, "Already active."
        if host_denied:
            msg = "You are muted by the host."
            self._notice(msg)
            return False, msg
        if source == VIDEO_STREAM_CAMERA and not self._manager.can_local(Action.SEND_VIDEO):
            msg = "Your role does not allow sharing camera video."
            self._notice(msg)
            return False, msg
        if source == VIDEO_STREAM_SCREEN and not self._manager.can_local(Action.SHARE_SCREEN):
            msg = "Your role does not allow screen sharing."
            self._notice(msg)
            return False, msg

        # Stop whichever stream may be active before switching.
        self._safe_video_stop()
        if not source:
            with self._lock:
                self._local.video_source = ""
                self._video_error = ""
            self._apply_video_config()
            self._send_my_state()
            self._publish_updated()
            return True, "Video stopped."

        with self._lock:
            self._local.video_source = source
            self._video_error = ""
            cfg = self._effective_video_config_locked()
        try:
            self._video.update_config(**cfg)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to update video config")
        # Announce the stream before the first frame leaves the sender.
        self._send_my_state()
        self._publish_updated()

        if source == VIDEO_STREAM_CAMERA:
            ok, msg = self._video.start_camera(
                self._on_video_backend_frame, camera_index=0, **cfg
            )
        else:
            ok, msg = self._video.start_screen(
                self._on_video_backend_frame, screen_index=0, **cfg
            )
        if not ok:
            error = msg or "Video source is unavailable."
            with self._lock:
                self._local.video_source = ""
                self._video_error = error
            self._apply_video_config()
            self._send_my_state()
            self._publish_updated()
            self._notice(error)
            return False, error
        return True, msg or "Video started."

    def toggle_camera(self) -> tuple[bool, str]:
        current = self.local_snapshot().video_source
        return self.set_video_source("" if current == VIDEO_STREAM_CAMERA else VIDEO_STREAM_CAMERA)

    def toggle_screen(self) -> tuple[bool, str]:
        current = self.local_snapshot().video_source
        return self.set_video_source("" if current == VIDEO_STREAM_SCREEN else VIDEO_STREAM_SCREEN)

    # ── frame ingestion (hardware callbacks / tests) ─────────────────────
    def ingest_audio_frame(self, pcm: bytes) -> None:
        """Consume one 20 ms canonical PCM frame from the microphone (or a test source)."""
        if not isinstance(pcm, (bytes, bytearray, memoryview)):
            return
        pcm = bytes(pcm)
        if len(pcm) != AUDIO_FRAME_BYTES:
            return
        payload: Optional[dict[str, Any]] = None
        changed_speaking = False
        with self._lock:
            if self._shutdown or not self._local.room_id:
                return
            now = time.time()
            if not self._is_transmitting_locked():
                if self._local.speaking:
                    self._local.speaking = False
                    changed_speaking = True
                self._vad_hold_until = 0.0
            else:
                level = rms_dbfs(pcm)
                gate_on = self._noise_gate_enabled
                gate_threshold = self._noise_gate_db
                vad_threshold = gate_threshold if gate_on else VAD_DEFAULT_THRESHOLD_DB
                if level >= vad_threshold:
                    self._vad_hold_until = now + VAD_HOLD_SEC
                gated = gate_on and level < gate_threshold
                speaking_now = (now < self._vad_hold_until) and not gated
                if self._local.speaking != speaking_now:
                    self._local.speaking = speaking_now
                    changed_speaking = True
                if not gated:
                    seq = self._audio_seq
                    self._audio_seq += 1
                    payload = {
                        "room_id": self._local.room_id,
                        "seq": seq,
                        "ts": int(now * 1000),
                        "sr": AUDIO_SAMPLE_RATE,
                        "ch": 1,
                        "fmt": "s16le",
                    }
        if changed_speaking:
            self._send_my_state()
        if payload is not None:
            self._enqueue_audio(payload, pcm)

    def _on_video_backend_frame(self, jpeg: bytes, width: int, height: int) -> None:
        if not jpeg:
            return
        raw = bytes(jpeg)
        with self._lock:
            if self._shutdown or not self._local.room_id:
                return
            stream = self._local.video_source
            if stream not in (VIDEO_STREAM_CAMERA, VIDEO_STREAM_SCREEN):
                return
            if self._host_muted_locked():
                return
            if len(raw) > MAX_VIDEO_FRAME_BYTES:
                self._stats["video_dropped"] += 1
                return
            seq = self._video_seq
            self._video_seq += 1
            payload = {
                "room_id": self._local.room_id,
                "stream": stream,
                "seq": seq,
                "ts": int(time.time() * 1000),
                "mime": "image/jpeg",
                "width": int(width or 0),
                "height": int(height or 0),
            }
        self._enqueue_video(payload, raw)
        get_bus().publish(
            "team.voice.local_preview",
            {"active": True, "stream": stream, "data": raw, "width": int(width or 0), "height": int(height or 0)},
            source="team.media",
        )

    # ── outgoing frame queues / sender worker ───────────────────────────
    def _enqueue_audio(self, payload: dict[str, Any], pcm: bytes) -> bool:
        item = (MessageType.VOICE_AUDIO, payload, pcm)
        try:
            self._audio_q.put_nowait(item)
        except queue.Full:
            with self._lock:
                self._stats["audio_dropped"] += 1
            return False
        with self._lock:
            self._stats["audio_queued"] += 1
        self._wake.set()
        return True

    def _enqueue_video(self, payload: dict[str, Any], jpeg: bytes) -> bool:
        item = (MessageType.VOICE_VIDEO, payload, jpeg)
        try:
            self._video_q.put_nowait(item)
        except queue.Full:
            # Video frames are disposable: drop the oldest queued frame.
            with self._lock:
                self._stats["video_dropped"] += 1
            try:
                self._video_q.get_nowait()
            except queue.Empty:
                pass
            try:
                self._video_q.put_nowait(item)
            except queue.Full:
                return False
        with self._lock:
            self._stats["video_queued"] += 1
        self._wake.set()
        return True

    def _send_loop(self) -> None:
        while True:
            self._wake.wait(0.25)
            self._wake.clear()
            if self._stop_worker.is_set():
                break
            while True:
                item = None
                try:
                    item = self._audio_q.get_nowait()
                except queue.Empty:
                    try:
                        item = self._video_q.get_nowait()
                    except queue.Empty:
                        item = None
                if item is None:
                    break
                msg_type, payload, raw = item
                try:
                    self._transmit_media(msg_type, payload, raw)
                except Exception:  # noqa: BLE001
                    logger.exception("Failed to transmit media frame")

    def _transmit_media(self, msg_type: MessageType, payload: dict[str, Any], raw: bytes) -> None:
        state = self._manager.state
        if state.mode not in (TeamConnectionMode.HOSTING, TeamConnectionMode.CLIENT):
            return
        local_id = state.local_member_id
        if not local_id:
            return
        with self._lock:
            if self._shutdown or not self._local.room_id:
                return
            if payload.get("room_id") != self._local.room_id:
                return
            if msg_type == MessageType.VOICE_AUDIO and not self._is_transmitting_locked():
                return
            if msg_type == MessageType.VOICE_VIDEO:
                if self._host_muted_locked():
                    return
                if payload.get("stream") != self._local.video_source:
                    return
        wire_payload = dict(payload)
        wire_payload["data_b64"] = base64.b64encode(raw).decode("ascii")
        env = create_message(msg_type, local_id, wire_payload)
        try:
            ok = bool(self._manager.send_message(env))
        except Exception:  # noqa: BLE001
            logger.exception("Failed to send media frame")
            ok = False
        with self._lock:
            if msg_type == MessageType.VOICE_AUDIO:
                if ok:
                    self._stats["audio_sent"] += 1
            elif ok:
                self._stats["video_sent"] += 1

    def _housekeeping_loop(self) -> None:
        while not self._stop_house.wait(0.15):
            now = time.time()
            expired = False
            with self._lock:
                for mid, until in list(self._remote_audio_hold.items()):
                    if now >= until:
                        self._remote_audio_hold.pop(mid, None)
                        rs = self._remote.get(mid)
                        if rs is not None and rs.speaking:
                            rs.speaking = False
                            expired = True
            if expired:
                self._publish_updated()

    # ── incoming messages ────────────────────────────────────────────────
    def _on_network_message(self, env: MessageEnvelope) -> None:
        if self._shutdown:
            return
        mt = env.msg_type
        if mt in (
            MessageType.MEMBER_MUTED.value,
            MessageType.MEMBER_WATCH_CHANGED.value,
            MessageType.MEMBER_LEFT.value,
            MessageType.MEMBER_KICKED.value,
            MessageType.MEMBER_BANNED.value,
            MessageType.MEMBER_ROLE_CHANGED.value,
        ):
            self._handle_member_event(env)
            return
        if mt not in (
            MessageType.VOICE_ROOM.value,
            MessageType.VOICE_AUDIO.value,
            MessageType.VOICE_VIDEO.value,
        ):
            return
        state = self._manager.state
        local_id = state.local_member_id
        if not local_id or env.sender_id == local_id:
            return  # own echo
        if state.get_member(env.sender_id) is None:
            return
        if mt == MessageType.VOICE_ROOM.value:
            self._handle_room_message(env)
        elif mt == MessageType.VOICE_AUDIO.value:
            self._handle_audio_message(env)
        else:
            self._handle_video_message(env)

    def _handle_member_event(self, env: MessageEnvelope) -> None:
        payload = env.payload if isinstance(env.payload, dict) else {}
        target = str(payload.get("member_id") or "")
        local_id = self._manager.state.local_member_id
        mt = env.msg_type
        if mt == MessageType.MEMBER_MUTED.value:
            muted = bool(payload.get("muted"))
            if target and target == local_id:
                if muted:
                    self._dispatch_main(self._apply_host_mute)
                else:
                    self._dispatch_main(self._notify_unmuted_by_host)
                return
            changed = False
            with self._lock:
                rs = self._remote.get(target)
                if rs is not None and muted:
                    rs.mic_muted = True
                    rs.speaking = False
                    rs.video_source = ""
                    self._remote_audio_hold.pop(target, None)
                    self._latest_frames.pop(target, None)
                    changed = True
            if muted:
                self._audio.clear_member(target)
            if changed:
                self._publish_updated()
            return

        if mt in (
            MessageType.MEMBER_LEFT.value,
            MessageType.MEMBER_KICKED.value,
            MessageType.MEMBER_BANNED.value,
        ):
            if target and target == local_id:
                if mt != MessageType.MEMBER_LEFT.value:
                    self._dispatch_main(self._force_leave_local)
                return
            removed = None
            with self._lock:
                removed = self._remote.pop(target, None)
                self._remote_audio_hold.pop(target, None)
                self._latest_frames.pop(target, None)
            if removed is not None:
                self._audio.remove_member(target)
                self._apply_video_config()
                self._publish_updated()
            return

        if mt == MessageType.MEMBER_WATCH_CHANGED.value:
            allowed = bool(payload.get("watch_allowed", payload.get("allowed", True)))
            if target and target == local_id:
                self._dispatch_main(lambda a=allowed: self._apply_watch_policy(a))
            return

        if mt == MessageType.MEMBER_ROLE_CHANGED.value:
            if target and target == local_id:
                self._dispatch_main(self._enforce_local_permissions)

    def _apply_watch_policy(self, allowed: bool) -> None:
        """Apply a host watch-permission change (main thread)."""
        allowed = bool(allowed)
        with self._lock:
            if self._shutdown:
                return
            if not allowed:
                self._latest_frames.clear()
                for rs in self._remote.values():
                    rs.video_source = ""
            room = self._local.room_id
        if not allowed:
            self._notice("The host blocked you from watching shared screens and cameras.")
        else:
            self._notice("The host allowed you to watch shared screens and cameras again.")
        self._publish_updated()
        if allowed and room:
            self._send_control(MessageType.VOICE_ROOM, {"action": "sync", "room_id": room})

    def _apply_host_mute(self) -> None:
        with self._lock:
            if self._shutdown or not self._local.room_id:
                return
            self._local.mic_muted = True
            self._ptt_mode = False
            self._ptt_active = False
            self._local.speaking = False
            self._vad_hold_until = 0.0
            had_video = bool(self._local.video_source)
        if had_video:
            self.set_video_source("")
        self._send_my_state(force=True)
        self._notice("You were muted by the host.")
        self._publish_updated()

    def _notify_unmuted_by_host(self) -> None:
        if self._local.room_id:
            self._notice("The host unmuted you. You can unmute your microphone again.")
            self._publish_updated()

    def _force_leave_local(self) -> None:
        if self._local.room_id:
            self.leave_room(notify=False)

    def _enforce_local_permissions(self) -> None:
        if self._shutdown or not self._local.room_id:
            return
        if not self._manager.can_local(Action.JOIN_VOICE):
            self.leave_room(notify=False)
            self._notice("Your role no longer allows joining voice rooms.")
            return
        if not self._manager.can_local(Action.SEND_VOICE):
            if not self._local.mic_muted or self._ptt_active:
                self.set_mic_muted(True)
        source = self.local_snapshot().video_source
        if source == VIDEO_STREAM_CAMERA and not self._manager.can_local(Action.SEND_VIDEO):
            self.set_video_source("")
        elif source == VIDEO_STREAM_SCREEN and not self._manager.can_local(Action.SHARE_SCREEN):
            self.set_video_source("")

    def _handle_room_message(self, env: MessageEnvelope) -> None:
        payload = env.payload if isinstance(env.payload, dict) else {}
        action = str(payload.get("action") or "")
        sender = env.sender_id
        if action == "sync":
            with self._lock:
                in_room = bool(self._local.room_id)
            if in_room:
                self._send_my_state(force=True)
            return
        if action == "leave":
            removed = None
            with self._lock:
                removed = self._remote.pop(sender, None)
                self._remote_audio_hold.pop(sender, None)
                self._latest_frames.pop(sender, None)
            if removed is not None:
                self._audio.remove_member(sender)
                self._apply_video_config()
                self._publish_updated()
            return
        if action not in ("join", "state"):
            return
        room = _clean_incoming_room(payload.get("room_id"))
        if not room:
            return
        now = time.time()
        video_source = str(payload.get("video_source") or "")
        if video_source not in (VIDEO_STREAM_CAMERA, VIDEO_STREAM_SCREEN):
            video_source = ""
        if video_source and not self._local_watch_allowed_locked():
            video_source = ""
        reply_needed = False
        left_our_room = False
        joined_our_room = False
        with self._lock:
            if self._shutdown:
                return
            local_room = self._local.room_id
            prev = self._remote.get(sender)
            remote_state = MemberMediaState(
                member_id=sender,
                room_id=room,
                mic_muted=bool(payload.get("mic_muted", True)),
                deafened=bool(payload.get("deafened", False)),
                video_source=video_source,
                speaking=bool(payload.get("speaking", False)),
                hand_raised=bool(payload.get("hand_raised", False)),
                joined_at=prev.joined_at if (prev is not None and prev.room_id == room) else now,
                volume=prev.volume if prev is not None else 1.0,
            )
            self._remote[sender] = remote_state
            joined_our_room = room == local_room and (prev is None or prev.room_id != room)
            left_our_room = prev is not None and prev.room_id == local_room and room != local_room
            if video_source == "" or (prev is not None and prev.video_source != video_source):
                self._latest_frames.pop(sender, None)
            if room != local_room or not remote_state.speaking:
                self._remote_audio_hold.pop(sender, None)
            reply_needed = bool(action == "join" and room == local_room and local_room)
        if left_our_room:
            self._audio.clear_member(sender)
        if reply_needed:
            self._send_my_state(force=True)
        if joined_our_room or left_our_room:
            self._apply_video_config()
        self._publish_updated()

    def _handle_audio_message(self, env: MessageEnvelope) -> None:
        payload = env.payload if isinstance(env.payload, dict) else {}
        sender = env.sender_id
        volume = 0.0
        changed = False
        pcm: Optional[bytes] = None
        with self._lock:
            local_room = self._local.room_id
            if self._shutdown or not local_room or self._local.deafened:
                return
            if _clean_incoming_room(payload.get("room_id")) != local_room:
                return
            rs = self._remote.get(sender)
            if rs is None or rs.room_id != local_room:
                return
            prof = self._manager.state.get_member(sender)
            if prof is not None and prof.muted:
                return
            data_b64 = payload.get("data_b64")
            if not isinstance(data_b64, str) or not data_b64 or len(data_b64) > MAX_AUDIO_FRAME_B64:
                return
            try:
                decoded = base64.b64decode(data_b64.encode("ascii"), validate=True)
            except Exception:  # noqa: BLE001
                return
            if len(decoded) != AUDIO_FRAME_BYTES:
                return
            pcm = decoded
            volume = rs.volume
            self._remote_audio_hold[sender] = time.time() + REMOTE_AUDIO_HOLD_SEC
            if not rs.speaking:
                rs.speaking = True
                changed = True
        if pcm is not None and volume > 0.0:
            try:
                self._audio.play_frame(sender, pcm)
            except Exception:  # noqa: BLE001
                logger.exception("Failed to enqueue playback frame")
        if changed:
            self._publish_updated()

    def _handle_video_message(self, env: MessageEnvelope) -> None:
        payload = env.payload if isinstance(env.payload, dict) else {}
        sender = env.sender_id
        with self._lock:
            local_room = self._local.room_id
            if self._shutdown or not local_room:
                return
            if _clean_incoming_room(payload.get("room_id")) != local_room:
                return
            rs = self._remote.get(sender)
            if rs is None or rs.room_id != local_room:
                return
            prof = self._manager.state.get_member(sender)
            if prof is not None and prof.muted:
                return
            if not self._local_watch_allowed_locked():
                return
            stream = str(payload.get("stream") or "")
            if stream not in (VIDEO_STREAM_CAMERA, VIDEO_STREAM_SCREEN):
                return
            if rs.video_source != stream:
                return
            mime = str(payload.get("mime") or "image/jpeg").lower()
            if mime not in ("image/jpeg", "image/jpg"):
                return
            data_b64 = payload.get("data_b64")
            if not isinstance(data_b64, str) or not data_b64 or len(data_b64) > MAX_VIDEO_FRAME_B64:
                return
            try:
                raw = base64.b64decode(data_b64.encode("ascii"), validate=True)
            except Exception:  # noqa: BLE001
                return
            if not raw or len(raw) > MAX_VIDEO_FRAME_BYTES:
                return
            if not (len(raw) > 4 and raw[:2] == b"\xff\xd8" and raw[-2:] == b"\xff\xd9"):
                return
            try:
                width = int(payload.get("width") or 0)
                height = int(payload.get("height") or 0)
            except (TypeError, ValueError):
                width, height = 0, 0
            now = time.time()
            rs.last_frame_at = now
            self._latest_frames[sender] = {
                "data": raw,
                "stream": stream,
                "width": width,
                "height": height,
                "ts": now,
            }
            self._stats.setdefault("video_received", 0)
            self._stats["video_received"] += 1
        get_bus().publish(
            "team.voice.frame",
            {
                "member_id": sender,
                "stream": stream,
                "data": raw,
                "width": width,
                "height": height,
            },
            source="team.media",
        )

    # ── lifecycle ────────────────────────────────────────────────────────
    def shutdown(self) -> None:
        if self._shutdown:
            return
        try:
            self.leave_room(notify=True)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to leave voice room during shutdown")
        with self._lock:
            self._shutdown = True
        self._stop_worker.set()
        self._wake.set()
        if self._sender_thread.is_alive():
            self._sender_thread.join(timeout=1.0)
        self._stop_house.set()
        if self._housekeeper_thread.is_alive():
            self._housekeeper_thread.join(timeout=0.6)
        try:
            get_bus().unsubscribe("team.state_changed", self._bus_handler)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._manager.remove_message_listener(self._on_network_message)
        except Exception:  # noqa: BLE001
            pass
        for backend in (self._video, self._audio):
            try:
                backend.shutdown()
            except Exception:  # noqa: BLE001
                logger.exception("Failed to shut down media backend")


_media_service: Optional[MediaService] = None
_media_service_lock = threading.Lock()


def get_media_service() -> MediaService:
    """Return the process-wide MediaService singleton."""
    global _media_service
    if _media_service is None:
        with _media_service_lock:
            if _media_service is None:
                _media_service = MediaService()
    return _media_service
