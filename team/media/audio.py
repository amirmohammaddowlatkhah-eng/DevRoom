"""
Voice audio pipeline for DevRoom Team.

The wire format is deliberately simple and dependency-free: 16 kHz mono
signed 16-bit little-endian PCM in 20 ms frames (320 samples / 640 bytes).
That keeps latency low over the existing TCP relay and lets the mixer stay in
pure Python, while ``CaptureConverter`` / ``PlaybackConverter`` transparently
adapt to whatever rate / channel count / sample format the OS audio device
offers (for example 48 kHz stereo float on Windows WASAPI).

The QtMultimedia objects are imported lazily so the rest of the engine (and
the test-suite) can run without touching audio hardware.
"""
from __future__ import annotations

import array
import logging
import math
import threading
import time
from typing import Callable, Optional

logger = logging.getLogger(__name__)

# ── Canonical wire format ────────────────────────────────────────────────────
AUDIO_SAMPLE_RATE = 16000
AUDIO_CHANNELS = 1
AUDIO_SAMPLE_WIDTH = 2
AUDIO_FRAME_MS = 20
AUDIO_SAMPLES_PER_FRAME = AUDIO_SAMPLE_RATE * AUDIO_FRAME_MS // 1000  # 320
AUDIO_FRAME_BYTES = AUDIO_SAMPLES_PER_FRAME * AUDIO_CHANNELS * AUDIO_SAMPLE_WIDTH  # 640

_SILENCE_FRAME = b"\x00" * AUDIO_FRAME_BYTES

VolumeChangeCallback = Callable[[str, bytes], None]


# ── PCM helpers ──────────────────────────────────────────────────────────────
def rms_dbfs(pcm: bytes) -> float:
    """Return the RMS level of 16-bit mono PCM in dBFS (-120 for silence)."""
    if not pcm or len(pcm) < 2:
        return -120.0
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    if not samples:
        return -120.0
    total = 0
    for s in samples:
        total += s * s
    rms = math.sqrt(total / len(samples)) / 32768.0
    if rms <= 1e-6:
        return -120.0
    return 20.0 * math.log10(rms)


def clamp_sample(value: float) -> int:
    if value >= 32767:
        return 32767
    if value <= -32768:
        return -32768
    return int(round(value))


def _format_name(sample_format: object) -> str:
    """Normalize a Qt QAudioFormat.SampleFormat (or string) to a short token."""
    raw = str(getattr(sample_format, "name", sample_format)).lower()
    if "float" in raw:
        return "float"
    if "int32" in raw or "s32" in raw:
        return "int32"
    if "uint8" in raw or "u8" in raw:
        return "uint8"
    return "int16"


_SAMPLE_WIDTHS = {"int16": 2, "float": 4, "int32": 4, "uint8": 1}


class PcmResampler:
    """Streaming mono linear-interpolation resampler (float samples in/out).

    State is carried between calls so arbitrary chunk boundaries produce the
    same output as one continuous stream.
    """

    def __init__(self, src_rate: int, dst_rate: int) -> None:
        self.src_rate = max(1, int(src_rate))
        self.dst_rate = max(1, int(dst_rate))
        self._step = self.src_rate / float(self.dst_rate)
        self._pos = 0.0
        self._prev = 0.0

    def process(self, samples: list[float]) -> list[float]:
        n = len(samples)
        if n == 0:
            return []
        if self.src_rate == self.dst_rate:
            return [float(s) for s in samples]

        step = self._step
        pos = self._pos
        prev = self._prev
        out: list[float] = []
        while True:
            i0 = math.floor(pos)
            frac = pos - i0
            if frac == 0.0:
                if i0 >= n:
                    break
                out.append(prev if i0 == -1 else float(samples[i0]))
                pos += step
                continue
            i1 = i0 + 1
            if i1 >= n:
                break
            a = prev if i0 == -1 else float(samples[i0])
            b = float(samples[i1])
            out.append(a + (b - a) * frac)
            pos += step
        self._pos = pos - n
        self._prev = float(samples[-1])
        return out


