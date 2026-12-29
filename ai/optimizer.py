"""
Model loading parameters, hardware-aware optimization and CLI argument
generation for llama-server.

Supports the full set of load-time options exposed by modern llama.cpp builds:
GPU offload / split / MoE offload, KV cache types, memory mapping and locking,
lazy loading, RoPE / YaRN context scaling, CPU affinity / scheduling,
chat template / reasoning / multimodal / LoRA / control vectors / shards,
speculative decoding (draft model + n-gram), server & logging options, default
sampling parameters and architecture-specific recommendations detected from
GGUF metadata.
"""
from __future__ import annotations

import logging
import math
import re
import shlex
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Optional

from ai.hardware import HardwareProfile

logger = logging.getLogger(__name__)

# Bump when the auto-tune plan logic changes so cached plans are invalidated.
_PLAN_SCHEMA = 4

# DevRoom's chat system prompt + all tool schemas already take ~1,650 prompt
# tokens before the user's message is even added. Loading a chat model with a
# smaller context makes every /v1/chat/completions request fail with HTTP 400
# ("request exceeds the available context size"), so the auto-tuner never goes
# below this floor (capped by the model's training context).
MIN_CHAT_CONTEXT = 4096


# Fields that the hardware-aware auto-tuner owns when auto-optimize is enabled.
# Keeping this list in one place lets the UI and the server use identical logic.
AUTO_HARDWARE_FIELDS: tuple[str, ...] = (
    "n_ctx",
    "n_gpu_layers",
    "n_threads",
    "n_threads_batch",
    "n_batch",
    "n_ubatch",
    "flash_attn",
    "cache_type_k",
    "cache_type_v",
    "tensor_split",
    "cpu_moe",
    "n_cpu_moe",
    "moe_cache_mib",
    "swa_full",
)

# Extra memory-related fields that auto-tune does not own (so manual config
# values stay untouched), but which a successful fallback may have changed
# (e.g. -nkvo for KV cache in RAM). Only saved/restored when a fallback
# actually needed a different value than the configured one.
LEARNED_EXTRA_FIELDS: tuple[str, ...] = ("kv_offload",)


_TRAIN_CTX_CACHE: dict[tuple[str, int, int], int] = {}
_TRAIN_CTX_CACHE_LIMIT = 64

# Approximate bytes per KV-cache element for llama.cpp cache types.
_CACHE_TYPE_BYTES: dict[str, float] = {
    "f32": 4.0,
    "f16": 2.0,
    "bf16": 2.0,
    "f8_e4m3": 1.0,
    "q8_0": 1.0625,
    "q5_0": 0.625,
    "q5_1": 0.75,
    "q4_0": 0.5625,
    "q4_1": 0.625,
    "iq4_nl": 0.5625,
}


def model_training_context(model_path: Path | str | None) -> int:
    """Return the GGUF model's native training context (0 when unknown)."""
    if not model_path:
        return 0
    key: tuple[str, int, int] | None = None
    try:
        p = Path(model_path)
        st = p.stat()
        key = (str(p.resolve()), st.st_mtime_ns, st.st_size)
        if key in _TRAIN_CTX_CACHE:
            return _TRAIN_CTX_CACHE[key]
    except Exception:  # noqa: BLE001
        key = None
    try:
        from ai.gguf import inspect_gguf

        info = inspect_gguf(model_path)
        value = max(0, int(getattr(info, "context_length", 0) or 0))
    except Exception:  # noqa: BLE001
        return 0
    if key is not None:
        if len(_TRAIN_CTX_CACHE) >= _TRAIN_CTX_CACHE_LIMIT:
            try:
                _TRAIN_CTX_CACHE.pop(next(iter(_TRAIN_CTX_CACHE)))
            except StopIteration:
                pass
        _TRAIN_CTX_CACHE[key] = value
    return value


def yarn_scale_for_context(n_ctx: int, train_ctx: int) -> float:
    """Smallest 3-decimal YaRN scale that lifts ``train_ctx`` to ``n_ctx``."""
    try:
        n_ctx = int(n_ctx)
        train_ctx = int(train_ctx)
    except (TypeError, ValueError):
        return 0.0
    if n_ctx <= 0 or train_ctx <= 0 or n_ctx <= train_ctx:
        return 0.0
    return math.ceil((float(n_ctx) / float(train_ctx)) * 1000.0 - 1e-9) / 1000.0


@dataclass(frozen=True)
class ContextCoverage:
    """How the selected context relates to the model's native limit.

    ``mode`` is one of:
    - ``model_default``: n_ctx=0 → llama-server uses the model's default context.
    - ``native``: selected context fits inside the training context.
    - ``auto_yarn``: n_ctx > training context; YaRN will be enabled automatically.
    - ``yarn``: manual YaRN scale already covers the selected context.
    - ``conflict``: manual RoPE / auto-YaRN disabled; llama-server will cap it.
    - ``unknown``: model metadata unavailable, so no comparison was possible.
    """

    requested_ctx: int
    train_ctx: int
    effective_ctx: int
    needed_scale: float
    yarn_scale: float
    mode: str
    conflict_reason: str = ""


def resolve_context_coverage(
    params: Any,
    model_path: Path | str | None = None,
    *,
    info: Any = None,
) -> ContextCoverage:
    """Resolve requested vs. actually effective context for *params*."""
    try:
        n_ctx = int(getattr(params, "n_ctx", 0) or 0)
    except (TypeError, ValueError):
        n_ctx = 0
    rope = str(getattr(params, "rope_scaling", "") or "").strip().lower()
    try:
        scale = float(getattr(params, "rope_scale", 0.0) or 0.0)
    except (TypeError, ValueError):
        scale = 0.0
    auto_yarn = bool(getattr(params, "auto_yarn_context", True))
    train = 0
    if info is not None:
        try:
            train = max(0, int(getattr(info, "context_length", 0) or 0))
        except (TypeError, ValueError):
            train = 0
    elif model_path is not None:
        train = model_training_context(model_path)

    configured_yarn = scale if rope == "yarn" and scale > 0 else 0.0
    if train <= 0:
        effective = n_ctx if n_ctx > 0 else 0
        return ContextCoverage(
            n_ctx, 0, effective, 0.0, configured_yarn, "unknown"
        )
    if n_ctx <= 0:
        return ContextCoverage(0, train, train, 0.0, configured_yarn, "model_default")
    if n_ctx <= train:
        return ContextCoverage(n_ctx, train, n_ctx, 0.0, configured_yarn, "native")

    needed = yarn_scale_for_context(n_ctx, train)
    if rope == "yarn" and scale + 1e-9 >= needed:
        return ContextCoverage(n_ctx, train, n_ctx, needed, scale, "yarn")

    # Explicit non-YaRN RoPE is respected: never silently override a manual
    # choice. llama-server caps the context (linear scaling does not extend it).
    if rope in ("linear", "none"):
        return ContextCoverage(
            n_ctx,
            train,
            train,
            needed,
            configured_yarn,
            "conflict",
            f"RoPE scaling is manually set to '{rope}'",
        )
    if not auto_yarn:
        effective = min(n_ctx, int(train * max(scale, 1.0))) if rope == "yarn" and scale > 0 else train
        return ContextCoverage(
            n_ctx,
            train,
            effective,
            needed,
            configured_yarn,
            "conflict",
            "automatic YaRN context extension is disabled",
        )
    # rope is "From model" (empty) or YaRN with no/short scale: auto-extend.
    return ContextCoverage(n_ctx, train, n_ctx, needed, needed, "auto_yarn")


def ensure_context_extrapolation(
    params: "LlamaParams",
    model_path: Path | str | None,
    *,
    force: bool = False,
) -> bool:
    """Make llama-server actually apply an explicit context above the model limit.

    llama-server caps ``-c`` at the model's training context unless YaRN RoPE
    scaling is enabled. With ``auto_yarn_context`` enabled (default) and no
    conflicting manual RoPE choice, enable YaRN with the scale needed to cover
    the selection. Explicit ``linear``/``none`` manual choices are respected
    (unless *force* is True). Returns True when parameters were changed.
    """
    try:
        coverage = resolve_context_coverage(params, model_path)
    except Exception:  # noqa: BLE001
        return False
    if coverage.mode == "auto_yarn":
        params.rope_scaling = "yarn"
        params.rope_scale = coverage.needed_scale
        return True
    if force and coverage.mode == "conflict" and coverage.needed_scale > 0:
        params.rope_scaling = "yarn"
        params.rope_scale = coverage.needed_scale
        return True
    return False


@dataclass(frozen=True)
class ContextMemoryEstimate:
    weights_gb: float = 0.0
    kv_gb: float = 0.0

    @property
    def total_gb(self) -> float:
        return self.weights_gb + self.kv_gb


def _cache_type_bytes(cache_type: str) -> float:
    return _CACHE_TYPE_BYTES.get(str(cache_type or "f16").strip().lower(), 2.0)


def usable_memory_for_context(hw: Any) -> float:
    """Best-effort memory budget (GB) available to weights + KV cache."""
    try:
        gpus = list(getattr(hw, "tuning_gpus", []) or [])
        vram = (
            max(0.0, float(getattr(hw, "usable_vram_gb", 0.0) or 0.0))
            if gpus
            else 0.0
        )
        ram = max(0.0, float(getattr(hw, "usable_ram_gb", 0.0) or 0.0))
        if vram > 0 and ram > 0:
            return vram + ram * 0.85
        return vram or ram
    except Exception:  # noqa: BLE001
        return 0.0


def estimate_context_memory(
    model_path: Path | str,
    n_ctx: int,
    *,
    cache_type_k: str = "f16",
    cache_type_v: str = "f16",
    info: Any = None,
) -> ContextMemoryEstimate:
    """Estimate model weights + KV-cache memory for *n_ctx* tokens."""
    info_obj = info
    if info_obj is None:
        try:
            from ai.gguf import inspect_gguf

            info_obj = inspect_gguf(model_path)
        except Exception:  # noqa: BLE001
            info_obj = None
    params_b = estimate_model_params_b(model_path)
    try:
        weights = max(0.0, _model_size_gb(model_path, params_b, info_obj)) * 1.02
    except Exception:  # noqa: BLE001
        weights = 0.0
    bytes_per_elem = (
        _cache_type_bytes(cache_type_k) + _cache_type_bytes(cache_type_v)
    ) / 2.0
    tokens = max(1, int(n_ctx or 0))
    kv = _estimate_kv_cache_gb(info_obj, tokens, params_b, bytes_per_elem)
    return ContextMemoryEstimate(weights_gb=weights, kv_gb=max(0.0, kv))


def max_context_for_memory(
    model_path: Path | str,
    hw: Any,
    *,
    cache_type_k: str = "f16",
    cache_type_v: str = "f16",
    info: Any = None,
    allow_extend: bool = True,
) -> int:
    """Largest clean (512-multiple) context that should fit in available memory.

    Returns 0 when the memory budget or model metadata cannot be estimated.
    When *allow_extend* is False the result is capped at the model's training
    context.
    """
    budget = usable_memory_for_context(hw)
    if budget <= 0:
        return 0
    info_obj = info
    if info_obj is None:
        try:
            from ai.gguf import inspect_gguf

            info_obj = inspect_gguf(model_path)
        except Exception:  # noqa: BLE001
            info_obj = None
    params_b = estimate_model_params_b(model_path)
    try:
        weights = max(0.0, _model_size_gb(model_path, params_b, info_obj)) * 1.02
    except Exception:  # noqa: BLE001
        weights = 0.0
    bytes_per_elem = (
        _cache_type_bytes(cache_type_k) + _cache_type_bytes(cache_type_v)
    ) / 2.0
    kv_per_token = _estimate_kv_cache_gb(info_obj, 1, params_b, bytes_per_elem)
    if kv_per_token <= 0:
        return 0
    # Keep a 10% safety margin for compute buffers / fragmentation.
    available = max(0.0, budget * 0.90 - weights)
    raw = available / kv_per_token
    fit = max(512, _nice_ctx(raw)) if raw > 0 else 512
    fit = min(131072, fit)
    if not allow_extend:
        train = max(0, int(getattr(info_obj, "context_length", 0) or 0))
        if train > 0:
            fit = min(fit, max(512, train - (train % 512) if train >= 512 else train))
    return max(512, fit)


