"""
Live model-load progress for DevRoom.

While llama-server is starting, the UI shows:
- the real total size of the model file / weights,
- how much of the model is offloaded to the GPU (bytes, percent, layers),
- the backend/device and KV-cache placement.

Numbers start as an estimate computed from the *actual* effective load settings
(including auto-tune, pinned fields and fallback attempts) and are replaced by
the measured values that llama-server itself reports in its log as loading
progresses (``offloaded N/M layers``, ``CUDA0 model buffer size = ... MiB``,
``CPU buffer size = ... MiB``).

The module is Qt-free; UI widgets poll :func:`get_load_tracker` with a timer.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

_MIB = 1024.0 * 1024.0
_GIB = 1024.0 ** 3

# Typical share of MoE weights stored in expert FFN tensors vs. attention /
# shared tensors.  Used only for the initial estimate; actual buffer sizes
# from llama-server replace it while loading.
_MOE_EXPERT_SHARE = 0.88
_DENSE_FFN_SHARE = 0.62


def format_size(num_bytes: Any) -> str:
    """Format a byte count as a compact human-readable size."""
    try:
        n = float(num_bytes or 0)
    except (TypeError, ValueError):
        n = 0.0
    if n <= 0:
        return "0 MB"
    if n >= _GIB:
        return f"{n / _GIB:.2f} GB"
    if n >= _MIB:
        mb = n / _MIB
        return f"{mb:.0f} MB" if mb >= 100 else f"{mb:.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.0f} KB"
    return f"{int(n)} B"


# ── offload estimate from real effective settings ───────────────────────
@dataclass
class OffloadEstimate:
    model_path: str = ""
    total_bytes: int = 0          # model file size on disk
    weights_bytes: int = 0        # tensor payload size (GGUF weights)
    total_layers: int = 0
    gpu_layers: int = 0
    cpu_layers: int = 0
    layer_percent: float = 0.0
    est_gpu_bytes: int = 0
    est_cpu_bytes: int = 0
    backend: str = "cpu"
    device: str = ""
    kv_offload: bool = True
    moe: bool = False
    auto_layers: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def offload_percent(self) -> float:
        gpu = float(self.est_gpu_bytes)
        denom = gpu + float(self.est_cpu_bytes)
        if denom > 0:
            return max(0.0, min(100.0, 100.0 * gpu / denom))
        return max(0.0, min(100.0, self.layer_percent))


def _as_backend(backend: Any, hw: Any) -> str:
    from app.constants import Backend

    b: Optional[Backend] = None
    if isinstance(backend, Backend):
        b = backend
    elif backend is not None and str(backend).strip():
        try:
            b = Backend(str(backend).strip().lower())
        except ValueError:
            b = None
    if b is None:
        try:
            b = hw.recommended_backend() if hw is not None else Backend.AUTO
        except Exception:  # noqa: BLE001
            b = Backend.CPU
    if b == Backend.AUTO:
        try:
            b = hw.recommended_backend() if hw is not None else Backend.CPU
        except Exception:  # noqa: BLE001
            b = Backend.CPU
    return (b or Backend.CPU).value


def _fallback_layers(model_path: Path, weights_bytes: int) -> int:
    try:
        from ai.optimizer import estimate_model_params_b

        return max(8, int(round(estimate_model_params_b(model_path) * 4.5)))
    except Exception:  # noqa: BLE001
        return 32


def _auto_gpu_layers(
    model_path: Path,
    params: Any,
    hw: Any,
    backend: str,
    info: Any,
    total_layers: int,
    weights_bytes: int,
) -> tuple[int, list[str]]:
    """Estimate how many layers llama.cpp's ``-ngl auto`` / ``--fit`` picks."""
    notes: list[str] = []
    if hw is None:
        return total_layers, notes
    try:
        tuning = list(hw.tuning_gpus)
    except Exception:  # noqa: BLE001
        tuning = list(getattr(hw, "gpus", []) or [])
    if not tuning:
        return 0, notes
    backend_enum: Any = backend
    try:
        from app.constants import Backend

        backend_enum = Backend(backend)
    except Exception:  # noqa: BLE001
        pass
    usable = 0.0
    for g in tuning:
        try:
            usable += max(0.0, float(hw.gpu_usable_vram_gb(g, backend_enum)))
        except Exception:  # noqa: BLE001
            free = float(getattr(g, "free_vram_gb", 0.0) or 0.0)
            usable += max(0.0, free * 0.92 - 0.6) if free > 0 else 0.0
    if usable <= 0:
        return 0, notes

    # Reserve headroom for the KV cache (when kept on GPU) and compute buffers.
    kv_gb = 0.0
    try:
        if bool(getattr(params, "kv_offload", True)):
            from ai.optimizer import _estimate_kv_cache_gb, estimate_model_params_b

            n_ctx = int(getattr(params, "n_ctx", 0) or 0)
            train_ctx = int(getattr(info, "context_length", 0) or 0) if info is not None else 0
            if n_ctx <= 0:
                n_ctx = min(train_ctx, 8192) if train_ctx > 0 else 4096
            cache_k = str(getattr(params, "cache_type_k", "f16") or "f16").lower()
            bytes_per_elem = 1.0 if cache_k in ("q8_0",) else 2.0
            kv_gb = float(
                _estimate_kv_cache_gb(info, n_ctx, estimate_model_params_b(model_path), bytes_per_elem)
            )
    except Exception:  # noqa: BLE001
        kv_gb = 0.4
    usable_weights_gb = max(0.0, usable - max(0.25, kv_gb + 0.35))
    weights_gb = max(1e-6, (weights_bytes / _GIB) * 1.02)
    frac = min(1.0, usable_weights_gb / weights_gb)
    if frac >= 0.995:
        return total_layers, notes
    layers = int(total_layers * frac)
    notes.append("GPU layers = auto: estimated from usable VRAM and free memory.")
    return max(0, min(total_layers, layers)), notes


