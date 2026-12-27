"""First-run onboarding plan: hardware check, model suggestions, disk space."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from app.config import get_config
from app.constants import MODELS_DIR


def _config(config: Any = None):
    return config if config is not None else get_config()


def plan_onboarding(hw: Any = None, config: Any = None) -> dict[str, Any]:
    """Build the data the first-run wizard displays (never raises)."""
    cfg = _config(config)
    hardware = hw
    hw_error = ""
    if hardware is None:
        try:
            from ai.hardware import detect_hardware

            hardware = detect_hardware()
        except Exception as exc:  # noqa: BLE001
            hw_error = str(exc)
    ram = vram = 0.0
    total_ram = total_vram = 0.0
    backend = ""
    gpu_name = ""
    if hardware is not None:
        try:
            ram = float(getattr(hardware, "usable_ram_gb", 0.0) or 0.0)
            vram = float(getattr(hardware, "usable_vram_gb", 0.0) or 0.0)
            total_ram = float(
                getattr(hardware, "total_ram_gb", 0.0)
                or getattr(hardware, "ram_gb", 0.0)
                or 0.0
            )
            total_vram = float(
                getattr(hardware, "total_vram_gb", 0.0)
                or getattr(hardware, "vram_gb", 0.0)
                or 0.0
            )
            backend = str(getattr(hardware, "recommended_backend", "") or "")
            if hasattr(hardware, "recommended_backend") and not isinstance(hardware.recommended_backend, str):
                try:
                    backend = str(hardware.recommended_backend().value)
                except Exception:  # noqa: BLE001
                    backend = str(hardware.recommended_backend)
            primary = getattr(hardware, "primary_gpu", None)
            if callable(getattr(hardware, "primary_gpu", None)):
                primary = hardware.primary_gpu()
            if primary is not None:
                gpu_name = str(getattr(primary, "name", "") or "")
        except Exception:  # noqa: BLE001
            pass
    suggestions: list[dict[str, Any]] = []
    try:
        from ai.model_hub import suggest_for_hardware

        if hardware is not None:
            suggestions = [e.to_dict() for e in suggest_for_hardware(hardware, limit=3)]
    except Exception:  # noqa: BLE001
        suggestions = []
    models_dir = Path(str(cfg.get("models_dir") or MODELS_DIR))
    try:
        models_dir.mkdir(parents=True, exist_ok=True)
        disk_free_gb = shutil.disk_usage(models_dir).free / (1024 ** 3)
    except OSError:
        disk_free_gb = 0.0
    try:
        models_dir_gb = sum(
            p.stat().st_size for p in models_dir.glob("*.gguf") if p.is_file()
        ) / (1024 ** 3)
        model_count = len(list(models_dir.glob("*.gguf")))
    except OSError:
        models_dir_gb = 0.0
        model_count = 0
    if vram >= 6:
        tier = "gpu"
    elif ram >= 7:
        tier = "cpu-good"
    else:
        tier = "cpu-limited"
    steps = ["hardware", "model", "download", "load"]
    return {
        "first_run": bool(cfg.get("first_run", True)),
        "completed": bool(cfg.get("onboarding_completed", False)),
        "tier": tier,
        "hardware": {
            "ram_gb": round(total_ram or ram, 2),
            "usable_ram_gb": round(ram, 2),
            "vram_gb": round(total_vram or vram, 2),
            "usable_vram_gb": round(vram, 2),
            "backend": backend,
            "gpu_name": gpu_name,
            "error": hw_error,
        },
        "suggestions": suggestions,
        "models_dir": str(models_dir),
        "model_count": model_count,
        "models_size_gb": round(models_dir_gb, 2),
        "disk_free_gb": round(disk_free_gb, 2),
        "steps": steps,
    }


def mark_onboarding_completed(config: Any = None) -> None:
    cfg = _config(config)
    try:
        cfg.update({"first_run": False, "onboarding_completed": True})
    except Exception:  # noqa: BLE001
        pass


def reset_onboarding(config: Any = None) -> None:
    cfg = _config(config)
    try:
        cfg.update({"first_run": True, "onboarding_completed": False})
    except Exception:  # noqa: BLE001
        pass
