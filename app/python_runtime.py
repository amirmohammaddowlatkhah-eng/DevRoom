"""Resolve a real Python interpreter for running user scripts.

In a frozen (PyInstaller) build ``sys.executable`` is ``DevRoom.exe`` itself,
not Python.  Passing a user's ``.py`` file to it would simply launch DevRoom
again instead of executing the script, so a real interpreter must be found
from the environment, ``PATH``, the Windows ``py`` launcher or common install
locations.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

_ENV_OVERRIDE = "DEVROOM_PYTHON"


def _is_usable_python(path: str | os.PathLike | None) -> bool:
    if not path:
        return False
    try:
        candidate = Path(path)
        if not candidate.is_file():
            return False
        resolved = candidate.resolve()
    except OSError:
        return False

    if getattr(sys, "frozen", False):
        try:
            if resolved == Path(sys.executable).resolve():
                return False
        except OSError:
            pass

    # Ignore the Microsoft Store alias stubs (WindowsApps\python.exe): they
    # open the Store instead of running Python.
    if any(part.lower() == "windowsapps" for part in resolved.parts):
        return False

    name = resolved.name.lower()
    return name.startswith("python") or name in ("py.exe", "py")


def _path_candidates() -> list[str]:
    if os.name == "nt":
        names = ("python.exe", "python3.exe")
    else:
        names = ("python3", "python")
    found: list[str] = []
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        directory = directory.strip().strip('"')
        if not directory:
            continue
        for name in names:
            candidate = Path(directory) / name
            if _is_usable_python(candidate):
                found.append(str(candidate))
    return found


def _common_install_candidates() -> list[str]:
    if os.name != "nt":
        return []
    roots: list[Path] = []
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        roots.append(Path(local_app_data) / "Programs" / "Python")
    for env_name in ("ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(env_name)
        if base:
            roots.append(Path(base))

    found: list[str] = []
    for root in roots:
        try:
            if not root.is_dir():
                continue
            matches = sorted(root.glob("Python3*"), reverse=True)
        except OSError:
            continue
        for folder in matches:
            candidate = folder / "python.exe"
            if _is_usable_python(candidate):
                found.append(str(candidate))
    return found


def _query_py_launcher() -> Optional[str]:
    if os.name != "nt":
        return None
    launcher = shutil.which("py") or shutil.which("py.exe")
    if not launcher:
        return None
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        result = subprocess.run(
            [launcher, "-3", "-c", "import sys; print(sys.executable)"],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=flags,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    lines = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
    if not lines:
        return None
    candidate = lines[-1]
    return candidate if _is_usable_python(candidate) else None


def get_python_executable() -> str:
    """Return a Python executable suitable for running user scripts."""
    override = os.environ.get(_ENV_OVERRIDE)
    if override and _is_usable_python(override):
        return str(Path(override))

    if not getattr(sys, "frozen", False) and _is_usable_python(sys.executable):
        return sys.executable

    for candidate in (
        *_path_candidates(),
        *_common_install_candidates(),
    ):
        return candidate

    launcher_python = _query_py_launcher()
    if launcher_python:
        return launcher_python

    found = shutil.which("python")
    if found and _is_usable_python(found):
        return found

    return "python"
