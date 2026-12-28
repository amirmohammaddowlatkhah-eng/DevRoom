# DevRoom — app/updater/downloader.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Download, minisign-signature verification and SHA-256 checks of release assets."""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any, Callable, Optional

from app.updater.checker import USER_AGENT

log = logging.getLogger("devroom.updater")

CHUNK_SIZE = 256 * 1024

ProgressCallback = Optional[Callable[[int, int], None]]
CancelCallback = Optional[Callable[[], bool]]


class DownloadCancelled(Exception):
    """Raised when the user cancels an in-progress download.

    The partial ``.part`` file is intentionally kept so the next attempt can
    resume with an HTTP ``Range`` request instead of starting over.
    """


def sha256_file(path: Path) -> str:
    """Return the lowercase hex SHA-256 of a file."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fetch_text(url: str, timeout: float = 15.0) -> str:
    """Download a small text asset (checksums / signature)."""
    import requests

    response = requests.get(
        url,
        headers={"User-Agent": USER_AGENT},
        timeout=timeout,
    )
    response.raise_for_status()
    return response.text


def parse_checksums(text: str) -> dict[str, str]:
    """Parse a ``sha256sum``-style checksums file → ``{filename: sha256}``."""
    result: dict[str, str] = {}
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        digest, name = parts[0].strip().lower(), parts[1].strip().lstrip("*").strip()
        if len(digest) == 64 and name:
            result[name] = digest
    return result


def fetch_checksums(url: str, timeout: float = 15.0) -> dict[str, str]:
    """Download a ``sha256sum``-style checksums file → ``{filename: sha256}``."""
    return parse_checksums(fetch_text(url, timeout=timeout))


def fetch_signed_checksums(
    checksums_url: str,
    signature_url: str,
    *,
    timeout: float = 15.0,
    public_key_text: Optional[str] = None,
) -> dict[str, str]:
    """Download checksums + detached minisign signature and verify FIRST.

    The signature is checked against the hardcoded DevRoom public key before
    the checksums text is parsed or trusted in any way.  Raises
    :class:`app.updater.minisign.MinisignError` on any signature problem.
    """
    from app.updater.minisign import MinisignError, verify_minisign_data

    if not signature_url:
        raise MinisignError("release has no checksums.txt.minisig signature asset")
    if public_key_text is None:
        from app.version import MINISIGN_PUBLIC_KEY

        public_key_text = MINISIGN_PUBLIC_KEY
    # Download both raw files, but do not parse the checksums until the
    # detached signature over the exact downloaded bytes has verified.
    signature_text = fetch_text(signature_url, timeout=timeout)
    checksums_text = fetch_text(checksums_url, timeout=timeout)
    verify_minisign_data(checksums_text.encode("utf-8"), signature_text, public_key_text)
    return parse_checksums(checksums_text)


def _is_cancelled(cancel: CancelCallback) -> bool:
    if cancel is None:
        return False
    try:
        return bool(cancel())
    except Exception:  # noqa: BLE001 — a broken callback must not break downloads
        return False


def _hash_existing(path: Path, cancel: CancelCallback = None) -> Any:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            if _is_cancelled(cancel):
                raise DownloadCancelled("Update download cancelled by the user.")
            chunk = handle.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest


def download_file(
    url: str,
    dest: Path,
    expected_sha256: Optional[str] = None,
    progress: ProgressCallback = None,
    timeout: tuple[float, float] = (10.0, 60.0),
    *,
    cancel: CancelCallback = None,
    resume: bool = True,
) -> Path:
    """Stream ``url`` into ``dest``, resuming a partial file and verifying SHA-256.

    Bytes are written to ``dest.part`` first; the file only appears at ``dest``
    once the hash matches, so an interrupted or tampered download can never be
    installed.  A cancelled or interrupted download keeps ``dest.part``; the
    next call sends ``Range: bytes=<size>-`` and appends the remaining chunks
    when the server supports it (GitHub releases do), otherwise it safely
    restarts from zero.
    """
    import requests

    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    if _is_cancelled(cancel):
        raise DownloadCancelled("Update download cancelled by the user.")

    offset = 0
    if resume and part.is_file():
        try:
            offset = part.stat().st_size
        except OSError:
            offset = 0

    headers = {"User-Agent": USER_AGENT}
    if offset > 0:
        headers["Range"] = f"bytes={offset}-"

    with requests.get(
        url,
        headers=headers,
        stream=True,
        timeout=timeout,
    ) as response:
        if offset > 0 and response.status_code == 416:
            # The server no longer has that range (file replaced/truncated):
            # discard the stale partial file and start cleanly once.
            response.close()
            try:
                part.unlink()
            except OSError:
                pass
            return download_file(
                url,
                dest,
                expected_sha256,
                progress,
                timeout,
                cancel=cancel,
                resume=False,
            )

        response.raise_for_status()
        if offset > 0 and response.status_code != 206:
            # Server ignored the Range header: restart from byte zero.
            offset = 0
        mode = "ab" if offset > 0 else "wb"
        remaining = int(response.headers.get("Content-Length") or 0)
        total = offset + remaining if offset > 0 and remaining > 0 else remaining
        digest = _hash_existing(part, cancel) if offset > 0 else hashlib.sha256()
        downloaded = offset

        with part.open(mode) as handle:
            for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
                if _is_cancelled(cancel):
                    raise DownloadCancelled("Update download cancelled by the user.")
                if not chunk:
                    continue
                handle.write(chunk)
                digest.update(chunk)
                downloaded += len(chunk)
                if progress is not None:
                    try:
                        progress(downloaded, total)
                    except Exception:  # noqa: BLE001 — UI callback must never break download
                        pass

    if _is_cancelled(cancel):
        raise DownloadCancelled("Update download cancelled by the user.")

    actual = digest.hexdigest()
    if expected_sha256 and actual.lower() != expected_sha256.strip().lower():
        try:
            part.unlink()
        except OSError:
            pass
        raise ValueError(
            f"SHA-256 mismatch for {dest.name}: expected {expected_sha256}, got {actual}"
        )

    part.replace(dest)
    log.info("Downloaded %s (%d bytes, sha256=%s)", dest.name, downloaded, actual[:12])
    return dest
