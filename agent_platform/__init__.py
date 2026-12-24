"""Standalone Agent workspace foundation.

This package is the product-level Agent workspace. It is intentionally
independent from the IDE and from the legacy ``agent`` package that powers the
IDE's embedded AI panel:

* ``agent_platform.domain``      - framework-free entities and events
* ``agent_platform.application`` - use cases and extension ports (protocols)
* ``agent_platform.infrastructure`` - adapters (JSON storage, preview engine)

Nothing in the domain or application layers imports Qt or anything from the
IDE. The UI lives in ``ui.agent`` and depends on this package, never the other
way around.
"""
from __future__ import annotations

__all__ = [
    "application",
    "domain",
    "infrastructure",
]
