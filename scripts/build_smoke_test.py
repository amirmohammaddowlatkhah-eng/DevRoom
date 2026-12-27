#!/usr/bin/env python3
# DevRoom — scripts/build_smoke_test.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Fast, offline smoke test for the DevRoom source tree.

Run before every release / in CI (and from pre-commit):

    python scripts/build_smoke_test.py

It does not launch the GUI or a model.  It checks that:
* every Python source file compiles (syntax);
* version in ``app/version.py`` matches a dated, non-empty CHANGELOG section;
* the new v0.0.4 service modules import cleanly;
* critical entry points / build files are present.

Exit code 0 = ready to build; 1 = a blocking problem was found.
"""
from __future__ import annotations

import compileall
import importlib
import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE_DIRS = (
    "agent", "agent_platform", "ai", "app", "core", "errors",
    "integrations", "memory", "publisher", "scripts", "team", "ui",
)
CRITICAL_FILES = (
    "main.py",
    "build_devroom_exe.py",
    "publisher/release_ops.py",
    "installer/DevRoom.iss",
    "assets/icons/logo.png",
    "assets/icons/logo.ico",
    "requirements.txt",
    "CHANGELOG.md",
    ".github/workflows/ci.yml",
    ".github/workflows/release.yml",
)
SMOKE_MODULES = (
    "app.version",
    "app.config",
    "app.history",
    "app.secrets",
    "app.onboarding",
    "app.system_status",
    "app.updater.checker",
    "app.updater.controller",
    "app.updater.security",
    "app.updater.delta",
    "ai.load_plan",
    "ai.model_hub",
    "ai.model_download",
    "ai.benchmark",
    "ai.request_queue",
    "agent.permissions",
    "agent.audit",
    "agent.checkpoints",
    "agent.rag",
    "agent.project_memory",
    "team.session_share",
    "team.ai_queue",
)


def _load_script(name: str):
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_devroom_{name}", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load script: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_sources() -> list[str]:
    errors: list[str] = []
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    for top in ("main.py", "build_devroom_exe.py", "publish_release.py", "install.py"):
        path = ROOT / top
        if path.is_file():
            try:
                compile(path.read_text(encoding="utf-8"), str(path), "exec")
            except SyntaxError as exc:
                errors.append(f"Syntax error in {top}: {exc}")
    for folder in SOURCE_DIRS:
        base = ROOT / folder
        if not base.is_dir():
            continue
        if not compileall.compile_dir(str(base), quiet=2, force=False, maxlevels=20):
            errors.append(f"compileall reported syntax errors under {folder}/")
    return errors


def check_version_and_changelog() -> list[str]:
    errors: list[str] = []
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        bump = _load_script("bump_version")
        from app.version import APP_VERSION

        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        ok, message = bump.check_changelog(changelog, APP_VERSION)
        if not ok:
            errors.append(message)
        parsed = bump.parse_semver(APP_VERSION)
        if not re.fullmatch(r"\d+\.\d+\.\d+", APP_VERSION):
            errors.append(f"APP_VERSION is not SemVer: {APP_VERSION!r}")
        if int(parsed[0]) < 0:
            errors.append("APP_VERSION major is invalid")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"Version/changelog check failed: {exc}")
    return errors


def check_imports() -> list[str]:
    errors: list[str] = []
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    for name in SMOKE_MODULES:
        try:
            importlib.import_module(name)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"Cannot import {name}: {type(exc).__name__}: {exc}")
    return errors


def check_critical_files() -> list[str]:
    errors: list[str] = []
    for rel in CRITICAL_FILES:
        path = ROOT / rel
        if not path.is_file() or path.stat().st_size == 0:
            errors.append(f"Missing or empty critical file: {rel}")
    return errors


def run_smoke_test() -> tuple[bool, list[str]]:
    errors: list[str] = []
    errors.extend(check_critical_files())
    errors.extend(check_version_and_changelog())
    errors.extend(check_sources())
    errors.extend(check_imports())
    return not errors, errors


def main() -> int:
    ok, errors = run_smoke_test()
    if ok:
        from app.version import APP_VERSION

        print(f"DevRoom build smoke test OK (v{APP_VERSION}).")
        return 0
    print("DevRoom build smoke test FAILED:", file=sys.stderr)
    for item in errors:
        print(f"  - {item}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
