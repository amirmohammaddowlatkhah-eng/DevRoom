"""Curated local model catalog ("Model Hub") with capability tags."""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any, Optional

CAPABILITIES = ("coding", "chat", "tool-use", "long-context", "reasoning", "vision", "embedding")


@dataclass(frozen=True)
class ModelHubEntry:
    id: str
    name: str
    params_b: float
    quantization: str
    size_gb: float
    min_ram_gb: float
    min_vram_gb: float
    capabilities: tuple[str, ...]
    description: str = ""
    source: str = "Hugging Face GGUF"
    url: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["capabilities"] = list(self.capabilities)
        return data


MODEL_HUB: tuple[ModelHubEntry, ...] = (
    ModelHubEntry(
        "qwen2.5-coder-1.5b-q4", "Qwen2.5 Coder 1.5B (Q4_K_M)", 1.5, "Q4_K_M", 1.0,
        3.0, 2.0, ("coding", "chat", "tool-use"),
        "Fast small coding model for weak laptops and CPU-only machines.",
        url="https://huggingface.co/Qwen/Qwen2.5-Coder-1.5B-Instruct-GGUF/resolve/main/qwen2.5-coder-1.5b-instruct-q4_k_m.gguf",
    ),
    ModelHubEntry(
        "qwen2.5-coder-3b-q4", "Qwen2.5 Coder 3B (Q4_K_M)", 3.0, "Q4_K_M", 2.0,
        4.5, 3.0, ("coding", "chat", "tool-use"),
        "Balanced small coding model with tool calling.",
        url="https://huggingface.co/bartowski/Qwen2.5-Coder-3B-Instruct-GGUF/resolve/main/Qwen2.5-Coder-3B-Instruct-Q4_K_M.gguf",
    ),
    ModelHubEntry(
        "qwen2.5-coder-7b-q4", "Qwen2.5 Coder 7B (Q4_K_M)", 7.0, "Q4_K_M", 4.7,
        8.0, 5.0, ("coding", "chat", "tool-use", "long-context"),
        "Strong local coding model; needs ~5 GB VRAM or 8 GB RAM.",
        url="https://huggingface.co/bartowski/Qwen2.5-Coder-7B-Instruct-GGUF/resolve/main/Qwen2.5-Coder-7B-Instruct-Q4_K_M.gguf",
    ),
    ModelHubEntry(
        "qwen2.5-coder-14b-q4", "Qwen2.5 Coder 14B (Q4_K_M)", 14.0, "Q4_K_M", 9.0,
        16.0, 9.5, ("coding", "chat", "tool-use", "long-context"),
        "High-quality coding model for 12+ GB GPUs.",
        url="https://huggingface.co/bartowski/Qwen2.5-Coder-14B-Instruct-GGUF/resolve/main/Qwen2.5-Coder-14B-Instruct-Q4_K_M.gguf",
    ),
    ModelHubEntry(
        "llama-3.1-8b-q4", "Llama 3.1 8B Instruct (Q4_K_M)", 8.0, "Q4_K_M", 5.0,
        9.0, 5.5, ("chat", "tool-use", "reasoning", "long-context"),
        "General assistant with solid tool use and long context.",
        url="https://huggingface.co/bartowski/Meta-Llama-3.1-8B-Instruct-GGUF/resolve/main/Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf",
    ),
    ModelHubEntry(
        "llama-3.2-3b-q4", "Llama 3.2 3B Instruct (Q4_K_M)", 3.2, "Q4_K_M", 2.2,
        4.5, 3.0, ("chat", "tool-use", "reasoning"),
        "Lightweight general assistant for everyday chat and edits.",
        url="https://huggingface.co/bartowski/Llama-3.2-3B-Instruct-GGUF/resolve/main/Llama-3.2-3B-Instruct-Q4_K_M.gguf",
    ),
    ModelHubEntry(
        "deepseek-coder-v2-lite-q4", "DeepSeek Coder V2 Lite (Q4_K_M)", 16.0, "Q4_K_M", 10.4,
        16.0, 10.0, ("coding", "chat", "tool-use", "reasoning", "long-context"),
        "MoE coding model with strong reasoning; benefits from large RAM.",
        url="https://huggingface.co/bartowski/DeepSeek-Coder-V2-Lite-Instruct-GGUF/resolve/main/DeepSeek-Coder-V2-Lite-Instruct-Q4_K_M.gguf",
    ),
    ModelHubEntry(
        "phi-3.5-mini-q4", "Phi 3.5 Mini Instruct (Q4_K_M)", 3.8, "Q4_K_M", 2.4,
        5.0, 3.0, ("chat", "reasoning", "coding"),
        "Compact reasoning-focused model.",
        url="https://huggingface.co/bartowski/Phi-3.5-mini-instruct-GGUF/resolve/main/Phi-3.5-mini-instruct-Q4_K_M.gguf",
    ),
    ModelHubEntry(
        "qwen2-vl-2b-q4", "Qwen2-VL 2B Instruct (Q4_K_M)", 2.0, "Q4_K_M", 1.5,
        5.0, 3.0, ("vision", "chat"),
        "Small vision-language model for image questions.",
        url="https://huggingface.co/bartowski/Qwen2-VL-2B-Instruct-GGUF/resolve/main/Qwen2-VL-2B-Instruct-Q4_K_M.gguf",
    ),
    ModelHubEntry(
        "nomic-embed-text-v1.5-q4", "Nomic Embed Text v1.5 (Q4_K_M)", 0.14, "Q4_K_M", 0.1,
        1.0, 0.5, ("embedding",),
        "Small embedding model for local semantic search.",
        url="https://huggingface.co/nomic-ai/nomic-embed-text-v1.5-GGUF/resolve/main/nomic-embed-text-v1.5.Q4_K_M.gguf",
    ),
)


