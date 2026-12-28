"""Regression tests: a selected context size must really be applied by llama-server."""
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
    """Write a minimal GGUF file that inspect_gguf can read."""
    kvs = [
        _gguf_str("general.architecture") + struct.pack("<I", 8) + _gguf_str(arch),
        _gguf_str(f"{arch}.context_length") + struct.pack("<I", 4) + struct.pack("<I", context_length),
    ]
    header = b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 0) + struct.pack("<Q", len(kvs))
    path.write_bytes(header + b"".join(kvs) + b"\0" * 128)
    return path


def _fake_hw():
    from ai.hardware import HardwareProfile

    return HardwareProfile(total_ram_gb=16.0, cpu_cores=8, cpu_threads=16, gpus=[])


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


# ── optimizer / CLI args ────────────────────────────────────────────────
def test_context_above_training_enables_yarn_automatically(tmp_path):
    from ai.optimizer import LlamaParams

    model = _write_gguf(tmp_path / "tiny.gguf", context_length=1024)
    params = LlamaParams(n_ctx=4096)
    args = params.to_cli_args(model)

    assert args[args.index("-c") + 1] == "4096"
    assert args[args.index("--rope-scaling") + 1] == "yarn"
    assert float(args[args.index("--rope-scale") + 1]) == pytest.approx(4.0)
    assert params.rope_scaling == "yarn"
    assert params.rope_scale == pytest.approx(4.0)


def test_context_within_training_is_not_scaled(tmp_path):
    from ai.optimizer import LlamaParams

    model = _write_gguf(tmp_path / "tiny.gguf", context_length=4096)
    params = LlamaParams(n_ctx=4096)
    args = params.to_cli_args(model)

    assert args[args.index("-c") + 1] == "4096"
    assert "--rope-scaling" not in args
    assert "--rope-scale" not in args
    assert params.rope_scaling == ""


def test_existing_yarn_scale_is_bumped_only_when_too_small(tmp_path):
    from ai.optimizer import LlamaParams, ensure_context_extrapolation

    model = _write_gguf(tmp_path / "tiny.gguf", context_length=1024)

    small = LlamaParams(n_ctx=8192, rope_scaling="yarn", rope_scale=2.0)
    assert ensure_context_extrapolation(small, model) is True
    assert small.rope_scale == pytest.approx(8.0)

    enough = LlamaParams(n_ctx=2048, rope_scaling="yarn", rope_scale=4.0)
    assert ensure_context_extrapolation(enough, model) is False
    assert enough.rope_scale == pytest.approx(4.0)


def test_non_power_of_two_context_scale_rounds_up(tmp_path):
    from ai.optimizer import yarn_scale_for_context

    scale = yarn_scale_for_context(1500, 1024)
    assert scale >= 1500 / 1024
    assert scale == pytest.approx(1.465)


def test_manual_linear_or_none_rope_is_respected_not_overridden(tmp_path):
    from ai.optimizer import LlamaParams, resolve_context_coverage

    model = _write_gguf(tmp_path / "tiny.gguf", context_length=1024)
    for rope in ("linear", "none"):
        params = LlamaParams(n_ctx=4096, rope_scaling=rope)
        cov = resolve_context_coverage(params, model)
        assert cov.mode == "conflict"
        assert cov.effective_ctx == 1024
        assert "manually set" in cov.conflict_reason

        args = params.to_cli_args(model)
        assert args[args.index("-c") + 1] == "4096"
        assert args[args.index("--rope-scaling") + 1] == rope
        assert "--rope-scale" not in args
        assert params.rope_scaling == rope


def test_auto_yarn_disabled_reports_conflict_and_does_not_override(tmp_path):
    from ai.optimizer import LlamaParams, resolve_context_coverage

    model = _write_gguf(tmp_path / "tiny.gguf", context_length=1024)
    params = LlamaParams(n_ctx=4096, auto_yarn_context=False)
    cov = resolve_context_coverage(params, model)
    assert cov.mode == "conflict"
    assert "disabled" in cov.conflict_reason

    args = params.to_cli_args(model)
    assert "--rope-scaling" not in args
    assert params.rope_scaling == ""

    # Explicit sufficient YaRN still works with auto extension turned off.
    manual = LlamaParams(
        n_ctx=2048, auto_yarn_context=False, rope_scaling="yarn", rope_scale=2.0
    )
    cov_manual = resolve_context_coverage(manual, model)
    assert cov_manual.mode == "yarn"
    assert cov_manual.effective_ctx == 2048


