"""
HTTP client for llama-server (OpenAI-compatible API).
Supports chat completions and streaming.
"""
from __future__ import annotations

import json
import logging
from typing import Generator, Optional

import requests

logger = logging.getLogger(__name__)


class AIClientError(RuntimeError):
    """Raised on client-side errors (server unreachable, bad response)."""


def _response_error_detail(response: requests.Response) -> str:
    """Human-readable error for a failed HTTP response, including the server body.

    llama-server reports the real reason (e.g. "request (1629 tokens) exceeds the
    available context size (512 tokens)") in the JSON body; the bare
    ``400 Client Error: Bad Request`` hides it completely.
    """
    status = f"{response.status_code} {response.reason or ''}".strip()
    detail = ""
    try:
        data = response.json()
    except ValueError:
        data = None
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            detail = str(err.get("message") or "").strip()
        elif err:
            detail = str(err).strip()
        if not detail:
            detail = str(data.get("message") or "").strip()
    if not detail:
        detail = (response.text or "").strip()[:500]
    message = f"{status}: {detail}" if detail else status
    low = detail.lower()
    if "exceed" in low and "context" in low:
        message += (
            " — the loaded model's context is too small for DevRoom's system "
            "prompt and tools; reload the model with a larger context "
            "(at least 4096 tokens)."
        )
    return message


def _normalize_messages(messages: list[dict]) -> list[dict]:
    """
    Normalize conversation messages for strict chat templates (e.g., Gemma):
    - Merge 'system' messages into the first 'user' message.
    - Ensure conversation starts with 'user' and alternates roles strictly.
    """
    system_parts: list[str] = []
    convo: list[dict] = []

    for msg in messages:
        role = (msg.get("role") or "").strip().lower()
        content = msg.get("content")
        text = content.strip() if isinstance(content, str) else ""

        if role == "tool" or msg.get("tool_calls"):
            convo.append(dict(msg))
            continue

        if not text:
            continue

        if role == "system":
            system_parts.append(text)
        elif role in ("user", "assistant"):
            if (
                convo
                and convo[-1].get("role") == role
                and not convo[-1].get("tool_calls")
                and isinstance(convo[-1].get("content"), str)
            ):
                convo[-1]["content"] += "\n\n" + text
            else:
                convo.append({"role": role, "content": text})

    while convo and convo[0].get("role") == "assistant" and not convo[0].get("tool_calls"):
        convo.pop(0)

    if not convo:
        convo = [{"role": "user", "content": "Hello"}]

    if system_parts:
        sys_block = "\n\n".join(system_parts)
        first_content = convo[0].get("content", "")
        if isinstance(first_content, str):
            convo[0]["content"] = f"{sys_block}\n\n---\n\n{first_content}"

    return convo


