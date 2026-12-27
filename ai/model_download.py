"""Resumable model download with incremental SHA-256 verification.

The partial file is kept as ``<dest>.part``.  A new call resumes with an HTTP
``Range`` request; if the server ignores Range the download restarts cleanly.
The final file only appears once the hash matches (when a hash is given).
"""
from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)
CHUNK_SIZE = 256 * 1024
ProgressCallback = Optional[Callable[[int, int], None]]


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_with_resume(
    url: str,
    dest: Path | str,
    *,
    expected_sha256: Optional[str] = None,
    progress: ProgressCallback = None,
    timeout: tuple[float, float] = (10.0, 120.0),
    session=None,
) -> Path:
    """Download ``url`` into ``dest``, resuming an existing ``.part`` file."""
    import requests

    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")

    if dest.is_file() and expected_sha256:
        if sha256_of(dest).lower() == str(expected_sha256).strip().lower():
            logger.info("Reusing verified download %s", dest.name)
            return dest

    offset = part.stat().st_size if part.is_file() else 0
    getter = session.get if session is not None else requests.get
    headers = {"Range": f"bytes={offset}-"} if offset > 0 else {}
    with getter(url, headers=headers, stream=True, timeout=timeout) as response:
        if getattr(response, "status_code", 200) == 416 and offset > 0:
            # Stale/oversized partial file: start over.
            part.unlink(missing_ok=True)
            return download_with_resume(
                url, dest, expected_sha256=expected_sha256, progress=progress,
                timeout=timeout, session=session,
            )
        response.raise_for_status()
        status = int(getattr(response, "status_code", 200) or 200)
        resumed = status == 206 and offset > 0
        if not resumed:
            offset = 0
        length = int(response.headers.get("Content-Length") or 0)
        total = offset + length if length else 0
        digest = hashlib.sha256()
        mode = "ab" if resumed else "wb"
        if resumed:
            with part.open("rb") as existing:
                for chunk in iter(lambda: existing.read(CHUNK_SIZE), b""):
                    digest.update(chunk)
        done = offset
        with part.open(mode) as handle:
            for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
                if not chunk:
                    continue
                handle.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if progress is not None:
                    try:
                        progress(done, total)
                    except Exception:  # noqa: BLE001 — UI callback must not break download
                        pass

    actual = digest.hexdigest()
    if expected_sha256 and actual.lower() != str(expected_sha256).strip().lower():
        try:
            part.unlink()
        except OSError:
            pass
        raise ValueError(
            f"SHA-256 mismatch for {dest.name}: expected {expected_sha256}, got {actual}"
        )
    os.replace(part, dest)
    logger.info("Downloaded %s (%d bytes, sha256=%s)", dest.name, done, actual[:12])
    return dest