def test_context_memory_estimate_and_fit_to_memory(tmp_path):
    from ai.optimizer import (
        estimate_context_memory,
        max_context_for_memory,
        usable_memory_for_context,
    )

    model = _write_gguf(tmp_path / "tiny.gguf", context_length=1024)
    hw = _fake_hw()
    assert usable_memory_for_context(hw) > 0
    est = estimate_context_memory(model, 4096, info=None)
    assert est.kv_gb > 0
    assert est.total_gb >= est.kv_gb

    fit = max_context_for_memory(model, hw, allow_extend=True)
    assert fit >= 512 and fit <= 131072
    assert fit % 512 == 0

    # With auto-extension disabled the suggested size never exceeds native.
    fit_native = max_context_for_memory(model, hw, allow_extend=False)
    assert fit_native == 1024


def test_server_verify_context_flags_mismatch(tmp_path, monkeypatch):
    from ai import server_manager as sm
    from ai.client import LlamaClient
    from ai.optimizer import LlamaParams

    model = _write_gguf(tmp_path / "tiny.gguf", context_length=1024)
    server = sm.LlamaServer()
    server._port = 18299

    monkeypatch.setattr(LlamaClient, "get_context_size", lambda self, timeout=2.0: 1024)
    params = LlamaParams(n_ctx=4096, auto_yarn_context=False)
    server._verify_context(model, params)
    assert server.actual_n_ctx == 1024
    assert server.requested_n_ctx == 4096
    assert "Requested context 4,096" in server.context_warning
    assert "1,024 tokens" in server.context_warning

    monkeypatch.setattr(LlamaClient, "get_context_size", lambda self, timeout=2.0: 4096)
    server._verify_context(model, LlamaParams(n_ctx=4096))
    assert server.actual_n_ctx == 4096
    assert server.context_warning == ""


def test_from_config_keeps_globally_pinned_context_and_scales_it(tmp_path, monkeypatch):
    from ai import tune_cache
    from ai.optimizer import LlamaParams
    from app.config import Config

    monkeypatch.setattr(tune_cache, "CACHE_FILE", tmp_path / "tune.json")
    model = _write_gguf(tmp_path / "tiny.gguf", context_length=1024)
    cfg = Config(tmp_path / "config.json")
    cfg.update({
        "auto_optimize": True,
        "auto_arch_preset": False,
        "auto_pinned_fields": ["n_ctx"],
        "n_ctx": 4096,
    }, save=False)

    params = LlamaParams.from_config(cfg, model_path=model, hw=_fake_hw())

    assert params.n_ctx == 4096
    assert params.rope_scaling == "yarn"
    assert params.rope_scale == pytest.approx(4.0)


def test_server_refresh_auto_fields_keeps_pinned_context_above_native(tmp_path, monkeypatch):
    from ai import server_manager as sm
    from ai import tune_cache
    from ai.optimizer import LlamaParams
    from app.config import Config

    monkeypatch.setattr(tune_cache, "CACHE_FILE", tmp_path / "tune.json")
    model = _write_gguf(tmp_path / "tiny.gguf", context_length=1024)
    cfg = Config(tmp_path / "config.json")
    cfg.update({"auto_optimize": True, "auto_arch_preset": False}, save=False)
    tune_cache.set_model_override(model, "n_ctx", 4096)

    server = sm.LlamaServer()
    params = server._refresh_auto_fields(LlamaParams(n_ctx=4096), model, _fake_hw(), cfg)

    assert params.n_ctx == 4096
    args = params.to_cli_args(model)
    assert args[args.index("-c") + 1] == "4096"
    assert args[args.index("--rope-scaling") + 1] == "yarn"
    assert float(args[args.index("--rope-scale") + 1]) == pytest.approx(4.0)


# ── UI round-trip ───────────────────────────────────────────────────────
def _make_widget(tmp_path, monkeypatch, *, context_length: int = 1024):
    from ai import tune_cache
    from app.config import Config
    import ui.widgets.model_load_settings as mls

    monkeypatch.setattr(tune_cache, "CACHE_FILE", tmp_path / "tune.json")
    monkeypatch.setattr(mls, "refresh_hardware_memory", lambda *a, **k: None)
    model = _write_gguf(tmp_path / "tiny.gguf", context_length=context_length)
    cfg = Config(tmp_path / "config.json")
    cfg.update({"auto_optimize": True, "auto_arch_preset": False, "n_ctx": 1024}, save=False)
    return mls.ModelLoadSettingsWidget(cfg, _fake_hw()), cfg, model


