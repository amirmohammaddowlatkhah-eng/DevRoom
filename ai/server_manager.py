"""
Manages the llama-server sidecar process.
- Picks the right binary (CUDA / Vulkan / CPU)
- Chooses a free port
- Starts, health-checks, and stops the server
- Honors user configuration overrides and full LlamaParams CLI options
- Captures server output into %APPDATA%/DevRoom/logs/llama-server.log so
  startup failures can be diagnosed
"""
from __future__ import annotations

import logging
import os
import socket
import subprocess
import time
from pathlib import Path
from typing import Optional

import requests

from ai.hardware import HardwareProfile
from ai.load_plan import resolve_load_plan
from ai.load_progress import get_load_tracker
from ai.optimizer import (
    AUTO_HARDWARE_FIELDS,
    LEARNED_EXTRA_FIELDS,
    LlamaParams,
    apply_model_preset,
    build_fallback_attempts,
    hardware_tuned_params,
    learned_auto_params,
    preset_params_from_params,
    resolve_context_coverage,
    resolve_pinned_fields,
)
from app.config import get_config
from app.constants import (
    Backend,
    DEFAULT_PORT_RANGE,
    LLAMA_CPU_EXE,
    LLAMA_CUDA_EXE,
    LLAMA_VULKAN_EXE,
    LOGS_DIR,
    SERVER_HEALTH_POLL,
    SERVER_START_TIMEOUT,
)

logger = logging.getLogger(__name__)


class ServerError(RuntimeError):
    """Raised when llama-server cannot be started or dies."""


class _LogTail:
    """Incrementally read complete new lines appended to llama-server's log."""

    def __init__(self, path: Optional[Path]) -> None:
        self._path = path
        self._offset = 0
        self._buffer = b""

    def poll(self) -> list[str]:
        if not self._path:
            return []
        try:
            with open(self._path, "rb") as fh:
                fh.seek(self._offset)
                data = fh.read()
        except OSError:
            return []
        if not data:
            return []
        self._offset += len(data)
        self._buffer += data
        parts = self._buffer.split(b"\n")
        self._buffer = parts.pop()
        return [ln.decode("utf-8", errors="replace").rstrip("\r") for ln in parts]

    def flush(self) -> list[str]:
        lines: list[str] = []
        if self._path:
            try:
                with open(self._path, "rb") as fh:
                    fh.seek(self._offset)
                    data = fh.read()
                if data:
                    self._offset += len(data)
                    self._buffer += data
            except OSError:
                pass
        if self._buffer:
            lines.append(self._buffer.decode("utf-8", errors="replace").rstrip("\r\n"))
            self._buffer = b""
        return [ln for ln in lines if ln.strip()]


def _port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _find_free_port(start: int, end: int) -> int:
    for port in range(start, end + 1):
        if _port_is_free(port):
            return port
    raise ServerError("No free port available in the configured range.")


def _exe_for_backend(backend: Backend) -> Optional[Path]:
    mapping = {
        Backend.CUDA: LLAMA_CUDA_EXE,
        Backend.VULKAN: LLAMA_VULKAN_EXE,
        Backend.CPU: LLAMA_CPU_EXE,
    }
    path = mapping.get(backend)
    return path if path and path.exists() else None


def _should_retry_load(exc: Exception) -> bool:
    """Whether an automatic fallback attempt makes sense for this failure."""
    text = str(exc).lower()
    non_retryable = (
        "model file not found",
        "no free port",
        "configured port",
        "no llama-server binary",
        # Only deterministic launcher argument-parse errors; broad substrings
        # like "invalid argument" also occur in runtime GPU/backend logs where
        # the CPU/context fallback is exactly what we need.
        "error: unknown argument",
        "error: unrecognized argument",
        "error: invalid argument:",
        "unknown option:",
    )
    return not any(marker in text for marker in non_retryable)