@dataclass
class LlamaParams:
    # ── Core ─────────────────────────────────────────────────────────────
    n_ctx: int = 0                      # 0 = loaded from model / default
    n_gpu_layers: int = -1              # -1 = auto (llama.cpp decides), 999 = all
    n_threads: int = 0
    n_threads_batch: int = 0            # 0 = same as n_threads
    n_batch: int = 512
    n_ubatch: int = 512
    n_parallel: int = -1                # -1 = auto
    n_predict: int = -1                 # -1 = unlimited
    n_keep: int = 0
    flash_attn: str = "auto"            # auto | on | off
    load_mode: str = "auto"             # auto | none | mmap | mlock | mmap+mlock | dio
    fit: str = "on"                     # on | off (auto-fit unset args)
    fit_target: str = ""                # e.g. "1024" or "1024,2048" (MiB margin per device)
    fit_ctx: int = 0                    # 0 = llama.cpp default (4096)
    lazy_mode: str = "auto"             # auto | on | off (on-demand tensor reading)
    port: int = 0                       # 0 = choose free port automatically
    host: str = "127.0.0.1"
    escape: bool = True                 # process escape sequences (--no-escape to disable)
    perf: bool = False                  # internal libllama performance timings (--perf)
    special: bool = False               # output special tokens (--special)
    spm_infill: bool = False            # Suffix/Prefix/Middle infill pattern (--spm-infill)

    # ── CPU affinity & scheduling ────────────────────────────────────────
    cpu_mask: str = ""                  # hex affinity mask (-C)
    cpu_range: str = ""                 # "lo-hi" CPU range (-Cr)
    cpu_strict: str = ""                # "" default | "0" | "1"
    prio: int = 0                       # -1..3 (low..realtime)
    poll: int = -1                      # -1 default (50) | 0..100
    cpu_mask_batch: str = ""
    cpu_range_batch: str = ""
    cpu_strict_batch: str = ""
    prio_batch: int = 0                 # 0..3 (normal..realtime)
    poll_batch: int = -1                # -1 default (same as --poll) | 0 | 1

    # ── Offload / memory ─────────────────────────────────────────────────
    split_mode: str = "layer"           # none | layer | row | tensor
    tensor_split: str = ""              # e.g. "3,1"
    main_gpu: int = 0
    device: str = ""                    # comma separated device list
    rpc: str = ""                       # comma separated RPC servers host:port
    cpu_moe: bool = False
    n_cpu_moe: int = 0
    moe_cache_mib: int = 0
    moe_cache_cpu_share: float = 0.0    # 0..1
    n_cpu_ffn: int = 0                  # keep dense FFN of first N layers on CPU
    kv_offload: bool = True
    cache_type_k: str = "f16"
    cache_type_v: str = "f16"
    swa_full: bool = False
    repack: bool = True
    op_offload: bool = True
    no_host: bool = False               # bypass host buffer (--no-host)
    numa: str = ""                      # "" | distribute | isolate | numactl
    check_tensors: bool = False

    # ── Context / RoPE / YaRN ────────────────────────────────────────────
    rope_scaling: str = ""              # "" | none | linear | yarn
    auto_yarn_context: bool = True      # auto-enable YaRN when n_ctx > training ctx
    rope_scale: float = 0.0
    rope_freq_base: float = 0.0
    rope_freq_scale: float = 0.0
    yarn_orig_ctx: int = 0
    yarn_ext_factor: float = -1.0
    yarn_attn_factor: float = -1.0
    yarn_beta_slow: float = -1.0
    yarn_beta_fast: float = -1.0
    context_shift: bool = False
    cache_prompt: bool = True
    cache_reuse: int = 0
    lookup_cache_static: str = ""       # -lcs static lookup cache file
    lookup_cache_dynamic: str = ""      # -lcd dynamic lookup cache file

    # ── KV cache / slots / batching behaviour ────────────────────────────
    kv_unified: str = "auto"            # auto | on | off
    kv_unified_per_slot: int = 0
    ctx_checkpoints: int = 0            # 0 = default (32)
    checkpoint_min_step: int = -1       # -1 = default (8192)
    cache_ram: int = -2                 # -2 = default (8192), -1 = no limit, 0 = disabled
    cache_idle_slots: bool = True
    cont_batching: bool = True
    warmup: bool = True
    slots_endpoint: bool = True
    metrics: bool = False
    props: bool = False
    slot_prompt_similarity: float = -1.0  # -1 = default (0.10)
    slot_save_path: str = ""
    sleep_idle_seconds: int = -1        # -1 = disabled
    sse_ping_interval: int = -2         # -2 = default (30), -1 = disabled
    timeout: int = 3600
    threads_http: int = -1
    reuse_port: bool = False
    tags: str = ""                      # comma separated informational tags (--tags)
    # ── Server: network security, CORS, static content & built-in Web UI ──
    api_key: str = ""                   # --api-key (comma separated list allowed)
    api_key_file: str = ""              # --api-key-file
    ssl_key_file: str = ""              # --ssl-key-file (HTTPS)
    ssl_cert_file: str = ""             # --ssl-cert-file (HTTPS)
    path: str = ""                      # --path static files directory
    api_prefix: str = ""                # --api-prefix
    cors_origins: str = ""              # --cors-origins (default * in llama.cpp)
    cors_methods: str = ""              # --cors-methods
    cors_headers: str = ""              # --cors-headers
    cors_credentials: bool = True       # --no-cors-credentials to disable
    webui: bool = True                  # built-in Llama Chat web UI (--no-ui to disable)
    ui_config: str = ""                 # --ui-config JSON defaults for the web UI
    ui_config_file: str = ""            # --ui-config-file
    log_prompts_dir: str = ""           # --log-prompts-dir (debugging)
    media_path: str = ""                # --media-path local media directory
    media_allow_private_urls: bool = False  # --media-allow-private-urls

    # ── Template / reasoning / multimodal / adapters ─────────────────────
    jinja: bool = True
    reasoning: str = "auto"             # auto | on | off
    reasoning_format: str = "auto"      # auto | none | deepseek | deepseek-legacy
    reasoning_effort: str = ""          # "" default | minimal | low | medium | high | xhigh | max
    reasoning_budget: int = -1
    reasoning_budget_message: str = ""
    reasoning_preserve: bool = True
    chat_template: str = ""
    chat_template_file: str = ""
    chat_template_kwargs: str = ""
    skip_chat_parsing: bool = False
    prefill_assistant: bool = True
    embedding: bool = False
    rerank: bool = False
    pooling: str = ""                   # "" default | none | mean | cls | last | rank
    embd_normalize: int = -99           # -99 = default (2)
    mmproj: str = ""
    mmproj_url: str = ""
    mmproj_auto: bool = True            # auto-use projector when available (--no-mmproj disables)
    mmproj_offload: bool = True
    mmproj_device: str = ""
    image_min_tokens: int = 0           # 0 = model default
    image_max_tokens: int = 0           # 0 = model default
    mtmd_batch_max_tokens: int = 0      # 0 = default (1024)
    video_fps: float = 0.0              # 0 = default (4.0)
    video_timestamp_interval: int = 0   # ms between text timestamps, 0 = default (5000)
    video_ffmpeg_dir: str = ""          # directory containing ffmpeg/ffprobe
    tts_lang: str = ""                  # ISO 639-1 language for TTS models (--tts-lang)
    tts_voice: str = ""                 # voice for TTS models (--tts-voice)
    reverse_prompt: str = ""            # -r halt generation at PROMPT
    grammar: str = ""                   # BNF-like grammar for constrained generation (--grammar)
    grammar_file: str = ""              # file with a BNF-like grammar (--grammar-file)
    json_schema: str = ""               # JSON schema for constrained output (-j)
    json_schema_file: str = ""          # file with a JSON schema (-jf)
    lora: str = ""
    lora_scaled: str = ""
    lora_init_without_apply: bool = False
    control_vector: str = ""
    control_vector_scaled: str = ""
    control_vector_layer_range: str = ""  # "START END"
    shard: str = ""                     # extra GGUF shards, comma separated
    override_kv: str = ""
    override_tensor: str = ""
    alias: str = ""

    # ── Speculative decoding ─────────────────────────────────────────────
    spec_default: bool = False          # enable default speculative decoding config (--spec-default)
    spec_synth_len: int = -1            # benchmarking only: synthetic acceptance length (-1 = off)
    spec_synth_rates: str = ""          # benchmarking only: comma separated synthetic acceptance rates
    spec_type: str = ""                 # "" default | ngram-simple | draft-simple | ...
    spec_draft_model: str = ""
    spec_draft_ngl: int = -1            # -1 = auto | 0..999
    spec_draft_device: str = ""
    spec_draft_threads: int = 0
    spec_draft_threads_batch: int = 0
    spec_draft_n_max: int = -1          # -1 = default (3)
    spec_draft_n_min: int = -1          # -1 = default (0)
    spec_draft_n_ubatch: int = 0        # 0 = same as -ub
    spec_draft_sampling: str = ""       # "" default | greedy | probabilistic
    spec_draft_cpu_moe: bool = False
    spec_draft_n_cpu_moe: int = 0
    spec_draft_override_tensor: str = ""
    spec_draft_cache_type_k: str = ""   # "" = default (f16)
    spec_draft_cache_type_v: str = ""   # "" = default (f16)
    spec_draft_cpu_mask: str = ""       # -Cd
    spec_draft_cpu_range: str = ""      # -Crd
    spec_draft_cpu_strict: str = ""     # "" | "0" | "1" (--cpu-strict-draft)
    spec_draft_prio: int = 0            # --spec-draft-prio: 0..3
    spec_draft_poll: int = -1           # -1 default (follows --poll) | 0 | 1
    spec_draft_cpu_mask_batch: str = "" # -Cbd
    spec_draft_cpu_strict_batch: str = ""  # "" | "0" | "1"
    spec_draft_prio_batch: int = 0      # --spec-draft-prio-batch: 0..3
    spec_draft_poll_batch: int = -1     # -1 default (follows draft poll) | 0 | 1
    spec_draft_p_split: float = -1.0    # --spec-draft-p-split (default 0.10)
    spec_draft_p_min: float = -1.0      # --spec-draft-p-min (default 0.00)
    spec_draft_backend_sampling: bool = True  # --no-spec-draft-backend-sampling disables
    spec_ngram_simple_size_n: int = 0
    spec_ngram_simple_size_m: int = 0
    spec_ngram_simple_min_hits: int = 0
    spec_ngram_mod_n_min: int = 0
    spec_ngram_mod_n_max: int = 0
    spec_ngram_mod_n_match: int = 0
    spec_ngram_map_k_size_n: int = 0
    spec_ngram_map_k_size_m: int = 0
    spec_ngram_map_k_min_hits: int = 0
    spec_ngram_map_k4v_size_n: int = 0
    spec_ngram_map_k4v_size_m: int = 0
    spec_ngram_map_k4v_min_hits: int = 0

    # ── Logging ──────────────────────────────────────────────────────────
    log_file: str = ""
    log_disable: bool = False
    log_jsonl: bool = False
    log_colors: str = "auto"            # auto | on | off
    log_verbose: bool = False
    log_verbosity: int = -1             # -1 = default (3) | 0..5
    log_prefix: bool = True
    log_timestamps: bool = True
    offline: bool = False

    # ── Sampling defaults ────────────────────────────────────────────────
    seed: int = -1                      # -1 = random
    temperature: float = -1.0           # -1 = default (0.80)
    top_k: int = -1                     # -1 = default (40)
    top_p: float = -1.0                 # -1 = default (0.95)
    min_p: float = -1.0                 # -1 = default (0.05)
    top_nsigma: float = -99.0           # -99 = default (-1.00 disabled)
    typical_p: float = -1.0             # -1 = default (1.00)
    xtc_probability: float = -1.0       # -1 = default (0.00)
    xtc_threshold: float = -1.0         # -1 = default (0.10)
    repeat_last_n: int = -1             # -1 = default (64)
    repeat_penalty: float = -1.0        # -1 = default (1.00)
    presence_penalty: float = -1.0      # -1 = default (0.00)
    frequency_penalty: float = -1.0     # -1 = default (0.00)
    dry_multiplier: float = -1.0        # -1 = default (0.00)
    dry_base: float = -1.0              # -1 = default (1.75)
    dry_allowed_length: int = -1        # -1 = default (2)
    dry_penalty_last_n: int = -1        # -1 = default (64)
    dry_sequence_breaker: str = ""      # custom DRY sequence breakers ("" default, "none" to clear)
    adaptive_target: float = -99.0      # -99 = default (disabled) | 0..1
    adaptive_decay: float = -1.0        # -1 = default (0.90)
    dynatemp_range: float = -1.0        # -1 = default (0.00)
    dynatemp_exp: float = -1.0          # -1 = default (1.00)
    mirostat: int = -1                  # -1 = default (0)
    mirostat_lr: float = -1.0           # -1 = default (0.10)
    mirostat_ent: float = -1.0          # -1 = default (5.00)
    ignore_eos: bool = False
    samplers: str = ""
    logit_bias: str = ""                # TOKEN_ID(+/-)BIAS entries separated by comma / semicolon
    backend_sampling: bool = False      # -bs (experimental)

    extra_args: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    # ── CLI generation ───────────────────────────────────────────────────
    def to_cli_args(self, model_path: Path | str) -> list[str]:
        args: list[str] = ["-m", str(model_path)]
        p = self
        # llama-server caps -c at the model's training context unless YaRN
        # scaling lifts it; make sure a selected larger context is applied.
        try:
            ensure_context_extrapolation(p, model_path)
        except Exception:  # noqa: BLE001
            pass

        def add(flag: str, value: Any) -> None:
            args.append(flag)
            args.append(str(value))

        # ── Model / API identity ─────────────────────────────────────────
        if p.alias.strip():
            add("-a", p.alias.strip())
        if p.shard.strip():
            add("--shard", p.shard.strip())

        # ── Server / network ─────────────────────────────────────────────
        if p.host.strip():
            add("--host", p.host.strip())
        if p.port and p.port > 0:
            add("--port", p.port)
        if p.reuse_port:
            args.append("--reuse-port")
        if p.timeout and p.timeout > 0:
            add("--timeout", p.timeout)
        if p.threads_http and p.threads_http > 0:
            add("--threads-http", p.threads_http)
        if p.sse_ping_interval != -2:
            add("--sse-ping-interval", p.sse_ping_interval)
        if p.slot_prompt_similarity >= 0:
            add("--slot-prompt-similarity", _fmt_float(p.slot_prompt_similarity))
        if p.slot_save_path.strip():
            add("--slot-save-path", p.slot_save_path.strip())
        if p.sleep_idle_seconds >= 0:
            add("--sleep-idle-seconds", p.sleep_idle_seconds)
        if not p.slots_endpoint:
            args.append("--no-slots")
        if p.metrics:
            args.append("--metrics")
        if p.props:
            args.append("--props")
        if not p.cont_batching:
            args.append("--no-cont-batching")
        if not p.warmup:
            args.append("--no-warmup")

        # ── Core runtime behaviour flags ─────────────────────────────────
        if not p.escape:
            args.append("--no-escape")
        if p.perf:
            args.append("--perf")
        if p.special:
            args.append("--special")
        if p.spm_infill:
            args.append("--spm-infill")

        # ── Identity, security, CORS, static content & built-in Web UI ───
        if p.tags.strip():
            add("--tags", p.tags.strip())
        if p.api_key.strip():
            add("--api-key", p.api_key.strip())
        if p.api_key_file.strip():
            add("--api-key-file", p.api_key_file.strip())
        if p.ssl_key_file.strip():
            add("--ssl-key-file", p.ssl_key_file.strip())
        if p.ssl_cert_file.strip():
            add("--ssl-cert-file", p.ssl_cert_file.strip())
        if p.path.strip():
            add("--path", p.path.strip())
        if p.api_prefix.strip():
            add("--api-prefix", p.api_prefix.strip())
        if p.cors_origins.strip():
            add("--cors-origins", p.cors_origins.strip())
        if p.cors_methods.strip():
            add("--cors-methods", p.cors_methods.strip())
        if p.cors_headers.strip():
            add("--cors-headers", p.cors_headers.strip())
        if not p.cors_credentials:
            args.append("--no-cors-credentials")
        if not p.webui:
            args.append("--no-ui")
        if p.ui_config.strip():
            add("--ui-config", p.ui_config.strip())
        if p.ui_config_file.strip():
            add("--ui-config-file", p.ui_config_file.strip())
        if p.media_path.strip():
            add("--media-path", p.media_path.strip())
        if p.media_allow_private_urls:
            args.append("--media-allow-private-urls")

        # ── Core inference ───────────────────────────────────────────────
        if p.n_ctx and p.n_ctx > 0:
            add("-c", p.n_ctx)
        if p.n_gpu_layers is None or p.n_gpu_layers < 0:
            add("-ngl", "auto")
        else:
            add("-ngl", p.n_gpu_layers)
        if p.n_threads and p.n_threads > 0:
            add("-t", p.n_threads)
        if p.n_threads_batch and p.n_threads_batch > 0:
            add("-tb", p.n_threads_batch)
        if p.n_batch and p.n_batch > 0:
            add("-b", p.n_batch)
        if p.n_ubatch and p.n_ubatch > 0:
            add("-ub", p.n_ubatch)
        if p.n_parallel and p.n_parallel > 0:
            add("-np", p.n_parallel)
        if p.n_predict is not None and p.n_predict >= 0:
            add("-n", p.n_predict)
        if p.n_keep and p.n_keep > 0:
            add("--keep", p.n_keep)

        flash = (p.flash_attn or "auto").strip().lower()
        if flash in ("on", "off"):
            add("-fa", flash)
        load_mode = (p.load_mode or "auto").strip().lower()
        if load_mode in ("none", "mmap", "mlock", "mmap+mlock", "dio"):
            add("-lm", load_mode)
        fit = (p.fit or "on").strip().lower()
        if fit == "off":
            add("--fit", "off")
        if p.fit_target.strip():
            add("-fitt", p.fit_target.strip())
        if p.fit_ctx and p.fit_ctx > 0:
            add("-fitc", p.fit_ctx)
        lazy = (p.lazy_mode or "auto").strip().lower()
        if lazy in ("on", "off"):
            add("-lzm", lazy)

        # ── CPU affinity & scheduling ────────────────────────────────────
        if p.cpu_mask.strip():
            add("-C", p.cpu_mask.strip())
        if p.cpu_range.strip():
            add("-Cr", p.cpu_range.strip())
        if p.cpu_strict in ("0", "1"):
            add("--cpu-strict", p.cpu_strict)
        if p.prio:
            add("--prio", p.prio)
        if p.poll >= 0:
            add("--poll", p.poll)
        if p.cpu_mask_batch.strip():
            add("-Cb", p.cpu_mask_batch.strip())
        if p.cpu_range_batch.strip():
            add("-Crb", p.cpu_range_batch.strip())
        if p.cpu_strict_batch in ("0", "1"):
            add("--cpu-strict-batch", p.cpu_strict_batch)
        if p.prio_batch:
            add("--prio-batch", p.prio_batch)
        if p.poll_batch >= 0:
            add("--poll-batch", p.poll_batch)
        if p.numa.strip():
            add("--numa", p.numa.strip().lower())

        # ── Offload / memory ─────────────────────────────────────────────
        split = (p.split_mode or "layer").strip().lower()
        if split in ("none", "row", "tensor"):
            add("-sm", split)
        if p.tensor_split.strip():
            add("-ts", p.tensor_split.strip())
        if p.main_gpu and p.main_gpu > 0:
            add("-mg", p.main_gpu)
        if p.device.strip():
            add("-dev", p.device.strip())
        if p.rpc.strip():
            add("--rpc", p.rpc.strip())
        if p.cpu_moe:
            args.append("-cmoe")
        if p.n_cpu_moe and p.n_cpu_moe > 0:
            add("-ncmoe", p.n_cpu_moe)
        if p.moe_cache_mib and p.moe_cache_mib > 0:
            add("--moe-cache-mib", p.moe_cache_mib)
        if p.moe_cache_cpu_share and p.moe_cache_cpu_share > 0:
            add("--moe-cache-cpu-share", _fmt_float(p.moe_cache_cpu_share))
        if p.n_cpu_ffn and p.n_cpu_ffn > 0:
            add("-ncffn", p.n_cpu_ffn)
        if not p.kv_offload:
            args.append("-nkvo")
        if p.swa_full:
            args.append("--swa-full")
        if not p.repack:
            args.append("--no-repack")
        if not p.op_offload:
            args.append("--no-op-offload")
        if p.no_host:
            args.append("--no-host")
        if p.check_tensors:
            args.append("--check-tensors")
        if p.override_tensor.strip():
            add("-ot", p.override_tensor.strip())

        ctk = (p.cache_type_k or "f16").strip().lower()
        ctv = (p.cache_type_v or "f16").strip().lower()
        if ctk and ctk != "f16":
            add("-ctk", ctk)
        if ctv and ctv != "f16":
            add("-ctv", ctv)

        # ── Context / RoPE / YaRN ────────────────────────────────────────
        rope = (p.rope_scaling or "").strip().lower()
        if rope in ("none", "linear", "yarn"):
            add("--rope-scaling", rope)
        if p.rope_scale and p.rope_scale > 0:
            add("--rope-scale", _fmt_float(p.rope_scale))
        if p.rope_freq_base and p.rope_freq_base > 0:
            add("--rope-freq-base", _fmt_float(p.rope_freq_base))
        if p.rope_freq_scale and p.rope_freq_scale > 0:
            add("--rope-freq-scale", _fmt_float(p.rope_freq_scale))
        if p.yarn_orig_ctx and p.yarn_orig_ctx > 0:
            add("--yarn-orig-ctx", p.yarn_orig_ctx)
        for flag, value in (
            ("--yarn-ext-factor", p.yarn_ext_factor),
            ("--yarn-attn-factor", p.yarn_attn_factor),
            ("--yarn-beta-slow", p.yarn_beta_slow),
            ("--yarn-beta-fast", p.yarn_beta_fast),
        ):
            if value is not None and value >= 0:
                add(flag, _fmt_float(value))
        if p.context_shift:
            args.append("--context-shift")
        if not p.cache_prompt:
            args.append("--no-cache-prompt")
        if p.cache_reuse and p.cache_reuse > 0:
            add("--cache-reuse", p.cache_reuse)
        if p.lookup_cache_static.strip():
            add("-lcs", p.lookup_cache_static.strip())
        if p.lookup_cache_dynamic.strip():
            add("-lcd", p.lookup_cache_dynamic.strip())

        # ── KV cache / slots / batching behaviour ────────────────────────
        kv_unified = (p.kv_unified or "auto").strip().lower()
        if kv_unified == "on":
            args.append("--kv-unified")
        elif kv_unified == "off":
            args.append("--no-kv-unified")
        elif (
            kv_unified == "auto"
            and p.n_parallel
            and p.n_parallel > 1
            and not (p.kv_unified_per_slot and p.kv_unified_per_slot > 0)
        ):
            # llama.cpp only defaults to unified KV when slots are auto. With an
            # explicit -np > 1 it would otherwise split -c across slots, so the
            # user's requested context would silently shrink per request
            # (e.g. 4096 -> 1024 with 4 slots).
            args.append("--kv-unified")
        if p.kv_unified_per_slot and p.kv_unified_per_slot > 0:
            add("--kv-unified-per-slot", p.kv_unified_per_slot)
        if p.ctx_checkpoints and p.ctx_checkpoints > 0:
            add("--ctx-checkpoints", p.ctx_checkpoints)
        if p.checkpoint_min_step is not None and p.checkpoint_min_step >= 0:
            add("--checkpoint-min-step", p.checkpoint_min_step)
        if p.cache_ram is not None and p.cache_ram != -2:
            add("--cache-ram", p.cache_ram)
        if not p.cache_idle_slots:
            args.append("--no-cache-idle-slots")

        # ── Template / reasoning / multimodal / adapters ─────────────────
        args += ["--jinja"] if p.jinja else ["--no-jinja"]
        reasoning = (p.reasoning or "auto").strip().lower()
        if reasoning in ("on", "off"):
            add("--reasoning", reasoning)
        rfmt = (p.reasoning_format or "auto").strip().lower()
        if rfmt in ("none", "deepseek", "deepseek-legacy"):
            add("--reasoning-format", rfmt)
        effort = (p.reasoning_effort or "").strip().lower()
        if effort in ("minimal", "low", "medium", "high", "xhigh", "max", "default"):
            add("--reasoning-effort", effort)
        if p.reasoning_budget is not None and p.reasoning_budget >= 0:
            add("--reasoning-budget", p.reasoning_budget)
        if p.reasoning_budget_message.strip():
            add("--reasoning-budget-message", p.reasoning_budget_message.strip())
        if not p.reasoning_preserve:
            args.append("--no-reasoning-preserve")
        if p.chat_template.strip():
            add("--chat-template", p.chat_template.strip())
        if p.chat_template_file.strip():
            add("--chat-template-file", p.chat_template_file.strip())
        if p.chat_template_kwargs.strip():
            add("--chat-template-kwargs", p.chat_template_kwargs.strip())
        if p.skip_chat_parsing:
            args.append("--skip-chat-parsing")
        if not p.prefill_assistant:
            args.append("--no-prefill-assistant")
        if p.embedding:
            args.append("--embedding")
        if p.rerank:
            args.append("--rerank")
        pooling = (p.pooling or "").strip().lower()
        if pooling in ("none", "mean", "cls", "last", "rank"):
            add("--pooling", pooling)
        if p.embd_normalize is not None and p.embd_normalize != -99:
            add("--embd-normalize", p.embd_normalize)
        if p.mmproj.strip():
            add("-mm", p.mmproj.strip())
        if not p.mmproj_offload:
            args.append("--no-mmproj-offload")
        if p.mmproj_url.strip():
            add("-mmu", p.mmproj_url.strip())
        if not p.mmproj_auto:
            args.append("--no-mmproj")
        if p.mmproj_device.strip():
            add("-mmdev", p.mmproj_device.strip())
        if p.image_min_tokens and p.image_min_tokens > 0:
            add("--image-min-tokens", p.image_min_tokens)
        if p.image_max_tokens and p.image_max_tokens > 0:
            add("--image-max-tokens", p.image_max_tokens)
        if p.mtmd_batch_max_tokens and p.mtmd_batch_max_tokens > 0:
            add("--mtmd-batch-max-tokens", p.mtmd_batch_max_tokens)
        if p.video_fps and p.video_fps > 0:
            add("--video-fps", _fmt_float(p.video_fps))
        if p.video_timestamp_interval and p.video_timestamp_interval > 0:
            add("--video-timestamp-interval", p.video_timestamp_interval)
        if p.video_ffmpeg_dir.strip():
            add("--video-ffmpeg-dir", p.video_ffmpeg_dir.strip())
        if p.tts_lang.strip():
            add("--tts-lang", p.tts_lang.strip())
        if p.tts_voice.strip():
            add("--tts-voice", p.tts_voice.strip())
        if p.reverse_prompt.strip():
            add("-r", p.reverse_prompt.strip())
        if p.grammar.strip():
            add("--grammar", p.grammar.strip())
        if p.grammar_file.strip():
            add("--grammar-file", p.grammar_file.strip())
        if p.json_schema.strip():
            add("-j", p.json_schema.strip())
        if p.json_schema_file.strip():
            add("-jf", p.json_schema_file.strip())
        if p.lora.strip():
            add("--lora", p.lora.strip())
        if p.lora_scaled.strip():
            add("--lora-scaled", p.lora_scaled.strip())
        if p.lora_init_without_apply:
            args.append("--lora-init-without-apply")
        if p.control_vector.strip():
            add("--control-vector", p.control_vector.strip())
        if p.control_vector_scaled.strip():
            add("--control-vector-scaled", p.control_vector_scaled.strip())
        if p.control_vector_layer_range.strip():
            parts = p.control_vector_layer_range.replace(",", " ").split()
            if len(parts) == 2 and all(_is_int(x) for x in parts):
                args += ["--control-vector-layer-range", parts[0], parts[1]]
        if p.override_kv.strip():
            add("--override-kv", p.override_kv.strip())

        # ── Logging ──────────────────────────────────────────────────────
        if p.log_disable:
            args.append("--log-disable")
        if p.log_file.strip():
            add("--log-file", p.log_file.strip())
        if p.log_prompts_dir.strip():
            add("--log-prompts-dir", p.log_prompts_dir.strip())
        if p.log_jsonl:
            args.append("--log-jsonl")
        colors = (p.log_colors or "auto").strip().lower()
        if colors in ("on", "off"):
            add("--log-colors", colors)
        if p.log_verbose:
            args.append("-v")
        if p.log_verbosity is not None and p.log_verbosity >= 0:
            add("-lv", p.log_verbosity)
        if not p.log_prefix:
            args.append("--no-log-prefix")
        if not p.log_timestamps:
            args.append("--no-log-timestamps")
        if p.offline:
            args.append("--offline")

        # ── Speculative decoding ─────────────────────────────────────────
        if p.spec_default:
            args.append("--spec-default")
        if p.spec_type.strip():
            add("--spec-type", p.spec_type.strip())
        if p.spec_draft_model.strip():
            add("-md", p.spec_draft_model.strip())
        if p.spec_draft_ngl is not None and p.spec_draft_ngl >= 0:
            add("-ngld", p.spec_draft_ngl)
        if p.spec_draft_device.strip():
            add("-devd", p.spec_draft_device.strip())
        if p.spec_draft_threads and p.spec_draft_threads > 0:
            add("-td", p.spec_draft_threads)
        if p.spec_draft_threads_batch and p.spec_draft_threads_batch > 0:
            add("-tbd", p.spec_draft_threads_batch)
        if p.spec_draft_n_max is not None and p.spec_draft_n_max >= 0:
            add("--spec-draft-n-max", p.spec_draft_n_max)
        if p.spec_draft_n_min is not None and p.spec_draft_n_min >= 0:
            add("--spec-draft-n-min", p.spec_draft_n_min)
        if p.spec_draft_n_ubatch and p.spec_draft_n_ubatch > 0:
            add("--spec-draft-n-ubatch", p.spec_draft_n_ubatch)
        ds = (p.spec_draft_sampling or "").strip().lower()
        if ds in ("greedy", "probabilistic"):
            add("--spec-draft-sampling", ds)
        if p.spec_draft_cpu_moe:
            args.append("-cmoed")
        if p.spec_draft_n_cpu_moe and p.spec_draft_n_cpu_moe > 0:
            add("-ncmoed", p.spec_draft_n_cpu_moe)
        if p.spec_draft_override_tensor.strip():
            add("-otd", p.spec_draft_override_tensor.strip())
        dctk = (p.spec_draft_cache_type_k or "").strip().lower()
        dctv = (p.spec_draft_cache_type_v or "").strip().lower()
        if dctk and dctk != "f16":
            add("-ctkd", dctk)
        if dctv and dctv != "f16":
            add("-ctvd", dctv)
        if p.spec_draft_cpu_mask.strip():
            add("-Cd", p.spec_draft_cpu_mask.strip())
        if p.spec_draft_cpu_range.strip():
            add("-Crd", p.spec_draft_cpu_range.strip())
        if p.spec_draft_cpu_strict in ("0", "1"):
            add("--cpu-strict-draft", p.spec_draft_cpu_strict)
        if p.spec_draft_prio:
            add("--spec-draft-prio", p.spec_draft_prio)
        if p.spec_draft_poll >= 0:
            add("--spec-draft-poll", p.spec_draft_poll)
        if p.spec_draft_cpu_mask_batch.strip():
            add("-Cbd", p.spec_draft_cpu_mask_batch.strip())
        if p.spec_draft_cpu_strict_batch in ("0", "1"):
            add("--cpu-strict-batch-draft", p.spec_draft_cpu_strict_batch)
        if p.spec_draft_prio_batch:
            add("--spec-draft-prio-batch", p.spec_draft_prio_batch)
        if p.spec_draft_poll_batch >= 0:
            add("--spec-draft-poll-batch", p.spec_draft_poll_batch)
        if p.spec_draft_p_split is not None and p.spec_draft_p_split >= 0:
            add("--spec-draft-p-split", _fmt_float(p.spec_draft_p_split))
        if p.spec_draft_p_min is not None and p.spec_draft_p_min >= 0:
            add("--spec-draft-p-min", _fmt_float(p.spec_draft_p_min))
        if not p.spec_draft_backend_sampling:
            args.append("--no-spec-draft-backend-sampling")
        if p.spec_synth_len is not None and p.spec_synth_len > 0:
            add("--spec-synth-len", p.spec_synth_len)
        if p.spec_synth_rates.strip():
            add("--spec-synth-rates", p.spec_synth_rates.strip())
        for flag, value in (
            ("--spec-ngram-simple-size-n", p.spec_ngram_simple_size_n),
            ("--spec-ngram-simple-size-m", p.spec_ngram_simple_size_m),
            ("--spec-ngram-simple-min-hits", p.spec_ngram_simple_min_hits),
            ("--spec-ngram-mod-n-min", p.spec_ngram_mod_n_min),
            ("--spec-ngram-mod-n-max", p.spec_ngram_mod_n_max),
            ("--spec-ngram-mod-n-match", p.spec_ngram_mod_n_match),
            ("--spec-ngram-map-k-size-n", p.spec_ngram_map_k_size_n),
            ("--spec-ngram-map-k-size-m", p.spec_ngram_map_k_size_m),
            ("--spec-ngram-map-k-min-hits", p.spec_ngram_map_k_min_hits),
            ("--spec-ngram-map-k4v-size-n", p.spec_ngram_map_k4v_size_n),
            ("--spec-ngram-map-k4v-size-m", p.spec_ngram_map_k4v_size_m),
            ("--spec-ngram-map-k4v-min-hits", p.spec_ngram_map_k4v_min_hits),
        ):
            if value and value > 0:
                add(flag, value)

        # ── Sampling defaults ────────────────────────────────────────────
        if p.seed is not None and p.seed >= 0:
            add("-s", p.seed)
        if p.temperature is not None and p.temperature >= 0:
            add("--temp", _fmt_float(p.temperature))
        if p.top_k is not None and p.top_k >= 0:
            add("--top-k", p.top_k)
        if p.top_p is not None and p.top_p >= 0:
            add("--top-p", _fmt_float(p.top_p))
        if p.min_p is not None and p.min_p >= 0:
            add("--min-p", _fmt_float(p.min_p))
        if p.top_nsigma is not None and p.top_nsigma > -90:
            add("--top-nsigma", _fmt_float(p.top_nsigma))
        if p.typical_p is not None and p.typical_p >= 0:
            add("--typical", _fmt_float(p.typical_p))
        if p.xtc_probability is not None and p.xtc_probability >= 0:
            add("--xtc-probability", _fmt_float(p.xtc_probability))
        if p.xtc_threshold is not None and p.xtc_threshold >= 0:
            add("--xtc-threshold", _fmt_float(p.xtc_threshold))
        if p.repeat_last_n is not None and p.repeat_last_n >= 0:
            add("--repeat-last-n", p.repeat_last_n)
        if p.repeat_penalty is not None and p.repeat_penalty >= 0:
            add("--repeat-penalty", _fmt_float(p.repeat_penalty))
        if p.presence_penalty is not None and p.presence_penalty >= 0:
            add("--presence-penalty", _fmt_float(p.presence_penalty))
        if p.frequency_penalty is not None and p.frequency_penalty >= 0:
            add("--frequency-penalty", _fmt_float(p.frequency_penalty))
        if p.dry_multiplier is not None and p.dry_multiplier >= 0:
            add("--dry-multiplier", _fmt_float(p.dry_multiplier))
        if p.dry_base is not None and p.dry_base >= 0:
            add("--dry-base", _fmt_float(p.dry_base))
        if p.dry_allowed_length is not None and p.dry_allowed_length >= 0:
            add("--dry-allowed-length", p.dry_allowed_length)
        if p.dry_penalty_last_n is not None and p.dry_penalty_last_n >= 0:
            add("--dry-penalty-last-n", p.dry_penalty_last_n)
        if p.dry_sequence_breaker.strip():
            add("--dry-sequence-breaker", p.dry_sequence_breaker.strip())
        if p.adaptive_target is not None and p.adaptive_target > -90:
            add("--adaptive-target", _fmt_float(p.adaptive_target))
        if p.adaptive_decay is not None and p.adaptive_decay >= 0:
            add("--adaptive-decay", _fmt_float(p.adaptive_decay))
        if p.dynatemp_range is not None and p.dynatemp_range >= 0:
            add("--dynatemp-range", _fmt_float(p.dynatemp_range))
        if p.dynatemp_exp is not None and p.dynatemp_exp >= 0:
            add("--dynatemp-exp", _fmt_float(p.dynatemp_exp))
        if p.mirostat is not None and p.mirostat >= 0:
            add("--mirostat", p.mirostat)
        if p.mirostat_lr is not None and p.mirostat_lr >= 0:
            add("--mirostat-lr", _fmt_float(p.mirostat_lr))
        if p.mirostat_ent is not None and p.mirostat_ent >= 0:
            add("--mirostat-ent", _fmt_float(p.mirostat_ent))
        if p.ignore_eos:
            args.append("--ignore-eos")
        if p.samplers.strip():
            add("--samplers", p.samplers.strip())
        if p.logit_bias.strip():
            for item in _split_list_items(p.logit_bias):
                add("-l", item)
        if p.backend_sampling:
            args.append("-bs")

        if p.extra_args.strip():
            args += _split_extra_args(p.extra_args)
        return args

    # ── Config construction ──────────────────────────────────────────────
    @classmethod
    def from_config(
        cls,
        config,
        model_path: Path | str | None = None,
        hw: HardwareProfile | None = None,
    ) -> "LlamaParams":
        """Build params from a Config object, type-converting every field."""
        params = cls()
        if config is not None:
            for f in fields(cls):
                try:
                    raw = config.get(f.name)
                except Exception:  # noqa: BLE001
                    raw = None
                if raw is None:
                    continue
                default = getattr(params, f.name)
                try:
                    if isinstance(default, bool):
                        if hasattr(config, "get_bool"):
                            val = bool(config.get_bool(f.name, default))
                        else:
                            val = bool(raw)
                    elif isinstance(default, int):
                        val = int(raw)
                    elif isinstance(default, float):
                        val = float(raw)
                    else:
                        val = str(raw)
                except (TypeError, ValueError):
                    continue
                setattr(params, f.name, val)

        # Secret store fallback: an API key saved via Settings/secret storage is
        # used when config.json does not carry a plaintext value.
        if not str(params.api_key or "").strip():
            try:
                from app.secrets import get_secret

                params.api_key = get_secret("llama_api_key", "") or params.api_key
            except Exception:  # noqa: BLE001
                pass

        # Auto-optimize overrides the hardware-tuned fields when enabled, and
        # the architecture preset applies model-specific defaults on top.
        # Per-field locks (pins) exempt individual fields from both.
        pinned_names: set[str] = set()
        if config is not None and model_path is not None and hw is not None:
            auto_hw = params.auto_optimize_enabled(config)
            pinned_names, pinned_values = resolve_pinned_fields(config, model_path)
            plan: _AutoPlan | None = None
            if auto_hw:
                plan = _build_plan(model_path, hw, config=config)
                tuned = _params_from_plan(plan)
                learned_saved = apply_learned_params(
                    tuned, model_path, hw, skip=pinned_names
                )
                for name in AUTO_HARDWARE_FIELDS:
                    if name in pinned_names:
                        continue
                    setattr(params, name, getattr(tuned, name))
                if learned_saved:
                    learned_fields = learned_auto_params(model_path, hw)
                    for name in LEARNED_EXTRA_FIELDS:
                        if name in pinned_names or name not in learned_fields:
                            continue
                        if hasattr(params, name):
                            setattr(params, name, getattr(tuned, name))

            if params.auto_arch_preset_enabled(config):
                if plan is None:
                    plan = _build_plan(model_path, hw, config=config)
                arch = plan.architecture
                if arch and arch != "unknown":
                    try:
                        overrides = suggested_architecture_params(
                            arch, plan.info, hw, model_path, plan=plan
                        )
                    except Exception:  # noqa: BLE001
                        overrides = {}
                    for name, value in overrides.items():
                        if name in pinned_names:
                            continue
                        if auto_hw and name in AUTO_HARDWARE_FIELDS:
                            continue
                        if name == "mmproj":
                            if not str(value or "").strip():
                                continue
                            current = (params.mmproj or "").strip()
                            try:
                                if current and Path(current).expanduser().is_file():
                                    continue
                            except OSError:
                                pass
                        if name == "spec_draft_model":
                            current = (params.spec_draft_model or "").strip()
                            if not str(value or "").strip():
                                continue
                            try:
                                if current and Path(current).expanduser().is_file():
                                    continue
                            except OSError:
                                pass
                        if hasattr(params, name):
                            setattr(params, name, value)

            # Explicit per-model pinned values win over auto-tune and presets.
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
        if model_path is not None:
            # A full settings snapshot explicitly saved for this model is the
            # final source of truth (used by panel, palette and direct loads),
            # except for fields the user explicitly locked for this model.
            apply_model_preset(params, model_path, skip=pinned_names)
            # Single source of truth for effective context/RoPE resolution.
            try:
                from ai.load_plan import resolve_load_plan

                resolved = resolve_load_plan(params, model_path, hw=hw).resolved_params
                if resolved is not None:
                    params.rope_scaling = resolved.rope_scaling
                    params.rope_scale = resolved.rope_scale
            except Exception:  # noqa: BLE001
                try:
                    ensure_context_extrapolation(params, model_path)
                except Exception:  # noqa: BLE001
                    pass
        return params

    @staticmethod
    def auto_optimize_enabled(config) -> bool:
        try:
            return bool(config.get_bool("auto_optimize", True))
        except Exception:  # noqa: BLE001
            return True

    @staticmethod
    def auto_arch_preset_enabled(config) -> bool:
        try:
            return bool(config.get_bool("auto_arch_preset", True))
        except Exception:  # noqa: BLE001
            return True


