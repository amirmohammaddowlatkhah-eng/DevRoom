"""
Bootstrap sequence for DevRoom.
- Ensures user data directories exist
- Initializes logging and global exception handler
- Applies high-DPI settings
- Offers DevRoom in the Windows "Open with" list for Python files
  (the default handler/icon is only applied when the user explicitly opts in)
- Creates and shows the main window and opens any CLI target file
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

from app.constants import (
    AGENT_DATA_DIR,
    BACKUPS_DIR,
    CONVERSATIONS_DIR,
    LOGS_DIR,
    MEMORY_DIR,
    MODELS_DIR,
    PROJECTS_DIR,
    USER_DATA_ROOT,
)


def _ensure_dirs() -> None:
    for d in (
        USER_DATA_ROOT,
        MODELS_DIR,
        CONVERSATIONS_DIR,
        MEMORY_DIR,
        BACKUPS_DIR,
        LOGS_DIR,
        AGENT_DATA_DIR,
        PROJECTS_DIR,
    ):
        d.mkdir(parents=True, exist_ok=True)


def _init_logging() -> None:
    import uuid

    from errors.logger import set_log_context, setup_logging

    setup_logging()
    # Structured session id: attached to every log line of this app run and
    # included in diagnostics bundles for correlating user reports.
    set_log_context(session_id=f"session-{uuid.uuid4().hex[:10]}")


def _install_exception_hook() -> None:
    from errors.handler import install_global_handler

    install_global_handler()


def _configure_qt() -> None:
    """Configure Qt attributes BEFORE QApplication is created."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication

    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )


def _open_cli_file_if_present(window):
    """Open the first valid existing file passed on the command line."""
    for raw_arg in sys.argv[1:]:
        arg = (raw_arg or "").strip().strip('"').strip("'")
        if not arg or arg.startswith("-"):
            continue
        candidate = Path(arg)
        try:
            if candidate.exists() and candidate.is_file():
                window._open_editor_for_path(candidate)
                return candidate
        except Exception:  # noqa: BLE001
            logging.getLogger("devroom.bootstrap").debug(
                "Ignoring non-file CLI argument: %s", raw_arg
            )
    return None


def bootstrap() -> int:
    """Main application bootstrap. Returns exit code."""
    # 1. Filesystem
    _ensure_dirs()

    # 2. Logging
    _init_logging()
    log = logging.getLogger("devroom.bootstrap")
    log.info("DevRoom starting...")

    # 3. Global exception handler
    _install_exception_hook()

    # 4. Qt configuration
    _configure_qt()

    # 5. Create application
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from app.config import get_config
    from app.constants import APP_ICON_ICO, APP_LOGO_PNG, APP_TITLE
    from ui.main_window import MainWindow

    # Ensure the configured model library folder exists (default: AppData/DevRoom/models)
    # and auto-link any .gguf files dropped directly into AppData/DevRoom.
    try:
        from ai.model_library import ensure_models_dir, link_legacy_models

        lib_dir = ensure_models_dir(None, get_config())
        link_legacy_models(lib_dir)
    except Exception:  # noqa: BLE001
        logging.getLogger("devroom.bootstrap").debug("Could not ensure models folder", exc_info=True)

    app = QApplication(sys.argv)
    app.setApplicationName("DevRoom")
    app.setOrganizationName("DevRoom")
    app.setApplicationDisplayName(APP_TITLE)

    # App icon: prefer .ico, fallback to .png
    if APP_ICON_ICO.exists():
        app.setWindowIcon(QIcon(str(APP_ICON_ICO)))
    elif APP_LOGO_PNG.exists():
        app.setWindowIcon(QIcon(str(APP_LOGO_PNG)))

    # Apply theme (needs QApplication alive)
    from ui.theme_manager import apply_theme

    cfg = get_config()
    apply_theme(
        app,
        cfg.get("theme", "dark"),
        touch=cfg.get_bool("touch_mode"),
        accent=cfg.get("ui_accent", ""),
        density=cfg.get("ui_density", "comfortable"),
        radius=cfg.get_int("ui_radius", 6),
        ui_font_size=cfg.get_int("ui_font_size", 13),
    )

    # 6. Explorer "Open with" registration (Windows HKCU).  This only offers
    #    DevRoom in the Open-with list; becoming the default handler is an
    #    explicit user choice made in the Python file association prompt.
    try:
        from integrations.explorer import register_open_with

        register_open_with()
    except Exception:  # noqa: BLE001
        log.debug("Explorer integration skipped or failed", exc_info=True)

    # 7. Main window & CLI file argument
    window = MainWindow()
    opened_file = _open_cli_file_if_present(window)
    window.show()

    if opened_file is not None:
        try:
            from ui.python_association import schedule_python_association_prompt

            schedule_python_association_prompt(window, opened_file)
        except Exception:  # noqa: BLE001
            log.debug("Python association prompt skipped", exc_info=True)

    # 7b. First-run onboarding wizard (hardware summary, suggested models).
    try:
        if opened_file is None and cfg.get_bool("first_run", True) and not cfg.get_bool(
            "onboarding_completed", False
        ):
            from PySide6.QtCore import QTimer

            from ui.widgets.pro_tools import OnboardingDialog

            def _show_onboarding() -> None:
                try:
                    OnboardingDialog(window, config=cfg).exec()
                except Exception:  # noqa: BLE001
                    log.debug("Onboarding wizard failed", exc_info=True)

            QTimer.singleShot(700, _show_onboarding)
    except Exception:  # noqa: BLE001
        log.debug("Onboarding setup skipped", exc_info=True)

    # 8. Silent auto-update (GitHub Releases) + one-time "What's new" notes.
    #    Both are best-effort: any failure is logged and never blocks startup.
    try:
        from app.updater import maybe_show_whats_new, start_background_update

        # Shows the release notes once, the first time the updated version runs.
        from PySide6.QtCore import QTimer

        QTimer.singleShot(900, lambda: maybe_show_whats_new(window))
        # Checks GitHub in a daemon thread; downloads + verifies the installer
        # silently.  It is applied when DevRoom exits (see below).
        start_background_update()
    except Exception:  # noqa: BLE001
        log.debug("Auto-update setup skipped", exc_info=True)

    log.info("DevRoom ready.")
    exit_code = app.exec()

    # 9. Apply a staged update silently after a normal exit: a detached helper
    #    waits for this process to end, runs the installer with /VERYSILENT and
    #    relaunches DevRoom.  If anything is missing this is a no-op.
    try:
        from app.updater import apply_pending_update_on_exit

        apply_pending_update_on_exit()
    except Exception:  # noqa: BLE001
        log.debug("Applying the pending update skipped", exc_info=True)

    return exit_code
