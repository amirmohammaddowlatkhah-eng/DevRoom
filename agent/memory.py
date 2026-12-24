"""
Agent memory integration.
Bridges the agent with the JSON-based memory store.
Provides the `remember` and `recall` tools used by the model.
"""
from __future__ import annotations

import logging

from memory.json_store import get_json_store

logger = logging.getLogger(__name__)


def remember(key: str, value: str) -> dict:
    """Store a key → value pair in global memory."""
    try:
        store = get_json_store()
        store.global_set(key, value)
        return {"ok": True, "message": f"Remembered '{key}'."}
    except Exception as exc:  # noqa: BLE001
        logger.exception("remember() failed")
        return {"ok": False, "error": str(exc)}


def recall(key: str) -> dict:
    """Retrieve a value from global memory."""
    try:
        store = get_json_store()
        value = store.global_get(key)
        if value is None:
            return {"ok": True, "value": None, "message": f"No memory for '{key}'."}
        return {"ok": True, "value": value}
    except Exception as exc:  # noqa: BLE001
        logger.exception("recall() failed")
        return {"ok": False, "error": str(exc)}