def _is_int(text: str) -> bool:
    try:
        int(text)
        return True
    except (TypeError, ValueError):
        return False


def _fmt_float(value: float) -> str:
    text = f"{float(value):.6f}".rstrip("0").rstrip(".")
    return text or "0"


def _split_list_items(raw: str) -> list[str]:
    """Split comma/semicolon/newline separated CLI list items."""
    items: list[str] = []
    for chunk in re.split(r"[,;\n]+", raw or ""):
        part = chunk.strip()
        if part:
            items.append(part)
    return items


def _split_extra_args(raw: str) -> list[str]:
    try:
        parts = shlex.split(raw, posix=False)
    except ValueError:
        parts = raw.split()
    cleaned: list[str] = []
    for part in parts:
        if len(part) >= 2 and part[0] == part[-1] and part[0] in ("'", '"'):
            part = part[1:-1]
        cleaned.append(part)
    return cleaned


# Rough GGUF size estimator: parse "7B" out of filename, default 7B.
_MODEL_PARAM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[bB]", re.IGNORECASE)


def estimate_model_params_b(path: Path | str) -> float:
    """Guess the parameter count (in billions) from the GGUF filename."""
    name = Path(path).name
    m = _MODEL_PARAM_RE.search(name)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            pass
    # Fallback: estimate from file size assuming ~4-bit quantization (~0.65 GB/B)
    try:
        size_gb = Path(path).stat().st_size / (1024 ** 3)
        if size_gb > 0.1:
            return round(size_gb / 0.65, 1)
    except OSError:
        pass
    return 7.0