class LlamaClient:
    """Thin wrapper around llama-server's /v1 endpoints."""

    def __init__(self, base_url: str, api_key: str = "") -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = str(api_key or "")
        self._context_size_cache = 0

    def _auth_headers(self) -> dict[str, str]:
        if self.api_key:
            return {"Authorization": f"Bearer {self.api_key}"}
        return {}

    # ── server properties ───────────────────────────────────────────────
    def invalidate_context_size(self) -> None:
        """Forget the cached /props context size (e.g. after a reload)."""
        self._context_size_cache = 0

    def get_context_size(self, timeout: float = 2.0, *, refresh: bool = False) -> int:
        """Return the loaded model's real context size from llama-server /props.

        Falls back to 0 when the endpoint is unavailable so callers can use
        configured defaults. Pass refresh=True (or call invalidate_context_size)
        to query the server again after a model reload/restart.
        """
        if refresh:
            self._context_size_cache = 0
        if self._context_size_cache > 0:
            return self._context_size_cache
        try:
            r = requests.get(
                f"{self.base_url}/props", headers=self._auth_headers(), timeout=timeout
            )
            if r.status_code >= 400:
                return 0
            data = r.json()
        except (requests.RequestException, ValueError):
            return 0
        if not isinstance(data, dict):
            return 0

        candidates: list = []
        dgs = data.get("default_generation_settings")
        if isinstance(dgs, dict):
            candidates.extend([dgs.get("n_ctx"), dgs.get("context_size"), dgs.get("n_ctx_train")])
        model_info = data.get("model_info")
        if isinstance(model_info, dict):
            candidates.extend([
                model_info.get("n_ctx"),
                model_info.get("context_length"),
                model_info.get("n_ctx_train"),
            ])
        candidates.extend([data.get("n_ctx"), data.get("context_size"), data.get("context_length")])
        for candidate in candidates:
            try:
                value = int(candidate or 0)
            except (TypeError, ValueError):
                continue
            if value > 0:
                self._context_size_cache = value
                return value
        return 0

    # ── models ───────────────────────────────────────────────────────────
    def list_models(self) -> list[dict]:
        try:
            r = requests.get(
                f"{self.base_url}/v1/models", headers=self._auth_headers(), timeout=5
            )
            r.raise_for_status()
            return r.json().get("data", [])
        except requests.RequestException as exc:
            raise AIClientError(f"Could not list models: {exc}") from exc

    # ── chat (non-streaming) ─────────────────────────────────────────────
    def chat(
        self,
        messages: list[dict],
        tools: Optional[list[dict]] = None,
        temperature: float = 0.2,
        max_tokens: int = 2048,
        timeout: float = 300,
    ) -> dict:
        payload: dict = {
            "messages": _normalize_messages(messages),
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        try:
            from ai.request_queue import request_slot

            slot_ctx = request_slot(priority=1)
        except Exception:  # noqa: BLE001
            import contextlib

            slot_ctx = contextlib.nullcontext()
        try:
            with slot_ctx:
                r = requests.post(
                    f"{self.base_url}/v1/chat/completions",
                    json=payload,
                    headers=self._auth_headers(),
                    timeout=timeout,
                )
        except requests.RequestException as exc:
            raise AIClientError(f"Chat request failed: {exc}") from exc
        if r.status_code >= 400:
            raise AIClientError(f"Chat request failed: {_response_error_detail(r)}")
        try:
            return r.json()
        except ValueError as exc:
            raise AIClientError(
                f"Chat request failed: invalid JSON response from server: {exc}"
            ) from exc

    # ── chat (streaming) ─────────────────────────────────────────────────
    def chat_stream(
        self,
        messages: list[dict],
        temperature: float = 0.2,
        max_tokens: int = 2048,
    ) -> Generator[str, None, None]:
        """Yield content chunks as they arrive."""
        payload = {
            "messages": _normalize_messages(messages),
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        try:
            from ai.request_queue import request_slot

            slot_ctx = request_slot(priority=0)
        except Exception:  # noqa: BLE001
            import contextlib

            slot_ctx = contextlib.nullcontext()
        try:
            with slot_ctx:
                with requests.post(
                    f"{self.base_url}/v1/chat/completions",
                    json=payload,
                    headers=self._auth_headers(),
                    stream=True,
                    timeout=600,
                ) as r:
                    if r.status_code >= 400:
                        raise AIClientError(
                            f"Streaming failed: {_response_error_detail(r)}"
                        )
                    for line in r.iter_lines(decode_unicode=True):
                        if not line:
                            continue
                        if line.startswith("data: "):
                            data = line[6:]
                            if data.strip() == "[DONE]":
                                break
                            try:
                                obj = json.loads(data)
                                delta = obj.get("choices", [{}])[0].get("delta", {})
                                content = delta.get("content")
                                if content:
                                    yield content
                            except json.JSONDecodeError:
                                continue
        except requests.RequestException as exc:
            raise AIClientError(f"Streaming failed: {exc}") from exc