class LlamaServer:
    """Lifecycle manager for a single llama-server instance."""

    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen] = None
        self._port: Optional[int] = None
        self._model_path: Optional[Path] = None
        self._backend: Optional[Backend] = None
        self._params: Optional[LlamaParams] = None
        self._log_handle = None
        self._log_path: Optional[Path] = None
        self._last_command: list[str] = []
        self._fallback_used: bool = False
        self._attempt_count: int = 0
        self._actual_n_ctx: int = 0
        self._requested_n_ctx: int = 0
        self._context_warning: str = ""

    @property
    def port(self) -> Optional[int]:
        return self._port

    @property
    def fallback_used(self) -> bool:
        """True if the running server needed safer fallback settings to start."""
        return self._fallback_used

    @property
    def actual_n_ctx(self) -> int:
        """Real context size reported by llama-server /props (0 if unknown)."""
        return self._actual_n_ctx

    @property
    def requested_n_ctx(self) -> int:
        """Context size requested for the running attempt (0 = model default)."""
        return self._requested_n_ctx

    @property
    def context_warning(self) -> str:
        """Non-empty when llama-server's real context differs from the request."""
        return self._context_warning

    @property
    def attempt_count(self) -> int:
        """How many start attempts were needed for the running server."""
        return self._attempt_count

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._port}" if self._port else ""

    @property
    def model_path(self) -> Optional[Path]:
        return self._model_path

    @property
    def last_command(self) -> list[str]:
        return list(self._last_command)

    @property
    def log_path(self) -> Optional[Path]:
        return self._log_path

    def _resolve_params_from_config(self, model: Path, hw: HardwareProfile) -> LlamaParams:
        return LlamaParams.from_config(get_config(), model_path=model, hw=hw)

    # ── server log helpers ───────────────────────────────────────────────
    def _open_server_log(self) -> None:
        self._close_server_log()
        try:
            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            self._log_path = LOGS_DIR / "llama-server.log"
            self._log_handle = open(self._log_path, "wb")
        except OSError as exc:
            logger.debug("Could not open llama-server log file: %s", exc)
            self._log_handle = None
            self._log_path = None

    def _close_server_log(self) -> None:
        handle = self._log_handle
        self._log_handle = None
        if handle is not None:
            try:
                handle.close()
            except Exception:  # noqa: BLE001
                pass

    def _read_log_tail(self, max_chars: int = 2000) -> str:
        self._close_server_log()
        if not self._log_path or not self._log_path.exists():
            return ""
        try:
            data = self._log_path.read_bytes()
            text = data.decode("utf-8", errors="replace").strip()
            if len(text) > max_chars:
                text = "…" + text[-max_chars:]
            return text
        except OSError:
            return ""

    # ── lifecycle ────────────────────────────────────────────────────────
    def _refresh_auto_fields(
        self, params: LlamaParams, model: Path, hw: HardwareProfile, cfg
    ) -> LlamaParams:
        """Re-apply freshly tuned auto fields (with current free memory).

        Pinned (locked) fields are skipped so manual per-model overrides win.
        """
        try:
            pinned_names, pinned_values = resolve_pinned_fields(cfg, model)
        except Exception:  # noqa: BLE001
            pinned_names, pinned_values = set(), {}
        try:
            fresh = hardware_tuned_params(model, hw, info=None, config=cfg)
        except Exception:  # noqa: BLE001
            return params
        for name in AUTO_HARDWARE_FIELDS:
            if name in pinned_names:
                continue
            if hasattr(params, name):
                setattr(params, name, getattr(fresh, name))
        try:
            learned = learned_auto_params(model, hw)
        except Exception:  # noqa: BLE001
            learned = {}
        for name in LEARNED_EXTRA_FIELDS:
            if name in pinned_names or name not in learned:
                continue
            if hasattr(params, name):
                setattr(params, name, getattr(fresh, name))
        for name, value in pinned_values.items():
            if not hasattr(params, name):
                continue
            try:
                default = getattr(params, name)
                if isinstance(default, bool):
                    value = bool(value)
                elif isinstance(default, int):
                    value = int(value)
                elif isinstance(default, float):
                    value = float(value)
                elif isinstance(default, str):
                    value = "" if value is None else str(value)
            except (TypeError, ValueError):
                continue
            setattr(params, name, value)
        # Full saved settings for this model win over fresh auto-tuning, but
        # never overwrite fields the user explicitly locked for this model.
        apply_model_preset(params, model, skip=pinned_names)
        return params

    def start(
        self,
        model_path: str | Path,
        hw: HardwareProfile,
        backend: Optional[Backend] = None,
        params_override: Optional[LlamaParams] = None,
        allow_fallback: bool = True,
    ) -> None:
        cfg = get_config()
        # External server configured: never start the bundled llama-server.
        try:
            from ai.client import normalize_server_url

            external_url = normalize_server_url(cfg.get("model_server_url", "") or "")
        except Exception:  # noqa: BLE001
            external_url = ""
        if external_url:
            if self.is_running:
                self.stop()
            raise ServerError(
                f"An external model server is configured ({external_url}); "
                "the local llama-server is not started. Clear Model server URL "
                "in Settings → Models to use the bundled local model."
            )

        if self.is_running:
            logger.info("Server already running; stopping before restart.")
            self.stop()

        model = Path(model_path)
        if not model.exists():
            raise ServerError(f"Model file not found: {model}")

        try:
            from ai.hardware import refresh_hardware_memory

            refresh_hardware_memory(hw, force=True)
        except Exception:  # noqa: BLE001
            logger.debug("Could not refresh free memory before start", exc_info=True)

        auto_enabled = LlamaParams.auto_optimize_enabled(cfg)
        if backend is None:
            raw_backend = cfg.get("backend", Backend.AUTO.value)
            try:
                backend = Backend(raw_backend)
            except ValueError:
                backend = Backend.AUTO

        if backend == Backend.AUTO:
            backend = hw.recommended_backend()
            # If a previous load for this model/hardware learned that another
            # backend works (e.g. CPU fallback after a Vulkan driver issue),
            # reuse it directly.
            if auto_enabled:
                try:
                    from ai import tune_cache

                    saved = tune_cache.get_successful_tune(model, hw)
                    if saved and saved.get("backend"):
                        saved_backend = Backend(str(saved["backend"]).lower())
                        if _exe_for_backend(saved_backend) is not None:
                            backend = saved_backend
                except Exception:  # noqa: BLE001
                    logger.debug("Could not read saved successful tune", exc_info=True)

        from copy import deepcopy

        params = (
            deepcopy(params_override)
            if params_override is not None
            else self._resolve_params_from_config(model, hw)
        )
        if auto_enabled and params_override is not None:
            params = self._refresh_auto_fields(params, model, hw, cfg)

        attempts: list[tuple[Backend, LlamaParams]] = [(backend, params)]
        if allow_fallback and auto_enabled:
            try:
                for fb_params, fb_backend in build_fallback_attempts(
                    params, model, hw, backend
                ):
                    attempts.append((fb_backend or backend, fb_params))
            except Exception:  # noqa: BLE001
                logger.debug("Could not build fallback attempts", exc_info=True)

        errors: list[str] = []
        self._fallback_used = False
        self._attempt_count = 0
        base_kv_offload = bool(getattr(params, "kv_offload", True))
        for idx, (attempt_backend, attempt_params) in enumerate(attempts):
            self._attempt_count = idx + 1
            try:
                self._launch_once(
                    model,
                    hw,
                    attempt_backend,
                    attempt_params,
                    use_configured_port=(idx == 0),
                )
            except ServerError as exc:
                errors.append(
                    f"Attempt {idx + 1} ({attempt_backend.value}): {exc}"
                )
                try:
                    self.stop()
                except Exception:  # noqa: BLE001
                    pass
                if idx >= len(attempts) - 1:
                    break
                if not _should_retry_load(exc):
                    break
                first_line = str(exc).splitlines()[0] if str(exc) else "start failed"
                logger.warning(
                    "llama-server failed to start (attempt %d/%d): %s — retrying with safer settings",
                    idx + 1,
                    len(attempts),
                    first_line,
                )
                continue

            # Success: remember these settings for the next load.
            self._fallback_used = idx > 0
            actual_backend = self._backend or attempt_backend
            if auto_enabled:
                try:
                    from ai import tune_cache

                    saved_params = {
                        name: getattr(attempt_params, name)
                        for name in AUTO_HARDWARE_FIELDS
                    }
                    if base_kv_offload and not bool(
                        getattr(attempt_params, "kv_offload", True)
                    ):
                        saved_params["kv_offload"] = False
                    tune_cache.store_successful_tune(
                        model,
                        hw,
                        actual_backend.value,
                        saved_params,
                        fallback_used=idx > 0,
                        attempt=idx,
                    )
                except Exception:  # noqa: BLE001
                    logger.debug("Could not save successful tune", exc_info=True)
            try:
                from ai import tune_cache

                if tune_cache.has_model_preset(model):
                    # Keep the per-model saved settings in sync with what
                    # actually started (including any automatic fallback),
                    # preserving an auto-port choice as auto.
                    existing = tune_cache.get_model_preset(model)
                    snapshot = preset_params_from_params(attempt_params)
                    if existing and "port" in existing:
                        # Keep the preset's requested port choice (0 = auto)
                        # instead of pinning a fallback's temporary free port.
                        snapshot["port"] = existing.get("port")
                    tune_cache.store_model_preset(model, snapshot)
            except Exception:  # noqa: BLE001
                logger.debug("Could not update model preset", exc_info=True)
            if idx > 0:
                logger.info(
                    "llama-server started with automatic fallback settings "
                    "(attempt %d/%d, backend=%s)",
                    idx + 1,
                    len(attempts),
                    actual_backend.value,
                )
            return

        last = errors[-1] if errors else "llama-server could not start."
        if len(errors) > 1:
            previous = "\n".join(errors[:-1])
            last = (
                f"{last}\n\nAutomatic fallback attempts that also failed:\n{previous}"
            )
        raise ServerError(last)

    def _launch_once(
        self,
        model: Path,
        hw: HardwareProfile,
        backend: Backend,
        params: LlamaParams,
        *,
        use_configured_port: bool = True,
    ) -> None:
        """Spawn one llama-server process and wait until it is healthy."""
        # Resolve effective context / YaRN once through the pure load plan so
        # the launched command matches what the UI preview and history report.
        try:
            resolved_plan = resolve_load_plan(params, model, hw=hw)
            if resolved_plan.resolved_params is not None:
                params = resolved_plan.resolved_params
        except Exception:  # noqa: BLE001
            logger.debug("Load plan resolution failed; using tuned params", exc_info=True)
        exe = _exe_for_backend(backend)
        if exe is None:
            # AMD target: Vulkan is primary, CPU is the safe fallback.
            fallback_order = {
                Backend.CUDA: (Backend.VULKAN, Backend.CPU),
                Backend.VULKAN: (Backend.CPU,),
                Backend.CPU: (Backend.VULKAN, Backend.CUDA),
            }.get(backend, (Backend.VULKAN, Backend.CPU))
            for fallback in fallback_order:
                exe = _exe_for_backend(fallback)
                if exe is not None:
                    backend = fallback
                    break
        if exe is None:
            raise ServerError(
                "No llama-server binary found in 'resources'. "
                "Please reinstall DevRoom or add the binaries."
            )

        tracker = get_load_tracker()
        try:
            # Report the exact settings and backend this attempt really uses.
            tracker.begin(
                model,
                params,
                hw,
                backend=backend,
                attempt=self._attempt_count,
                fallback=self._attempt_count > 1,
            )
        except Exception:  # noqa: BLE001
            logger.debug("Could not start live load progress tracking", exc_info=True)

        try:
            if use_configured_port and params.port and params.port > 0:
                if not _port_is_free(params.port):
                    raise ServerError(f"Configured port {params.port} is already in use.")
                port = params.port
            else:
                port = _find_free_port(*DEFAULT_PORT_RANGE)
            # The chosen port is the single --port value in the command.
            params.port = port

            # Normalize defaults used by the CLI builder / health-check.
            if params.n_threads <= 0:
                try:
                    params.n_threads = int(hw.recommended_threads)
                except Exception:  # noqa: BLE001
                    params.n_threads = max(1, hw.cpu_cores - 1)

            cmd = [str(exe)] + params.to_cli_args(model)
            if not params.host.strip():
                # Bind on all interfaces so the host can explicitly share its local
                # model with LAN team members (access is only announced when the
                # host turns sharing on in the AI panel).
                cmd += ["--host", "0.0.0.0"]

            self._last_command = list(cmd)
            logger.info("Starting llama-server (%s): %s", backend.value, subprocess.list2cmdline(cmd))

            creationflags = 0
            if os.name == "nt":
                creationflags = subprocess.CREATE_NO_WINDOW

            self._open_server_log()
            stdout_target = self._log_handle if self._log_handle is not None else subprocess.DEVNULL
            stderr_target = subprocess.STDOUT if self._log_handle is not None else subprocess.DEVNULL

            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=stdout_target,
                    stderr=stderr_target,
                    creationflags=creationflags,
                )
            except Exception as exc:  # noqa: BLE001
                self._close_server_log()
                raise ServerError(f"Failed to launch llama-server: {exc}") from exc

            self._proc = proc
            self._port = port
            self._model_path = model
            self._backend = backend
            self._params = params
            self._actual_n_ctx = 0
            self._requested_n_ctx = int(getattr(params, "n_ctx", 0) or 0)
            self._context_warning = ""

            self._wait_until_healthy()
            self._verify_context(model, params, hw=hw)
            try:
                tracker.finish(self._port)
            except Exception:  # noqa: BLE001
                pass
        except ServerError as exc:
            try:
                tracker.fail(str(exc))
            except Exception:  # noqa: BLE001
                pass
            raise

    def _wait_until_healthy(self) -> None:
        if not self._port:
            raise ServerError("Internal error: no port assigned.")
        deadline = time.time() + SERVER_START_TIMEOUT
        url = f"http://127.0.0.1:{self._port}/health"
        api_key = str(getattr(self._params, "api_key", "") or "").strip()
        health_headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        tracker = get_load_tracker()
        tail = _LogTail(self._log_path)

        def pump(flush: bool = False) -> None:
            lines = tail.poll()
            if flush:
                lines.extend(tail.flush())
            for ln in lines:
                try:
                    tracker.feed_log_line(ln)
                except Exception:  # noqa: BLE001
                    logger.debug("Could not parse live load log line", exc_info=True)

        while time.time() < deadline:
            pump()
            if self._proc and self._proc.poll() is not None:
                pump(flush=True)
                code = self._proc.returncode
                tail_text = self._read_log_tail()
                self._cleanup_after_crash()
                msg = f"llama-server exited early (code {code})."
                if tail_text:
                    msg += f"\n\nllama-server output:\n{tail_text}"
                try:
                    tracker.fail(msg)
                except Exception:  # noqa: BLE001
                    pass
                raise ServerError(msg)
            try:
                if health_headers:
                    r = requests.get(url, headers=health_headers, timeout=1)
                else:
                    r = requests.get(url, timeout=1)
                if r.status_code == 200:
                    pump(flush=True)
                    logger.info("llama-server is healthy on port %s", self._port)
                    return
            except requests.RequestException:
                pass
            try:
                tracker.heartbeat()
            except Exception:  # noqa: BLE001
                pass
            time.sleep(SERVER_HEALTH_POLL)

        pump(flush=True)
        tail = self._read_log_tail()
        msg = (
            "llama-server did not become healthy in time. "
            "The model may be too large for this hardware."
        )
        if tail:
            msg += f"\n\nllama-server output:\n{tail}"
        try:
            tracker.fail(msg)
        except Exception:  # noqa: BLE001
            pass
        self.stop()
        raise ServerError(msg)

    def _verify_context(self, model: Path, params: LlamaParams, hw=None) -> None:
        """Read the real context from /props and flag a UI/request mismatch."""
        self._actual_n_ctx = 0
        self._requested_n_ctx = int(getattr(params, "n_ctx", 0) or 0)
        self._context_warning = ""
        if not self._port:
            return
        actual = 0
        try:
            from ai.client import LlamaClient

            client = LlamaClient(
                f"http://127.0.0.1:{self._port}",
                api_key=str(getattr(params, "api_key", "") or ""),
            )
            for _ in range(3):
                actual = int(client.get_context_size(timeout=2.0) or 0)
                if actual > 0:
                    break
                time.sleep(0.15)
        except Exception:  # noqa: BLE001
            actual = 0
        self._actual_n_ctx = actual
        expected = 0
        try:
            plan = resolve_load_plan(params, model, hw=hw)
            expected = plan.requested_n_ctx if plan.requested_n_ctx > 0 else plan.train_ctx
        except Exception:  # noqa: BLE001
            expected = self._requested_n_ctx
        if actual > 0 and expected > 0 and actual != expected:
            self._context_warning = (
                f"Requested context {expected:,} tokens, but llama-server is actually "
                f"running with {actual:,} tokens. Check the Context size / RoPE (YaRN) "
                f"settings; the token meter and compaction follow the real "
                f"{actual:,}-token context."
            )
            logger.warning(
                "Context mismatch for %s: requested %s, llama-server reports %s",
                model,
                expected,
                actual,
            )
        elif actual > 0:
            logger.info("llama-server context verified: %d tokens", actual)
        try:
            from app.history import record_event

            record_event(
                "model_load",
                model=str(model),
                port=int(self._port or 0),
                requested_n_ctx=int(expected or self._requested_n_ctx or 0),
                actual_n_ctx=int(actual or 0),
                warning=self._context_warning,
                fallback_used=bool(self._fallback_used),
                command=list(self._last_command or []),
            )
        except Exception:  # noqa: BLE001
            pass

    def _cleanup_after_crash(self) -> None:
        if self._proc:
            try:
                self._proc.terminate()
            except Exception:  # noqa: BLE001
                pass
        self._proc = None
        self._port = None
        self._actual_n_ctx = 0
        self._context_warning = ""
        self._close_server_log()

    def stop(self) -> None:
        """Stop the server gracefully."""
        if self._proc is None:
            self._actual_n_ctx = 0
            self._requested_n_ctx = 0
            self._context_warning = ""
            self._close_server_log()
            try:
                if get_load_tracker().is_active:
                    get_load_tracker().cancel("Stopped by user")
            except Exception:  # noqa: BLE001
                pass
            return
        try:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        except Exception:  # noqa: BLE001
            logger.exception("Error stopping llama-server")
        finally:
            self._proc = None
            self._port = None
            self._actual_n_ctx = 0
            self._requested_n_ctx = 0
            self._context_warning = ""
            self._close_server_log()
            logger.info("llama-server stopped.")


_server: Optional[LlamaServer] = None


def get_server() -> LlamaServer:
    global _server
    if _server is None:
        _server = LlamaServer()
    return _server
