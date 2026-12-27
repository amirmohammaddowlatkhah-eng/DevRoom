"""Pure, single-source load resolution (no side effects on the input params).

``resolve_load_plan`` answers every question about a model load in one place:
what context was requested, whether YaRN will/can extend it, the effective
context llama-server should use, memory fit, warnings, and the final CLI args.
The UI preview, server verification and tests all consume this result instead
of mutating parameters in several places.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Optional

from ai.optimizer import (
    ContextCoverage,
    ContextMemoryEstimate,
    LlamaParams,
    estimate_context_memory,
    resolve_context_coverage,
    usable_memory_for_context,
)


@dataclass(frozen=True)
class ResolvedLoadPlan:
    requested_n_ctx: int
    train_ctx: int
    effective_n_ctx: int
    rope_scaling: str
    rope_scale: float
    coverage: ContextCoverage
    memory: Optional[ContextMemoryEstimate] = None
    available_gb: float = 0.0
    warnings: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    cli_args: tuple[str, ...] = ()
    resolved_params: Optional[LlamaParams] = field(default=None, repr=False)

    @property
    def context_mismatch_risk(self) -> bool:
        return self.coverage.mode == "conflict"

    def to_dict(self) -> dict[str, Any]:
        return {
            "requested_n_ctx": self.requested_n_ctx,
            "train_ctx": self.train_ctx,
            "effective_n_ctx": self.effective_n_ctx,
            "rope_scaling": self.rope_scaling,
            "rope_scale": self.rope_scale,
            "mode": self.coverage.mode,
            "warnings": list(self.warnings),
            "notes": list(self.notes),
            "memory": (
                {
                    "weights_gb": round(self.memory.weights_gb, 3),
                    "kv_gb": round(self.memory.kv_gb, 3),
                    "total_gb": round(self.memory.total_gb, 3),
                }
                if self.memory
                else None
            ),
            "available_gb": round(self.available_gb, 3),
            "cli_args": list(self.cli_args),
        }


def resolve_load_plan(
    params: LlamaParams,
    model_path: Optional[Path | str] = None,
    *,
    hw: Any = None,
    info: Any = None,
) -> ResolvedLoadPlan:
    """Resolve *params* for *model_path* without mutating *params*."""
    coverage = resolve_context_coverage(params, model_path, info=info)
    resolved = replace(params)
    if coverage.mode == "auto_yarn":
        resolved.rope_scaling = "yarn"
        resolved.rope_scale = coverage.needed_scale

    warnings: list[str] = []
    notes: list[str] = []
    effective = coverage.effective_ctx
    if effective <= 0 and coverage.train_ctx > 0:
        effective = coverage.train_ctx
    if coverage.mode == "auto_yarn":
        notes.append(
            f"Context {coverage.requested_ctx:,} exceeds native {coverage.train_ctx:,}; "
            f"YaRN ×{coverage.needed_scale:g} will be applied automatically."
        )
    elif coverage.mode == "yarn":
        notes.append(
            f"YaRN ×{coverage.yarn_scale:g} manually configured for {coverage.requested_ctx:,} tokens."
        )
    elif coverage.mode == "conflict":
        warnings.append(
            f"Requested context {coverage.requested_ctx:,} cannot be honored "
            f"({coverage.conflict_reason}); llama-server will cap it near {effective:,} tokens."
        )
    elif coverage.mode == "model_default":
        notes.append(
            f"Context 0 = model default ({coverage.train_ctx:,} tokens)."
        )

    memory: Optional[ContextMemoryEstimate] = None
    available = 0.0
    if model_path and effective > 0:
        try:
            memory = estimate_context_memory(
                model_path,
                effective,
                cache_type_k=getattr(params, "cache_type_k", "f16") or "f16",
                cache_type_v=getattr(params, "cache_type_v", "f16") or "f16",
                info=info,
            )
        except Exception:  # noqa: BLE001
            memory = None
        if hw is not None:
            try:
                available = usable_memory_for_context(hw)
            except Exception:  # noqa: BLE001
                available = 0.0
        if memory is not None and available > 0 and memory.total_gb > available:
            warnings.append(
                f"Estimated memory ~{memory.total_gb:.2f} GB (weights {memory.weights_gb:.2f} + "
                f"KV {memory.kv_gb:.2f}) exceeds available ~{available:.1f} GB."
            )

    args: tuple[str, ...] = ()
    if model_path:
        try:
            args = tuple(resolved.to_cli_args(model_path))
        except Exception:  # noqa: BLE001
            args = ()

    return ResolvedLoadPlan(
        requested_n_ctx=coverage.requested_ctx,
        train_ctx=coverage.train_ctx,
        effective_n_ctx=int(effective),
        rope_scaling=str(resolved.rope_scaling or ""),
        rope_scale=float(resolved.rope_scale or 0.0),
        coverage=coverage,
        memory=memory,
        available_gb=available,
        warnings=tuple(warnings),
        notes=tuple(notes),
        cli_args=args,
        resolved_params=resolved,
    )