def list_hub_models() -> list[ModelHubEntry]:
    return list(MODEL_HUB)


def filter_models(
    *,
    capability: Optional[str] = None,
    max_ram_gb: Optional[float] = None,
    max_vram_gb: Optional[float] = None,
    query: str = "",
) -> list[ModelHubEntry]:
    """Filter catalog by capability, machine budget and free-text query."""
    q = str(query or "").strip().lower()
    out: list[ModelHubEntry] = []
    for entry in MODEL_HUB:
        if capability and capability.lower() not in entry.capabilities:
            continue
        if max_ram_gb is not None and entry.min_ram_gb > float(max_ram_gb):
            continue
        if max_vram_gb is not None and entry.min_vram_gb > float(max_vram_gb):
            continue
        if q:
            hay = f"{entry.id} {entry.name} {entry.description} {' '.join(entry.capabilities)}".lower()
            if q not in hay:
                continue
        out.append(entry)
    return out


def suggest_for_hardware(hw: Any, *, capability: Optional[str] = None, limit: int = 3) -> list[ModelHubEntry]:
    """Recommend models that fit *hw*'s usable RAM/VRAM, best first."""
    try:
        ram = float(getattr(hw, "usable_ram_gb", 0.0) or 0.0)
    except (TypeError, ValueError):
        ram = 0.0
    try:
        vram = float(getattr(hw, "usable_vram_gb", 0.0) or 0.0)
    except (TypeError, ValueError):
        vram = 0.0
    candidates = filter_models(capability=capability) if capability else list(MODEL_HUB)
    fitting = [
        e for e in candidates
        if (ram > 0 and e.min_ram_gb <= ram) or (vram > 0 and e.min_vram_gb <= vram)
    ]
    if not fitting:
        # Nothing fits: offer the lightest model in the requested category.
        fitting = sorted(candidates, key=lambda e: e.min_ram_gb)[:1]
    # Prefer coding + tool-use models when the user didn't specify a capability,
    # then the largest model that still fits comfortably.
    def score(entry: ModelHubEntry) -> tuple[int, int, int, float]:
        cap_bonus = 2 if "coding" in entry.capabilities else (1 if "tool-use" in entry.capabilities else 0)
        if "embedding" in entry.capabilities and capability != "embedding":
            cap_bonus -= 5
        headroom = int((vram - entry.min_vram_gb >= 1.0) or (ram - entry.min_ram_gb >= 2.0))
        return (cap_bonus, headroom, len(entry.capabilities), entry.min_ram_gb)

    fitting.sort(key=score, reverse=True)
    return fitting[: max(1, int(limit))]
