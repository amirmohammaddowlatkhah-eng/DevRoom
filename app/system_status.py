"""System status collection and one-click diagnostics bundle export."""
from __future__ import annotations

import json
import logging
import platform
import re
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from app.config import get_config
from app.constants import (
    LOGS_DIR,
    USER_DATA_ROOT,
    APP_VERSION,
)
from app.history import recent_events
from errors.logger import redact_secrets

logger = logging.getLogger(__name__)

_SECRET_KEY_RE = re.compile(r"(api[_-]?key|secret|password|passwd|token|ssl_key)", re.I)


def _safe_config_dict() -> dict[str, Any]:
    try:
        cfg = get_config()
        raw = getattr(cfg, "_data", {}) or {}
    except Exception:  # noqa: BLE001
        raw = {}
    out: dict[str, Any] = {}
    for key, value in raw.items():
        if _SECRET_KEY_RE.search(str(key)):
            out[key] = "***" if value else ""
        elif isinstance(value, (str, int, float, bool)) or value is None:
            out[key] = value
        elif isinstance(value, (list, dict)):
            try:
                text = json.dumps(value, ensure_ascii=False)
                out[key] = value if len(text) < 2000 else text[:2000] + "…"
            except (TypeError, ValueError):
                out[key] = str(value)[:500]
        else:
            out[key] = str(value)[:500]
    return dict(sorted(out.items()))


def _hardware_dict() -> dict[str, Any]:
    try:
        from ai.hardware import detect_hardware

        hw = detect_hardware()
        gpus = []
        for gpu in getattr(hw, "gpus", []) or []:
            gpus.append({
                "name": getattr(gpu, "name", ""),
                "vram_gb": getattr(gpu, "vram_gb", 0),
                "vendor": getattr(gpu, "vendor", ""),
                "kind": getattr(gpu, "kind", ""),
            })
        backend = getattr(hw, "recommended_backend", "")
        if not isinstance(backend, str):
            backend = getattr(backend, "value", str(backend))
        return {
            "cpu": getattr(hw, "cpu_name", ""),
            "cores": getattr(hw, "cpu_cores", 0),
            "ram_gb": getattr(hw, "total_ram_gb", 0) or getattr(hw, "ram_gb", 0),
            "usable_ram_gb": getattr(hw, "usable_ram_gb", 0),
            "total_vram_gb": getattr(hw, "total_vram_gb", 0),
            "usable_vram_gb": getattr(hw, "usable_vram_gb", 0),
            "recommended_backend": str(backend),
            "gpus": gpus,
        }
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


def _server_dict() -> dict[str, Any]:
    try:
        from ai.server_manager import get_server

        srv = get_server()
        return {
            "running": bool(srv.is_running),
            "port": srv.port,
            "model": str(srv.model_path) if srv.model_path else "",
            "requested_n_ctx": getattr(srv, "requested_n_ctx", 0),
            "actual_n_ctx": getattr(srv, "actual_n_ctx", 0),
            "context_warning": getattr(srv, "context_warning", ""),
            "fallback_used": getattr(srv, "fallback_used", False),
            "attempt_count": getattr(srv, "attempt_count", 0),
            "log_path": str(srv.log_path) if srv.log_path else "",
        }
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


def _queue_dict() -> dict[str, Any]:
    try:
        from ai.request_queue import get_request_queue

        return get_request_queue().stats()
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


def _team_queue_dict() -> dict[str, Any]:
    try:
        from team.ai_queue import get_team_ai_queue

        return get_team_ai_queue().stats()
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


def _team_share_dict() -> dict[str, Any]:
    try:
        from team.session_share import list_shared_sessions

        return {"shared_chats": len(list_shared_sessions())}
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


def collect_system_status() -> dict[str, Any]:
    """Snapshot used by the System Dashboard and diagnostics bundle."""
    cfg = get_config()
    try:
        from ai.benchmark import load_last_benchmark

        benchmark = load_last_benchmark()
    except Exception:  # noqa: BLE001
        benchmark = None
    return {
        "collected_at": datetime.now().astimezone().isoformat(),
        "app": {
            "version": APP_VERSION,
            "channel": cfg.get("update_channel", "stable"),
            "frozen": bool(getattr(sys, "frozen", False)),
            "python": platform.python_version(),
            "platform": platform.platform(),
        },
        "hardware": _hardware_dict(),
        "server": _server_dict(),
        "ai_queue": _queue_dict(),
        "team_ai_queue": _team_queue_dict(),
        "team_share": _team_share_dict(),
        "benchmark": benchmark,
        "onboarding": {
            "completed": bool(cfg.get("onboarding_completed", False)),
            "first_run": bool(cfg.get("first_run", True)),
        },
        "recent_loads": recent_events("model_load", limit=5),
        "recent_updates": recent_events("update", limit=5),
        "recent_errors": _recent_log_errors(limit=10),
    }


def _log_tail(path: Path, max_bytes: int = 256 * 1024) -> str:
    try:
        if not path.is_file():
            return ""
        size = path.stat().st_size
        with path.open("rb") as handle:
            if size > max_bytes:
                handle.seek(size - max_bytes)
            data = handle.read().decode("utf-8", errors="replace")
        return redact_secrets(data)
    except OSError:
        return ""


def _recent_log_errors(limit: int = 10) -> list[str]:
    tail = _log_tail(LOGS_DIR / "devroom.log", max_bytes=512 * 1024)
    errors = [
        line for line in tail.splitlines()
        if "| ERROR" in line or "| CRITICAL" in line
    ]
    return errors[-max(1, limit):]


def _write_zip_member(zf: zipfile.ZipFile, name: str, text: str) -> None:
    zf.writestr(name, redact_secrets(text))


def collect_diagnostics_bundle(dest_dir: Optional[Path | str] = None) -> Path:
    """Create a redacted zip with status, sanitized config, logs and history."""
    folder = Path(dest_dir) if dest_dir else (USER_DATA_ROOT / "diagnostics")
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    bundle = folder / f"DevRoom-diagnostics-{APP_VERSION}-{stamp}.zip"
    status = collect_system_status()
    with zipfile.ZipFile(bundle, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _write_zip_member(
            zf, "system_status.json", json.dumps(status, indent=2, ensure_ascii=False, default=str)
        )
        _write_zip_member(
            zf, "config_sanitized.json", json.dumps(_safe_config_dict(), indent=2, ensure_ascii=False)
        )
        _write_zip_member(zf, "hardware.json", json.dumps(status.get("hardware"), indent=2, ensure_ascii=False))
        _write_zip_member(
            zf, "history.jsonl",
            "\n".join(json.dumps(e, ensure_ascii=False, default=str) for e in recent_events(limit=200)),
        )
        try:
            from agent.audit import read_recent_audit

            _write_zip_member(
                zf, "agent_audit_tail.jsonl",
                "\n".join(json.dumps(e, ensure_ascii=False) for e in read_recent_audit(200)),
            )
        except Exception:  # noqa: BLE001
            pass
        _write_zip_member(zf, "devroom.log.tail.txt", _log_tail(LOGS_DIR / "devroom.log"))
        server_log = status.get("server", {}).get("log_path") or ""
        if server_log:
            _write_zip_member(
                zf, "llama-server.log.tail.txt", _log_tail(Path(server_log))
            )
        _write_zip_member(zf, "README.txt", (
            "DevRoom diagnostics bundle.\n"
            "Secrets are redacted. It contains system/hardware status, sanitized config,\n"
            "recent history, audit tail and log tails. Review before sharing publicly.\n"
        ))
    logger.info("Diagnostics bundle written to %s", bundle)
    return bundle