def test_ui_global_pin_context_survives_selecting_model(qapp, tmp_path, monkeypatch):
    widget, cfg, model = _make_widget(tmp_path, monkeypatch)

    # Pin context before a model is selected (global pin), then choose a model.
    widget._lock_buttons["n_ctx"].setChecked(True)
    widget.n_ctx.setValue(4096)
    assert cfg.get("n_ctx") == 4096

    widget.set_model_info(model)

    assert "n_ctx" in widget._pinned
    assert widget.n_ctx.value() == 4096
    assert widget.n_ctx.isEnabled()
    assert "4,096" in widget.ctx_extrap_label.text()
    assert "1,024" in widget.ctx_extrap_label.text()

    params = widget.params()
    assert params.n_ctx == 4096
    assert params.rope_scaling == "yarn"
    assert params.rope_scale == pytest.approx(4.0)


def test_ui_per_model_pinned_context_round_trips(qapp, tmp_path, monkeypatch):
    from ai import tune_cache
    from app.config import Config
    import ui.widgets.model_load_settings as mls

    widget, cfg, model = _make_widget(tmp_path, monkeypatch)
    widget.set_model_info(model)
    # Auto-tune caps at native context, but the field stays editable so a manual
    # entry is never blocked; editing it self-locks the value.
    assert widget.n_ctx.value() == 1024
    assert widget.n_ctx.isEnabled()

    widget._lock_buttons["n_ctx"].setChecked(True)
    widget.n_ctx.setValue(4096)
    assert tune_cache.get_model_overrides(model).get("n_ctx") == 4096

    cfg.update(widget.to_config_dict(), save=False)
    # Rebuild the widget (app restart / dialog reopen): value and lock persist.
    again = mls.ModelLoadSettingsWidget(Config(tmp_path / "config.json"), _fake_hw())
    again.set_model_info(model)
    assert "n_ctx" in again._pinned
    assert again.n_ctx.value() == 4096
    assert again.n_ctx.isEnabled()
    params = again.params()
    assert params.n_ctx == 4096
    assert params.rope_scaling == "yarn"
    assert params.rope_scale == pytest.approx(4.0)


def test_ui_manual_context_entry_self_locks_and_is_honored(qapp, tmp_path, monkeypatch):
    from ai import server_manager as sm
    from ai import tune_cache

    widget, cfg, model = _make_widget(tmp_path, monkeypatch)
    widget.set_model_info(model)
    assert widget.auto_opt_chk.isChecked()
    assert widget.n_ctx.value() == 1024

    # Typing a new context while auto-optimize is on must win: the field
    # self-locks and auto-tune/load refresh must keep the manual value.
    widget.n_ctx.setValue(8192)
    assert "n_ctx" in widget._pinned
    assert widget._lock_buttons["n_ctx"].isChecked()
    assert tune_cache.get_model_overrides(model).get("n_ctx") == 8192

    cfg.update(widget.to_config_dict(), save=False)
    assert cfg.get("effective_context_size") == 8192
    assert cfg.get("n_ctx") == 1024  # global value is not leaked

    params = widget.params()
    assert params.n_ctx == 8192
    assert params.rope_scaling == "yarn"
    assert params.rope_scale == pytest.approx(8.0)
    assert "-c 8192" in widget.preview_command()

    # The server-side auto refresh path (used by the Models tab load worker)
    # must keep the manual context too.
    server = sm.LlamaServer()
    refreshed = server._refresh_auto_fields(params, model, _fake_hw(), cfg)
    assert refreshed.n_ctx == 8192
    assert refreshed.rope_scale == pytest.approx(8.0)

    # Selecting the model again (dialog reopen) restores the locked value.
    again = type(widget)(cfg, _fake_hw())
    again.set_model_info(model)
    assert again.n_ctx.value() == 8192
    assert "n_ctx" in again._pinned
    assert again.params().n_ctx == 8192


def test_ui_manual_context_survives_reenabling_auto_optimize(qapp, tmp_path, monkeypatch):
    from ai import tune_cache

    widget, _cfg, model = _make_widget(tmp_path, monkeypatch)
    widget.set_model_info(model)
    widget.auto_opt_chk.setChecked(False)
    widget.n_ctx.setValue(8192)
    assert widget.n_ctx.value() == 8192

    # Turning auto-optimize back on must not discard the manual entry.
    widget.auto_opt_chk.setChecked(True)
    assert "n_ctx" in widget._pinned
    assert widget.n_ctx.value() == 8192
    assert tune_cache.get_model_overrides(model).get("n_ctx") == 8192
    params = widget.params()
    assert params.n_ctx == 8192
    assert params.rope_scale == pytest.approx(8.0)


