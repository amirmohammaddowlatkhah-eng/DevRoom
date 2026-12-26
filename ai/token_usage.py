"""Token usage accounting for AI chat responses.

llama-server reports OpenAI-style ``usage`` (and/or llama.cpp ``timings``) on
every chat completion.  The chat UI uses this module to show how many tokens
the active conversation currently occupies out of the model's context window
(``n_ctx``), plus per-message input/output totals.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


def _to_int(value: Any) -> int:
    try:
        return max(0, int(float(value or 0)))
    except (TypeError, ValueError):
        return 0


def format_token_count(value: Any) -> str:
    """Format a token count with thousands separators (e.g. ``12,480``)."""
    return f"{_to_int(value):,}"


@dataclass
class TokenUsage:
    """One model call's token usage plus the turn's cumulative totals."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    context_window: int = 0
    step: int = 0
    cumulative_prompt_tokens: int = 0
    cumulative_completion_tokens: int = 0
    cumulative_total_tokens: int = 0
    estimated: bool = False

    @property
    def used_tokens(self) -> int:
        """Tokens occupying the context after this call (prompt + reply)."""
        if self.total_tokens > 0:
            return self.total_tokens
        return self.prompt_tokens + self.completion_tokens

    @property
    def percent(self) -> float:
        if self.context_window <= 0:
            return 0.0
        return max(0.0, min(100.0, 100.0 * self.used_tokens / self.context_window))

    @property
    def remaining_tokens(self) -> int:
        if self.context_window <= 0:
            return 0
        return max(0, self.context_window - self.used_tokens)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["used_tokens"] = self.used_tokens
        data["percent"] = self.percent
        data["remaining_tokens"] = self.remaining_tokens
        return data


def extract_token_usage(response: Any) -> TokenUsage:
    """Read prompt/completion/total token counts from a chat response."""
    usage = TokenUsage()
    if not isinstance(response, dict):
        return usage

    block = response.get("usage")
    if isinstance(block, dict):
        usage.prompt_tokens = _to_int(block.get("prompt_tokens") or block.get("input_tokens"))
        usage.completion_tokens = _to_int(
            block.get("completion_tokens") or block.get("output_tokens")
        )
        usage.total_tokens = _to_int(block.get("total_tokens") or block.get("total"))

    timings = response.get("timings")
    if isinstance(timings, dict):
        if usage.prompt_tokens <= 0:
            usage.prompt_tokens = _to_int(
                timings.get("prompt_n") or timings.get("prompt_tokens")
            )
        if usage.completion_tokens <= 0:
            usage.completion_tokens = _to_int(
                timings.get("predicted_n") or timings.get("completion_tokens")
            )

    if usage.prompt_tokens <= 0:
        usage.prompt_tokens = _to_int(
            response.get("tokens_evaluated") or response.get("prompt_tokens")
        )
    if usage.completion_tokens <= 0:
        usage.completion_tokens = _to_int(
            response.get("tokens_predicted") or response.get("completion_tokens")
        )

    derived = usage.prompt_tokens + usage.completion_tokens
    if usage.total_tokens <= 0:
        usage.total_tokens = derived
    if usage.prompt_tokens <= 0 and usage.total_tokens > 0:
        usage.prompt_tokens = max(0, usage.total_tokens - usage.completion_tokens)
    if usage.completion_tokens <= 0 and usage.total_tokens > usage.prompt_tokens:
        usage.completion_tokens = usage.total_tokens - usage.prompt_tokens
    if usage.total_tokens < usage.prompt_tokens + usage.completion_tokens:
        usage.total_tokens = usage.prompt_tokens + usage.completion_tokens
    return usage