def _model_size_gb(model_path: Path | str, params_b: float, info=None) -> float:
    """Real weight size in GB: tensor payload from GGUF header when known."""
    if info is not None:
        try:
            weights_bytes = int(getattr(info, "weights_bytes", 0) or 0)
            if weights_bytes > 0:
                return weights_bytes / (1024 ** 3)
        except (TypeError, ValueError):
            pass
    try:
        size = Path(model_path).stat().st_size
        if size > 0:
            return size / (1024 ** 3)
    except OSError:
        pass
    return max(0.1, params_b * 0.65)


def _meta_first_int(meta: Any, *keys: str, suffix: str = "") -> int:
    if not isinstance(meta, dict):
        return 0
    for key in keys:
        val = meta.get(key)
        if isinstance(val, (int, float)) and val > 0:
            return int(val)
    if suffix:
        for key, val in meta.items():
            if str(key).endswith(suffix) and isinstance(val, (int, float)) and val > 0:
                return int(val)
    return 0


def _estimate_kv_cache_gb(info, n_ctx: int, params_b: float, bytes_per_elem: float = 2.0) -> float:
    """Estimate KV cache size in GB from GGUF metadata (with safe fallbacks)."""
    if info is not None and getattr(info, "is_valid", False) and info.block_count and (
        info.embedding_length or getattr(info, "key_length", 0)
    ):
        arch = str(getattr(info, "architecture", "") or "").strip().lower()
        meta = getattr(info, "metadata", {}) or {}

        # MLA models (DeepSeek V2/V3) cache a single compressed latent per
        # layer/token instead of per-head K/V tensors, so the generic formula
        # would over-estimate the cache size by orders of magnitude.
        if arch in ("deepseek2", "deepseek3"):
            kv_lora = _meta_first_int(
                meta,
                f"{arch}.attention.kv_lora_rank",
                suffix=".attention.kv_lora_rank",
            ) or 512
            rope_dim = _meta_first_int(
                meta,
                f"{arch}.attention.qk_rope_head_dim",
                suffix=".attention.qk_rope_head_dim",
            ) or 64
            elements = info.block_count * (2 * kv_lora + max(0, rope_dim))
            return (elements * n_ctx * bytes_per_elem) / (1024 ** 3)

        head_count = max(1, info.head_count or 1)
        key_len = int(getattr(info, "key_length", 0) or 0)
        val_len = int(getattr(info, "value_length", 0) or 0)
        if key_len <= 0:
            key_len = max(16, int(info.embedding_length / head_count))
        if val_len <= 0:
            val_len = key_len
        kv_heads = max(1, info.head_count_kv or head_count)
        # Sliding-window (SWA) models only keep a bounded number of tokens in
        # the local layers, so their KV cache grows much slower than n_ctx.
        tokens = float(n_ctx)
        sliding = int(getattr(info, "sliding_window", 0) or 0)
        if sliding > 0 and n_ctx > sliding:
            pattern = _meta_first_int(
                meta, f"{arch}.attention.sliding_window_pattern"
            )
            if pattern >= 2:
                local_frac = (pattern - 1) / float(pattern)
            else:
                local_frac = 0.5
            tokens = (1.0 - local_frac) * n_ctx + local_frac * min(float(n_ctx), float(sliding))
        # layers * ctx * kv_heads * (key_len + value_len) * bytes per element
        return (info.block_count * tokens * kv_heads * (key_len + val_len) * bytes_per_elem) / (1024 ** 3)
    # Very rough fallback when metadata is unavailable.
    layers = max(8, int(round(params_b * 4.5)))
    return (2 * layers * n_ctx * 16 * 128 * bytes_per_elem) / (1024 ** 3)


