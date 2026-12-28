"""
Persistent cache for hardware-aware auto-tuning.

Stores three things in %APPDATA%/DevRoom/auto_tune_cache.json:

* ``entries``   – computed auto-tune plans keyed by
                  (model fingerprint, hardware fingerprint, backend, schema).
* ``success``   – the last *successful* load settings for a model/hardware
                  combination (including settings learned after an automatic
                  fallback). The model fingerprint includes path, size and
                  mtime, and the hardware fingerprint covers GPU names/VRAM,
                  CPU and RAM, so changing the model file or the hardware
                  automatically invalidates the entry.
* ``overrides`` – per-model pinned (locked) fields. When the user locks a
                  field in the UI it is stored here and no longer overwritten
                  by auto-optimize / architecture presets for that model.

All writes are atomic and the file is pruned to a bounded size.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Optional

from app.constants import TUNE_CACHE_FILE

logger = logging.getLogger(__name__)

# Keep module attribute mutable so tests can point it at a temporary file.
CACHE_FILE: Path = TUNE_CACHE_FILE

_CACHE_VERSION = 2
_MAX_ENTRIES = 128
_MAX_SUCCESS = 128
_MAX_OVERRIDES = 256
_MAX_PRESETS = 256

_FILE_LOCK = threading.RLock()


def _sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", errors="replace")).hexdigest()


def _norm_path(model_path: Path | str) -> str:
    try:
        return os.path.normcase(str(Path(model_path).resolve()))
    except OSError:
        return os.path.normcase(str(model_path))


# ── fingerprints ─────────────────────────────────────────────────────────
def model_fingerprint(model_path: Path | str) -> str:
    """Fingerprint of the model file: resolved path + size + mtime."""
    try:
        p = Path(model_path)
        st = p.stat()
        raw = f"{_norm_path(p)}|{st.st_size}|{st.st_mtime_ns}"
    except OSError:
        raw = _norm_path(model_path)
    return _sha1(raw)


def hardware_fingerprint(hw: Any) -> str:
    """Stable fingerprint of the static hardware profile."""
    gpus = []
    for g in getattr(hw, "gpus", None) or []:
        gpus.append([
            str(getattr(g, "name", "") or "").strip().lower(),
            str(getattr(g, "vendor", "") or "").strip().lower(),
            round(float(getattr(g, "vram_gb", 0.0) or 0.0), 2),
        ])
    payload = {
        "gpus": gpus,
        "ram": round(float(getattr(hw, "total_ram_gb", 0.0) or 0.0), 1),
        "cores": int(getattr(hw, "cpu_cores", 0) or 0),
        "threads": int(getattr(hw, "cpu_threads", 0) or 0),
        "cpu": str(getattr(hw, "cpu_name", "") or "").strip().lower(),
    }
    return _sha1(json.dumps(payload, sort_keys=True))


def tune_key(model_path: Path | str, hw: Any, backend: str, schema: int = 1) -> str:
    return _sha1(
        f"{model_fingerprint(model_path)}|{hardware_fingerprint(hw)}|"
        f"{str(backend or '').lower()}|{int(schema)}"
    )


def success_key(model_path: Path | str, hw: Any) -> str:
    # Backend is stored inside the entry so a fallback to another backend
    # (e.g. Vulkan → CPU) is remembered for the same model/hardware.
    return _sha1(f"{model_fingerprint(model_path)}|{hardware_fingerprint(hw)}|success")


# ── storage helpers ──────────────────────────────────────────────────────
def _cache_file() -> Path:
    return Path(CACHE_FILE)


def _empty() -> dict[str, Any]:
    return {
        "version": _CACHE_VERSION,
        "entries": {},
        "success": {},
        "overrides": {},
        "presets": {},
    }


def _load() -> dict[str, Any]:
    path = _cache_file()
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("version") == _CACHE_VERSION:
                for key in ("entries", "success", "overrides", "presets"):
                    if not isinstance(data.get(key), dict):
                        data[key] = {}
                return data
    except Exception as exc:  # noqa: BLE001
        logger.debug("Could not read tune cache %s: %s", path, exc)
    return _empty()


def _prune(bucket: dict[str, Any], limit: int) -> None:
    if len(bucket) <= limit:
        return
    def _ts(item: tuple[str, Any]) -> float:
        val = item[1]
        try:
            return float(val.get("updated", 0.0)) if isinstance(val, dict) else 0.0
        except (TypeError, ValueError):
            return 0.0
    ordered = sorted(bucket.items(), key=_ts, reverse=True)
    keep = dict(ordered[:limit])
    bucket.clear()
    bucket.update(keep)


def _save(data: dict[str, Any]) -> None:
    _prune(data.get("entries", {}), _MAX_ENTRIES)
    _prune(data.get("success", {}), _MAX_SUCCESS)
    _prune(data.get("overrides", {}), _MAX_OVERRIDES)
    _prune(data.get("presets", {}), _MAX_PRESETS)
    path = _cache_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Could not write tune cache %s: %s", path, exc)


# ── plan cache ───────────────────────────────────────────────────────────
def get_cached_plan(
    model_path: Path | str, hw: Any, backend: str, schema: int = 1
) -> Optional[dict[str, Any]]:
    with _FILE_LOCK:
        data = _load()
        key = tune_key(model_path, hw, backend, schema)
        entry = data["entries"].get(key)
        if isinstance(entry, dict) and isinstance(entry.get("plan"), dict):
            return dict(entry["plan"])
    return None


def store_cached_plan(
    model_path: Path | str,
    hw: Any,
    backend: str,
    plan: dict[str, Any],
    schema: int = 1,
) -> None:
    with _FILE_LOCK:
        data = _load()
        key = tune_key(model_path, hw, backend, schema)
        data["entries"][key] = {
            "model": _norm_path(model_path),
            "backend": str(backend or "").lower(),
            "plan": plan,
            "updated": time.time(),
        }
        _save(data)


# ── last successful load settings ────────────────────────────────────────
def get_successful_tune(model_path: Path | str, hw: Any) -> Optional[dict[str, Any]]:
    with _FILE_LOCK:
        data = _load()
        entry = data["success"].get(success_key(model_path, hw))
        if isinstance(entry, dict) and isinstance(entry.get("params"), dict):
            return dict(entry)
    return None


def store_successful_tune(
    model_path: Path | str,
    hw: Any,
    backend: str,
    params: dict[str, Any],
    *,
    fallback_used: bool = False,
    attempt: int = 0,
) -> None:
    with _FILE_LOCK:
        data = _load()
        key = success_key(model_path, hw)
        data["success"][key] = {
            "model": _norm_path(model_path),
            "backend": str(backend or "").lower(),
            "params": dict(params),
            "fallback_used": bool(fallback_used),
            "attempt": int(attempt),
            "updated": time.time(),
        }
        _save(data)


def clear_successful_tune(model_path: Path | str, hw: Any) -> None:
    with _FILE_LOCK:
        data = _load()
        data["success"].pop(success_key(model_path, hw), None)
        _save(data)


# ── per-model pinned fields (locks) ──────────────────────────────────────
def get_model_overrides(model_path: Path | str) -> dict[str, Any]:
    if not model_path:
        return {}
    with _FILE_LOCK:
        data = _load()
        key = model_fingerprint(model_path)
        entry = data["overrides"].get(key)
        if isinstance(entry, dict) and isinstance(entry.get("fields"), dict):
            return dict(entry["fields"])
    return {}


def set_model_override(model_path: Path | str, field: str, value: Any) -> None:
    if not model_path or not field:
        return
    with _FILE_LOCK:
        data = _load()
        key = model_fingerprint(model_path)
        entry = data["overrides"].setdefault(key, {"model": _norm_path(model_path), "fields": {}})
        fields = entry.setdefault("fields", {})
        fields[str(field)] = value
        entry["model"] = _norm_path(model_path)
        entry["updated"] = time.time()
        _save(data)


def remove_model_override(model_path: Path | str, field: str) -> None:
    if not model_path or not field:
        return
    with _FILE_LOCK:
        data = _load()
        key = model_fingerprint(model_path)
        entry = data["overrides"].get(key)
        if not isinstance(entry, dict):
            return
        fields = entry.get("fields")
        if isinstance(fields, dict) and field in fields:
            fields.pop(field, None)
            if fields:
                entry["updated"] = time.time()
            else:
                data["overrides"].pop(key, None)
            _save(data)


def clear_model_overrides(model_path: Path | str) -> None:
    if not model_path:
        return
    with _FILE_LOCK:
        data = _load()
        key = model_fingerprint(model_path)
        if key in data["overrides"]:
            data["overrides"].pop(key, None)
            _save(data)


# ── per-model saved load-settings presets ────────────────────────────────
def get_model_preset(model_path: Path | str) -> dict[str, Any]:
    if not model_path:
        return {}
    with _FILE_LOCK:
        data = _load()
        key = model_fingerprint(model_path)
        entry = data.get("presets", {}).get(key)
        if isinstance(entry, dict) and isinstance(entry.get("params"), dict):
            return dict(entry["params"])
    return {}


def has_model_preset(model_path: Path | str) -> bool:
    if not model_path:
        return False
    with _FILE_LOCK:
        data = _load()
        key = model_fingerprint(model_path)
        entry = data.get("presets", {}).get(key)
        return isinstance(entry, dict) and isinstance(entry.get("params"), dict)


def store_model_preset(model_path: Path | str, params: dict[str, Any]) -> None:
    if not model_path or not isinstance(params, dict):
        return
    with _FILE_LOCK:
        data = _load()
        key = model_fingerprint(model_path)
        data.setdefault("presets", {})[key] = {
            "model": _norm_path(model_path),
            "params": dict(params),
            "updated": time.time(),
        }
        _save(data)


def clear_model_preset(model_path: Path | str) -> None:
    if not model_path:
        return
    with _FILE_LOCK:
        data = _load()
        key = model_fingerprint(model_path)
        if key in data.get("presets", {}):
            data["presets"].pop(key, None)
            _save(data)