def test_ui_manual_context_before_selecting_model_is_global_pin(qapp, tmp_path, monkeypatch):
    widget, cfg, model = _make_widget(tmp_path, monkeypatch)
    # No model selected yet; type a context while auto-optimize is on.
    widget.n_ctx.setValue(4096)
    assert "n_ctx" in widget._pinned
    assert cfg.get("n_ctx") == 4096
    assert "n_ctx" in (cfg.get("auto_pinned_fields") or [])

    widget.set_model_info(model)
    assert widget.n_ctx.value() == 4096
    assert widget.params().n_ctx == 4096


def test_explicit_parallel_slots_keep_requested_context_unified(tmp_path):
    from ai.optimizer import LlamaParams

    model = _write_gguf(tmp_path / "tiny.gguf", context_length=8192)
    auto_args = LlamaParams(n_ctx=4096, n_parallel=4, kv_unified="auto").to_cli_args(model)
    assert auto_args[auto_args.index("-c") + 1] == "4096"
    assert "--kv-unified" in auto_args

    # Explicitly disabling unified KV is still respected.
    off_args = LlamaParams(n_ctx=4096, n_parallel=4, kv_unified="off").to_cli_args(model)
    assert "--no-kv-unified" in off_args
    assert "--kv-unified" not in off_args


def test_ui_effective_yarn_is_visible_in_label_preview_and_config(qapp, tmp_path, monkeypatch):
    widget, cfg, model = _make_widget(tmp_path, monkeypatch)
    widget._lock_buttons["n_ctx"].setChecked(True)
    widget.n_ctx.setValue(4096)
    widget.set_model_info(model)

    text = widget.ctx_extrap_label.text()
    assert "Effective at load: 4,096 tokens via YaRN ×4" in text
    assert "Estimated KV cache" in text

    preview = widget.preview_command()
    assert "-c 4096" in preview
    assert "--rope-scaling yarn" in preview
    assert "--rope-scale 4" in preview

    data = widget.to_config_dict()
    assert data["effective_context_size"] == 4096
    assert data["effective_rope_scaling"] == "yarn"
    assert data["effective_rope_scale"] == pytest.approx(4.0)
    assert data["auto_yarn_context"] is True


def test_ui_model_default_and_conflict_messages(qapp, tmp_path, monkeypatch):
    widget, _cfg, model = _make_widget(tmp_path, monkeypatch)
    widget.set_model_info(model)

    # 0 = model default: clarify the effective size.
    widget.auto_opt_chk.setChecked(False)
    widget.n_ctx.setValue(0)
    text = widget.ctx_extrap_label.text()
    assert "0 uses the model's default" in text
    assert "1,024" in text

    # Manual Linear RoPE above native: warn instead of silently overriding.
    widget.n_ctx.setValue(4096)
    idx = widget.rope_scaling.findData("linear")
    assert idx >= 0
    widget.rope_scaling.setCurrentIndex(idx)
    text = widget.ctx_extrap_label.text()
    assert "manually set to 'linear'" in text
    assert "will cap it" in text
    args = widget.params().to_cli_args(model)
    assert args[args.index("--rope-scaling") + 1] == "linear"
    assert "--rope-scale" not in args


def test_ui_fit_to_memory_pins_value_and_respects_auto_yarn(qapp, tmp_path, monkeypatch):
    from ai import tune_cache

    widget, _cfg, model = _make_widget(tmp_path, monkeypatch)
    widget.set_model_info(model)

    widget.auto_yarn_context.setChecked(False)
    widget._fit_context_to_memory()
    assert widget.n_ctx.value() == 1024
    assert "n_ctx" in widget._pinned
    assert tune_cache.get_model_overrides(model).get("n_ctx") == 1024

    widget.auto_yarn_context.setChecked(True)
    widget._fit_context_to_memory()
    value = widget.n_ctx.value()
    assert value >= 512 and value % 512 == 0
    assert tune_cache.get_model_overrides(model).get("n_ctx") == value
    assert "Effective at load:" in widget.ctx_extrap_label.text() or value <= 1024