def _nice_ctx(tokens: float) -> int:
    """Round a token count down to a clean 512-token multiple (min 512)."""
    try:
        value = int(tokens)
    except (TypeError, ValueError):
        return 512
    if value <= 512:
        return 512
    return value - (value % 512)


@dataclass
class _AutoPlan:
    """Inferred hardware-aware loading plan for one model."""

    info: Any
    architecture: str
    params_b: float
    weights_gb: float
    has_gpu: bool
    vram_gb: float
    ram_gb: float
    usable_vram_gb: float
    usable_ram_gb: float
    total_layers: int
    n_ctx: int
    kv_per_token_gb: float
    kv_gb: float
    cache_type: str
    n_gpu_layers: int
    full_offload: bool
    flash_attn: str
    n_batch: int
    n_ubatch: int
    n_threads: int
    tensor_split: str
    is_moe: bool
    cpu_moe: bool
    n_cpu_moe: int
    moe_cache_mib: int
    swa_full: bool
    # ── diagnostics (cached + shown in the "why" panel) ──────────────────
    backend: str = ""
    overhead_gb: float = 0.0
    weights_need_gb: float = 0.0
    mmproj_gb: float = 0.0
    mmproj_path: str = ""
    draft_model: str = ""
    vram_free_gb: float = 0.0
    ram_available_gb: float = 0.0
    vram_source: str = "total"
    explanation: list[str] = field(default_factory=list)


def _plan_to_dict(plan: _AutoPlan) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for f in fields(_AutoPlan):
        if f.name == "info":
            continue
        val = getattr(plan, f.name)
        if f.name == "explanation":
            val = list(val or [])
        out[f.name] = val
    return out


def _plan_from_dict(data: dict[str, Any], info) -> Optional[_AutoPlan]:
    names = {f.name for f in fields(_AutoPlan) if f.name != "info"}
    kwargs = {k: v for k, v in data.items() if k in names}
    required = (
        "architecture", "params_b", "weights_gb", "has_gpu", "vram_gb",
        "ram_gb", "usable_vram_gb", "usable_ram_gb", "total_layers", "n_ctx",
        "kv_per_token_gb", "kv_gb", "cache_type", "n_gpu_layers",
        "full_offload", "flash_attn", "n_batch", "n_ubatch", "n_threads",
        "tensor_split", "is_moe", "cpu_moe", "n_cpu_moe", "moe_cache_mib",
        "swa_full",
    )
    if any(k not in kwargs for k in required):
        return None
    try:
        kwargs["explanation"] = list(kwargs.get("explanation") or [])
        return _AutoPlan(info=info, **kwargs)
    except Exception:  # noqa: BLE001
        return None


def _plan_cache_matches_memory(plan: _AutoPlan, hw: HardwareProfile) -> bool:
    """Drop a cached plan when measured free memory changed noticeably."""
    try:
        if plan.vram_free_gb > 0:
            cur_free = sum(
                float(g.free_vram_gb or 0.0)
                for g in hw.tuning_gpus
                if float(g.free_vram_gb or 0.0) > 0
            )
            if cur_free > 0 and abs(cur_free - plan.vram_free_gb) > 1.0:
                return False
        cur_avail = float(getattr(hw, "available_ram_gb", 0.0) or 0.0)
        if plan.ram_available_gb > 0 and cur_avail > 0:
            if abs(cur_avail - plan.ram_available_gb) > 1.5:
                return False
    except Exception:  # noqa: BLE001
        return True
    return True


def _plan_backend(hw: HardwareProfile, config=None) -> str:
    """Backend the plan must be tuned for (honoring an explicit CPU/GPU choice)."""
    raw = None
    if config is not None:
        try:
            raw = config.get("backend", "auto")
        except Exception:  # noqa: BLE001
            raw = None
    if hasattr(raw, "value"):
        raw = raw.value
    backend = str(raw or "auto").strip().lower()
    if backend in ("cuda", "vulkan", "cpu"):
        return backend
    try:
        return hw.recommended_backend().value
    except Exception:  # noqa: BLE001
        return "auto"


def _build_plan(
    model_path: Path | str,
    hw: HardwareProfile,
    info=None,
    *,
    config=None,
) -> _AutoPlan:
    """Compute (or load from cache) the memory/performance plan for one model.

    Results are cached by (model fingerprint, hardware fingerprint, backend)
    so selecting the same model again is instant and the entry automatically
    invalidates when the model file or hardware changes. A cached plan is also
    ignored when measured free RAM/VRAM moved by more than ~1 GB.
    """
    if info is None:
        try:
            from ai.gguf import inspect_gguf

            info = inspect_gguf(model_path)
        except Exception:  # noqa: BLE001
            info = None

    resolved = Path(model_path)
    backend = _plan_backend(hw, config)

    cached_plan: Optional[_AutoPlan] = None
    try:
        from ai import tune_cache

        cached = tune_cache.get_cached_plan(resolved, hw, backend, schema=_PLAN_SCHEMA)
        if isinstance(cached, dict):
            cached_plan = _plan_from_dict(cached, info)
            if cached_plan is not None and _plan_cache_matches_memory(cached_plan, hw):
                return cached_plan
    except Exception:  # noqa: BLE001
        cached_plan = None

    plan = _compute_plan(resolved, hw, info, backend)
    try:
        from ai import tune_cache

        tune_cache.store_cached_plan(
            resolved, hw, backend, _plan_to_dict(plan), schema=_PLAN_SCHEMA
        )
    except Exception:  # noqa: BLE001
        pass
    return plan


def _compute_plan(
    model_path: Path, hw: HardwareProfile, info, backend: str
) -> _AutoPlan:
    """Build the hardware-aware loading plan from scratch."""
    info_ok = info is not None and bool(getattr(info, "is_valid", False))
    arch = str(getattr(info, "architecture", "") or "").strip().lower() if info is not None else ""
    arch_profile = architecture_profile(arch, info) if arch else {
        "is_moe": False,
        "is_swa": False,
        "is_embedding": False,
        "is_vision": False,
    }
    params_b = estimate_model_params_b(model_path)
    weights_gb = max(0.05, _model_size_gb(model_path, params_b, info))
    # 2% safety margin for metadata / alignment / temporary copies.
    weights_need = weights_gb * 1.02

    # ── Vision projector (mmproj) memory estimate ──────────────────────────
    mmproj_gb = 0.0
    mmproj_path = ""
    if arch_profile.get("is_vision"):
        try:
            from ai.model_library import find_mmproj_candidates

            candidates = find_mmproj_candidates(model_path)
            if candidates:
                mmproj_path = str(candidates[0])
                try:
                    mmproj_gb = candidates[0].stat().st_size / (1024 ** 3) * 1.02
                except OSError:
                    mmproj_gb = 0.0
        except Exception:  # noqa: BLE001
            pass
    weights_need += mmproj_gb

    # ── Draft model (speculative decoding) suggested next to the model ─────
    draft_name = ""
    try:
        from ai.model_library import find_draft_candidates

        drafts = find_draft_candidates(model_path)
        if drafts:
            draft_name = drafts[0].name
    except Exception:  # noqa: BLE001
        pass

    all_gpus = list(getattr(hw, "gpus", None) or [])
    try:
        tuning_gpus = list(hw.tuning_gpus)
    except Exception:  # noqa: BLE001
        tuning_gpus = list(all_gpus)

    backend_enum = None
    try:
        from app.constants import Backend

        backend_enum = Backend(str(backend).lower())
    except Exception:  # noqa: BLE001
        backend_enum = None

    has_gpu = bool(tuning_gpus) and str(backend).lower() != "cpu"
    if not has_gpu:
        tuning_gpus = []

    def _gpu_usable(gpu) -> float:
        try:
            return max(0.0, float(hw.gpu_usable_vram_gb(gpu, backend_enum)))
        except Exception:  # noqa: BLE001
            if gpu.free_vram_gb > 0:
                return max(0.0, gpu.free_vram_gb * 0.92 - 0.6)
            return max(0.0, gpu.vram_gb * 0.88 - 0.6)

    def _gpu_overhead(gpu) -> float:
        try:
            return max(0.0, float(hw.gpu_runtime_overhead_gb(gpu, backend_enum)))
        except Exception:  # noqa: BLE001
            return 0.6 if gpu.vram_gb > 0 else 0.0

    vram_gb = sum(max(0.0, float(g.vram_gb or 0.0)) for g in tuning_gpus) if has_gpu else 0.0
    free_vals = [float(g.free_vram_gb or 0.0) for g in tuning_gpus if float(g.free_vram_gb or 0.0) > 0]
    vram_free = sum(free_vals) if free_vals else 0.0
    usable_vram = sum(_gpu_usable(g) for g in tuning_gpus) if has_gpu else 0.0
    overhead_gb = sum(_gpu_overhead(g) for g in tuning_gpus) if has_gpu else 0.0
    ram_gb = max(0.0, float(getattr(hw, "total_ram_gb", 0.0) or 0.0))
    try:
        usable_ram = max(0.5, float(hw.usable_ram_gb))
    except Exception:  # noqa: BLE001
        usable_ram = max(0.5, ram_gb * 0.68)
    ram_available = float(getattr(hw, "available_ram_gb", 0.0) or 0.0)

    train_ctx = int(getattr(info, "context_length", 0) or 0) if info_ok else 0
    kv_per_token = max(1e-7, _estimate_kv_cache_gb(info, 1, params_b))
    total_layers = int(getattr(info, "block_count", 0) or 0) if info_ok else 0
    if total_layers <= 0:
        total_layers = max(8, int(round(params_b * 4.5)))

    # ── 1. Context target from RAM / VRAM tier, capped by training context ──
    if has_gpu:
        if vram_gb < 4:
            target = 4096
        elif vram_gb < 8:
            target = 4096
        elif vram_gb < 12:
            target = 8192
        elif vram_gb < 24:
            target = 16384
        elif vram_gb < 48:
            target = 32768
        else:
            target = 65536
        combined_usable = usable_vram + usable_ram * 0.85
    else:
        if ram_gb < 6:
            target = 4096
        elif ram_gb < 12:
            target = 4096
        elif ram_gb < 24:
            target = 8192
        elif ram_gb < 48:
            target = 16384
        else:
            target = 32768
        combined_usable = usable_ram

    requested_target = target

    is_embedding = bool(arch_profile.get("is_embedding"))
    embedding_ctx_cap = 2048 if is_embedding else 0
    if embedding_ctx_cap:
        target = min(target, embedding_ctx_cap)

    if train_ctx > 0:
        target = min(target, max(512, train_ctx))
    target = _nice_ctx(target)

    # ── 2. Cap context so weights + f16 KV cache fit in usable memory ──────
    kv_budget = max(0.0, combined_usable - weights_need)
    max_ctx_by_mem = int(kv_budget / kv_per_token) if kv_per_token > 0 else target
    n_ctx = min(target, _nice_ctx(max_ctx_by_mem)) if max_ctx_by_mem >= 512 else 512
    # Memory pressure may shrink the context, but never below what DevRoom needs
    # to send its system prompt + tool schemas (capped by the training context).
    # Below this the server starts fine while every chat request returns HTTP 400.
    min_ctx = 512 if embedding_ctx_cap else MIN_CHAT_CONTEXT
    if train_ctx > 0:
        min_ctx = min(min_ctx, max(512, train_ctx))
    n_ctx = max(n_ctx, min_ctx)
    n_ctx = max(512, min(n_ctx, 131072))
    if embedding_ctx_cap:
        n_ctx = min(n_ctx, embedding_ctx_cap)
    kv_f16 = _estimate_kv_cache_gb(info, n_ctx, params_b)

    # ── 3. GPU offload & KV cache precision ────────────────────────────────
    cache_type = "f16"
    full_offload = False
    if has_gpu:
        if weights_need + kv_f16 <= usable_vram:
            cache_type = "f16"
            n_gpu_layers = 999
            full_offload = True
        elif weights_need + kv_f16 / 2.0 <= usable_vram:
            cache_type = "q8_0"
            n_gpu_layers = 999
            full_offload = True
        else:
            # Prefer q8_0 KV when it frees enough VRAM for more GPU layers.
            cache_type = "q8_0" if kv_f16 >= 0.25 else "f16"
            kv_used = kv_f16 / (2.0 if cache_type == "q8_0" else 1.0)
            budget_weights = max(0.0, usable_vram - kv_used)
            fraction = min(1.0, budget_weights / max(weights_need, 0.01))
            if fraction >= 1.0:
                n_gpu_layers = 999
                full_offload = True
            else:
                n_gpu_layers = max(0, min(total_layers - 1, int(total_layers * fraction)))
                full_offload = False
    else:
        n_gpu_layers = 0
        full_offload = False
        if weights_need + kv_f16 > usable_ram and kv_f16 >= 0.25:
            cache_type = "q8_0"

    kv_used = kv_f16 / (2.0 if cache_type == "q8_0" else 1.0)

    # ── 4. Flash Attention / batching / threads / multi-GPU split ──────────
    if cache_type != "f16" or (has_gpu and n_gpu_layers != 0):
        flash_attn = "on"
    else:
        flash_attn = "auto"

    cores = max(1, int(getattr(hw, "cpu_cores", 1) or 1))
    try:
        n_threads = int(hw.recommended_threads)
    except Exception:  # noqa: BLE001
        n_threads = max(1, cores - 1)
    n_threads = max(1, n_threads)

    if has_gpu:
        comfortable = full_offload and vram_gb >= 12.0
        tight = (not full_offload) and (vram_gb < 8.0 or ram_gb < 8.0)
        n_batch = 1024 if comfortable else 512
        n_ubatch = 256 if tight else 512
    else:
        n_batch = 512
        n_ubatch = 256 if ram_gb < 8.0 else 512

    # Multi-GPU split proportional to each card's usable (free) VRAM.
    tensor_split = ""
    gpu_caps = [_gpu_usable(g) for g in tuning_gpus]
    if len(gpu_caps) > 1 and all(v > 0 for v in gpu_caps):
        cap_total = sum(gpu_caps)
        if cap_total > 0 and (max(gpu_caps) - min(gpu_caps)) >= 0.25:
            tensor_split = ",".join(_fmt_float(round(v / cap_total, 3)) for v in gpu_caps)

    # ── 5. Architecture flags: MoE expert offload & full SWA cache ─────────
    is_moe = bool(arch_profile.get("is_moe")) or (
        info is not None and int(getattr(info, "expert_count", 0) or 0) > 0
    )

    cpu_moe = False
    n_cpu_moe = 0
    moe_cache_mib = 0
    if is_moe and has_gpu and not full_offload:
        gpu_capacity = max(0.0, usable_vram - kv_used)
        frac = min(1.0, gpu_capacity / max(weights_need, 0.01))
        # Dense/shared weights take roughly a quarter of a MoE model; the rest
        # are expert weights that can stay in system RAM via --n-cpu-moe.
        dense_frac = 0.25
        if frac <= dense_frac:
            cpu_moe = True
            n_cpu_moe = 0
        else:
            expert_on_gpu = min(1.0, (frac - dense_frac) / (1.0 - dense_frac))
            n_cpu_moe = int(round(total_layers * (1.0 - expert_on_gpu)))
            n_cpu_moe = max(1, min(total_layers - 1, n_cpu_moe))
        # With expert layers on CPU, all layers can still be offloaded (-ngl 999).
        n_gpu_layers = 999
        full_offload = True
        if usable_vram >= 8.0:
            moe_cache_mib = 512
        elif usable_vram >= 4.0:
            moe_cache_mib = 256

    is_swa = bool(arch_profile.get("is_swa"))
    swa_full = False
    if is_swa and train_ctx >= 32768 and n_ctx >= 8192:
        if has_gpu:
            spare_vram = usable_vram - (weights_need + kv_f16)
            swa_full = bool(full_offload and spare_vram >= max(1.0, kv_f16 * 0.25))
        else:
            swa_full = (weights_need + kv_f16 * 2.0) <= usable_ram

    plan = _AutoPlan(
        info=info,
        architecture=arch,
        params_b=params_b,
        weights_gb=weights_gb,
        has_gpu=has_gpu,
        vram_gb=vram_gb,
        ram_gb=ram_gb,
        usable_vram_gb=usable_vram,
        usable_ram_gb=usable_ram,
        total_layers=total_layers,
        n_ctx=n_ctx,
        kv_per_token_gb=kv_per_token,
        kv_gb=kv_used,
        cache_type=cache_type,
        n_gpu_layers=n_gpu_layers,
        full_offload=full_offload,
        flash_attn=flash_attn,
        n_batch=n_batch,
        n_ubatch=n_ubatch,
        n_threads=n_threads,
        tensor_split=tensor_split,
        is_moe=is_moe,
        cpu_moe=cpu_moe,
        n_cpu_moe=n_cpu_moe,
        moe_cache_mib=moe_cache_mib,
        swa_full=swa_full,
        backend=str(backend or ""),
        overhead_gb=overhead_gb,
        weights_need_gb=weights_need,
        mmproj_gb=mmproj_gb,
        mmproj_path=mmproj_path,
        draft_model=draft_name,
        vram_free_gb=vram_free,
        ram_available_gb=ram_available,
        vram_source="free" if vram_free > 0 else "total",
    )

    plan.explanation = _explain_plan(
        plan,
        hw=hw,
        all_gpus=all_gpus,
        kv_f16=kv_f16,
        requested_target=requested_target,
        train_ctx=train_ctx,
        embedding_ctx_cap=embedding_ctx_cap,
        sliding_window=int(getattr(info, "sliding_window", 0) or 0) if info is not None else 0,
    )
    return plan


