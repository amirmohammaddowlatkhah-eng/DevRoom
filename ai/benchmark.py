"""Quick local model benchmark (tokens/second) using any chat client."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.constants import USER_DATA_ROOT

logger = logging.getLogger(__name__)


@dataclass
class BenchmarkResult:
    model: str = ""
    prompt: str = ""
    runs: int = 1
    total_tokens: int = 0
    seconds: float = 0.0
    tokens_per_second: float = 0.0
    per_run_seconds: list[float] = field(default_factory=list)
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    ok: bool = True
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def benchmark_file() -> Path:
    return USER_DATA_ROOT / "benchmark.json"


def save_benchmark(result: BenchmarkResult) -> None:
    try:
        path = benchmark_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result.to_dict(), indent=2), encoding="utf-8")
    except OSError:
        logger.debug("Could not save benchmark result", exc_info=True)


def load_last_benchmark() -> Optional[dict[str, Any]]:
    try:
        data = json.loads(benchmark_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _count_tokens(response: dict, content: str) -> int:
    try:
        usage = response.get("usage") or {}
        for key in ("completion_tokens", "output_tokens"):
            value = int(usage.get(key) or 0)
            if value > 0:
                return value
    except (TypeError, ValueError, AttributeError):
        pass
    return max(1, len(str(content or "").split()))


def run_benchmark(
    client: Any,
    *,
    prompt: str = "Write a Python function that returns the n-th Fibonacci number.",
    max_tokens: int = 64,
    runs: int = 1,
    save: bool = True,
) -> BenchmarkResult:
    """Run a tiny generation benchmark and return tokens/second."""
    runs = max(1, int(runs or 1))
    model = str(getattr(client, "model", "") or "")
    per_run: list[float] = []
    total_tokens = 0
    total_seconds = 0.0
    try:
        for _ in range(runs):
            started = time.perf_counter()
            response = client.chat(
                [{"role": "user", "content": prompt}], max_tokens=max_tokens
            )
            elapsed = max(1e-6, time.perf_counter() - started)
            choice = (response.get("choices") or [{}])[0]
            content = (choice.get("message") or {}).get("content") or ""
            tokens = _count_tokens(response, content)
            per_run.append(elapsed)
            total_tokens += tokens
            total_seconds += elapsed
    except Exception as exc:  # noqa: BLE001
        result = BenchmarkResult(
            model=model, prompt=prompt, runs=runs, ok=False, error=str(exc)
        )
        if save:
            save_benchmark(result)
        return result
    result = BenchmarkResult(
        model=model,
        prompt=prompt,
        runs=runs,
        total_tokens=total_tokens,
        seconds=total_seconds,
        tokens_per_second=total_tokens / total_seconds if total_seconds > 0 else 0.0,
        per_run_seconds=per_run,
    )
    if save:
        save_benchmark(result)
    return result
