"""Regression tests for model loading, fallback, backend and context fixes."""
from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402


def _gguf_str(text: str) -> bytes:
    raw = text.encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def _write_gguf(path: Path, *, arch: str = "qwen2", context_length: int = 1024) -> Path:
    kvs = [
        _gguf_str("general.architecture") + struct.pack("<I", 8) + _gguf_str(arch),
        _gguf_str(f"{arch}.context_length")
        + struct.pack("<I", 4)
        + struct.pack("<I", context_length),
    ]
    header = b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 0) + struct.pack("<Q", len(kvs))
    path.write_bytes(header + b"".join(kvs) + b"\0" * 128)
    return path


def _fake_hw():
    from ai.hardware import HardwareProfile

    return HardwareProfile(total_ram_gb=16.0, cpu_cores=8, cpu_threads=16, gpus=[])


def test_launch_fallback_emits_single_free_port(tmp_path, monkeypatch):
    from ai import load_progress
    from ai import server_manager as sm
    from ai.optimizer import LlamaParams
    from app.constants import Backend

    load_progress.reset_load_tracker()
    model = _write_gguf(tmp_path / "tiny.gguf")
    captured: dict[str, object] = {}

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

    def _fake_popen(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        return _Proc()

    monkeypatch.setattr(sm, "_exe_for_backend", lambda b: tmp_path / "llama-server.exe")
    monkeypatch.setattr(sm, "_find_free_port", lambda start, end: 18123)
    monkeypatch.setattr(sm.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(
        sm.LlamaServer, "_open_server_log", lambda self: setattr(self, "_log_handle", None)
    )
    monkeypatch.setattr(sm.LlamaServer, "_wait_until_healthy", lambda self: None)
    monkeypatch.setattr(sm.LlamaServer, "_verify_context", lambda self, *a, **k: None)

    server = sm.LlamaServer()
    params = LlamaParams(n_ctx=1024, port=8099, n_threads=2)
    try:
        server._launch_once(
            model, _fake_hw(), Backend.CPU, params, use_configured_port=False
        )
        cmd = captured["cmd"]
        assert isinstance(cmd, list)
        assert cmd.count("--port") == 1
        assert cmd[cmd.index("--port") + 1] == "18123"
        assert server.port == 18123
        assert server._params is not None and server._params.port == 18123
    finally:
        load_progress.reset_load_tracker()


def test_configured_port_conflict_is_not_retried_with_safer_settings():
    from ai import server_manager as sm

    exc = sm.ServerError("Configured port 8080 is already in use.")
    assert sm._should_retry_load(exc) is False
    assert sm._should_retry_load(sm.ServerError("out of memory")) is True


def test_start_persists_actual_backend_and_learned_kv_offload(tmp_path, monkeypatch):
    from ai import hardware
    from ai import server_manager as sm
    from ai import tune_cache
    from ai.hardware import HardwareProfile
    from ai.optimizer import LlamaParams, learned_auto_params
    from app.config import Config
    from app.constants import Backend

    monkeypatch.setattr(tune_cache, "CACHE_FILE", tmp_path / "tune.json")
    monkeypatch.setattr(hardware, "refresh_hardware_memory", lambda *a, **k: None)
    model = _write_gguf(tmp_path / "tiny.gguf")
    cfg = Config(tmp_path / "config.json")
    cfg.update({"auto_optimize": True, "auto_arch_preset": False}, save=False)
    hw = HardwareProfile(total_ram_gb=16.0, cpu_cores=8, cpu_threads=16, gpus=[])
    monkeypatch.setattr(hw, "recommended_backend", lambda: Backend.VULKAN)
    monkeypatch.setattr(sm, "get_config", lambda: cfg)
    monkeypatch.setattr(
        sm.LlamaServer, "_refresh_auto_fields", lambda self, params, model, hw, cfg: params
    )

    def _fake_launch(self, model, hw, backend, params, *, use_configured_port=True):
        params.kv_offload = False
        self._backend = Backend.CPU
        self._params = params

    monkeypatch.setattr(sm.LlamaServer, "_launch_once", _fake_launch)

    server = sm.LlamaServer()
    server.start(
        model,
        hw,
        params_override=LlamaParams(n_ctx=1024, kv_offload=True),
        allow_fallback=False,
    )

    entry = tune_cache.get_successful_tune(model, hw)
    assert entry is not None
    assert entry["backend"] == "cpu"
    assert entry["params"]["kv_offload"] is False
    assert learned_auto_params(model, hw).get("kv_offload") is False

    params = LlamaParams.from_config(cfg, model_path=model, hw=hw)
    assert params.kv_offload is False


def test_build_plan_respects_explicit_cpu_backend(tmp_path, monkeypatch):
    from ai import hardware
    from ai import optimizer
    from ai import tune_cache
    from ai.hardware import GPUInfo, HardwareProfile
    from app.config import Config
    from app.constants import Backend

    monkeypatch.setattr(tune_cache, "CACHE_FILE", tmp_path / "tune.json")
    monkeypatch.setattr(
        hardware, "_backend_binary_exists", lambda b: b == Backend.CUDA
    )
    monkeypatch.setattr(hardware, "_any_backend_installed", lambda: True)
    hw = HardwareProfile(
        total_ram_gb=32.0,
        cpu_cores=8,
        cpu_threads=16,
        gpus=[GPUInfo(name="NVIDIA GeForce RTX 4090", vendor="nvidia", vram_gb=24.0)],
    )
    model = _write_gguf(tmp_path / "tiny.gguf", context_length=32768)

    cfg_cpu = Config(tmp_path / "cpu.json")
    cfg_cpu.update({"backend": "cpu"}, save=False)
    cfg_auto = Config(tmp_path / "auto.json")
    cfg_auto.update({"backend": "auto"}, save=False)

    plan_cpu = optimizer._build_plan(model, hw, config=cfg_cpu)
    plan_auto = optimizer._build_plan(model, hw, config=cfg_auto)
    assert plan_cpu.backend == "cpu"
    assert plan_cpu.has_gpu is False
    assert plan_cpu.n_gpu_layers == 0
    assert plan_auto.backend == "cuda"
    assert plan_auto.has_gpu is True
    assert plan_auto.n_gpu_layers == 999


def test_config_bool_strings_and_effective_context_persist(tmp_path):
    from agent.compaction import resolve_context_window
    from app.config import Config

    cfg = Config(tmp_path / "config.json")
    for raw, expected in (
        ("1", True),
        ("yes", True),
        ("on", True),
        ("TRUE", True),
        ("0", False),
        ("no", False),
        ("off", False),
        ("false", False),
    ):
        cfg.update({"auto_optimize": raw}, save=False)
        assert cfg.get_bool("auto_optimize") is expected

    cfg.update(
        {
            "auto_optimize": True,
            "n_ctx": None,
            "effective_context_size": 16384,
            "effective_rope_scaling": "yarn",
            "effective_rope_scale": 2.0,
        },
        save=False,
    )
    cfg.save()
    again = Config(tmp_path / "config.json")
    assert again.get("effective_context_size") == 16384
    assert again.get("effective_rope_scaling") == "yarn"
    assert again.effective_context_size() == 16384
    assert resolve_context_window(object(), again) == 16384

    again.update({"n_ctx": 4096}, save=False)
    assert again.effective_context_size() == 4096


def test_fallback_recomputes_yarn_scale_for_halved_custom_context(tmp_path, monkeypatch):
    from ai import tune_cache
    from ai.optimizer import build_fallback_attempts, LlamaParams
    import ui.widgets.model_load_settings as mls
    from app.config import Config
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(tune_cache, "CACHE_FILE", tmp_path / "tune.json")
    monkeypatch.setattr(mls, "refresh_hardware_memory", lambda *a, **k: None)
    model = _write_gguf(tmp_path / "tiny.gguf", context_length=4096)
    hw = _fake_hw()
    cfg = Config(tmp_path / "config.json")
    cfg.update({"auto_optimize": True, "auto_arch_preset": False}, save=False)
    widget = mls.ModelLoadSettingsWidget(cfg, hw)
    widget.set_model_info(model)
    widget._lock_buttons["n_ctx"].setChecked(True)
    widget.n_ctx.setValue(16384)

    # The UI params() path returns the resolved plan (yarn x4 for 16384/4096).
    params = widget.params()
    assert params.n_ctx == 16384
    assert params.rope_scaling == "yarn"
    assert params.rope_scale == pytest.approx(4.0)

    fallback, _backend = build_fallback_attempts(params, model, hw)[0]
    assert fallback.n_ctx == 8192
    assert fallback.rope_scaling == "yarn"
    assert fallback.rope_scale == pytest.approx(2.0)
    args = fallback.to_cli_args(model)
    assert args[args.index("-c") + 1] == "8192"
    assert args[args.index("--rope-scaling") + 1] == "yarn"
    assert float(args[args.index("--rope-scale") + 1]) == pytest.approx(2.0)

    # When halving reaches the native context, the auto YaRN is cleared.
    widget.n_ctx.setValue(8192)
    params = widget.params()
    assert params.rope_scale == pytest.approx(2.0)
    fallback, _backend = build_fallback_attempts(params, model, hw)[0]
    assert fallback.n_ctx == 4096
    assert fallback.rope_scaling == ""
    assert fallback.rope_scale == 0.0
    args = fallback.to_cli_args(model)
    assert args[args.index("-c") + 1] == "4096"
    assert "--rope-scaling" not in args
    assert "--rope-scale" not in args

    # Manual YaRN with auto-extension disabled is left alone.
    manual = LlamaParams(
        n_ctx=16384,
        auto_yarn_context=False,
        rope_scaling="yarn",
        rope_scale=4.0,
    )
    manual_fb, _backend = build_fallback_attempts(manual, model, hw)[0]
    assert manual_fb.n_ctx == 8192
    assert manual_fb.rope_scaling == "yarn"
    assert manual_fb.rope_scale == pytest.approx(4.0)


def test_per_model_pinned_context_does_not_leak_into_global_pin(tmp_path, monkeypatch):
    from ai import tune_cache
    from ai.optimizer import LlamaParams
    from app.config import Config
    from PySide6.QtWidgets import QApplication
    import ui.widgets.model_load_settings as mls

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(tune_cache, "CACHE_FILE", tmp_path / "tune.json")
    monkeypatch.setattr(mls, "refresh_hardware_memory", lambda *a, **k: None)
    model_a = _write_gguf(tmp_path / "a.gguf", context_length=1024)
    model_b = _write_gguf(tmp_path / "b.gguf", context_length=1024)
    hw = _fake_hw()
    cfg = Config(tmp_path / "config.json")
    cfg.update(
        {
            "auto_optimize": True,
            "auto_arch_preset": False,
            "auto_pinned_fields": ["n_ctx"],
            "n_ctx": 4096,
        },
        save=False,
    )
    widget = mls.ModelLoadSettingsWidget(cfg, hw)
    widget.set_model_info(model_a)
    assert widget.n_ctx.value() == 4096

    # Edit the context while a model is selected: this is a per-model pin,
    # not a change to the global pinned value.
    widget.n_ctx.setValue(8192)
    assert tune_cache.get_model_overrides(model_a).get("n_ctx") == 8192
    assert cfg.get("n_ctx") == 4096

    # Persisting on load/save must not leak model A's value into config.json.
    cfg.update(widget.to_config_dict(), save=False)
    assert cfg.get("n_ctx") == 4096
    assert cfg.get("effective_context_size") == 8192

    # Model B has no per-model pin, so it keeps the global 4096 context and
    # the matching YaRN scale in both UI and palette/from_config loads.
    widget.set_model_info(model_b)
    assert widget.n_ctx.value() == 4096
    params_b = widget.params()
    assert params_b.n_ctx == 4096
    assert params_b.rope_scale == pytest.approx(4.0)
    from_config_b = LlamaParams.from_config(cfg, model_path=model_b, hw=hw)
    assert from_config_b.n_ctx == 4096
    assert from_config_b.rope_scale == pytest.approx(4.0)

    # Model A still gets its own pinned custom context.
    from_config_a = LlamaParams.from_config(cfg, model_path=model_a, hw=hw)
    assert from_config_a.n_ctx == 8192
    assert from_config_a.rope_scale == pytest.approx(8.0)


def test_per_model_pinned_context_does_not_leak_on_model_switch(tmp_path, monkeypatch):
    from ai import tune_cache
    from app.config import Config
    from PySide6.QtWidgets import QApplication
    import ui.widgets.model_load_settings as mls

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(tune_cache, "CACHE_FILE", tmp_path / "tune.json")
    monkeypatch.setattr(mls, "refresh_hardware_memory", lambda *a, **k: None)
    model_a = _write_gguf(tmp_path / "a.gguf", context_length=1024)
    model_b = _write_gguf(tmp_path / "b.gguf", context_length=1024)
    hw = _fake_hw()
    cfg = Config(tmp_path / "config.json")
    cfg.update(
        {"auto_optimize": False, "auto_arch_preset": False, "n_ctx": 4096},
        save=False,
    )
    widget = mls.ModelLoadSettingsWidget(cfg, hw)
    widget.set_model_info(model_a)
    widget._lock_buttons["n_ctx"].setChecked(True)
    widget.n_ctx.setValue(8192)
    assert widget.params().n_ctx == 8192

    # Switching to model B (which has no lock) restores the shared context.
    widget.set_model_info(model_b)
    assert "n_ctx" not in widget._pinned
    assert widget.n_ctx.value() == 4096
    assert widget.params().n_ctx == 4096

    # Deselecting after locking a model must not write the per-model value
    # into the global config.
    widget.set_model_info(model_a)
    assert widget.n_ctx.value() == 8192
    widget.set_model_info(None)
    assert widget.n_ctx.value() == 4096
    assert widget.to_config_dict().get("n_ctx") == 4096


def test_saved_per_model_preset_drives_all_load_paths(tmp_path, monkeypatch):
    from ai import tune_cache
    from ai.optimizer import LlamaParams
    from app.config import Config
    from PySide6.QtWidgets import QApplication
    import ui.widgets.model_load_settings as mls

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(tune_cache, "CACHE_FILE", tmp_path / "tune.json")
    monkeypatch.setattr(mls, "refresh_hardware_memory", lambda *a, **k: None)
    model_a = _write_gguf(tmp_path / "a.gguf", context_length=4096)
    model_b = _write_gguf(tmp_path / "b.gguf", context_length=4096)
    hw = _fake_hw()
    cfg = Config(tmp_path / "config.json")
    cfg.update(
        {"auto_optimize": True, "auto_arch_preset": False, "n_ctx": 4096},
        save=False,
    )
    widget = mls.ModelLoadSettingsWidget(cfg, hw)
    widget.set_model_info(model_a)
    assert not widget.save_model_preset_chk.isChecked()
    assert widget.save_model_preset_chk.isEnabled()

    # Custom context + sampling for model A, then tick "Save settings for this
    # model" and persist (which is what the Load button / Save does).
    widget._lock_buttons["n_ctx"].setChecked(True)
    widget.n_ctx.setValue(8192)
    widget.temperature.setValue(0.33)
    widget.save_model_preset_chk.setChecked(True)
    assert tune_cache.has_model_preset(model_a)
    preset = tune_cache.get_model_preset(model_a)
    assert preset["n_ctx"] == 8192
    assert preset["temperature"] == pytest.approx(0.33)
    assert "api_key" not in preset

    cfg.update(widget.to_config_dict(), save=False)
    assert cfg.get("n_ctx") == 4096
    assert cfg.get("temperature") == pytest.approx(LlamaParams().temperature)

    # Model B is unaffected by model A's saved settings (UI + palette path).
    widget.set_model_info(model_b)
    assert not widget.save_model_preset_chk.isChecked()
    assert widget.n_ctx.value() == 4096
    assert widget.temperature.value() == pytest.approx(LlamaParams().temperature)
    params_b = widget.params()
    assert params_b.n_ctx == 4096
    assert params_b.temperature == pytest.approx(LlamaParams().temperature)
    from_b = LlamaParams.from_config(cfg, model_path=model_b, hw=hw)
    assert from_b.n_ctx == 4096
    assert from_b.temperature == pytest.approx(LlamaParams().temperature)

    # Selecting model A again restores its saved preset in the UI and in the
    # palette/config load path.
    widget.set_model_info(model_a)
    assert widget.save_model_preset_chk.isChecked()
    assert widget.n_ctx.value() == 8192
    assert widget.temperature.value() == pytest.approx(0.33)
    params_a = widget.params()
    assert params_a.n_ctx == 8192
    assert params_a.temperature == pytest.approx(0.33)
    from_a = LlamaParams.from_config(cfg, model_path=model_a, hw=hw)
    assert from_a.n_ctx == 8192
    assert from_a.temperature == pytest.approx(0.33)
    assert from_a.rope_scaling == "yarn"
    assert from_a.rope_scale == pytest.approx(2.0)

    # The panel load path passes params_override, which refreshes auto fields;
    # the saved preset must still win there.
    from ai.server_manager import LlamaServer

    server = LlamaServer()
    refreshed = server._refresh_auto_fields(
        LlamaParams(n_ctx=4096, temperature=LlamaParams().temperature),
        model_a,
        hw,
        cfg,
    )
    assert refreshed.n_ctx == 8192
    assert refreshed.temperature == pytest.approx(0.33)

    # Unticking removes the saved preset (normal auto/global behavior returns).
    widget.save_model_preset_chk.setChecked(False)
    assert not tune_cache.has_model_preset(model_a)


def test_successful_load_updates_saved_model_preset(tmp_path, monkeypatch):
    from ai import hardware
    from ai import server_manager as sm
    from ai import tune_cache
    from ai.hardware import HardwareProfile
    from ai.optimizer import LlamaParams
    from app.config import Config
    from app.constants import Backend

    monkeypatch.setattr(tune_cache, "CACHE_FILE", tmp_path / "tune.json")
    monkeypatch.setattr(hardware, "refresh_hardware_memory", lambda *a, **k: None)
    model = _write_gguf(tmp_path / "tiny.gguf")
    hw = HardwareProfile(total_ram_gb=16.0, cpu_cores=8, cpu_threads=16, gpus=[])
    cfg = Config(tmp_path / "config.json")
    cfg.update({"auto_optimize": True, "auto_arch_preset": False}, save=False)
    monkeypatch.setattr(sm, "get_config", lambda: cfg)
    monkeypatch.setattr(
        sm.LlamaServer, "_refresh_auto_fields", lambda self, params, model, hw, cfg: params
    )

    def _fake_launch(self, model, hw, backend, params, *, use_configured_port=True):
        params.n_ctx = 2048
        params.port = 18099
        self._backend = Backend.CPU
        self._params = params

    monkeypatch.setattr(sm.LlamaServer, "_launch_once", _fake_launch)
    tune_cache.store_model_preset(model, {"n_ctx": 4096, "port": 0, "temperature": 0.2})

    server = sm.LlamaServer()
    server.start(
        model,
        hw,
        params_override=LlamaParams(n_ctx=4096, port=0, temperature=0.2),
        allow_fallback=False,
    )
    preset = tune_cache.get_model_preset(model)
    assert preset["n_ctx"] == 2048
    assert preset["port"] == 0
    assert preset["temperature"] == pytest.approx(0.2)


def test_model_tab_shows_selected_model_and_target_settings(tmp_path, monkeypatch):
    from app.config import Config
    from PySide6.QtWidgets import QApplication
    import ui.widgets.model_manager as mm

    app = QApplication.instance() or QApplication([])
    model_a = _write_gguf(tmp_path / "alpha-model.gguf", context_length=1024)
    model_b = _write_gguf(tmp_path / "beta-model.gguf", context_length=1024)
    cfg = Config(tmp_path / "config.json")
    cfg.update(
        {"auto_optimize": True, "auto_arch_preset": False, "n_ctx": 4096},
        save=False,
    )
    monkeypatch.setattr(mm, "ensure_models_dir", lambda *a, **k: tmp_path)
    monkeypatch.setattr(mm, "resolve_models_dir", lambda *a, **k: tmp_path)
    monkeypatch.setattr(mm, "is_model_feasible", lambda *a, **k: (True, ""))
    panel = mm.ModelManagerPanel(config=cfg, hw=_fake_hw())

    # The panel auto-selects the first model and names it in the top banner
    # and inside the Load Settings target banner.
    assert panel.selected_record() is not None
    first_name = panel.selected_record().name
    first_plain = panel.selected_model_label.text()
    assert "Your selected model is" in first_plain
    assert first_name in first_plain
    assert "Configuring load settings for:" in panel.load_settings.target_model_label.text()
    assert first_name in panel.load_settings.target_model_label.text()

    # Selecting the other model updates both banners to that model.
    other = model_b if first_name == model_a.name else model_a
    assert panel._select_path(other)
    panel._on_selection_changed()
    assert other.name in panel.selected_model_label.text()
    assert first_name not in panel.selected_model_label.text()
    assert other.name in panel.load_settings.target_model_label.text()
    assert first_name not in panel.load_settings.target_model_label.text()

    # Clearing the selection resets both banners (no stale model name).
    panel.tree.setCurrentItem(None)
    panel._on_selection_changed()
    assert "none" in panel.selected_model_label.text().lower()
    assert "No model selected" in panel.load_settings.target_model_label.text()


def test_llama_client_context_cache_can_refresh(monkeypatch):
    from ai import client as client_mod
    from ai.client import LlamaClient

    state = {"n": 1024}
    calls: list[str] = []

    class _Resp:
        status_code = 200

        def json(self):
            return {"default_generation_settings": {"n_ctx": state["n"]}}

    def _fake_get(url, headers=None, timeout=None):
        calls.append(url)
        return _Resp()

    monkeypatch.setattr(client_mod.requests, "get", _fake_get)
    client = LlamaClient("http://127.0.0.1:1234")
    assert client.get_context_size() == 1024
    state["n"] = 4096
    assert client.get_context_size() == 1024
    assert client.get_context_size(refresh=True) == 4096
    assert len(calls) == 2
    state["n"] = 8192
    client.invalidate_context_size()
    assert client.get_context_size() == 8192
    assert len(calls) == 3


def test_effective_context_prefers_resolved_model_value(tmp_path):
    from app.config import Config

    cfg = Config(tmp_path / "config.json")
    cfg.update({"n_ctx": 4096}, save=False)
    assert cfg.effective_context_size() == 4096
    # A per-model pin/preset resolves a different effective context while the
    # global n_ctx fallback stays unchanged.
    cfg.update({"effective_context_size": 8192}, save=False)
    assert cfg.effective_context_size() == 8192
    # Changing global n_ctx invalidates the stale effective value.
    cfg.update({"n_ctx": 2048}, save=False)
    assert cfg.effective_context_size() == 2048
    cfg.set("effective_context_size", 16384, save=False)
    cfg.set("n_ctx", 1024, save=False)
    assert cfg.effective_context_size() == 1024


def test_apply_model_preset_does_not_overwrite_pinned_fields(monkeypatch):
    from ai import tune_cache
    from ai.optimizer import LlamaParams, apply_model_preset

    monkeypatch.setattr(
        tune_cache,
        "get_model_preset",
        lambda _model: {"n_ctx": 8192, "n_threads": 3, "n_batch": 128},
    )
    params = LlamaParams(n_ctx=2048, n_threads=8, n_batch=512)
    applied = apply_model_preset(params, "model.gguf", skip={"n_ctx"})
    assert applied is True
    assert params.n_ctx == 2048  # pinned value wins
    assert params.n_threads == 3 and params.n_batch == 128


def test_widget_saved_preset_respects_per_model_lock(tmp_path, monkeypatch):
    from ai import tune_cache
    from app.config import Config
    from PySide6.QtWidgets import QApplication
    import ui.widgets.model_load_settings as mls

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(tune_cache, "CACHE_FILE", tmp_path / "tune.json")
    monkeypatch.setattr(mls, "refresh_hardware_memory", lambda *a, **k: None)
    model = _write_gguf(tmp_path / "locked.gguf", context_length=1024)
    cfg = Config(tmp_path / "config.json")
    cfg.update({"auto_optimize": True, "auto_arch_preset": False}, save=False)
    widget = mls.ModelLoadSettingsWidget(cfg, _fake_hw())
    widget.set_model_info(model)
    widget._lock_buttons["n_ctx"].setChecked(True)
    widget.n_ctx.setValue(8192)
    tune_cache.store_model_preset(model, {"n_ctx": 2048, "n_threads": 2})
    assert widget._apply_saved_preset_to_widgets() is True
    assert widget.n_ctx.value() == 8192
    assert widget.n_threads.value() == 2


def test_llama_client_props_uses_server_root_with_v1_suffix(monkeypatch):
    from ai import client as client_mod
    from ai.client import LlamaClient

    calls: list[str] = []

    class _Resp:
        def __init__(self, status, payload):
            self.status_code = status
            self._payload = payload

        def json(self):
            return self._payload

    def _fake_get(url, headers=None, timeout=None):
        calls.append(url)
        if url.endswith("/v1/props"):
            return _Resp(404, {})
        return _Resp(200, {"default_generation_settings": {"n_ctx": 4096}})

    monkeypatch.setattr(client_mod.requests, "get", _fake_get)
    client = LlamaClient("http://127.0.0.1:1234/v1")
    assert client.get_context_size() == 4096
    assert calls == ["http://127.0.0.1:1234/props"]


def test_runtime_invalid_argument_log_still_allows_fallback():
    from ai import server_manager as sm

    runtime = sm.ServerError(
        "llama-server exited early:\n"
        "ggml_vulkan: Device memory allocation of size 123 failed.\n"
        "CUDA error: invalid argument\n"
        "failed to parse tensor metadata"
    )
    assert sm._should_retry_load(runtime) is True
    arg_error = sm.ServerError("server exited:\nerror: invalid argument: --foo\n")
    assert sm._should_retry_load(arg_error) is False
    assert sm._should_retry_load(sm.ServerError("error: unknown argument: --bar")) is False