def _explain_plan(
    plan: _AutoPlan,
    *,
    hw: HardwareProfile,
    all_gpus: list,
    kv_f16: float,
    requested_target: int,
    train_ctx: int,
    embedding_ctx_cap: int,
    sliding_window: int,
) -> list[str]:
    """Human-readable reasons behind the chosen auto-tune settings."""
    lines: list[str] = []
    backend_label = (plan.backend or "cpu").upper()
    tuning_set = set(id(g) for g in hw.tuning_gpus) if hasattr(hw, "tuning_gpus") else set()
    tuning_gpus = [g for g in all_gpus if not tuning_set or id(g) in tuning_set]
    vendors = {str(getattr(g, "vendor", "")).lower() for g in tuning_gpus}

    if plan.has_gpu:
        if "amd" in vendors:
            lines.append(
                f"AMD GPU target: using the {backend_label} backend "
                "(Vulkan is the primary backend for Radeon cards)."
            )
        elif "nvidia" in vendors:
            lines.append(f"NVIDIA GPU target: using the {backend_label} backend.")
        else:
            lines.append(f"GPU target: using the {backend_label} backend.")
        if plan.vram_free_gb > 0:
            vram_src = (
                f"{plan.vram_free_gb:.2f} GB measured free of {plan.vram_gb:.2f} GB"
            )
        else:
            vram_src = f"{plan.vram_gb:.2f} GB total (free VRAM not reported)"
        weights_bits = f"weights ≈ {plan.weights_gb:.2f} GB"
        if plan.mmproj_gb > 0:
            weights_bits += f" + vision projector ≈ {plan.mmproj_gb:.2f} GB"
        total_est = (
            plan.weights_gb * 1.02 + plan.mmproj_gb + plan.kv_gb + plan.overhead_gb
        )
        lines.append(
            f"Estimated VRAM: {weights_bits} + KV cache ({plan.cache_type}) ≈ "
            f"{plan.kv_gb:.2f} GB + runtime overhead ≈ {plan.overhead_gb:.2f} GB "
            f"= ≈ {total_est:.2f} GB, vs {vram_src}; usable budget "
            f"{plan.usable_vram_gb:.2f} GB."
        )
        if plan.ram_available_gb > 0:
            ram_note = (
                f"{plan.ram_available_gb:.2f} GB measured available of "
                f"{plan.ram_gb:.1f} GB"
            )
        else:
            ram_note = f"{plan.ram_gb:.1f} GB total"
        lines.append(
            f"System RAM: {plan.usable_ram_gb:.2f} GB usable ({ram_note})."
        )
    else:
        if plan.ram_available_gb > 0:
            lines.append(
                f"CPU-only plan: {plan.usable_ram_gb:.2f} GB usable RAM "
                f"({plan.ram_available_gb:.2f} GB measured available), "
                f"{plan.n_threads} threads."
            )
        else:
            lines.append(
                f"CPU-only plan: {plan.usable_ram_gb:.2f} GB usable RAM of "
                f"{plan.ram_gb:.1f} GB, {plan.n_threads} threads."
            )
        if all_gpus:
            lines.append(
                "No usable GPU: detected GPUs are integrated / too weak, or the "
                "backend binary is missing (AMD/Intel cards need the Vulkan "
                "llama-server, NVIDIA needs CUDA or Vulkan)."
            )

    if plan.has_gpu:
        moe_cpu = plan.is_moe and (plan.cpu_moe or plan.n_cpu_moe > 0)
        if moe_cpu:
            if plan.cpu_moe:
                lines.append(
                    "MoE model and VRAM is tight: all expert weights stay in "
                    "system RAM (-cmoe); layers are still offloaded (-ngl 999)."
                )
            else:
                lines.append(
                    f"MoE model does not fully fit in VRAM: expert weights of the "
                    f"first {plan.n_cpu_moe} of {plan.total_layers} layers stay in "
                    f"system RAM (-ncmoe {plan.n_cpu_moe}); dense weights and KV "
                    "cache stay on the GPU."
                )
        elif plan.full_offload:
            lines.append(
                f"All {plan.total_layers} layers fit on the GPU (full offload, "
                "-ngl 999)."
            )
        else:
            leftover = max(0.0, plan.usable_vram_gb - plan.kv_gb)
            lines.append(
                f"{plan.n_gpu_layers} of {plan.total_layers} layers are offloaded "
                f"to the GPU: after reserving the KV cache only ≈ {leftover:.2f} GB "
                f"of VRAM remains for weights ({plan.weights_need_gb:.2f} GB needed "
                "for all layers), so the remaining layers run from system RAM."
            )
        if plan.cache_type == "q8_0":
            lines.append(
                f"KV cache uses q8_0 instead of f16 (f16 would need ≈ {kv_f16:.2f} GB "
                f"and did not leave enough room); q8_0 halves KV memory to ≈ "
                f"{plan.kv_gb:.2f} GB."
            )
        else:
            lines.append(
                f"KV cache stays at f16 (≈ {plan.kv_gb:.2f} GB) because it fits "
                "the memory budget."
            )
    elif plan.cache_type == "q8_0":
        lines.append(
            f"KV cache quantized to q8_0 (≈ {plan.kv_gb:.2f} GB instead of "
            f"≈ {kv_f16:.2f} GB) to fit in usable RAM."
        )

    ctx_note = f"Context {plan.n_ctx:,} tokens"
    if embedding_ctx_cap and plan.n_ctx <= embedding_ctx_cap:
        ctx_note += " (embedding model: a large context is unnecessary)"
    elif train_ctx > 0 and plan.n_ctx >= train_ctx:
        ctx_note += f" (capped at the model's training context {train_ctx:,})"
    elif plan.n_ctx < _nice_ctx(requested_target):
        ctx_note += (
            f" (reduced from {_nice_ctx(requested_target):,} so weights + KV cache "
            "fit in memory)"
        )
    lines.append(ctx_note + ".")

    perf = int(getattr(hw, "cpu_perf_cores", 0) or 0)
    eff = int(getattr(hw, "cpu_eff_cores", 0) or 0)
    if perf > 0 and eff > 0:
        lines.append(
            f"Hybrid CPU ({perf} performance + {eff} efficiency cores): using "
            f"{plan.n_threads} threads on the performance cores only."
        )
    features = [str(f).lower() for f in (getattr(hw, "cpu_features", None) or [])]
    if features:
        best = next((f for f in ("avx512f", "avx2", "avx") if f in features), "")
        if best:
            lines.append(f"CPU instruction set: {best.upper()} detected.")

    if plan.is_moe and plan.moe_cache_mib:
        lines.append(
            f"MoE GPU cache for CPU-resident experts: {plan.moe_cache_mib} MiB."
        )
    if plan.tensor_split:
        lines.append(
            f"Multi-GPU split {plan.tensor_split} is proportional to each GPU's "
            "usable (free) VRAM."
        )

    is_swa_arch = bool(architecture_profile(plan.architecture).get("is_swa"))
    if is_swa_arch:
        if plan.swa_full:
            lines.append(
                "Sliding-window attention model: full SWA cache enabled "
                "(--swa-full) for better long-context quality; memory budget allows it."
            )
        else:
            window = f" ({sliding_window:,} tokens)" if sliding_window else ""
            lines.append(
                "Sliding-window attention model: KV estimate accounts for the "
                f"local attention window{window}; full SWA cache stays off to save memory."
            )

    if plan.mmproj_path:
        lines.append(
            f"Vision projector found next to the model "
            f"({Path(plan.mmproj_path).name}) ≈ {plan.mmproj_gb:.2f} GB accounted "
            "in the memory estimate."
        )
    if plan.draft_model:
        lines.append(
            f"Draft model found next to the model ({plan.draft_model}): speculative "
            "decoding is suggested automatically."
        )

    excluded = [g for g in all_gpus if tuning_set and id(g) not in tuning_set]
    if excluded and plan.has_gpu:
        lines.append(
            "Excluded GPU(s): "
            + ", ".join(str(getattr(g, "name", "GPU")) for g in excluded)
            + " (integrated, too weak, or backend binary not installed)."
        )
    return lines


def _params_from_plan(plan: _AutoPlan) -> LlamaParams:
    """Build a LlamaParams containing every hardware-tuned field."""
    return LlamaParams(
        n_ctx=plan.n_ctx,
        n_gpu_layers=plan.n_gpu_layers,
        n_threads=plan.n_threads,
        n_threads_batch=0,
        n_batch=plan.n_batch,
        n_ubatch=plan.n_ubatch,
        flash_attn=plan.flash_attn,
        cache_type_k=plan.cache_type,
        cache_type_v=plan.cache_type,
        tensor_split=plan.tensor_split,
        cpu_moe=plan.cpu_moe,
        n_cpu_moe=plan.n_cpu_moe,
        moe_cache_mib=plan.moe_cache_mib,
        swa_full=plan.swa_full,
    )


