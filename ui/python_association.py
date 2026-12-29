"""
Python file association prompt.

Shown when DevRoom opens a Python source file (from Explorer or File -> Open)
while it is not yet the default Windows handler for Python files.  DevRoom is
only ever added to the "Open with" list automatically; becoming the default
handler (and therefore giving every Python file DevRoom's icon in Explorer)
requires the user to choose "Always use DevRoom" here.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox, QWidget

from app.constants import APP_ICON_ICO, APP_LOGO_PNG, APP_NAME
from integrations.explorer import PYTHON_EXTENSIONS, is_default_handler, set_as_default

logger = logging.getLogger(__name__)

_prompted_this_session = False


def _icon():
    try:
        from PySide6.QtGui import QIcon

        if APP_ICON_ICO.exists():
            return QIcon(str(APP_ICON_ICO))
        if APP_LOGO_PNG.exists():
            return QIcon(str(APP_LOGO_PNG))
    except Exception:  # noqa: BLE001
        pass
    return None


def maybe_suggest_python_association(parent: Optional[QWidget], file_path) -> None:
    """Offer DevRoom as the default Python handler (once per app session)."""
    global _prompted_this_session
    if _prompted_this_session or os.name != "nt":
        return
    path = Path(file_path)
    if path.suffix.lower() not in PYTHON_EXTENSIONS:
        return
    try:
        if is_default_handler(path.suffix.lower()):
            return
    except Exception:  # noqa: BLE001
        return
    _prompted_this_session = True

    box = QMessageBox(parent)
    box.setWindowTitle(f"Open Python files with {APP_NAME}?")
    icon = _icon()
    if icon is not None and not icon.isNull():
        box.setIconPixmap(icon.pixmap(48, 48))
    else:
        box.setIcon(QMessageBox.Icon.Question)
    box.setText(f'"{path.name}" was opened in {APP_NAME}.')
    box.setInformativeText(
        f"Would you like to use {APP_NAME} to open Python files?\n\n"
        "Choose \"Always use DevRoom\" to make DevRoom the default app for "
        ".py, .pyw and .pyi files. Python files will keep the standard "
        "Python file icon in Windows Explorer.\n\n"
        "You can change this later in Windows Settings > Apps > Default apps."
    )
    once_btn = box.addButton("Open Once", QMessageBox.ButtonRole.AcceptRole)
    always_btn = box.addButton("Always use DevRoom", QMessageBox.ButtonRole.YesRole)
    box.setDefaultButton(once_btn)
    box.setEscapeButton(once_btn)
    box.exec()

    if box.clickedButton() is always_btn:
        ok = set_as_default()
        if not ok:
            QMessageBox.warning(
                parent,
                APP_NAME,
                "Windows did not allow DevRoom to become the default Python handler.\n"
                "You can still choose DevRoom manually in Windows Settings > "
                "Apps > Default apps.",
            )


def schedule_python_association_prompt(parent: Optional[QWidget], file_path) -> None:
    """Show the prompt shortly after startup so the main window paints first."""
    QTimer.singleShot(
        350, lambda: maybe_suggest_python_association(parent, file_path)
    )
