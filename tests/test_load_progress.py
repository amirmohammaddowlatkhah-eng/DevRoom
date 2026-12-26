"""Tests for live model-load size/offload tracking and UI wiring."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from ai import load_progress as lp  # noqa: E402
from app.constants import Backend  # noqa: E402

MIB = 1024 * 1024
GIB = 1024 * MIB


class _FakeHw:
    def __init__(self, usable_gb: float = 6.0) -> None:
        self.usable_gb = usable_gb
        self.gpus = [
            SimpleNamespace(name="TestGPU", vram_gb=8.0, free_vram_gb=6.0)
        ]
        self.tuning_gpus = list(self.gpus)
        self.total_ram_gb = 32.0
        self.cpu_cores = 8
        self.cpu_threads = 16

    def recommended_backend(self) -> Backend:
        return Backend.VULKAN

    def gpu_usable_vram_gb(self, gpu, backend=None) -> float:
        return self.usable_gb


def _make_model(tmp_path: Path, name: str = "Model-8B.gguf") -> Path:
    path = tmp_path / name
    path.write_bytes(b"\0" * (10 * MIB))
    return path


def _fake_info(weights_bytes: int = 8 * MIB, layers: int = 32, *, moe: bool = False):
    return SimpleNamespace(
        is_valid=True,
        weights_bytes=weights_bytes,
        block_count=layers,
        context_length=8192,
        is_moe=moe,
        expert_count=8 if moe else 0,
    )


# ── offload estimation from effective LlamaParams ──────────────────────
def test_estimate_full_gpu_offload(tmp_path):
    from ai.optimizer import LlamaParams

    model = _make_model(tmp_path)
    params = LlamaParams(n_gpu_layers=999)
    est = lp.estimate_offload(model, params, _FakeHw(), backend="vulkan", info=_fake_info())

    assert est.total_bytes == 10 * MIB
    assert est.weights_bytes == 8 * MIB
    assert est.total_layers == 32
    assert est.gpu_layers == 32 and est.cpu_layers == 0
    assert est.layer_percent == pytest.approx(100.0)
    assert est.est_gpu_bytes == 8 * MIB
    assert est.est_cpu_bytes == 0
    assert est.offload_percent == pytest.approx(100.0)
    assert est.backend == "vulkan"
    assert est.kv_offload is True


def test_estimate_partial_offload_layers(tmp_path):
    from ai.optimizer import LlamaParams

    model = _make_model(tmp_path)
    est = lp.estimate_offload(
        model,
        LlamaParams(n_gpu_layers=16),
        _FakeHw(),
        backend=Backend.VULKAN,
        info=_fake_info(),
    )
    assert est.gpu_layers == 16 and est.cpu_layers == 16
    assert est.est_gpu_bytes == 4 * MIB
    assert est.est_cpu_bytes == 4 * MIB
    assert est.offload_percent == pytest.approx(50.0)


def test_estimate_cpu_only_and_device_none(tmp_path):
    from ai.optimizer import LlamaParams

    model = _make_model(tmp_path)
    info = _fake_info()
    cpu_est = lp.estimate_offload(
        model, LlamaParams(n_gpu_layers=999), _FakeHw(), backend="cpu", info=info
    )
    assert cpu_est.gpu_layers == 0
    assert cpu_est.est_gpu_bytes == 0
    assert cpu_est.est_cpu_bytes == 8 * MIB
    assert cpu_est.offload_percent == 0.0

    forced_cpu = lp.estimate_offload(
        model,
        LlamaParams(n_gpu_layers=999, device="none"),
        _FakeHw(),
        backend="vulkan",
        info=info,
    )
    assert forced_cpu.gpu_layers == 0
    assert any("Devices = none" in n for n in forced_cpu.notes)


def test_estimate_auto_layers_with_fit_off_and_moe_cpu_offload(tmp_path):
    from ai.optimizer import LlamaParams

    model = _make_model(tmp_path)
    # --fit off means -ngl auto offloads every layer.
    auto_off = lp.estimate_offload(
        model,
        LlamaParams(n_gpu_layers=-1, fit="off"),
        _FakeHw(),
        backend="vulkan",
        info=_fake_info(),
    )
    assert auto_off.auto_layers is True
    assert auto_off.gpu_layers == 32
    assert auto_off.est_gpu_bytes == 8 * MIB

    # MoE with -cmoe keeps expert weights on CPU even with all layers on GPU.
    moe = lp.estimate_offload(
        model,
        LlamaParams(n_gpu_layers=999, cpu_moe=True),
        _FakeHw(),
        backend="vulkan",
        info=_fake_info(moe=True),
    )
    assert 0 < moe.est_gpu_bytes < 8 * MIB
    assert moe.est_gpu_bytes + moe.est_cpu_bytes == 8 * MIB
    assert any("expert weights stay on the CPU" in n for n in moe.notes)


def test_auto_gpu_layers_scales_with_usable_vram(tmp_path, monkeypatch):
    from ai import optimizer as opt
    from ai.optimizer import LlamaParams

    model = _make_model(tmp_path)
    info = _fake_info(weights_bytes=2 * GIB, layers=32)
    hw = _FakeHw(usable_gb=1.0)
    params = LlamaParams(n_gpu_layers=-1, n_ctx=4096, kv_offload=False)

    layers, notes = lp._auto_gpu_layers(
        model, params, hw, "vulkan", info, 32, 2 * GIB
    )
    assert 0 < layers < 32
    assert any("GPU layers = auto" in n for n in notes)

    # End-to-end estimate with an actual model file size: tight usable VRAM
    # must yield a partial auto offload instead of all-or-nothing.
    monkeypatch.setattr(opt, "_estimate_kv_cache_gb", lambda *a, **k: 0.0)
    small_info = _fake_info(weights_bytes=8 * MIB, layers=32)
    tight_hw = _FakeHw(usable_gb=0.354)
    est = lp.estimate_offload(
        model,
        params,
        tight_hw,
        backend="vulkan",
        info=small_info,
    )
    assert est.auto_layers is True
    assert 0 < est.gpu_layers < est.total_layers
    assert 0 < est.offload_percent < 100.0


# ── live tracker + llama-server log parsing ────────────────────────────
def test_tracker_parses_real_offload_and_buffer_lines(tmp_path):
    from ai.optimizer import LlamaParams

    tracker = lp.reset_load_tracker()
    model = _make_model(tmp_path)
    state = tracker.begin(
        model,
        LlamaParams(n_gpu_layers=999),
        _FakeHw(),
        backend="vulkan",
        info=_fake_info(),
    )
    assert state.active and not state.measured_offload
    assert state.backend == "vulkan"
    est = lp.snapshot_lines(state)
    assert "estimated" in est["gpu"]
    assert "8.0 MB" in est["gpu"] or "8 MB" in est["gpu"]

    tracker.feed_log_line("llama_model_loader: loaded meta data with 25 key-value pairs")
    tracker.feed_log_line("load_tensors: offloading 32 repeating layers to GPU")
    tracker.feed_log_line("load_tensors: offloading output layer to GPU")
    tracker.feed_log_line("load_tensors: offloaded 33/33 layers to GPU")
    tracker.feed_log_line("load_tensors: CUDA0 model buffer size = 3072.00 MiB")
    tracker.feed_log_line("load_tensors: CPU model buffer size = 1024.00 MiB")
    tracker.feed_log_line("llama_context: n_ctx = 4096")

    snap = tracker.snapshot()
    assert snap.measured_offload
    assert snap.measured_gpu_layers == 33
    assert snap.measured_total_layers == 33
    assert snap.measured_gpu_bytes == 3072 * MIB
    assert snap.measured_cpu_bytes == 1024 * MIB
    assert snap.n_ctx == 4096
    assert snap.progress >= 80

    lines = lp.snapshot_lines(snap)
    assert "actual" in lines["gpu"]
    assert "3.00 GB" in lines["gpu"]
    assert "1.00 GB" in lines["cpu"]
    assert "75%" in lines["gpu"]
    assert "CUDA0" in snap.detail or "CUDA0" in lines["note"] or snap.gpu_buffers

    tracker.heartbeat()
    tracker.finish(8080)
    done = tracker.snapshot()
    assert done.ready and not done.active
    assert lp.short_status(done).startswith("Loaded Model-8B")
    assert "GPU 3.00 GB (75%)" in lp.short_status(done)
    assert "port 8080" in lp.snapshot_lines(done)["phase"]


def test_tracker_fallback_attempt_and_failure_state(tmp_path):
    from ai.optimizer import LlamaParams

    tracker = lp.reset_load_tracker()
    model = _make_model(tmp_path)
    first = tracker.begin(model, LlamaParams(n_gpu_layers=999), _FakeHw(), backend="vulkan")
    tracker.fail("Out of memory")
    failed = tracker.snapshot()
    assert not failed.active and failed.error == "Out of memory"
    assert "failed" in lp.short_status(failed).lower()

    second = tracker.begin(
        model,
        LlamaParams(n_gpu_layers=8),
        _FakeHw(),
        backend="vulkan",
        attempt=2,
        fallback=True,
    )
    assert second.load_id > first.load_id
    assert second.attempt == 2 and second.fallback is True
    assert second.gpu_layers == 8
    lines = lp.snapshot_lines(second)
    assert "Fallback attempt 2" in lines["note"]

    tracker.cancel("Stopped by user")
    cancelled = tracker.snapshot()
    assert cancelled.cancelled and not cancelled.active
    assert "stopped" in lp.short_status(cancelled).lower()


# ── server_manager integration: real log tail feeds the tracker ─────────
def test_server_start_streams_log_into_tracker(tmp_path, monkeypatch):
    from ai import server_manager as sm
    from ai.optimizer import LlamaParams

    tracker = lp.reset_load_tracker()
    model = _make_model(tmp_path)
    log_path = tmp_path / "llama-server.log"

    class _Cfg:
        def get_bool(self, key, default=False):
            return False

        def get(self, key, default=None):
            return default

    class _Proc:
        returncode = 0

        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    def _fake_open(self):
        self._log_path = log_path
        self._log_handle = open(log_path, "wb")

    def _fake_popen(cmd, stdout=None, stderr=None, creationflags=0):
        return _Proc()

    def _fake_get(url, timeout=1):
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write("load_tensors: offloaded 32/32 layers to GPU\n")
            fh.write("load_tensors: CUDA0 model buffer size = 4096.00 MiB\n")
            fh.write("load_tensors: CPU model buffer size = 1024.00 MiB\n")
        return SimpleNamespace(status_code=200)

    monkeypatch.setattr(sm, "get_config", lambda: _Cfg())
    monkeypatch.setattr(sm, "_exe_for_backend", lambda b: tmp_path / "fake-server.exe")
    monkeypatch.setattr(sm, "_port_is_free", lambda port: True)
    monkeypatch.setattr(sm.LlamaServer, "_open_server_log", _fake_open)
    monkeypatch.setattr(sm.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(sm.requests, "get", _fake_get)
    monkeypatch.setattr(sm.time, "sleep", lambda s: None)
    monkeypatch.setattr(sm, "refresh_hardware_memory", lambda hw, force=True: None, raising=False)

    server = sm.LlamaServer()
    server.start(
        model,
        _FakeHw(),
        backend=Backend.VULKAN,
        params_override=LlamaParams(n_gpu_layers=999, port=8099, n_threads=4),
        allow_fallback=False,
    )
    try:
        snap = tracker.snapshot()
        assert snap.ready and not snap.active
        assert snap.backend == "vulkan"
        assert snap.gpu_layers == snap.total_layers and snap.gpu_layers > 0
        assert snap.measured_gpu_layers == 32
        assert snap.measured_gpu_bytes == 4096 * MIB
        assert snap.measured_cpu_bytes == 1024 * MIB
        assert snap.port == 8099
        assert "actual" in lp.snapshot_lines(snap)["gpu"]
    finally:
        server.stop()
        lp.reset_load_tracker()


# ── Model Manager live banner ───────────────────────────────────────────
@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_model_manager_panel_shows_live_size_and_offload(qapp, tmp_path):
    from ai.optimizer import LlamaParams
    from app.config import Config
    from ui.widgets.model_manager import ModelManagerPanel

    lp.reset_load_tracker()
    tracker = lp.get_load_tracker()
    model = _make_model(tmp_path)
    cfg = Config(tmp_path / "config.json")
    cfg.update({"models_dir": str(tmp_path / "models")}, save=False)

    panel = ModelManagerPanel(config=cfg, hw=_FakeHw())
    panel._set_busy(True)
    tracker.begin(
        model,
        LlamaParams(n_gpu_layers=999),
        _FakeHw(),
        backend="vulkan",
        info=_fake_info(),
    )
    panel._poll_load_progress()
    text = panel.load_status_label.text()
    assert "Total model size:" in text
    assert "GPU offload (estimated):" in text
    assert "100%" in text
    assert panel.load_status_label.text() == text
    assert not panel.load_status_label.isHidden()
    assert not panel.load_progress.isHidden()
    assert panel.load_progress.value() >= 5

    tracker.feed_log_line("load_tensors: offloaded 32/32 layers to GPU")
    tracker.feed_log_line("load_tensors: CUDA0 model buffer size = 4096.00 MiB")
    panel._poll_load_progress()
    text = panel.load_status_label.text()
    assert "GPU offload (actual):" in text
    assert "4.00 GB" in text
    assert "32/32 layers" in text

    panel._set_busy(False)
    panel.deleteLater()
    lp.reset_load_tracker()
