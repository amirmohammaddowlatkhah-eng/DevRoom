#!/usr/bin/env python3
# DevRoom — publish_release.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""DevRoom Release Publisher — one-click new GitHub Release.

Usage (from the project root, or from any V<version>/ snapshot folder):

    python publish_release.py

The window lets you write every text of the release page (title, release notes,
footer), set every page setting (version, tag, repository, branch, draft /
pre-release / latest, description, homepage, topics, snapshot ...) and publish
with a single **Publish Release** button.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def _bootstrap() -> None:
    root = Path(__file__).resolve().parent
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    os.chdir(root)


if __name__ == "__main__":
    _bootstrap()
    from publisher.ui import main

    raise SystemExit(main())
