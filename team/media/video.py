"""
Camera & screen-share video pipeline for DevRoom Team.

Frames are downscaled and JPEG-compressed before being relayed through the
LAN protocol (which is JSON + base64 over TCP).  ``encode_qimage_jpeg`` keeps
every frame under the protocol's byte budget by stepping quality / resolution
down, and ``QtVideoBackend`` throttles capture to the configured frame rate so
large calls stay lightweight.

QtMultimedia is imported lazily so tests and headless environments can use the
service without cameras or screens.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Optional

from team.protocol import MAX_VIDEO_FRAME_B64

logger = logging.getLogger(__name__)

# Raw JPEG budget derived from the wire (base64) guard in team.protocol.
MAX_VIDEO_FRAME_BYTES = (MAX_VIDEO_FRAME_B64 // 4) * 3 - 64  # ~337 KB

VIDEO_STREAM_CAMERA = "camera"
VIDEO_STREAM_SCREEN = "screen"
VIDEO_STREAMS = (VIDEO_STREAM_CAMERA, VIDEO_STREAM_SCREEN)

FrameCallback = Callable[[bytes, int, int], None]  # (jpeg_bytes, width, height)


def encode_qimage_jpeg(
    image,
    max_width: int,
    max_height: int,
    quality: int,
    max_bytes: int = MAX_VIDEO_FRAME_BYTES,
) -> tuple[bytes, int, int]:
    """Scale a QImage down to the requested box and encode it as JPEG.

    Returns ``(jpeg_bytes, width, height)`` or ``(b"", 0, 0)`` when encoding
    fails or the frame cannot fit under ``max_bytes``.
    """
    if image is None or image.isNull():
        return b"", 0, 0
    try:
        from PySide6.QtCore import QBuffer, QIODevice, Qt
        from PySide6.QtGui import QImage
    except Exception:  # noqa: BLE001
        return b"", 0, 0

    max_w = max(64, int(max_width))
    max_h = max(48, int(max_height))
    img = QImage(image)
    if img.width() > max_w or img.height() > max_h:
        img = img.scaled(
            max_w,
            max_h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    if img.isNull():
        return b"", 0, 0

    q = max(20, min(95, int(quality)))
    last_data = b""
    for _attempt in range(8):
        buffer = QBuffer()
        if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
            return b"", 0, 0
        ok = img.save(buffer, "JPEG", q)
        data = bytes(buffer.data())
        buffer.close()
        if not ok or not data:
            return b"", 0, 0
        last_data = data
        if len(data) <= max_bytes:
            return data, int(img.width()), int(img.height())
        if q > 35:
            q = max(30, q - 14)
            continue
        # Quality floor reached: shrink the image and try again.
        new_w = int(img.width() * 0.8)
        new_h = int(img.height() * 0.8)
        if new_w < 96 or new_h < 54:
            break
        img = img.scaled(
            new_w,
            new_h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        q = max(35, quality - 10)
    return b"", 0, 0


class VideoBackend:
    """Abstract camera / screen-share backend."""

    def start_camera(
        self,
        on_frame: FrameCallback,
        *,
        fps: float,
        max_width: int,
        max_height: int,
        quality: int,
        camera_index: int = 0,
    ) -> tuple[bool, str]:
        raise NotImplementedError

    def stop_camera(self) -> None:
        raise NotImplementedError

    def start_screen(
        self,
        on_frame: FrameCallback,
        *,
        fps: float,
        max_width: int,
        max_height: int,
        quality: int,
        screen_index: int = 0,
    ) -> tuple[bool, str]:
        raise NotImplementedError

    def stop_screen(self) -> None:
        raise NotImplementedError

    def update_config(
        self,
        *,
        fps: Optional[float] = None,
        max_width: Optional[int] = None,
        max_height: Optional[int] = None,
        quality: Optional[int] = None,
    ) -> None:
        """Update throttling / encoding settings for the active stream (or next one)."""
        return None

    def list_cameras(self) -> list[str]:
        return []

    def shutdown(self) -> None:
        try:
            self.stop_camera()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.stop_screen()
        except Exception:  # noqa: BLE001
            pass


class NullVideoBackend(VideoBackend):
    """Fallback used when QtMultimedia / capture devices are unavailable."""

    def start_camera(self, on_frame, *, fps, max_width, max_height, quality, camera_index=0):
        return False, "Camera capture is unavailable."

    def stop_camera(self) -> None:
        return None

    def start_screen(self, on_frame, *, fps, max_width, max_height, quality, screen_index=0):
        return False, "Screen sharing is unavailable."

    def stop_screen(self) -> None:
        return None


class QtVideoBackend(VideoBackend):
    """QtMultimedia camera + QScreen capture backend with throttled JPEG output."""

    def __init__(
        self,
        *,
        fps: float = 4.0,
        max_width: int = 320,
        max_height: int = 240,
        quality: int = 55,
    ) -> None:
        self._lock = threading.RLock()
        self._fps = max(0.5, float(fps))
        self._max_width = max(64, int(max_width))
        self._max_height = max(48, int(max_height))
        self._quality = max(20, min(95, int(quality)))

        self._callback: Optional[FrameCallback] = None
        self._last_emit = 0.0
        self._active_stream = ""

        self._camera = None
        self._session = None
        self._sink = None
        self._screen = None
        self._screen_timer = None

    def update_config(
        self,
        *,
        fps: Optional[float] = None,
        max_width: Optional[int] = None,
        max_height: Optional[int] = None,
        quality: Optional[int] = None,
    ) -> None:
        with self._lock:
            if fps is not None:
                self._fps = max(0.5, float(fps))
            if max_width is not None:
                self._max_width = max(64, int(max_width))
            if max_height is not None:
                self._max_height = max(48, int(max_height))
            if quality is not None:
                self._quality = max(20, min(95, int(quality)))

    def _emit_jpeg(self, image) -> None:
        with self._lock:
            cb = self._callback
            max_w, max_h, q = self._max_width, self._max_height, self._quality
        if cb is None:
            return
        data, w, h = encode_qimage_jpeg(image, max_w, max_h, q, MAX_VIDEO_FRAME_BYTES)
        if not data:
            return
        try:
            cb(data, w, h)
        except Exception:  # noqa: BLE001
            logger.exception("Video frame callback failed")

    # ── camera ───────────────────────────────────────────────────────────
    def list_cameras(self) -> list[str]:
        try:
            from PySide6.QtMultimedia import QMediaDevices

            return [str(d.description() or "Camera") for d in QMediaDevices.videoInputs()]
        except Exception:  # noqa: BLE001
            return []

    def start_camera(
        self,
        on_frame: FrameCallback,
        *,
        fps: float,
        max_width: int,
        max_height: int,
        quality: int,
        camera_index: int = 0,
    ) -> tuple[bool, str]:
        self.stop_camera()
        try:
            from PySide6.QtMultimedia import QCamera, QMediaCaptureSession, QMediaDevices, QVideoSink
        except Exception as exc:  # noqa: BLE001
            return False, f"QtMultimedia camera support is unavailable ({exc})."
        try:
            devices = QMediaDevices.videoInputs()
            if not devices:
                return False, "No camera was found."
            idx = camera_index if 0 <= int(camera_index) < len(devices) else 0
            device = devices[idx]
            camera = QCamera(device)
            session = QMediaCaptureSession()
            sink = QVideoSink()
            session.setCamera(camera)
            session.setVideoSink(sink)
            with self._lock:
                self._callback = on_frame
                self._fps = max(0.5, float(fps))
                self._max_width = max(64, int(max_width))
                self._max_height = max(48, int(max_height))
                self._quality = max(20, min(95, int(quality)))
                self._last_emit = 0.0
                self._active_stream = VIDEO_STREAM_CAMERA
                self._camera = camera
                self._session = session
                self._sink = sink
            sink.videoFrameChanged.connect(self._on_video_frame)
            camera.start()
            return True, f"Camera: {device.description() or 'Camera'}"
        except Exception as exc:  # noqa: BLE001
            logger.exception("Failed to start Qt camera")
            self.stop_camera()
            return False, f"Camera error: {exc}"

    def _on_video_frame(self, frame) -> None:
        with self._lock:
            if self._active_stream != VIDEO_STREAM_CAMERA or self._callback is None:
                return
            now = time.monotonic()
            if now - self._last_emit < (1.0 / self._fps):
                return
            self._last_emit = now
        try:
            image = frame.toImage()
        except Exception:  # noqa: BLE001
            return
        if image is None or image.isNull():
            return
        self._emit_jpeg(image)

    def stop_camera(self) -> None:
        with self._lock:
            camera, session, sink = self._camera, self._session, self._sink
            self._camera = None
            self._session = None
            self._sink = None
            if self._active_stream == VIDEO_STREAM_CAMERA:
                self._active_stream = ""
                self._callback = None
        if sink is not None:
            try:
                sink.videoFrameChanged.disconnect(self._on_video_frame)
            except Exception:  # noqa: BLE001
                pass
        if camera is not None:
            try:
                camera.stop()
            except Exception:  # noqa: BLE001
                pass
        for obj in (camera, session, sink):
            if obj is not None:
                try:
                    obj.deleteLater()
                except Exception:  # noqa: BLE001
                    pass

    # ── screen share ─────────────────────────────────────────────────────
    def start_screen(
        self,
        on_frame: FrameCallback,
        *,
        fps: float,
        max_width: int,
        max_height: int,
        quality: int,
        screen_index: int = 0,
    ) -> tuple[bool, str]:
        self.stop_screen()
        try:
            from PySide6.QtCore import Qt, QTimer
            from PySide6.QtGui import QGuiApplication
        except Exception as exc:  # noqa: BLE001
            return False, f"Qt screen capture support is unavailable ({exc})."
        try:
            screens = QGuiApplication.screens()
            if not screens:
                return False, "No screen was found to share."
            idx = screen_index if 0 <= int(screen_index) < len(screens) else 0
            screen = screens[idx]
            with self._lock:
                self._callback = on_frame
                self._fps = max(0.5, float(fps))
                self._max_width = max(64, int(max_width))
                self._max_height = max(48, int(max_height))
                self._quality = max(20, min(95, int(quality)))
                self._last_emit = 0.0
                self._active_stream = VIDEO_STREAM_SCREEN
                self._screen = screen
            timer = QTimer()
            timer.setTimerType(Qt.TimerType.CoarseTimer)
            # Poll at 10 Hz and throttle to the configured fps, so adaptive
            # quality changes never have to restart the timer.
            timer.setInterval(100)
            timer.timeout.connect(self._grab_screen)
            timer.start()
            self._screen_timer = timer
            self._grab_screen()
            return True, f"Sharing screen: {screen.name() or 'Display'}"
        except Exception as exc:  # noqa: BLE001
            logger.exception("Failed to start screen sharing")
            self.stop_screen()
            return False, f"Screen share error: {exc}"

    def _grab_screen(self) -> None:
        with self._lock:
            screen = self._screen
            if self._active_stream != VIDEO_STREAM_SCREEN or self._callback is None or screen is None:
                return
            now = time.monotonic()
            if self._last_emit and (now - self._last_emit) < (1.0 / self._fps):
                return
            self._last_emit = now
        try:
            pixmap = screen.grabWindow(0)
            if pixmap.isNull():
                return
            image = pixmap.toImage()
        except Exception:  # noqa: BLE001
            logger.exception("Screen capture failed")
            return
        if image is None or image.isNull():
            return
        self._emit_jpeg(image)

    def stop_screen(self) -> None:
        with self._lock:
            timer = self._screen_timer
            self._screen_timer = None
            self._screen = None
            if self._active_stream == VIDEO_STREAM_SCREEN:
                self._active_stream = ""
                self._callback = None
        if timer is not None:
            try:
                timer.stop()
                timer.deleteLater()
            except Exception:  # noqa: BLE001
                pass

    def shutdown(self) -> None:
        super().shutdown()


def create_default_video_backend() -> VideoBackend:
    """Return the Qt video backend when available, otherwise a null backend."""
    try:
        import PySide6.QtMultimedia  # noqa: F401
    except Exception:  # noqa: BLE001
        return NullVideoBackend()
    return QtVideoBackend()