class CaptureConverter:
    """Convert arbitrary device PCM chunks into canonical 16 kHz mono S16LE frames."""

    def __init__(self, sample_rate: int, channels: int, sample_format: object) -> None:
        self.src_rate = max(1, int(sample_rate))
        self.channels = max(1, int(channels))
        self.fmt = _format_name(sample_format)
        self._sample_width = _SAMPLE_WIDTHS[self.fmt]
        self._frame_bytes_in = self.channels * self._sample_width
        self._raw = bytearray()
        self._out = bytearray()
        self._passthrough = (
            self.src_rate == AUDIO_SAMPLE_RATE and self.channels == 1 and self.fmt == "int16"
        )
        self._resampler = (
            None if self.src_rate == AUDIO_SAMPLE_RATE else PcmResampler(self.src_rate, AUDIO_SAMPLE_RATE)
        )

    def _decode_mono(self, raw: bytes) -> list[float]:
        ch = self.channels
        fmt = self.fmt
        if fmt == "int16":
            arr = array.array("h")
            arr.frombytes(raw)
            if ch == 1:
                return [float(v) for v in arr]
            out: list[float] = []
            inv = 1.0 / ch
            for i in range(0, len(arr) - ch + 1, ch):
                out.append(sum(arr[i : i + ch]) * inv)
            return out
        if fmt == "float":
            arr = array.array("f")
            arr.frombytes(raw)
            if ch == 1:
                return [v * 32767.0 for v in arr]
            out = []
            inv = (1.0 / ch) * 32767.0
            for i in range(0, len(arr) - ch + 1, ch):
                out.append(sum(arr[i : i + ch]) * inv)
            return out
        if fmt == "int32":
            arr = array.array("i")
            arr.frombytes(raw)
            if ch == 1:
                return [v / 65536.0 for v in arr]
            out = []
            inv = (1.0 / ch) / 65536.0
            for i in range(0, len(arr) - ch + 1, ch):
                out.append(sum(arr[i : i + ch]) * inv)
            return out
        # uint8
        data = raw
        if ch == 1:
            return [(b - 128) * 256.0 for b in data]
        out = []
        inv = 256.0 / ch
        for i in range(0, len(data) - ch + 1, ch):
            out.append((sum(data[i : i + ch]) - 128 * ch) * inv)
        return out

    def convert(self, data: bytes) -> list[bytes]:
        """Feed raw device bytes, return zero or more complete canonical frames."""
        if not data:
            return []
        if self._passthrough:
            self._out.extend(data)
        else:
            self._raw.extend(data)
            frame_bytes = self._frame_bytes_in
            usable = (len(self._raw) // frame_bytes) * frame_bytes
            if usable <= 0:
                return []
            chunk = bytes(self._raw[:usable])
            del self._raw[:usable]
            samples = self._decode_mono(chunk)
            if self._resampler is not None:
                samples = self._resampler.process(samples)
            if samples:
                pcm = array.array("h", (clamp_sample(s) for s in samples))
                self._out.extend(pcm.tobytes())

        frames: list[bytes] = []
        while len(self._out) >= AUDIO_FRAME_BYTES:
            frames.append(bytes(self._out[:AUDIO_FRAME_BYTES]))
            del self._out[:AUDIO_FRAME_BYTES]
        return frames


class PlaybackConverter:
    """Convert canonical 16 kHz mono S16LE frames into the output device format."""

    def __init__(self, sample_rate: int, channels: int, sample_format: object) -> None:
        self.dst_rate = max(1, int(sample_rate))
        self.channels = max(1, int(channels))
        self.fmt = _format_name(sample_format)
        self._passthrough = (
            self.dst_rate == AUDIO_SAMPLE_RATE and self.channels == 1 and self.fmt == "int16"
        )
        self._resampler = (
            None if self.dst_rate == AUDIO_SAMPLE_RATE else PcmResampler(AUDIO_SAMPLE_RATE, self.dst_rate)
        )

    def convert(self, canonical_pcm: bytes) -> bytes:
        if not canonical_pcm:
            return b""
        if self._passthrough:
            return bytes(canonical_pcm)

        src = array.array("h")
        src.frombytes(canonical_pcm[: len(canonical_pcm) - (len(canonical_pcm) % 2)])
        samples: list[float] = [float(v) for v in src]
        if self._resampler is not None:
            samples = [clamp_sample(v) for v in self._resampler.process(samples)]
        else:
            samples = [clamp_sample(v) for v in samples]

        ch = self.channels
        fmt = self.fmt
        if fmt == "int16":
            if ch == 1:
                return array.array("h", samples).tobytes()
            interleaved = array.array("h", [v for v in samples for _ in range(ch)])
            return interleaved.tobytes()
        if fmt == "float":
            if ch == 1:
                return array.array("f", (v / 32768.0 for v in samples)).tobytes()
            return array.array("f", (v / 32768.0 for v in samples for _ in range(ch))).tobytes()
        if fmt == "int32":
            if ch == 1:
                return array.array("i", (v << 16 for v in samples)).tobytes()
            return array.array("i", (v << 16 for v in samples for _ in range(ch))).tobytes()
        # uint8
        if ch == 1:
            return bytes(max(0, min(255, (v >> 8) + 128)) for v in samples)
        return bytes(max(0, min(255, (v >> 8) + 128)) for v in samples for _ in range(ch))


class AudioMixer:
    """Thread-safe multi-speaker mixer with per-member volume & bounded jitter buffers."""

    def __init__(self, max_buffer_frames: int = 6) -> None:
        self._lock = threading.Lock()
        self._max_bytes = max(2, int(max_buffer_frames)) * AUDIO_FRAME_BYTES
        self._buffers: dict[str, bytearray] = {}
        self._volumes: dict[str, float] = {}
        self._master_volume = 1.0

    def add_frame(self, member_id: str, pcm: bytes) -> None:
        if not member_id or len(pcm) != AUDIO_FRAME_BYTES:
            return
        with self._lock:
            buf = self._buffers.setdefault(member_id, bytearray())
            overflow = len(buf) + len(pcm) - self._max_bytes
            if overflow > 0:
                drop = ((overflow + AUDIO_FRAME_BYTES - 1) // AUDIO_FRAME_BYTES) * AUDIO_FRAME_BYTES
                if drop >= len(buf):
                    buf.clear()
                else:
                    del buf[:drop]
            buf.extend(pcm)

    def clear_member(self, member_id: str) -> None:
        with self._lock:
            buf = self._buffers.get(member_id)
            if buf is not None:
                buf.clear()

    def remove_member(self, member_id: str) -> None:
        with self._lock:
            self._buffers.pop(member_id, None)
            self._volumes.pop(member_id, None)

    def set_member_volume(self, member_id: str, volume: float) -> None:
        with self._lock:
            self._volumes[member_id] = max(0.0, min(2.0, float(volume)))

    def get_member_volume(self, member_id: str) -> float:
        with self._lock:
            return self._volumes.get(member_id, 1.0)

    def set_master_volume(self, volume: float) -> None:
        with self._lock:
            self._master_volume = max(0.0, min(2.0, float(volume)))

    def reset(self) -> None:
        with self._lock:
            self._buffers.clear()

    def buffered_bytes(self, member_id: str) -> int:
        with self._lock:
            return len(self._buffers.get(member_id, b""))

    def pop_frame(self) -> bytes:
        """Mix one 20 ms frame. Returns silence when no speaker has data ready."""
        mixed = [0] * AUDIO_SAMPLES_PER_FRAME
        active = False
        with self._lock:
            master = self._master_volume
            for mid, buf in self._buffers.items():
                if len(buf) < AUDIO_FRAME_BYTES:
                    continue
                chunk = bytes(buf[:AUDIO_FRAME_BYTES])
                del buf[:AUDIO_FRAME_BYTES]
                vol = master * self._volumes.get(mid, 1.0)
                if vol <= 0.0:
                    continue
                active = True
                arr = array.array("h")
                arr.frombytes(chunk)
                if vol == 1.0:
                    for i, s in enumerate(arr):
                        mixed[i] += s
                else:
                    for i, s in enumerate(arr):
                        mixed[i] += int(s * vol)
        if not active:
            return _SILENCE_FRAME
        return array.array("h", (clamp_sample(v) for v in mixed)).tobytes()


# ── Backend interface ────────────────────────────────────────────────────────
class AudioBackend:
    """Abstract audio I/O backend (real Qt implementation or test fakes)."""

    def start_capture(self, on_frame: Callable[[bytes], None]) -> tuple[bool, str]:
        raise NotImplementedError

    def stop_capture(self) -> None:
        raise NotImplementedError

    def start_playback(self) -> tuple[bool, str]:
        raise NotImplementedError

    def stop_playback(self) -> None:
        raise NotImplementedError

    def play_frame(self, member_id: str, pcm: bytes) -> None:
        raise NotImplementedError

    def set_member_volume(self, member_id: str, volume: float) -> None:
        raise NotImplementedError

    def remove_member(self, member_id: str) -> None:
        raise NotImplementedError

    def clear_member(self, member_id: str) -> None:
        raise NotImplementedError

    def set_master_volume(self, volume: float) -> None:
        raise NotImplementedError

    def shutdown(self) -> None:
        try:
            self.stop_capture()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.stop_playback()
        except Exception:  # noqa: BLE001
            pass


class NullAudioBackend(AudioBackend):
    """Graceful fallback when audio hardware / QtMultimedia is unavailable."""

    def start_capture(self, on_frame: Callable[[bytes], None]) -> tuple[bool, str]:
        return False, "Audio capture is unavailable."

    def stop_capture(self) -> None:
        return None

    def start_playback(self) -> tuple[bool, str]:
        return False, "Audio playback is unavailable."

    def stop_playback(self) -> None:
        return None

    def play_frame(self, member_id: str, pcm: bytes) -> None:
        return None

    def set_member_volume(self, member_id: str, volume: float) -> None:
        return None

    def remove_member(self, member_id: str) -> None:
        return None

    def clear_member(self, member_id: str) -> None:
        return None

    def set_master_volume(self, volume: float) -> None:
        return None


class QtAudioBackend(AudioBackend):
    """QtMultimedia microphone/speaker backend with a 20 ms software mixer."""

    def __init__(self, mixer: Optional[AudioMixer] = None) -> None:
        self.mixer = mixer or AudioMixer()
        self._source = None
        self._source_io = None
        self._sink = None
        self._sink_io = None
        self._playback_timer = None
        self._playback_conv: Optional[PlaybackConverter] = None
        self._capture_cb: Optional[Callable[[bytes], None]] = None
        self._playback_pending = bytearray()
        self._capture_device_name = ""
        self._playback_device_name = ""

    # ── capture ──────────────────────────────────────────────────────────
    def start_capture(self, on_frame: Callable[[bytes], None]) -> tuple[bool, str]:
        self.stop_capture()
        try:
            from PySide6.QtMultimedia import QAudioFormat, QAudioSource, QMediaDevices
        except Exception as exc:  # noqa: BLE001
            return False, f"QtMultimedia is unavailable ({exc})."
        try:
            device = QMediaDevices.defaultAudioInput()
            if device.isNull():
                return False, "No microphone was found."
            desired = QAudioFormat()
            desired.setSampleRate(AUDIO_SAMPLE_RATE)
            desired.setChannelCount(AUDIO_CHANNELS)
            desired.setSampleFormat(QAudioFormat.SampleFormat.Int16)
            fmt = desired if device.isFormatSupported(desired) else device.preferredFormat()
            if not fmt.isValid():
                return False, "The microphone does not offer a usable audio format."
            source = QAudioSource(device, fmt)
            try:
                source.setBufferSize(AUDIO_FRAME_BYTES * 4)
            except Exception:  # noqa: BLE001
                pass
            io = source.start()
            if io is None:
                return False, "Could not start microphone capture."
            self._source = source
            self._source_io = io
            self._capture_cb = on_frame
            self._capture_conv = CaptureConverter(
                fmt.sampleRate(), fmt.channelCount(), fmt.sampleFormat()
            )
            self._capture_device_name = str(device.description() or "Microphone")
            io.readyRead.connect(self._on_capture_ready)
            return True, f"Microphone: {self._capture_device_name}"
        except Exception as exc:  # noqa: BLE001
            logger.exception("Failed to start Qt audio capture")
            self.stop_capture()
            return False, f"Microphone error: {exc}"

    def _on_capture_ready(self) -> None:
        io = self._source_io
        cb = self._capture_cb
        conv = getattr(self, "_capture_conv", None)
        if io is None or cb is None or conv is None:
            return
        try:
            raw = bytes(io.readAll())
            for frame in conv.convert(raw):
                try:
                    cb(frame)
                except Exception:  # noqa: BLE001
                    logger.exception("Audio capture callback failed")
        except RuntimeError:
            return
        except Exception:  # noqa: BLE001
            logger.exception("Audio capture read failed")

    def stop_capture(self) -> None:
        io, source = self._source_io, self._source
        self._source_io = None
        self._source = None
        self._capture_cb = None
        if io is not None:
            try:
                io.readyRead.disconnect(self._on_capture_ready)
            except Exception:  # noqa: BLE001
                pass
        if source is not None:
            try:
                source.stop()
            except Exception:  # noqa: BLE001
                pass
            try:
                source.deleteLater()
            except Exception:  # noqa: BLE001
                pass

    # ── playback ─────────────────────────────────────────────────────────
    def start_playback(self) -> tuple[bool, str]:
        self.stop_playback()
        try:
            from PySide6.QtCore import Qt, QTimer
            from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices
        except Exception as exc:  # noqa: BLE001
            return False, f"QtMultimedia is unavailable ({exc})."
        try:
            device = QMediaDevices.defaultAudioOutput()
            if device.isNull():
                return False, "No speaker or headphone output was found."
            desired = QAudioFormat()
            desired.setSampleRate(AUDIO_SAMPLE_RATE)
            desired.setChannelCount(AUDIO_CHANNELS)
            desired.setSampleFormat(QAudioFormat.SampleFormat.Int16)
            fmt = desired if device.isFormatSupported(desired) else device.preferredFormat()
            if not fmt.isValid():
                return False, "The output device does not offer a usable audio format."
            sink = QAudioSink(device, fmt)
            try:
                bytes_per_sec = (
                    fmt.sampleRate()
                    * fmt.channelCount()
                    * _SAMPLE_WIDTHS[_format_name(fmt.sampleFormat())]
                )
                # ~80 ms output buffer keeps latency pleasant without underruns.
                sink.setBufferSize(max(2048, bytes_per_sec * 80 // 1000))
            except Exception:  # noqa: BLE001
                pass
            io = sink.start()
            if io is None:
                return False, "Could not start audio playback."
            self._sink = sink
            self._sink_io = io
            self._playback_conv = PlaybackConverter(
                fmt.sampleRate(), fmt.channelCount(), fmt.sampleFormat()
            )
            self._playback_pending.clear()
            self._playback_device_name = str(device.description() or "Speakers")
            timer = QTimer()
            timer.setTimerType(Qt.TimerType.PreciseTimer)
            timer.setInterval(AUDIO_FRAME_MS)
            timer.timeout.connect(self._on_playback_tick)
            timer.start()
            self._playback_timer = timer
            return True, f"Speaker: {self._playback_device_name}"
        except Exception as exc:  # noqa: BLE001
            logger.exception("Failed to start Qt audio playback")
            self.stop_playback()
            return False, f"Speaker error: {exc}"

    def _on_playback_tick(self) -> None:
        io = self._sink_io
        conv = self._playback_conv
        if io is None or conv is None:
            return
        try:
            pcm = self.mixer.pop_frame()
            out = conv.convert(pcm)
            if out:
                self._playback_pending.extend(out)
            if self._playback_pending:
                written = io.write(bytes(self._playback_pending))
                if written is not None and written > 0:
                    del self._playback_pending[:written]
        except RuntimeError:
            return
        except Exception:  # noqa: BLE001
            logger.exception("Audio playback tick failed")

    def stop_playback(self) -> None:
        timer, sink, io = self._playback_timer, self._sink, self._sink_io
        self._playback_timer = None
        self._sink = None
        self._sink_io = None
        self._playback_conv = None
        self._playback_pending.clear()
        if timer is not None:
            try:
                timer.stop()
                timer.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        if sink is not None:
            try:
                sink.stop()
            except Exception:  # noqa: BLE001
                pass
            try:
                sink.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.mixer.reset()
        except Exception:  # noqa: BLE001
            pass

    # ── frames & mixer ───────────────────────────────────────────────────
    def play_frame(self, member_id: str, pcm: bytes) -> None:
        self.mixer.add_frame(member_id, pcm)

    def set_member_volume(self, member_id: str, volume: float) -> None:
        self.mixer.set_member_volume(member_id, volume)

    def remove_member(self, member_id: str) -> None:
        self.mixer.remove_member(member_id)

    def clear_member(self, member_id: str) -> None:
        self.mixer.clear_member(member_id)

    def set_master_volume(self, volume: float) -> None:
        self.mixer.set_master_volume(volume)

    def shutdown(self) -> None:
        super().shutdown()


def create_default_audio_backend() -> AudioBackend:
    """Return the Qt audio backend when available, otherwise a null backend."""
    try:
        import PySide6.QtMultimedia  # noqa: F401
    except Exception:  # noqa: BLE001
        return NullAudioBackend()
    return QtAudioBackend()
