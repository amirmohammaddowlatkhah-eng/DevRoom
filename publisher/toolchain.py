# DevRoom — publisher/toolchain.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Locate external tools (git, gh) even when they are not on PATH."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Iterable


def _extra_candidates(name: str) -> list[Path]:
    local = os.environ.get("LOCALAPPDATA", "")
    roots = [Path(r"C:\Program Files"), Path(r"C:\Program Files (x86)")]
    if local:
        roots.append(Path(local) / "Programs")
    found: list[Path] = []
    if name == "git":
        for r in roots:
            found += [r / "Git" / "cmd" / "git.exe", r / "Git" / "bin" / "git.exe", r / "Git" / "mingw64" / "bin" / "git.exe"]
    elif name == "gh":
        for r in roots:
            found += [r / "GitHub CLI" / "gh.exe"]
    return found


def find_executable(name: str, extra: Iterable[str | Path] = ()) -> str | None:
    """Return the full path of ``name`` (PATH first, then common Windows install dirs)."""
    candidates: list[str | Path] = []
    env_override = os.environ.get(f"{name.upper()}_PATH", "").strip()
    if env_override:
        candidates.append(env_override)
    which = shutil.which(name)
    if which:
        candidates.append(which)
    candidates += list(extra)
    candidates += _extra_candidates(name)
    for cand in candidates:
        try:
            p = Path(str(cand))
            if p.is_file():
                return str(p)
        except OSError:
            continue
    return None


def find_git() -> str | None:
    return find_executable("git")


def find_gh() -> str | None:
    return find_executable("gh")


def run_cmd(
    cmd: list[str],
    cwd: str | Path | None = None,
    timeout: float | None = 300,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a command and capture text output without flashing a console window."""
    kwargs: dict = {
        "cwd": str(cwd) if cwd else None,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "input": input_text,
    }
    if env is not None:
        kwargs["env"] = env
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    return subprocess.run(cmd, **kwargs)


def gh_auth_token() -> str | None:
    """Return the token of the locally logged-in GitHub CLI (``gh auth token``)."""
    gh = find_gh()
    if not gh:
        return None
    try:
        r = run_cmd([gh, "auth", "token", "--hostname", "github.com"], timeout=20)
    except Exception:  # noqa: BLE001
        return None
    token = (r.stdout or "").strip()
    return token if r.returncode == 0 and token else None