def estimate_offload(
    model_path: str | Path,
    params: Any = None,
    hw: Any = None,
    *,
    backend: Any = None,
    info: Any = None,
) -> OffloadEstimate:
    """Estimate total size and GPU offload from the effective ``LlamaParams``."""
    p = Path(model_path)
    total_bytes = 0
    try:
        total_bytes = int(p.stat().st_size)
    except OSError:
        pass

    if info is None:
        try:
            from ai.gguf import inspect_gguf

            info = inspect_gguf(p)
        except Exception:  # noqa: BLE001
            info = None
    valid = bool(info is not None and getattr(info, "is_valid", False))
    weights_bytes = int(getattr(info, "weights_bytes", 0) or 0) if valid else 0
    if weights_bytes <= 0 or (total_bytes and weights_bytes > total_bytes):
        weights_bytes = total_bytes
    total_layers = int(getattr(info, "block_count", 0) or 0) if valid else 0
    if total_layers <= 0:
        total_layers = _fallback_layers(p, weights_bytes)

    try:
        is_moe = bool(info.is_moe) if valid else False
    except Exception:  # noqa: BLE001
        is_moe = bool(getattr(info, "expert_count", 0)) if valid else False

    backend_name = _as_backend(backend, hw)
    device = str(getattr(params, "device", "") or "").strip()
    device_tokens = [d.strip().lower() for d in device.split(",") if d.strip()]
    force_cpu = "none" in device_tokens
    gpus = list(getattr(hw, "gpus", []) or []) if hw is not None else []
    if hw is not None:
        gpu_available = backend_name != "cpu" and not force_cpu and bool(gpus)
    else:
        gpu_available = backend_name != "cpu" and not force_cpu

    notes: list[str] = []
    try:
        raw_ngl = getattr(params, "n_gpu_layers", -1)
        ngl = int(raw_ngl) if raw_ngl is not None else -1
    except (TypeError, ValueError):
        ngl = -1
    fit = str(getattr(params, "fit", "on") or "on").strip().lower()
    auto_layers = False
    if not gpu_available:
        gpu_layers = 0
        if force_cpu:
            notes.append("Devices = none: the model runs on the CPU.")
        elif backend_name == "cpu":
            notes.append("CPU backend selected: no GPU offload.")
    elif ngl < 0:
        auto_layers = True
        if fit == "off":
            gpu_layers = total_layers
            notes.append("GPU layers = auto with --fit off: llama.cpp offloads all layers.")
        else:
            gpu_layers, extra = _auto_gpu_layers(
                p, params, hw, backend_name, info, total_layers, weights_bytes
            )
            notes.extend(extra)
    elif ngl >= 999 or ngl >= total_layers:
        gpu_layers = total_layers
    else:
        gpu_layers = max(0, min(ngl, total_layers))
    gpu_layers = max(0, min(total_layers, gpu_layers))

    layer_frac = (gpu_layers / total_layers) if total_layers else 0.0
    gpu_bytes = float(weights_bytes) * layer_frac
    if gpu_layers > 0 and gpu_bytes > 0:
        try:
            cpu_moe = bool(getattr(params, "cpu_moe", False))
            n_cpu_moe = int(getattr(params, "n_cpu_moe", 0) or 0)
            n_cpu_ffn = int(getattr(params, "n_cpu_ffn", 0) or 0)
        except (TypeError, ValueError):
            cpu_moe, n_cpu_moe, n_cpu_ffn = False, 0, 0
        if is_moe:
            if cpu_moe:
                gpu_bytes -= float(weights_bytes) * _MOE_EXPERT_SHARE * layer_frac
                notes.append("MoE: all expert weights stay on the CPU (-cmoe).")
            elif n_cpu_moe > 0:
                kept = min(n_cpu_moe, gpu_layers)
                gpu_bytes -= float(weights_bytes) * _MOE_EXPERT_SHARE * (kept / total_layers)
                notes.append(f"MoE: expert weights of the first {n_cpu_moe} layers stay on the CPU (-ncmoe).")
        if n_cpu_ffn > 0:
            kept = min(n_cpu_ffn, gpu_layers)
            share = 0.04 if is_moe else _DENSE_FFN_SHARE
            gpu_bytes -= float(weights_bytes) * share * (kept / total_layers)
            notes.append(f"FFN weights of the first {n_cpu_ffn} layers stay on the CPU (-ncffn).")
    gpu_bytes = int(max(0.0, min(float(weights_bytes), gpu_bytes)))
    cpu_bytes = int(max(0, weights_bytes - gpu_bytes))
    layer_percent = (100.0 * gpu_layers / total_layers) if total_layers else 0.0

    return OffloadEstimate(
        model_path=str(p),
        total_bytes=total_bytes or weights_bytes,
        weights_bytes=weights_bytes,
        total_layers=total_layers,
        gpu_layers=gpu_layers,
        cpu_layers=max(0, total_layers - gpu_layers),
        layer_percent=layer_percent,
        est_gpu_bytes=gpu_bytes,
        est_cpu_bytes=cpu_bytes,
        backend=backend_name,
        device=device,
        kv_offload=bool(getattr(params, "kv_offload", True)),
        moe=is_moe,
        auto_layers=auto_layers,
        notes=notes,
    )


