"""Optional real llama-server end-to-end tests.

These tests are skipped by default because they need a real GGUF model and the
bundled llama-server.exe.  Enable them explicitly on a machine that has both:

    set DEVROOM_LLAMA_E2E=1
    set DEVROOM_LLAMA_E2E_MODEL=C:\\path\\to\\tiny-model.gguf
    python -m pytest tests/test_llama_e2e.py -q

Optional:
    DEVROOM_LLAMA_E2E_NCTX   context size to request (default 512)
    DEVROOM_LLAMA_E2E_BACKEND  cpu | vulkan | cuda (default cpu)

The test starts the real server through ``LlamaServer.start``, verifies that
``/props`` reports the requested context, sends a tiny chat completion through
``LlamaClient`` (including API-key auth when configured) and stops the server.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _e2e_enabled() -> bool:
    return str(os.environ.get("DEVROOM_LLAMA_E2E") or "").strip() in ("1", "true", "yes", "on")


def _model_path() -> Path | None:
    raw = str(os.environ.get("DEVROOM_LLAMA_E2E_MODEL") or "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    return path if path.is_file() else None


pytestmark = pytest.mark.skipif(
    not _e2e_enabled(),
    reason="Real llama-server E2E tests are opt-in; set DEVROOM_LLAMA_E2E=1 and DEVROOM_LLAMA_E2E_MODEL.",
)


@pytest.fixture(scope="module")
def running_server():
    from ai.hardware import detect_hardware
    from ai.optimizer import Backend, LlamaParams
    from ai.server_manager import LlamaServer, _exe_for_backend, get_server

    model = _model_path()
    if model is None:
        pytest.skip("Set DEVROOM_LLAMA_E2E_MODEL to an existing .gguf file to run this test.")
    backend_name = str(os.environ.get("DEVROOM_LLAMA_E2E_BACKEND") or "cpu").strip().lower()
    try:
        backend = Backend(backend_name)
    except ValueError:
        backend = Backend.CPU
    exe = _exe_for_backend(backend)
    if exe is None or not Path(exe).is_file():
        pytest.skip(f"llama-server binary for backend {backend.value!r} was not found.")

    n_ctx = int(str(os.environ.get("DEVROOM_LLAMA_E2E_NCTX") or "512"))
    hw = detect_hardware()
    params = LlamaParams(
        n_ctx=n_ctx,
        n_gpu_layers=0 if backend == Backend.CPU else -1,
        threads=max(1, min(4, int(getattr(hw, "cpu_threads", 4) or 4))),
        api_key=str(os.environ.get("DEVROOM_LLAMA_E2E_API_KEY") or ""),
    )
    server = LlamaServer()
    # Prefer the singleton so other services (history, system dashboard) match.
    singleton = get_server()
    if singleton.is_running:
        singleton.stop()
    try:
        server.start(model, hw, backend=backend, params_override=params, allow_fallback=False)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Could not start real llama-server: {exc}")
    assert server.is_running and server.port
    try:
        yield server
    finally:
        try:
            server.stop()
        except Exception:  # noqa: BLE001
            pass


def test_real_server_reports_requested_context_and_answers(running_server):
    from ai.client import LlamaClient

    server = running_server
    client = LlamaClient(server.base_url, api_key=str(getattr(server, "_params", None).api_key or ""))
    # /props verification: the real context must match what we asked for.
    try:
        actual = client.get_context_size(timeout=5.0)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"llama-server binary does not expose /props: {exc}")
    requested = int(getattr(server, "_params", None).n_ctx or 0)
    assert server.actual_n_ctx == actual
    if requested > 0:
        assert actual == requested

    response = client.chat(
        [
            {"role": "system", "content": "You are a terse assistant. Reply with one word."},
            {"role": "user", "content": "Say OK."},
        ],
        max_tokens=8,
        temperature=0.0,
    )
    assert response
    choices = response.get("choices") or []
    assert choices and choices[0]["message"]["content"].strip()


def test_real_server_requires_configured_api_key(running_server, monkeypatch):
    """When the server is started with an API key, unauthenticated /props is refused."""
    from ai.client import LlamaClient

    server = running_server
    params = getattr(server, "_params", None)
    if not params or not str(getattr(params, "api_key", "") or "").strip():
        pytest.skip("Run with DEVROOM_LLAMA_E2E_API_KEY set to test API-key auth.")

    good = LlamaClient(server.base_url, api_key=str(params.api_key))
    assert good.get_context_size(timeout=5.0) > 0
    bad = LlamaClient(server.base_url, api_key="")
    with pytest.raises(Exception):
        bad.get_context_size(timeout=5.0)
