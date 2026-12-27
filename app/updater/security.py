"""Installer integrity/signature verification helpers for the updater."""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Any

from app.updater.downloader import sha256_file

log = logging.getLogger("devroom.updater")


def verify_sha256(path: Path | str, expected_sha256: str) -> bool:
    """Constant-time-ish SHA-256 check (case-insensitive)."""
    try:
        return sha256_file(Path(path)).lower() == str(expected_sha256).strip().lower()
    except OSError:
        return False


def verify_authenticode(path: Path | str, *, timeout: float = 20.0) -> dict[str, Any]:
    """Check the Windows Authenticode signature via PowerShell.

    Returns ``{"supported", "status", "signer", "ok", "error"}``.  On
    non-Windows platforms ``supported`` is False and ``ok`` is False.
    """
    import os

    result: dict[str, Any] = {
        "supported": os.name == "nt",
        "status": "unsupported",
        "signer": "",
        "ok": False,
        "error": "",
    }
    if os.name != "nt":
        return result
    script = (
        "$s = Get-AuthenticodeSignature -LiteralPath $env:DEVROOM_SIG_PATH; "
        "$v = ''; if ($s.SignerCertificate) { $v = $s.SignerCertificate.Subject }; "
        "Write-Output ($s.Status.ToString() + '|' + $v)"
    )
    env = dict(os.environ)
    env["DEVROOM_SIG_PATH"] = str(Path(path).resolve())
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        line = (proc.stdout or "").strip().splitlines()[-1] if (proc.stdout or "").strip() else ""
        status, _, signer = line.partition("|")
        result["status"] = status.strip() or "UnknownError"
        result["signer"] = signer.strip()
        result["ok"] = result["status"] == "Valid"
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
    return result


def verify_update_installer(
    path: Path | str,
    expected_sha256: str | None = None,
    *,
    require_signature: bool = False,
) -> dict[str, Any]:
    """Validate an installer's hash and (optionally) its Authenticode signature.

    Raises ``ValueError`` when a required check fails.
    """
    info: dict[str, Any] = {"path": str(path), "hash_ok": None, "signature": None}
    if expected_sha256:
        info["hash_ok"] = verify_sha256(path, expected_sha256)
        if not info["hash_ok"]:
            raise ValueError("Installer SHA-256 does not match the expected checksum.")
    if require_signature:
        sig = verify_authenticode(path)
        info["signature"] = sig
        if not sig.get("ok"):
            raise ValueError(
                f"Installer signature is not valid (status: {sig.get('status')})."
            )
    return info