# ── live state & tracker ────────────────────────────────────────────────
@dataclass
class LoadState:
    load_id: int = 0
    active: bool = False
    ready: bool = False
    error: str = ""
    cancelled: bool = False
    model_path: str = ""
    model_name: str = ""
    phase: str = ""
    detail: str = ""
    started_at: float = 0.0
    finished_at: float = 0.0
    step: int = 0
    total_steps: int = 6
    progress: int = 0
    port: int = 0
    # totals / estimate
    total_bytes: int = 0
    weights_bytes: int = 0
    total_layers: int = 0
    gpu_layers: int = 0
    cpu_layers: int = 0
    layer_percent: float = 0.0
    est_gpu_bytes: int = 0
    est_cpu_bytes: int = 0
    auto_layers: bool = False
    kv_offload: bool = True
    moe: bool = False
    backend: str = "cpu"
    device: str = ""
    notes: list[str] = field(default_factory=list)
    # actual values reported by llama-server
    measured_gpu_layers: int = 0
    measured_total_layers: int = 0
    measured_gpu_bytes: int = 0
    measured_cpu_bytes: int = 0
    gpu_buffers: dict[str, int] = field(default_factory=dict)
    cpu_buffer_name: str = ""
    n_ctx: int = 0
    # attempt info
    attempt: int = 1
    fallback: bool = False
    log_tail: str = ""

    # ── derived display values ─────────────────────────────────────────
    @property
    def measured_offload(self) -> bool:
        """True once llama-server has reported real offload/buffer numbers."""
        return bool(
            self.measured_gpu_bytes
            or self.measured_cpu_bytes
            or self.measured_total_layers
        )

    @property
    def gpu_bytes(self) -> int:
        if self.measured_gpu_bytes > 0:
            return self.measured_gpu_bytes
        if self.measured_cpu_bytes > 0:
            return int(max(0, self.weights_bytes - self.measured_cpu_bytes))
        return self.est_gpu_bytes

    @property
    def cpu_bytes(self) -> int:
        if self.measured_cpu_bytes > 0:
            return self.measured_cpu_bytes
        if self.measured_gpu_bytes > 0:
            return int(max(0, self.weights_bytes - self.measured_gpu_bytes))
        return self.est_cpu_bytes

    @property
    def display_gpu_layers(self) -> int:
        if self.measured_total_layers > 0:
            return self.measured_gpu_layers
        return self.gpu_layers

    @property
    def display_total_layers(self) -> int:
        if self.measured_total_layers > 0:
            return self.measured_total_layers
        return self.total_layers

    @property
    def offload_percent(self) -> float:
        gpu = float(self.gpu_bytes)
        denom = gpu + float(self.cpu_bytes)
        if denom > 0:
            return max(0.0, min(100.0, 100.0 * gpu / denom))
        return max(0.0, min(100.0, self.layer_percent))

    @property
    def elapsed_s(self) -> float:
        if not self.started_at:
            return 0.0
        end = self.finished_at if self.finished_at else time.time()
        return max(0.0, end - self.started_at)