_PRESET_SKIP_FIELDS = frozenset({"api_key"})


def preset_params_from_params(params: "LlamaParams") -> dict[str, Any]:
    """JSON-safe snapshot of every load setting for a per-model preset."""
    data: dict[str, Any] = {}
    for f in fields(LlamaParams):
        if f.name in _PRESET_SKIP_FIELDS:
            continue
        value = getattr(params, f.name, None)
        if isinstance(value, (bool, int, float, str)) or value is None:
            data[f.name] = value
    return data


def apply_model_preset(
    params: "LlamaParams",
    model_path: Path | str | None,
    *,
    skip: set[str] | None = None,
) -> bool:
    """Overlay a saved per-model settings preset onto ``params``.

    Returns True when a preset existed and at least one field was applied.
    Fields in ``skip`` (per-model pins/locks) are left untouched.
    Secret fields (``api_key``) are never stored in or loaded from presets.
    """
    skipped = set(skip or ())
    if model_path is None:
        return False
    try:
        from ai import tune_cache

        saved = tune_cache.get_model_preset(model_path)
    except Exception:  # noqa: BLE001
        saved = {}
    if not isinstance(saved, dict) or not saved:
        return False
    applied = False
    for name, value in saved.items():
        if name in _PRESET_SKIP_FIELDS or name in skipped or not hasattr(params, name):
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
        applied = True
    return applied


def resolve_pinned_fields(config, model_path: Path | str | None) -> tuple[set[str], dict[str, Any]]:
    """Return (pinned field names, explicit per-model pinned values).

    * Global pins come from ``auto_pinned_fields`` in config (fields are kept
      at their manual config value).
    * Per-model pins live in the tune cache and carry the exact value that was
      locked for that model.
    """
    names: set[str] = set()
    values: dict[str, Any] = {}
    if config is not None:
        try:
            raw = config.get("auto_pinned_fields", None)
        except Exception:  # noqa: BLE001
            raw = None
        if isinstance(raw, (list, tuple, set)):
            names |= {str(n) for n in raw if n}
        elif isinstance(raw, dict):
            names |= {str(n) for n in raw.keys() if n}
    if model_path is not None:
        try:
            from ai import tune_cache

            overrides = tune_cache.get_model_overrides(model_path)
        except Exception:  # noqa: BLE001
            overrides = {}
        if isinstance(overrides, dict):
            for key, value in overrides.items():
                names.add(str(key))
                values[str(key)] = value
    return names, values


def learned_auto_params(model_path: Path | str, hw: HardwareProfile) -> dict[str, Any]:
    """Last successful auto-tune fields for this model/hardware (if any)."""
    try:
        from ai import tune_cache

        entry = tune_cache.get_successful_tune(model_path, hw)
    except Exception:  # noqa: BLE001
        entry = None
    if not isinstance(entry, dict):
        return {}
    raw = entry.get("params")
    if not isinstance(raw, dict):
        return {}
    learned = {
        name: raw[name]
        for name in AUTO_HARDWARE_FIELDS + LEARNED_EXTRA_FIELDS
        if name in raw and raw[name] is not None
    }
    # Older versions could save a "successful" load with a tiny context (e.g.
    # 512) that cannot even hold DevRoom's system prompt. Ignore it so the fresh
    # plan's safe context is used instead.
    saved_ctx = learned.get("n_ctx")
    if isinstance(saved_ctx, (int, float)) and 0 < saved_ctx < MIN_CHAT_CONTEXT:
        learned.pop("n_ctx", None)
    return learned


def apply_learned_params(
    params: LlamaParams,
    model_path: Path | str,
    hw: HardwareProfile,
    *,
    skip: set[str] | None = None,
) -> bool:
    """Overlay the last successful load settings onto ``params``.

    Returns True when a saved successful configuration was applied. Fields in
    ``skip`` (pinned/locked fields) are left untouched.
    """
    saved = learned_auto_params(model_path, hw)
    if not saved:
        return False
    skip = skip or set()
    applied = False
    for name, value in saved.items():
        if name in skip or not hasattr(params, name):
            continue
        try:
            default = getattr(params, name)
            if isinstance(default, bool):
                value = bool(value)
            elif isinstance(default, int):
                value = int(value)
            elif isinstance(default, float):
                value = float(value)
            else:
                value = "" if value is None else str(value)
        except (TypeError, ValueError):
            continue
        if name == "n_ctx" and isinstance(value, int) and value < MIN_CHAT_CONTEXT:
            continue
        setattr(params, name, value)
        applied = True
    return applied


@dataclass
class AutoTuneDetails:
    """Auto-tune result plus the reasons behind it (for the UI)."""

    params: LlamaParams
    explanation: list[str]
    summary: str
    source: str = "auto"   # "auto" | "learned"
    backend: str = ""


def auto_tune_details(
    model_path: Path | str,
    hw: HardwareProfile,
    info=None,
    *,
    config=None,
) -> AutoTuneDetails:
    """Hardware-tuned params + explanation + whether learned settings were used."""
    plan = _build_plan(model_path, hw, info, config=config)
    params = _params_from_plan(plan)
    learned = apply_learned_params(params, model_path, hw)
    lines = list(plan.explanation or [])
    if learned:
        lines.insert(
            0,
            "Using the last successful load settings saved for this model and "
            "hardware (learned settings take priority over the fresh estimate).",
        )
    try:
        summary = summarize_auto_tune(params, hw)
    except Exception:  # noqa: BLE001
        summary = ""
    return AutoTuneDetails(
        params=params,
        explanation=lines,
        summary=summary,
        source="learned" if learned else "auto",
        backend=plan.backend,
    )


def explain_auto_tune(
    model_path: Path | str, hw: HardwareProfile, info=None, *, config=None
) -> list[str]:
    """Return the human-readable reasons for the chosen auto settings."""
    try:
        return list(_build_plan(model_path, hw, info, config=config).explanation or [])
    except Exception:  # noqa: BLE001
        return []


def optimize(model_path: Path | str, hw: HardwareProfile, *, config=None) -> LlamaParams:
    """
    Compute safe default inference parameters for the current hardware/model.
    Uses GGUF metadata (training context, layers, KV geometry) when available.
    """
    plan = _build_plan(model_path, hw, config=config)
    return LlamaParams(
        n_ctx=plan.n_ctx,
        n_gpu_layers=plan.n_gpu_layers,
        n_threads=plan.n_threads,
        n_batch=plan.n_batch,
        n_ubatch=plan.n_ubatch,
    )


def hardware_tuned_params(
    model_path: Path | str,
    hw: HardwareProfile,
    info=None,
    *,
    use_learned: bool = True,
    config=None,
) -> LlamaParams:
    """Return the complete hardware-aware tuning profile for a model.

    Applies the last successful load settings for this model/hardware on top
    of the computed plan so a fallback that worked once is reused directly.
    """
    params = _params_from_plan(_build_plan(model_path, hw, info, config=config))
    if use_learned:
        apply_learned_params(params, model_path, hw)
    return params


def auto_tune(
    model_path: Path | str,
    hw: HardwareProfile,
    info=None,
    *,
    include_architecture: bool = True,
    config=None,
) -> LlamaParams:
    """
    Pick the best load settings for one model on the user's hardware.

    Combines the hardware-aware memory plan (context, GPU layers, KV cache
    precision, Flash Attention, batching, MoE CPU offload, multi-GPU split)
    with architecture-specific recommendations (reasoning format, embedding
    mode, vision projector, model-recommended sampling).
    """
    plan = _build_plan(model_path, hw, info, config=config)
    params = _params_from_plan(plan)
    apply_learned_params(params, model_path, hw)
    if not include_architecture or not plan.architecture or plan.architecture == "unknown":
        return params

    try:
        overrides = suggested_architecture_params(
            plan.architecture,
            plan.info,
            hw,
            model_path,
            plan=plan,
            config=config,
        )
    except Exception:  # noqa: BLE001
        overrides = {}
    for name, value in overrides.items():
        if name in AUTO_HARDWARE_FIELDS:
            continue
        if hasattr(params, name):
            setattr(params, name, value)
    return params


def summarize_auto_tune(params: LlamaParams, hw: HardwareProfile) -> str:
    """Human-readable one-line description of the auto-tuned settings."""
    tuning = list(getattr(hw, "tuning_gpus", None) or [])
    primary = tuning[0] if tuning else None
    if primary is not None:
        if primary.free_vram_gb > 0:
            vram_txt = f"{primary.vram_gb:.1f} GB VRAM, {primary.free_vram_gb:.1f} GB free"
        else:
            vram_txt = f"{primary.vram_gb:.1f} GB VRAM"
        target = f"{primary.name} ({vram_txt}"
        if len(tuning) > 1:
            target += f", {len(tuning)} GPUs"
        target += ")"
    else:
        target = f"CPU / {hw.total_ram_gb:.1f} GB RAM"

    parts = [
        f"context {params.n_ctx:,}",
        "GPU layers all" if params.n_gpu_layers >= 999 else f"GPU layers {params.n_gpu_layers}",
        f"threads {params.n_threads}",
        f"KV {params.cache_type_k}",
        f"batch {params.n_batch}/{params.n_ubatch}",
    ]
    if params.flash_attn == "on":
        parts.append("flash-attn on")
    if params.n_cpu_moe:
        parts.append(f"CPU expert layers {params.n_cpu_moe}")
    elif params.cpu_moe:
        parts.append("MoE experts on CPU")
    if params.tensor_split:
        parts.append(f"split {params.tensor_split}")
    if params.swa_full:
        parts.append("SWA full cache")
    return f"Auto-tuned for {target}: " + ", ".join(parts)


def _params_signature(params: LlamaParams) -> tuple:
    """Hashable snapshot of the fields that affect server memory usage."""
    watch = (
        "n_ctx", "n_gpu_layers", "n_threads", "n_batch", "n_ubatch",
        "flash_attn", "cache_type_k", "cache_type_v", "kv_offload",
        "cpu_moe", "n_cpu_moe", "moe_cache_mib", "swa_full", "tensor_split",
    )
    return tuple(getattr(params, name) for name in watch)


