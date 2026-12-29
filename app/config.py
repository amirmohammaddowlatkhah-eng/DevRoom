"""
Configuration manager for DevRoom.
Loads/saves user settings to %APPDATA%/DevRoom/config.json
Provides typed access to settings.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Optional

from app.constants import (
    CONFIG_FILE,
    USER_DATA_ROOT,
    AIEditorMode,
    ToolMode,
    Backend,
    DEFAULT_CONTEXT_SIZE,
    DEFAULT_GPU_LAYERS,
    DEFAULT_THREADS,
)

logger = logging.getLogger(__name__)


# Default configuration. Any missing key in user config falls back to here.
DEFAULTS: dict[str, Any] = {
    "version": 1,
    # AI
    "ai_editor_mode": AIEditorMode.CHAT.value,
    "tool_mode": ToolMode.AUTO.value,
    "backend": Backend.AUTO.value,
    "active_model": None,          # path/filename inside the models library
    "embedding_model": None,       # filename inside the models library
    # Models library (None => default %APPDATA%/DevRoom/models)
    "models_dir": None,
    "last_model_browse_dir": None,
    # Optimizer (None means auto)
    "n_ctx": None,
    "n_gpu_layers": None,
    "n_threads": None,
    "n_batch": 512,
    "n_ubatch": 512,
    "auto_optimize": True,
    "auto_arch_preset": True,
    "auto_pinned_fields": [],       # field names locked against auto-optimize (global, no model selected)
    # Last resolved runtime context/RoPE values written by the Load Settings UI
    # so token meter/compaction keep the real effective size when n_ctx is auto.
    "effective_context_size": None,
    "effective_rope_scaling": "",
    "effective_rope_scale": 0.0,
    # ── Model loading: core ──────────────────────────────────────────────
    "n_threads_batch": 0,
    "n_parallel": -1,
    "n_predict": -1,
    "n_keep": 0,
    "flash_attn": "auto",
    "load_mode": "auto",
    "fit": "on",
    "fit_target": "",
    "fit_ctx": 0,
    "lazy_mode": "auto",
    "port": 0,
    "host": "127.0.0.1",
    "escape": True,
    "perf": False,
    "special": False,
    "spm_infill": False,
    # ── Model loading: CPU affinity & scheduling ─────────────────────────
    "cpu_mask": "",
    "cpu_range": "",
    "cpu_strict": "",
    "prio": 0,
    "poll": -1,
    "cpu_mask_batch": "",
    "cpu_range_batch": "",
    "cpu_strict_batch": "",
    "prio_batch": 0,
    "poll_batch": -1,
    # ── Model loading: offload / memory ──────────────────────────────────
    "split_mode": "layer",
    "tensor_split": "",
    "main_gpu": 0,
    "device": "",
    "rpc": "",
    "cpu_moe": False,
    "n_cpu_moe": 0,
    "moe_cache_mib": 0,
    "moe_cache_cpu_share": 0.0,
    "n_cpu_ffn": 0,
    "kv_offload": True,
    "cache_type_k": "f16",
    "cache_type_v": "f16",
    "swa_full": False,
    "repack": True,
    "op_offload": True,
    "no_host": False,
    "numa": "",
    "check_tensors": False,
    # ── Model loading: context / RoPE / YaRN ─────────────────────────────
    "rope_scaling": "",
    "auto_yarn_context": True,
    "rope_scale": 0.0,
    "rope_freq_base": 0.0,
    "rope_freq_scale": 0.0,
    "yarn_orig_ctx": 0,
    "yarn_ext_factor": -1.0,
    "yarn_attn_factor": -1.0,
    "yarn_beta_slow": -1.0,
    "yarn_beta_fast": -1.0,
    "context_shift": False,
    "cache_prompt": True,
    "cache_reuse": 0,
    "lookup_cache_static": "",
    "lookup_cache_dynamic": "",
    # ── Model loading: KV cache / slots / batching behaviour ─────────────
    "kv_unified": "auto",
    "kv_unified_per_slot": 0,
    "ctx_checkpoints": 0,
    "checkpoint_min_step": -1,
    "cache_ram": -2,
    "cache_idle_slots": True,
    "cont_batching": True,
    "warmup": True,
    "slots_endpoint": True,
    "metrics": False,
    "props": False,
    "slot_prompt_similarity": -1.0,
    "slot_save_path": "",
    "sleep_idle_seconds": -1,
    "sse_ping_interval": -2,
    "timeout": 3600,
    "threads_http": -1,
    "reuse_port": False,
    "tags": "",
    # ── Model loading: server security / CORS / static content / Web UI ──
    "api_key": "",
    "api_key_file": "",
    "ssl_key_file": "",
    "ssl_cert_file": "",
    "path": "",
    "api_prefix": "",
    "cors_origins": "",
    "cors_methods": "",
    "cors_headers": "",
    "cors_credentials": True,
    "webui": True,
    "ui_config": "",
    "ui_config_file": "",
    "log_prompts_dir": "",
    "media_path": "",
    "media_allow_private_urls": False,
    # ── Model loading: template / reasoning / multimodal / extras ────────
    "jinja": True,
    "reasoning": "auto",
    "reasoning_format": "auto",
    "reasoning_effort": "",
    "reasoning_budget": -1,
    "reasoning_budget_message": "",
    "reasoning_preserve": True,
    "chat_template": "",
    "chat_template_file": "",
    "chat_template_kwargs": "",
    "skip_chat_parsing": False,
    "prefill_assistant": True,
    "embedding": False,
    "rerank": False,
    "pooling": "",
    "embd_normalize": -99,
    "mmproj": "",
    "mmproj_url": "",
    "mmproj_auto": True,
    "mmproj_offload": True,
    "mmproj_device": "",
    "image_min_tokens": 0,
    "image_max_tokens": 0,
    "mtmd_batch_max_tokens": 0,
    "video_fps": 0.0,
    "video_timestamp_interval": 0,
    "video_ffmpeg_dir": "",
    "tts_lang": "",
    "tts_voice": "",
    "reverse_prompt": "",
    "grammar": "",
    "grammar_file": "",
    "json_schema": "",
    "json_schema_file": "",
    "lora": "",
    "lora_scaled": "",
    "lora_init_without_apply": False,
    "control_vector": "",
    "control_vector_scaled": "",
    "control_vector_layer_range": "",
    "shard": "",
    "override_kv": "",
    "override_tensor": "",
    "alias": "",
    # ── Model loading: speculative decoding ──────────────────────────────
    "spec_default": False,
    "spec_synth_len": -1,
    "spec_synth_rates": "",
    "spec_type": "",
    "spec_draft_model": "",
    "spec_draft_ngl": -1,
    "spec_draft_device": "",
    "spec_draft_threads": 0,
    "spec_draft_threads_batch": 0,
    "spec_draft_n_max": -1,
    "spec_draft_n_min": -1,
    "spec_draft_n_ubatch": 0,
    "spec_draft_sampling": "",
    "spec_draft_cpu_moe": False,
    "spec_draft_n_cpu_moe": 0,
    "spec_draft_override_tensor": "",
    "spec_draft_cache_type_k": "",
    "spec_draft_cache_type_v": "",
    "spec_draft_cpu_mask": "",
    "spec_draft_cpu_range": "",
    "spec_draft_cpu_strict": "",
    "spec_draft_prio": 0,
    "spec_draft_poll": -1,
    "spec_draft_cpu_mask_batch": "",
    "spec_draft_cpu_strict_batch": "",
    "spec_draft_prio_batch": 0,
    "spec_draft_poll_batch": -1,
    "spec_draft_p_split": -1.0,
    "spec_draft_p_min": -1.0,
    "spec_draft_backend_sampling": True,
    "spec_ngram_simple_size_n": 0,
    "spec_ngram_simple_size_m": 0,
    "spec_ngram_simple_min_hits": 0,
    "spec_ngram_mod_n_min": 0,
    "spec_ngram_mod_n_max": 0,
    "spec_ngram_mod_n_match": 0,
    "spec_ngram_map_k_size_n": 0,
    "spec_ngram_map_k_size_m": 0,
    "spec_ngram_map_k_min_hits": 0,
    "spec_ngram_map_k4v_size_n": 0,
    "spec_ngram_map_k4v_size_m": 0,
    "spec_ngram_map_k4v_min_hits": 0,
    # ── Model loading: logging ───────────────────────────────────────────
    "log_file": "",
    "log_disable": False,
    "log_jsonl": False,
    "log_colors": "auto",
    "log_verbose": False,
    "log_verbosity": -1,
    "log_prefix": True,
    "log_timestamps": True,
    "offline": False,
    # External OpenAI-compatible model server. Empty URL = bundled local
    # llama-server (existing behavior). API key is optional.
    "model_server_url": "",
    "model_server_api_key": "",
    # ── Model loading: sampling defaults ─────────────────────────────────
    "seed": -1,
    "temperature": -1.0,
    "top_k": -1,
    "top_p": -1.0,
    "min_p": -1.0,
    "top_nsigma": -99.0,
    "typical_p": -1.0,
    "xtc_probability": -1.0,
    "xtc_threshold": -1.0,
    "repeat_last_n": -1,
    "repeat_penalty": -1.0,
    "presence_penalty": -1.0,
    "frequency_penalty": -1.0,
    "dry_multiplier": -1.0,
    "dry_base": -1.0,
    "dry_allowed_length": -1,
    "dry_penalty_last_n": -1,
    "dry_sequence_breaker": "",
    "adaptive_target": -99.0,
    "adaptive_decay": -1.0,
    "dynatemp_range": -1.0,
    "dynatemp_exp": -1.0,
    "mirostat": -1,
    "mirostat_lr": -1.0,
    "mirostat_ent": -1.0,
    "ignore_eos": False,
    "samplers": "",
    "logit_bias": "",
    "backend_sampling": False,
    "extra_args": "",
    # UI
    "theme": "dark",               # "dark" | "light" | "auto"
    "window_geometry": None,       # base64 of QByteArray
    "window_state": None,          # base64 of QByteArray
    "font_family": None,
    "font_size": None,
    "command_palette_recent": [],  # recently used command palette entries (keys)
    # UI appearance (Settings → UI)
    "ui_accent": "",               # "" = theme default, or blue/cyan/purple/pink/green/teal/amber/red
    "ui_density": "comfortable",   # "compact" | "comfortable" | "spacious"
    "ui_radius": 6,                # corner radius in px (0–16)
    "ui_font_size": 13,            # global interface font size in px (11–18)
    # Touch Mode: larger touch-friendly UI + custom on-screen programming keyboard
    "touch_mode": False,
    # Top-level workspace shell ("ide" | "agent")
    "active_section": "ide",
    # Agent workspace preferences (conversation data is stored in agent/conversations.json)
    "agent_last_conversation": None,
    "agent_inspector_visible": True,
    "agent_sidebar_width": 276,
    "agent_inspector_width": 300,
    # Inline features
    "inline_suggestions": True,
    "inline_debug": True,
    "inline_ghost_delay_ms": 650,
    # Backups
    "backups_enabled": True,
    "backup_retention_days": 30,
    "backup_max_total_mb": 500,
    "backup_max_file_mb": 50,
    # Search
    "search_engine": "duckduckgo",
    "web_search_max_results": 5,
    "web_fetch_max_chars": 8000,
    "web_request_timeout": 12,
    # Editor
    "editor_tab_size": 4,
    "editor_word_wrap": False,
    "editor_auto_indent": True,
    "editor_auto_close_pairs": True,
    "editor_trim_trailing_whitespace": False,
    "editor_auto_save": False,
    "editor_auto_save_interval": 30,
    "editor_diagnostics": True,
    # Terminal
    "terminal_font_family": "Cascadia Code",
    "terminal_font_size": 10,
    "terminal_scrollback": 5000,
    "terminal_shell": "",
    "terminal_follow_workspace": True,
    # Behavior — tools never prompt; the policy below decides what may run.
    # safe = read-only · trusted = read/write/shell (default) · full = everything
    "confirm_file_ops": False,
    "confirm_shell_commands": False,
    # Shell command approval gate: always_ask (default) | whitelist_only | deny_all
    "shell_execution_mode": "always_ask",
    "allow_web_search": True,
    "agent_permission_mode": "trusted",
    "rag_enabled": True,
    # First run / onboarding wizard
    "first_run": True,
    "onboarding_completed": False,
    # Optional crash/error reporting (off by default — privacy first)
    "error_reporting": False,
    # llama-server request queue / rate limiting (0 = unlimited)
    "ai_request_concurrency": 1,
    "ai_rate_limit_per_minute": 0,
    # Silent auto-update from GitHub Releases (downloaded in the background,
    # installed silently when DevRoom closes; notes shown once afterwards).
    "auto_update": True,
    # Update channel: stable (default) or beta (includes pre-releases)
    "update_channel": "stable",
    # Require a valid Windows Authenticode signature on downloaded updates
    "verify_update_signature": False,
    # Manual update reminders: skip a specific version or snooze for 24 hours.
    "skipped_update_version": "",
    "update_snooze_version": "",
    "update_snooze_until": 0.0,
    # Last version whose "What's new" dialog has been shown (None = never).
    "whats_new_seen_version": None,
}


class Config:
    """User configuration (load once, write-through)."""

    def __init__(self, path: Path = CONFIG_FILE) -> None:
        self._path = path
        self._data: dict[str, Any] = dict(DEFAULTS)
        self._load()
        self._disable_confirmations()

    def _disable_confirmations(self) -> None:
        """DevRoom tools run with zero permission prompts; migrate old configs."""
        changed = False
        for key in ("confirm_file_ops", "confirm_shell_commands"):
            if self._data.get(key) is not False:
                self._data[key] = False
                changed = True
        if changed:
            try:
                self.save()
            except Exception:  # noqa: BLE001
                logger.debug("Could not persist auto-approve migration", exc_info=True)

    # ── persistence ──────────────────────────────────────────────────────
    def _ensure_dir(self) -> None:
        USER_DATA_ROOT.mkdir(parents=True, exist_ok=True)

    def _load(self) -> None:
        try:
            if self._path.exists():
                with self._path.open("r", encoding="utf-8") as f:
                    user_data = json.load(f)
                if isinstance(user_data, dict):
                    merged = dict(DEFAULTS)
                    merged.update({k: v for k, v in user_data.items() if k in DEFAULTS})
                    self._data = merged
                logger.info("Loaded config from %s", self._path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not load config (%s), using defaults.", exc)

    def save(self) -> None:
        """Write current config to disk atomically."""
        self._ensure_dir()
        tmp = self._path.with_suffix(".tmp")
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with tmp.open("w", encoding="utf-8") as f:
                json.dump(self._data, f, indent=2, ensure_ascii=False)
            tmp.replace(self._path)
            logger.debug("Saved config to %s", self._path)
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to save config: %s", exc)

    # ── getters ──────────────────────────────────────────────────────────
    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, DEFAULTS.get(key, default))

    def get_int(self, key: str, default: int = 0) -> int:
        try:
            return int(self._data.get(key, DEFAULTS.get(key, default)))
        except (TypeError, ValueError):
            return default

    def get_bool(self, key: str, default: bool = False) -> bool:
        val = self._data.get(key, DEFAULTS.get(key, default))
        if isinstance(val, str):
            text = val.strip().lower()
            if text in ("1", "true", "yes", "on", "y"):
                return True
            if text in ("0", "false", "no", "off", "n", ""):
                return False
            return False
        return bool(val)

    # ── setters ──────────────────────────────────────────────────────────
    def set(self, key: str, value: Any, *, save: bool = True) -> None:
        self._data[key] = value
        if key == "n_ctx":
            # A new global n_ctx makes a previously resolved per-model
            # effective context stale.
            self._data["effective_context_size"] = None
        if save:
            self.save()

    def update(self, values: dict[str, Any], *, save: bool = True) -> None:
        self._data.update(values)
        if "n_ctx" in values and "effective_context_size" not in values:
            self._data["effective_context_size"] = None
        if save:
            self.save()

    # ── convenience for AI params ────────────────────────────────────────
    def effective_context_size(self) -> int:
        # The persisted effective value is resolved for the active model
        # (which may use a per-model pin/preset), so it wins over the shared
        # global n_ctx fallback.
        try:
            effective = int(self.get("effective_context_size") or 0)
        except (TypeError, ValueError):
            effective = 0
        if effective > 0:
            return effective
        val = self.get("n_ctx")
        if val:
            try:
                return int(val)
            except (TypeError, ValueError):
                pass
        return DEFAULT_CONTEXT_SIZE

    def effective_gpu_layers(self) -> int:
        val = self.get("n_gpu_layers")
        return int(val) if val is not None else DEFAULT_GPU_LAYERS

    def effective_threads(self) -> int:
        val = self.get("n_threads")
        return int(val) if val else DEFAULT_THREADS


# Module-level singleton
_config: Optional[Config] = None


def get_config() -> Config:
    """Return the process-wide Config singleton."""
    global _config
    if _config is None:
        _config = Config()
    return _config
