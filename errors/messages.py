"""
Pre-written friendly error messages.
The UI shows these instead of raw tracebacks.
"""
from __future__ import annotations

# Central dictionary of friendly messages keyed by category.
MESSAGES: dict[str, dict[str, str]] = {
    "startup": {
        "title": "DevRoom could not start",
        "body": (
            "DevRoom encountered an unexpected problem during startup.\n\n"
            "A detailed log has been saved. If the problem persists, please try "
            "restarting DevRoom or reinstalling it."
        ),
    },
    "model_load": {
        "title": "Could not load model",
        "body": (
            "The selected model could not be loaded.\n\n"
            "Possible reasons:\n"
            "  • The .gguf file is corrupt or incomplete.\n"
            "  • The model is too large for your hardware.\n"
            "  • The backend (CUDA / Vulkan) is not available.\n\n"
            "Try selecting a smaller model or switching the backend in Settings."
        ),
    },
    "model_too_big": {
        "title": "Model too large for this system",
        "body": (
            "This model requires more RAM/VRAM than your system has available.\n\n"
            "Choose a smaller model, or enable 'Force run' in Settings at your own risk."
        ),
    },
    "server_start": {
        "title": "AI engine failed to start",
        "body": (
            "The local AI engine (llama-server) could not be started.\n\n"
            "Check that the 'resources' folder is present and not blocked by antivirus."
        ),
    },
    "server_crash": {
        "title": "AI engine stopped unexpectedly",
        "body": (
            "The local AI engine crashed. This is often caused by insufficient memory.\n\n"
            "Try a smaller model or lower the context size in Settings."
        ),
    },
    "file_op": {
        "title": "File operation failed",
        "body": (
            "DevRoom could not complete the file operation.\n\n"
            "The file may be in use by another program, or you may not have permission."
        ),
    },
    "shell_op": {
        "title": "Command failed",
        "body": "The command could not be executed. See the terminal output for details.",
    },
    "network": {
        "title": "Network error",
        "body": "Could not reach the service. Check your internet connection.",
    },
    "generic": {
        "title": "Something went wrong",
        "body": (
            "DevRoom hit an unexpected problem.\n\n"
            "The error has been logged. You can continue working; if it keeps happening, "
            "please check the log file."
        ),
    },
}


def get_message(category: str) -> dict[str, str]:
    """Return friendly title/body for a category (falls back to generic)."""
    return MESSAGES.get(category, MESSAGES["generic"])