def build_fallback_attempts(
    params: LlamaParams,
    model_path: Path | str,
    hw: Optional[HardwareProfile] = None,
    backend=None,
):
    """Build progressively more conservative settings after a failed load.

    Returns a list of ``(LlamaParams, backend_or_None)`` pairs (not including
    the original attempt). The sequence lowers memory usage step by step:

    1. half the context + smaller physical batch (-ub)
    2. quantized q8_0 KV cache + Flash Attention on
    3. fewer GPU layers (half offloaded, or half of all layers)
    4. CPU-only layer offload (``-ngl 0``, KV cache kept in RAM)
    5. the CPU llama-server binary as the last resort
    """
    from copy import deepcopy

    try:
        from app.constants import Backend
    except Exception:  # noqa: BLE001
        Backend = None  # type: ignore[assignment]

    attempts: list[tuple[LlamaParams, Any]] = []
    seen: set[tuple] = {_params_signature(params)}

    def add(candidate: LlamaParams, candidate_backend=None) -> None:
        sig = (candidate_backend.value if hasattr(candidate_backend, "value") else candidate_backend, _params_signature(candidate))
        if sig in seen:
            return
        seen.add(sig)
        attempts.append((candidate, candidate_backend))

    total_layers = 0
    train_ctx = 0
    try:
        from ai.gguf import inspect_gguf

        info = inspect_gguf(model_path)
        if info is not None and getattr(info, "is_valid", False):
            total_layers = int(getattr(info, "block_count", 0) or 0)
            train_ctx = max(0, int(getattr(info, "context_length", 0) or 0))
    except Exception:  # noqa: BLE001
        total_layers = 0
        train_ctx = 0
    original_ctx = int(getattr(params, "n_ctx", 0) or 0)

    # 1. Half the context, smaller physical batch. Never below the minimum
    # DevRoom needs to fit its system prompt + tool schemas.
    p1 = deepcopy(params)
    if p1.n_ctx and p1.n_ctx > MIN_CHAT_CONTEXT:
        halved = max(MIN_CHAT_CONTEXT, p1.n_ctx // 2)
        p1.n_ctx = (halved // 512) * 512 or MIN_CHAT_CONTEXT
    elif not p1.n_ctx:
        p1.n_ctx = MIN_CHAT_CONTEXT
    # A pre-resolved load plan may already have enabled YaRN for the original
    # custom context (UI / from_config paths).  When the fallback lowers the
    # context, bring the automatic YaRN scale down with it (or clear it once
    # the lowered context fits natively) so the fallback does not keep a stale
    # scale for the larger context.
    if (
        train_ctx > 0
        and original_ctx > train_ctx
        and str(getattr(p1, "rope_scaling", "") or "").strip().lower() == "yarn"
        and bool(getattr(p1, "auto_yarn_context", True))
    ):
        if p1.n_ctx > train_ctx:
            p1.rope_scale = yarn_scale_for_context(p1.n_ctx, train_ctx)
        else:
            p1.rope_scaling = ""
            p1.rope_scale = 0.0
    if p1.n_ubatch and p1.n_ubatch > 256:
        p1.n_ubatch = 256
    if p1.n_batch and p1.n_batch > 512:
        p1.n_batch = 512
    add(p1)

    # 2. q8_0 KV cache + Flash Attention.
    p2 = deepcopy(p1)
    if str(p2.cache_type_k or "f16").lower() in ("f16", "f32", "bf16"):
        p2.cache_type_k = "q8_0"
    if str(p2.cache_type_v or "f16").lower() in ("f16", "f32", "bf16"):
        p2.cache_type_v = "q8_0"
    p2.flash_attn = "on"
    add(p2)

    # 3. Fewer GPU layers (roughly half).
    p3 = deepcopy(p2)
    if p3.n_gpu_layers is None or p3.n_gpu_layers < 0 or p3.n_gpu_layers >= 999:
        p3.n_gpu_layers = max(0, total_layers // 2) if total_layers > 1 else 0
    elif p3.n_gpu_layers > 0:
        p3.n_gpu_layers = max(0, p3.n_gpu_layers // 2)
    add(p3)

    # 4. No GPU layer offload; KV cache stays in system RAM; tiny ubatch.
    p4 = deepcopy(p3)
    p4.n_gpu_layers = 0
    p4.kv_offload = False
    if p4.n_ubatch and p4.n_ubatch > 128:
        p4.n_ubatch = 128
    add(p4)

    # 5. CPU backend binary as the last resort.
    if Backend is not None and backend != Backend.CPU:
        add(deepcopy(p4), Backend.CPU)

    return attempts


def is_model_feasible(model_path: Path | str, hw: HardwareProfile) -> tuple[bool, str]:
    """
    Return (ok, reason). Rejects clearly-impossible combos to avoid crashes.
    """
    params_b = estimate_model_params_b(model_path)

    # Absolute minimums
    if params_b >= 12 and hw.total_ram_gb < 3.0:
        return False, (
            f"This model needs about {params_b:.0f}B parameters and your system has "
            f"only {hw.total_ram_gb:.1f}GB RAM. Please choose a smaller model."
        )
    if params_b >= 7 and hw.total_ram_gb < 2.0:
        return False, (
            f"This model needs about {params_b:.0f}B parameters and your system has "
            f"only {hw.total_ram_gb:.1f}GB RAM. Please choose a smaller model."
        )
    return True, ""


# ── Architecture profiles ────────────────────────────────────────────────
_VISION_ARCHES = {
    "clip", "llava", "llava16", "llava_next", "bakllava", "mllama", "llama3vl",
    "llama4", "qwen2vl", "qwen25vl", "qwen2_vl", "qwen3vl", "qwen3vlmoe",
    "qwen35vl", "pixtral", "minicpmv", "internvl", "smolvlm", "lfm2vl",
    "gemma3", "gemma3n", "gemma4", "mistral3", "deepseek2vl", "hunyuan-vl",
    "glm4v", "glm4v_moe", "nanovlm", "kimi-vl", "seed1_6", "step3",
}
_REASONING_ARCHES = {
    "qwen3", "qwen3moe", "qwen3next", "qwen35", "qwen35moe", "qwen3vl",
    "qwen3vlmoe", "deepseek2", "deepseek3", "deepseek-r1", "glm4", "glm4moe",
    "glm4v", "glm4v_moe", "magistral", "gpt-oss", "exaone4", "seed_oss",
    "hunyuan-moe", "kimi-k2", "minimax", "minimax-m2", "phi4-reasoning",
}
_EMBEDDING_ARCHES = {
    "bert", "nomic-bert", "nomic-bert-moe", "jina-bert-v2", "jina-bert-v3",
    "bge", "mxbai-embed", "e5", "qwen3embedding", "qwen3-embedding",
    "llama-embed", "modernbert", "embeddinggemma", "gemma-embedding",
}
_MOE_ARCHES = {
    "deepseek2", "deepseek3", "qwen2moe", "qwen3moe", "qwen3next", "qwen35moe",
    "qwen3vlmoe", "mixtral", "gpt-oss", "hunyuan-moe", "exaone-moe", "glm4moe",
    "olmoe", "phimoe", "granite", "granitemoe", "dbrx", "jamba", "lfm2moe",
    "minimax", "minimax-m2", "kimi-k2", "glm4v_moe", "llama4",
}
_SWA_ARCHES = {"gemma2", "gemma3", "gemma3n", "gemma4", "phi3", "phi4", "gpt-oss", "qwen3next"}
_FAMILY_LABELS = {
    "llama": "Llama", "llama4": "Llama 4", "llama3vl": "Llama 3 Vision",
    "qwen2": "Qwen2 / Qwen2.5", "qwen2moe": "Qwen2 MoE", "qwen3": "Qwen3",
    "qwen3moe": "Qwen3 MoE", "qwen3next": "Qwen3 Next", "qwen35": "Qwen3.5",
    "qwen35moe": "Qwen3.5 MoE", "qwen2vl": "Qwen2-VL", "qwen25vl": "Qwen2.5-VL",
    "qwen3vl": "Qwen3-VL", "qwen3vlmoe": "Qwen3-VL MoE",
    "gemma": "Gemma", "gemma2": "Gemma 2", "gemma3": "Gemma 3",
    "gemma3n": "Gemma 3n", "gemma4": "Gemma 4", "phi2": "Phi-2", "phi3": "Phi-3",
    "phi4": "Phi-4", "phimoe": "Phi-MoE", "mistral": "Mistral", "mixtral": "Mixtral",
    "deepseek2": "DeepSeek V2/V3", "deepseek3": "DeepSeek V3", "glm4": "GLM-4",
    "glm4moe": "GLM-4 MoE", "glm4v": "GLM-4V (vision)", "gpt-oss": "GPT-OSS",
    "mamba": "Mamba", "rwkv7": "RWKV-7", "bert": "BERT (embedding)",
    "nomic-bert": "Nomic BERT (embedding)", "jina-bert-v2": "Jina BERT (embedding)",
    "granite": "Granite", "granitemoe": "Granite MoE", "hunyuan-moe": "Hunyuan MoE",
    "exaone-moe": "EXAONE MoE", "qwen3embedding": "Qwen3 Embedding",
    "llava": "LLaVA (vision)", "mllama": "Llama Vision", "pixtral": "Pixtral (vision)",
    "smolvlm": "SmolVLM (vision)", "jamba": "Jamba", "command-r": "Command-R",
    "cohere2": "Command-R", "falcon": "Falcon", "falcon2": "Falcon 2",
    "minicpm": "MiniCPM", "starcoder2": "StarCoder2", "codegeex4": "CodeGeeX4",
    "kimi-k2": "Kimi K2", "minimax": "MiniMax", "minimax-m2": "MiniMax M2",
}


def architecture_profile(arch: str, info=None) -> dict[str, Any]:
    """Return a human-friendly architecture profile with capability flags and notes."""
    key = (arch or "unknown").strip().lower()
    expert_count = int(getattr(info, "expert_count", 0) or 0) if info is not None else 0
    is_moe = key in _MOE_ARCHES or expert_count > 0
    is_vision = key in _VISION_ARCHES
    is_reasoning = key in _REASONING_ARCHES
    is_embedding = key in _EMBEDDING_ARCHES
    is_swa = key in _SWA_ARCHES
    family = _FAMILY_LABELS.get(key, key.replace("_", " ").title() if key != "unknown" else "Unknown")

    notes: list[str] = []
    if is_moe:
        notes.append(
            "Mixture-of-Experts model: use CPU MoE offload (-cmoe / -ncmoe) and optionally "
            "--moe-cache-mib when VRAM is tight; -ot can pin expert tensors to CPU."
        )
    if is_vision:
        notes.append(
            "Multimodal architecture: select the matching mmproj projector file "
            "(the architecture preset auto-detects a sibling mmproj-*.gguf)."
        )
    if is_embedding:
        notes.append("Embedding architecture: enable 'Embeddings-only mode' (and optionally pooling).")
    if is_reasoning:
        notes.append(
            "Thinking/reasoning-capable architecture: reasoning format 'auto' (or 'deepseek' for "
            "DeepSeek) is usually preferred; set reasoning off to disable thinking."
        )
    if is_swa:
        notes.append(
            "Sliding-window attention architecture: --swa-full uses a full-size SWA cache, "
            "which helps quality for very long contexts at the cost of extra memory."
        )
    if key in ("mamba", "rwkv7", "jamba"):
        notes.append("Hybrid/SSM architecture: llama.cpp handles state management automatically; keep defaults.")
    if key == "gpt-oss":
        notes.append("GPT-OSS uses MXFP4 weights and MoE: partial GPU offload with CPU expert layers is often best.")
    if key.startswith("gemma"):
        notes.append(
            "Gemma family: uses sliding-window + global attention layers and a large native context; "
            "the 'gemma' built-in chat template is selected automatically unless overridden."
        )
    if key.startswith("deepseek"):
        notes.append(
            "DeepSeek family: MLA/MoE architecture; keep KV cache types at f16 or q8_0 and "
            "use reasoning format 'deepseek' so thoughts land in reasoning_content."
        )
    if key.startswith("qwen3") or key in ("qwen35", "qwen35moe"):
        notes.append(
            "Qwen3.x hybrid thinking model: toggle thinking via reasoning (on/off/auto) or "
            "chat-template-kwargs (e.g. {\"enable_thinking\": false})."
        )
    if key.startswith("qwen2") and not key.startswith("qwen2vl") and key != "qwen2moe":
        notes.append(
            "Qwen2/Qwen2.5: standard GQA architecture; defaults are optimal. "
            "Qwen2.5 models support very long contexts via YaRN (--rope-scaling yarn)."
        )
    if key.startswith("llama") and key not in ("llama4", "llama3vl"):
        notes.append(
            "Llama family: standard GQA; use YaRN/RoPE scaling only when extending beyond the "
            "model's trained context length."
        )
    if key.startswith("phi"):
        notes.append(
            "Phi family: Phi-3/Phi-4 use sliding-window attention for long contexts; "
            "the tokenizer/template is read from the GGUF automatically."
        )
    if key.startswith("mistral") or key.startswith("mixtral"):
        notes.append(
            "Mistral family: standard GQA or MoE; llama.cpp applies the built-in mistral chat "
            "template automatically."
        )
    if key in ("bert", "nomic-bert", "modernbert", "jina-bert-v2", "jina-bert-v3", "bge", "e5"):
        notes.append("BERT-style encoder: only useful with --embedding / --rerank endpoints.")

    features: list[str] = []
    if key.startswith("qwen"): features.append("Qwen")
    if key.startswith("gemma"): features.append("Gemma")
    if key.startswith("llama"): features.append("Llama")
    if key.startswith("deepseek"): features.append("DeepSeek")
    if key.startswith("phi"): features.append("Phi")
    if key.startswith("mistral") or key.startswith("mixtral"): features.append("Mistral")
    if "moe" in key or is_moe: features.append("MoE")
    if is_vision: features.append("Vision")
    if is_reasoning: features.append("Reasoning")
    if is_embedding: features.append("Embedding")
    if is_swa: features.append("SWA")
    return {
        "architecture": key,
        "family": family,
        "features": features,
        "is_moe": is_moe,
        "is_vision": is_vision,
        "is_reasoning": is_reasoning,
        "is_embedding": is_embedding,
        "is_swa": is_swa,
        "notes": notes,
    }


def _size_of(info=None, model_path=None) -> float:
    candidates = []
    if model_path is not None:
        candidates.append(model_path)
    if info is not None:
        p = getattr(info, "path", None)
        if p is not None:
            candidates.append(p)
    for p in candidates:
        try:
            return Path(p).stat().st_size / (1024 ** 3)
        except OSError:
            continue
    return 0.0


def suggested_architecture_params(
    arch: str,
    info=None,
    hw: Optional[HardwareProfile] = None,
    model_path: Path | str | None = None,
    *,
    plan: Optional[_AutoPlan] = None,
    config=None,
) -> dict[str, Any]:
    """Return safe recommended LlamaParams overrides for a detected architecture."""
    profile = architecture_profile(arch, info)
    key = (arch or "").strip().lower()
    out: dict[str, Any] = {}

    if profile["is_embedding"]:
        out["embedding"] = True

    if profile["is_reasoning"]:
        out["reasoning"] = "auto"
        if key.startswith("deepseek"):
            out["reasoning_format"] = "deepseek"
        elif key in ("gpt-oss", "qwen3", "qwen3moe", "qwen3next", "qwen35", "qwen35moe",
                     "qwen3vl", "qwen3vlmoe", "glm4", "glm4moe", "glm4v"):
            out["reasoning_format"] = "auto"

    if profile["is_moe"] and hw is not None and hw.gpus:
        moe_plan = plan
        if moe_plan is None and model_path is not None:
            try:
                moe_plan = _build_plan(model_path, hw, info, config=config)
            except Exception:  # noqa: BLE001
                moe_plan = None
        if moe_plan is not None:
            out["cpu_moe"] = bool(moe_plan.cpu_moe)
            out["n_cpu_moe"] = int(moe_plan.n_cpu_moe)
            out["moe_cache_mib"] = int(moe_plan.moe_cache_mib)
        else:
            size_gb = _size_of(info, model_path)
            total_vram = hw.total_vram_gb
            if size_gb > total_vram * 0.8:
                # Model does not fit fully in VRAM: keep expert weights of the first
                # layers on CPU so the dense layers + KV cache still fit on GPU.
                block_count = int(getattr(info, "block_count", 0) or 0)
                out["n_cpu_moe"] = max(1, int(block_count * 0.6)) if block_count else 10
                out["cpu_moe"] = False
                if total_vram >= 6.0:
                    out["moe_cache_mib"] = 512
            else:
                out["cpu_moe"] = False
                out["n_cpu_moe"] = 0
                out["moe_cache_mib"] = 0

    if profile["is_swa"]:
        # For long contexts on SWA models, the full-size SWA cache avoids quality loss.
        train_ctx = int(getattr(info, "context_length", 0) or 0) if info is not None else 0
        if plan is not None:
            if plan.swa_full:
                out["swa_full"] = True
        elif train_ctx >= 32768:
            if hw is None or (not hw.gpus and hw.total_ram_gb >= 24.0) or (
                hw.gpus and hw.total_vram_gb >= 12.0
            ):
                out["swa_full"] = True

    if profile["is_vision"] and model_path is not None:
        # Attach a matching multimodal projector that lives next to the model.
        try:
            from ai.model_library import find_mmproj_candidates

            candidates = find_mmproj_candidates(model_path)
            if candidates:
                out["mmproj"] = str(candidates[0])
                out["mmproj_offload"] = True
        except Exception:  # noqa: BLE001
            pass

    if model_path is not None:
        # Suggest speculative decoding when a draft model sits next to the model.
        try:
            from ai.model_library import find_draft_candidates

            drafts = find_draft_candidates(model_path)
            if drafts:
                out["spec_draft_model"] = str(drafts[0])
                out["spec_type"] = "draft-simple"
        except Exception:  # noqa: BLE001
            pass

    # Model-author recommended sampling defaults embedded in the GGUF metadata.
    if info is not None:
        try:
            temp = float(getattr(info, "sampling_temp", 0.0) or 0.0)
            top_k = int(getattr(info, "sampling_top_k", 0) or 0)
            top_p = float(getattr(info, "sampling_top_p", 0.0) or 0.0)
            if 0.0 < temp <= 5.0:
                out["temperature"] = round(temp, 3)
            if top_k > 0:
                out["top_k"] = top_k
            if 0.0 < top_p <= 1.0:
                out["top_p"] = round(top_p, 3)
        except Exception:  # noqa: BLE001
            pass

    return out
