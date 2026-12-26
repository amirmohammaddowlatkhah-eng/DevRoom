# DevRoom — app/updater/installer.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Silently install a verified update after DevRoom exits, then relaunch it.

The running executable cannot replace itself on Windows, so we drop a tiny
PowerShell helper into the updates folder.  The helper waits for the current
DevRoom process to exit, runs the Inno Setup installer with ``/VERYSILENT``
(per-user install → no UAC prompt) and starts the updated DevRoom again.
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

from app.constants import LOGS_DIR, USER_DATA_ROOT
from app.version import APP_NAME

log = logging.getLogger("devroom.updater")

UPDATES_DIR: Path = USER_DATA_ROOT / "updates"
INSTALL_LOG: Path = LOGS_DIR / "updater-install.log"

_CREATE_NO_WINDOW = 0x08000000
# NOTE: DETACHED_PROCESS (0x8) must NOT be combined with CREATE_NO_WINDOW:
# on Windows the helper process then exits immediately without running the
# script, so the staged update was never installed.  CREATE_NO_WINDOW alone
# (plus a new process group so it survives the parent's exit) works.
_CREATE_NEW_PROCESS_GROUP = 0x00000200

_HELPER_PS1 = r"""param(
    [int]$ProcessId,
    [string]$Installer,
    [string]$Log,
    [string]$RestartCandidates
)
$ErrorActionPreference = 'SilentlyContinue'

# 1. Wait for the running DevRoom (which spawned us) to exit.
$deadline = (Get-Date).AddHours(24)
while ((Get-Process -Id $ProcessId -ErrorAction SilentlyContinue) -and ((Get-Date) -lt $deadline)) {
    Start-Sleep -Milliseconds 600
}
Start-Sleep -Milliseconds 900

# 2. Silent per-user install (no UAC, no wizard, no restart prompt).
$installArgs = @(
    '/VERYSILENT',
    '/SUPPRESSMSGBOXES',
    '/NORESTART',
    '/CLOSEAPPLICATIONS',
    '/FORCECLOSEAPPLICATIONS',
    ('/LOG=' + $Log)
)
try {
    Start-Process -FilePath $Installer -ArgumentList $installArgs -Wait
} catch { }

# 3. Start the updated DevRoom again (first existing candidate wins).
foreach ($candidate in ($RestartCandidates -split ';')) {
    if ($candidate -and (Test-Path -LiteralPath $candidate)) {
        try { Start-Process -FilePath $candidate } catch { }
        break
    }
}

# 4. Clean up.
Remove-Item -LiteralPath $Installer -Force
Remove-Item -LiteralPath $PSCommandPath -Force
"""


def updates_dir() -> Path:
    """Folder where downloaded installers are cached."""
    UPDATES_DIR.mkdir(parents=True, exist_ok=True)
    return UPDATES_DIR


def restart_candidates() -> list[Path]:
    """Executables to try after the update, best match first.

    The installer now installs per-user into ``%LOCALAPPDATA%\\Programs\\DevRoom``.
    The current executable path comes last so portable copies keep working too.
    """
    candidates: list[Path] = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "Programs" / APP_NAME / f"{APP_NAME}.exe")
    if getattr(sys, "frozen", False):
        try:
            candidates.append(Path(sys.executable).resolve())
        except OSError:
            pass
    unique: list[Path] = []
    for item in candidates:
        if item not in unique:
            unique.append(item)
    return unique


def write_apply_script(folder: Path) -> Path:
    """Write the PowerShell apply-helper and return its path."""
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "apply_update.ps1"
    # UTF-8 with BOM so Windows PowerShell 5.1 reads it correctly.
    script.write_text(_HELPER_PS1, encoding="utf-8-sig")
    return script


def spawn_apply_update(
    pid: int,
    installer_path: Path,
    candidates: list[Path] | None = None,
    log_path: Path | None = None,
) -> bool:
    """Launch the detached helper that installs ``installer_path`` after ``pid`` exits."""
    if os.name != "nt":
        log.info("Silent apply is only implemented on Windows.")
        return False
    installer_path = Path(installer_path)
    if not installer_path.is_file():
        log.warning("Installer to apply does not exist: %s", installer_path)
        return False
    candidates = candidates or restart_candidates()
    log_path = log_path or INSTALL_LOG
    try:
        script = write_apply_script(updates_dir())
        powershell = os.environ.get("SystemRoot", r"C:\Windows") + r"\System32\WindowsPowerShell\v1.0\powershell.exe"
        if not Path(powershell).exists():
            powershell = "powershell.exe"
        cmd = [
            powershell,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
            str(script),
            "-ProcessId",
            str(pid),
            "-Installer",
            str(installer_path),
            "-Log",
            str(log_path),
            "-RestartCandidates",
            ";".join(str(c) for c in candidates),
        ]
        subprocess.Popen(
            cmd,
            creationflags=_CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP,
            close_fds=True,
            cwd=str(updates_dir()),
        )
        log.info("Silent update helper started (pid=%s, installer=%s)", pid, installer_path.name)
        return True
    except Exception:  # noqa: BLE001
        log.exception("Could not start the silent update helper")
        return False
