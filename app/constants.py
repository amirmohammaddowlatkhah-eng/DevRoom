"""
Central constants for DevRoom.
All magic values live here so behavior stays consistent across modules.
"""
from __future__ import annotations

import os
import sys
from enum import Enum
from pathlib import Path


# ─── Paths ───────────────────────────────────────────────────────────────
def _resolve_project_root() -> Path:
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


PROJECT_ROOT: Path = _resolve_project_root()


def _user_data_root() -> Path:
    """Return the per-user data directory (AppData on Windows)."""
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "DevRoom"
    return Path.home() / ".config" / "DevRoom"


USER_DATA_ROOT: Path = _user_data_root()
MODELS_DIR: Path = USER_DATA_ROOT / "models"
CONVERSATIONS_DIR: Path = USER_DATA_ROOT / "conversations"
MEMORY_DIR: Path = USER_DATA_ROOT / "memory"
BACKUPS_DIR: Path = USER_DATA_ROOT / "backups"
LOGS_DIR: Path = USER_DATA_ROOT / "logs"
AGENT_DATA_DIR: Path = USER_DATA_ROOT / "agent"
PROJECTS_DIR: Path = USER_DATA_ROOT / "projects"
PM_DATA_FILE: Path = PROJECTS_DIR / "pm_data.json"
CONFIG_FILE: Path = USER_DATA_ROOT / "config.json"
REGISTRY_FILE: Path = USER_DATA_ROOT / "model_registry.json"
TUNE_CACHE_FILE: Path = USER_DATA_ROOT / "auto_tune_cache.json"

# Bundled resources
ASSETS_DIR: Path = PROJECT_ROOT / "assets"
ICONS_DIR: Path = ASSETS_DIR / "icons"
THEMES_DIR: Path = ASSETS_DIR / "themes"
# App logo (PNG provided by the developer)
APP_LOGO_PNG: Path = ICONS_DIR / "logo.png"
# Windows icon (generated from logo.png; optional)
APP_ICON_ICO: Path = ICONS_DIR / "logo.ico"

# llama-server executables (sidecar)
RESOURCES_DIR: Path = PROJECT_ROOT / "resources"
LLAMA_VULKAN_EXE: Path = RESOURCES_DIR / "llama-vulkan" / "llama-server.exe"
LLAMA_CUDA_EXE: Path = RESOURCES_DIR / "llama-cuda" / "llama-server.exe"
LLAMA_CPU_EXE: Path = RESOURCES_DIR / "llama-cpu" / "llama-server.exe"

# ─── Model / AI ──────────────────────────────────────────────────────────
DEFAULT_PORT_RANGE = (8080, 8200)
SERVER_START_TIMEOUT = 180         # seconds
SERVER_HEALTH_POLL = 0.25          # seconds
DEFAULT_CONTEXT_SIZE = 8192
DEFAULT_GPU_LAYERS = 99
DEFAULT_THREADS = max(1, (os.cpu_count() or 4) - 1)

# Backup limits
BACKUP_FILE_SIZE_LIMIT = 50 * 1024 * 1024        # 50 MB per file
BACKUP_TOTAL_SIZE_LIMIT = 500 * 1024 * 1024      # 500 MB total
BACKUP_RETENTION_DAYS = 30

# Hardware rejection thresholds (GB)
HARDWARE_MIN_RAM_FOR_12B = 3.0
HARDWARE_MIN_RAM_FOR_7B = 2.0

# ─── UI ──────────────────────────────────────────────────────────────────
MIN_WINDOW_SIZE = (900, 600)
DEFAULT_WINDOW_SIZE = (1440, 900)
AI_PANEL_MIN_WIDTH = 340
AI_PANEL_DEFAULT_WIDTH = 420
FILE_TREE_MIN_WIDTH = 200
FILE_TREE_DEFAULT_WIDTH = 260

EDITOR_FONT_FAMILY = "Cascadia Code"
EDITOR_FONT_FALLBACKS = ["JetBrains Mono", "Fira Code", "Consolas", "Courier New"]
EDITOR_FONT_SIZE = 11
EDITOR_TAB_SIZE = 4

# ─── Behavior enums ──────────────────────────────────────────────────────
class AIEditorMode(str, Enum):
    """How the AI responds in the assistant panel."""
    EDITOR = "editor"  # only code, no explanation
    CHAT = "chat"      # explanation + code


class ToolMode(str, Enum):
    """How agent tools are selected."""
    AUTO = "auto"      # model decides which tools to call
    MANUAL = "manual"  # only user-selected tools are visible to the model


class Backend(str, Enum):
    """Inference backend for llama-server."""
    AUTO = "auto"
    CUDA = "cuda"
    VULKAN = "vulkan"
    CPU = "cpu"


# ─── Misc ────────────────────────────────────────────────────────────────
# Version + release channel live in app/version.py (single source of truth).
from app.version import (  # noqa: E402
    APP_NAME,
    APP_VERSION,
    APP_VERSION_NUMERIC,
    COPYRIGHT,
    GITHUB_LATEST_API,
    GITHUB_OWNER,
    GITHUB_RELEASES_API,
    GITHUB_RELEASES_PAGE,
    GITHUB_REPO,
    GITHUB_REPO_URL,
    TAGLINE,
)

APP_TITLE = "DevRoom — AI-Native Python IDE"
SUPPORTED_FILE_EXTENSIONS = {".py", ".pyw"}
MODEL_FILE_EXTENSION = ".gguf"
EMBEDDING_MODEL_FILENAME = "nomic-embed-text-v1.5.Q4_K_M.gguf"

# ─── Event Bus topics ────────────────────────────────────────────────────
class EventTopic(str, Enum):
    FILE_CREATED = "file.created"
    FILE_MODIFIED = "file.modified"
    FILE_DELETED = "file.deleted"
    FILE_OPENED = "file.opened"
    FILE_CLOSED = "file.closed"
    EDITOR_CONTENT_CHANGED = "editor.content_changed"
    EDITOR_CURSOR_MOVED = "editor.cursor_moved"
    EDITOR_SELECTION_CHANGED = "editor.selection_changed"
    TAB_ACTIVATED = "tab.activated"
    RUN_STARTED = "run.started"
    RUN_OUTPUT = "run.output"
    RUN_FINISHED = "run.finished"
    DEBUG_STARTED = "debug.started"
    DEBUG_STOPPED = "debug.stopped"
    AI_MESSAGE = "ai.message"
    AI_STREAM_CHUNK = "ai.stream_chunk"
    AI_STREAM_END = "ai.stream_end"
    MODEL_LOADED = "model.loaded"
    MODEL_UNLOADED = "model.unloaded"
    PROJECT_OPENED = "project.opened"
    PROJECT_CLOSED = "project.closed"