_RE_META = re.compile(r"loaded meta data", re.I)
_RE_TENSORS = re.compile(r"loading model tensors", re.I)
_RE_OFFLOAD_REPEAT = re.compile(r"offloading\s+(\d+)\s+repeating layers to GPU", re.I)
_RE_OFFLOAD_OUTPUT = re.compile(r"offloading output layer to GPU", re.I)
_RE_OFFLOADED = re.compile(r"offloaded\s+(\d+)\s*/\s*(\d+)\s+layers to GPU", re.I)
_RE_BUFFER = re.compile(
    r"([A-Za-z][A-Za-z0-9_.+-]*)\s+model buffer size\s*=\s*([0-9.]+)\s*MiB", re.I
)
_RE_N_CTX = re.compile(r"n_ctx\s*[:=]\s*(\d+)", re.I)
_RE_CONTEXT = re.compile(r"llama_context|llama_kv_cache|kv_cache", re.I)
_RE_LISTEN = re.compile(r"listening on|listening at|starting the server|server is listening|srv\s+.*listening", re.I)
_RE_ERROR = re.compile(r"\berror\b|failed to load|ggml_assert|out of memory", re.I)


class ModelLoadTracker:
    """Thread-safe live state shared by the loader thread and UI timers."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._state = LoadState()
        self._seq = 0

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._state.active

    def begin(
        self,
        model_path: str | Path,
        params: Any = None,
        hw: Any = None,
        *,
        backend: Any = None,
        attempt: int = 1,
        fallback: bool = False,
        info: Any = None,
    ) -> LoadState:
        """Start tracking a new load attempt with the effective settings."""
        try:
            est = estimate_offload(model_path, params, hw, backend=backend, info=info)
        except Exception:  # noqa: BLE001
            logger.debug("Offload estimate failed; using empty estimate", exc_info=True)
            est = OffloadEstimate(model_path=str(model_path))
        p = Path(model_path)
        with self._lock:
            self._seq += 1
            state = LoadState(
                load_id=self._seq,
                active=True,
                model_path=str(p),
                model_name=p.stem or p.name,
                phase="Preparing llama-server…",
                detail="Applying the active load settings",
                started_at=time.time(),
                step=0,
                total_steps=6,
                progress=5,
                total_bytes=est.total_bytes,
                weights_bytes=est.weights_bytes,
                total_layers=est.total_layers,
                gpu_layers=est.gpu_layers,
                cpu_layers=est.cpu_layers,
                layer_percent=est.layer_percent,
                est_gpu_bytes=est.est_gpu_bytes,
                est_cpu_bytes=est.est_cpu_bytes,
                auto_layers=est.auto_layers,
                kv_offload=est.kv_offload,
                moe=est.moe,
                backend=est.backend,
                device=est.device,
                notes=list(est.notes),
                attempt=int(attempt or 1),
                fallback=bool(fallback),
            )
            self._state = state
            return replace(state, notes=list(state.notes))

    def update(
        self,
        *,
        phase: Optional[str] = None,
        detail: Optional[str] = None,
        progress: Optional[int] = None,
        step: Optional[int] = None,
    ) -> None:
        with self._lock:
            s = self._state
            if not s.active:
                return
            if phase:
                s.phase = phase
            if detail is not None:
                s.detail = detail
            if progress is not None:
                s.progress = max(0, min(100, max(int(s.progress), int(progress))))
            if step is not None:
                s.step = max(s.step, int(step))

    def feed_log_line(self, line: str) -> None:
        """Parse one llama-server output line and update the live state."""
        text = (line or "").rstrip("\r\n")
        if not text.strip():
            return
        with self._lock:
            s = self._state
            if not s.active:
                return
            s.log_tail = (s.log_tail + "\n" + text)[-3000:]
            low = text.lower()

            m_buf = _RE_BUFFER.search(text)
            if m_buf:
                name = m_buf.group(1).upper()
                try:
                    size = int(float(m_buf.group(2)) * _MIB)
                except (TypeError, ValueError):
                    size = 0
                if size > 0:
                    if name.startswith("CPU"):
                        # CPU + CPU_Mapped can both appear; keep the largest/primary.
                        s.measured_cpu_bytes = max(s.measured_cpu_bytes, size)
                        s.cpu_buffer_name = name
                    else:
                        s.gpu_buffers[name] = size
                        s.measured_gpu_bytes = sum(s.gpu_buffers.values())
                    s.phase = "Loading tensors into GPU / CPU buffers…"
                    parts = []
                    if s.measured_gpu_bytes:
                        gpus = ", ".join(f"{k} {format_size(v)}" for k, v in s.gpu_buffers.items())
                        parts.append(f"GPU buffer: {gpus}")
                    if s.measured_cpu_bytes:
                        parts.append(f"CPU buffer: {format_size(s.measured_cpu_bytes)}")
                    s.detail = " · ".join(parts)
                    s.progress = max(s.progress, 74)
                    s.step = max(s.step, 3)
                return

            m_off = _RE_OFFLOADED.search(text)
            if m_off:
                try:
                    s.measured_gpu_layers = int(m_off.group(1))
                    s.measured_total_layers = int(m_off.group(2))
                except (TypeError, ValueError):
                    pass
                s.phase = "Offloading layers to GPU…"
                s.detail = (
                    f"llama-server offloaded {s.measured_gpu_layers}/"
                    f"{s.measured_total_layers} layers to GPU"
                )
                s.progress = max(s.progress, 68)
                s.step = max(s.step, 3)
                return

            m_rep = _RE_OFFLOAD_REPEAT.search(text)
            if m_rep:
                try:
                    n = int(m_rep.group(1))
                except (TypeError, ValueError):
                    n = 0
                s.phase = "Offloading layers to GPU…"
                s.detail = (
                    f"Offloading {n} repeating layers to GPU"
                    + (" (+ output layer)" if s.measured_gpu_layers or "output layer" in s.detail else "")
                )
                s.progress = max(s.progress, 54)
                s.step = max(s.step, 3)
                return

            if _RE_OFFLOAD_OUTPUT.search(text):
                s.phase = "Offloading layers to GPU…"
                s.detail = "Offloading the output layer to GPU"
                s.progress = max(s.progress, 56)
                s.step = max(s.step, 3)
                return

            if _RE_TENSORS.search(text):
                s.phase = "Loading model tensors…"
                size_txt = format_size(s.weights_bytes) if s.weights_bytes else format_size(s.total_bytes)
                s.detail = f"Reading {size_txt} of weights from disk"
                s.progress = max(s.progress, 40)
                s.step = max(s.step, 2)
                return

            if _RE_META.search(text):
                s.phase = "Reading model metadata…"
                s.detail = (
                    f"GGUF metadata parsed · {s.total_layers} layers"
                    if s.total_layers
                    else "GGUF metadata parsed"
                )
                s.progress = max(s.progress, 22)
                s.step = max(s.step, 1)
                return

            if _RE_CONTEXT.search(text):
                m_ctx = _RE_N_CTX.search(text)
                if m_ctx:
                    try:
                        s.n_ctx = int(m_ctx.group(1))
                    except (TypeError, ValueError):
                        pass
                if s.progress < 80:
                    s.phase = "Creating context & KV cache…"
                    bits = []
                    if s.n_ctx:
                        bits.append(f"context {s.n_ctx:,} tokens")
                    bits.append(f"KV cache on {'GPU' if s.kv_offload else 'CPU'}")
                    s.detail = " · ".join(bits)
                    s.progress = max(s.progress, 80)
                    s.step = max(s.step, 4)
                return

            if _RE_LISTEN.search(text):
                s.phase = "Starting HTTP server…"
                s.detail = "llama-server is listening; waiting for health check"
                s.progress = max(s.progress, 94)
                s.step = max(s.step, 5)
                return

            if "warmup" in low:
                s.phase = "Warming up model…"
                s.detail = "Running warmup pass"
                s.progress = max(s.progress, 97)
                s.step = max(s.step, 5)
                return

            if _RE_ERROR.search(text):
                s.detail = text.strip()[:300]

    def heartbeat(self) -> None:
        """Advance the phase while waiting for the health endpoint."""
        with self._lock:
            s = self._state
            if not s.active:
                return
            if s.progress >= 80 and s.step < 5:
                s.phase = "Waiting for llama-server to become ready…"
                s.detail = "Model tensors loaded; finishing startup"
                s.progress = max(s.progress, 90)
                s.step = 5

    def finish(self, port: Optional[int] = None) -> None:
        with self._lock:
            s = self._state
            if not s.active:
                return
            s.active = False
            s.ready = True
            s.error = ""
            s.phase = "Model loaded"
            s.detail = (
                f"llama-server is ready on port {port}" if port else "llama-server is ready"
            )
            s.port = int(port or 0)
            s.progress = 100
            s.step = s.total_steps
            s.finished_at = time.time()

    def fail(self, error: str) -> None:
        with self._lock:
            s = self._state
            if not s.active:
                return
            s.active = False
            s.ready = False
            s.error = str(error or "llama-server failed to start")
            first = s.error.splitlines()[0] if s.error else "llama-server failed to start"
            s.phase = "Model load failed"
            s.detail = first[:300]
            s.finished_at = time.time()

    def cancel(self, reason: str = "Stopped") -> None:
        with self._lock:
            s = self._state
            if not s.active:
                return
            s.active = False
            s.cancelled = True
            s.error = ""
            s.phase = "Cancelled"
            s.detail = reason
            s.finished_at = time.time()

    def snapshot(self) -> LoadState:
        with self._lock:
            s = self._state
            return replace(
                s,
                notes=list(s.notes),
                gpu_buffers=dict(s.gpu_buffers),
            )


_tracker = ModelLoadTracker()
_tracker_lock = threading.Lock()


def get_load_tracker() -> ModelLoadTracker:
    global _tracker
    with _tracker_lock:
        return _tracker


def reset_load_tracker() -> ModelLoadTracker:
    """Replace the global tracker (used by tests for isolation)."""
    global _tracker
    with _tracker_lock:
        _tracker = ModelLoadTracker()
        return _tracker


# ── presentation helpers (shared by Model Manager & status bar) ─────────
def snapshot_lines(s: LoadState) -> dict[str, str]:
    """Return ready-to-display text lines for a load snapshot."""
    total_txt = format_size(s.total_bytes or s.weights_bytes)
    weights_txt = format_size(s.weights_bytes or s.total_bytes)
    gpu_layers = s.display_gpu_layers
    total_layers = s.display_total_layers
    cpu_layers = max(0, total_layers - gpu_layers)
    pct = s.offload_percent
    cpu_pct = max(0.0, 100.0 - pct)
    source = "actual" if s.measured_offload else "estimated"
    backend = (s.backend or "cpu").upper()
    target = backend + (f" · {s.device or 'auto'}" if backend != "CPU" else "")

    if total_layers:
        size_line = f"Total model size: {total_txt}  ·  weights {weights_txt}  ·  {total_layers} layers"
        gpu_line = (
            f"GPU offload ({source}): {format_size(s.gpu_bytes)} of {weights_txt} "
            f"({pct:.0f}%)  ·  {gpu_layers}/{total_layers} layers  ·  {target}"
        )
        cpu_line = (
            f"CPU: {format_size(s.cpu_bytes)} ({cpu_pct:.0f}%)  ·  {cpu_layers}/{total_layers} layers"
            f"  ·  KV cache: {'GPU' if s.kv_offload else 'CPU'}"
        )
    else:
        size_line = f"Total model size: {total_txt}"
        gpu_line = f"GPU offload ({source}): {format_size(s.gpu_bytes)} ({pct:.0f}%)  ·  {target}"
        cpu_line = (
            f"CPU: {format_size(s.cpu_bytes)} ({cpu_pct:.0f}%)"
            f"  ·  KV cache: {'GPU' if s.kv_offload else 'CPU'}"
        )

    if s.ready:
        phase_line = f"✅ {s.detail or 'Model loaded'}"
    elif s.error:
        phase_line = f"❌ {s.detail or s.error}"
    elif s.cancelled:
        phase_line = f"■ {s.detail or 'Cancelled'}"
    else:
        phase_line = f"⏳ {s.phase or 'Loading…'}" + (f" — {s.detail}" if s.detail else "")

    note_bits: list[str] = []
    if s.fallback:
        note_bits.append(f"Fallback attempt {s.attempt} with safer settings.")
    if s.active or s.ready:
        if s.measured_offload:
            note_bits.append("Live numbers reported by llama-server (model buffer sizes / offloaded layers).")
        elif s.auto_layers:
            note_bits.append(
                "GPU layers = auto: estimate from usable VRAM; llama-server reports the actual "
                "offload while loading."
            )
        else:
            note_bits.append(
                "Estimated from the active load settings; switches to llama-server's measured "
                "buffer sizes as soon as they are reported."
            )
        note_bits.extend(s.notes)
    note = " ".join(note_bits)

    return {
        "size": size_line,
        "gpu": gpu_line,
        "cpu": cpu_line,
        "phase": phase_line,
        "note": note,
    }


def short_status(s: LoadState) -> str:
    """One-line status for the main-window status bar / AI panel."""
    total_txt = format_size(s.total_bytes or s.weights_bytes)
    gpu_txt = format_size(s.gpu_bytes)
    pct = s.offload_percent
    if s.error:
        return f"Model load failed: {s.model_name} — {s.detail or s.error.splitlines()[0]}"
    if s.ready:
        return f"Loaded {s.model_name} · total {total_txt} · GPU {gpu_txt} ({pct:.0f}%)"
    if s.cancelled:
        return f"Model load stopped: {s.model_name}"
    return f"Loading {s.model_name}… {s.phase} · total {total_txt} · GPU {gpu_txt} ({pct:.0f}%)"


def tooltip_text(s: LoadState) -> str:
    lines = snapshot_lines(s)
    parts = [short_status(s), lines["size"], lines["gpu"], lines["cpu"], lines["phase"]]
    if lines["note"]:
        parts.append(lines["note"])
    return "\n".join(parts)
