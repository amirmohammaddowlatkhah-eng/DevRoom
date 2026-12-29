"""Shared pytest fixtures for the DevRoom test-suite."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _cleanup_qt_widgets():
    """Destroy Qt widgets created by each test, even without ``deleteLater``.

    Many widgets (notably ``ModelLoadSettingsWidget``, with ~900 child widgets
    each) are created as top-level widgets in tests.  If they are left alive,
    later theme tests call ``QApplication.setStyleSheet()``, which re-polishes
    every live widget; thousands of leaked widgets make the suite progressively
    slower until it looks hung for tens of minutes.

    Besides closing/deleting new top-level widgets, flush ``DeferredDelete``
    events explicitly because ``QApplication.processEvents()`` alone does not
    dispatch them.
    """
    try:
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QApplication
    except Exception:  # noqa: BLE001 - Qt may not be installed/needed
        yield
        return

    app = QApplication.instance()
    before = tuple(app.topLevelWidgets()) if app is not None else ()

    yield

    app = QApplication.instance()
    if app is None:
        return
    try:
        for widget in list(app.topLevelWidgets()):
            if any(widget is old for old in before):
                continue
            try:
                widget.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                widget.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
    except Exception:  # noqa: BLE001 - teardown must never fail a test
        pass
