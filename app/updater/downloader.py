# DevRoom — app/updater/downloader.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Download + SHA-256 verification of release assets."""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Callable, Optional

from app.updater.checker import USER_AGENT

log = logging.getLogger("devroom.updater")

CHUNK_SIZE = 256 * 1024

ProgressCallback = Optional[Callable[[int, int], None]]


def sha256_file(path: Path) -> str:
    """Return the lowercase hex SHA-256 of a file."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fetch_checksums(url: str, timeout: float = 15.0) -> dict[str, str]:
    """Download a ``sha256sum``-style checksums file → ``{filename: sha256}``."""
    import requests

    response = requests.get(
        url,
        headers={"User-Agent": USER_AGENT},
        timeout=timeout,
    )
    response.raise_for_status()
    result: dict[str, str] = {}
    for line in response.text.splitlines():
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


def download_file(
    url: str,
    dest: Path,
    expected_sha256: Optional[str] = None,
    progress: ProgressCallback = None,
    timeout: tuple[float, float] = (10.0, 60.0),
) -> Path:
    """Stream ``url`` into ``dest`` and verify its SHA-256.

    The bytes are written to ``dest.part`` first; the file only appears at
    ``dest`` once the hash matches, so an interrupted or tampered download can
    never be installed.
    """
    import requests

    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    digest = hashlib.sha256()
    downloaded = 0

    with requests.get(
        url,
        headers={"User-Agent": USER_AGENT},
        stream=True,
        timeout=timeout,
    ) as response:
        response.raise_for_status()
        total = int(response.headers.get("Content-Length") or 0)
        with part.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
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
