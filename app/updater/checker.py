# DevRoom — app/updater/checker.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Ask GitHub Releases for the latest DevRoom release and compare versions."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Optional

from app.version import (
    APP_NAME,
    APP_VERSION,
    CHECKSUMS_ASSET_NAME,
    GITHUB_LATEST_API,
    GITHUB_OWNER,
    GITHUB_REPO,
)
from app.updater.versioning import is_newer, normalize_version

log = logging.getLogger("devroom.updater")

USER_AGENT = f"{APP_NAME}-Updater/{APP_VERSION} (+https://github.com/{GITHUB_OWNER}/{GITHUB_REPO})"
_INSTALLER_RE = re.compile(r"^DevRoom-Setup-(?P<ver>.+)\.exe$", re.IGNORECASE)


@dataclass
class ReleaseInfo:
    """Everything the updater needs to know about a newer release."""

    version: str
    tag: str
    notes: str = ""
    page_url: str = ""
    installer_name: Optional[str] = None
    installer_url: Optional[str] = None
    installer_size: int = 0
    checksums_url: Optional[str] = None
    published_at: str = ""


@dataclass
class CheckResponse:
    """Result of one update check.

    status is one of: ``update``, ``latest``, ``not_modified``, ``error``.
    """

    status: str
    release: Optional[ReleaseInfo] = None
    etag: Optional[str] = None
    http_status: Optional[int] = None
    error: str = ""


def _session():
    import requests  # imported lazily so the app can start without network libs

    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
    )
    return session


def _pick_installer(assets: list[dict], version: str) -> tuple[Optional[dict], Optional[dict]]:
    """Choose the installer asset for ``version`` and the checksums asset."""
    installer = None
    expected = f"devroom-setup-{version}.exe".lower()
    fallbacks: list[tuple[tuple[int, int], dict]] = []
    checksums = None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        lname = name.lower()
        if lname == CHECKSUMS_ASSET_NAME.lower():
            checksums = asset
            continue
        match = _INSTALLER_RE.match(name)
        if not match or not lname.endswith(".exe") or lname.endswith(".exe.blockmap"):
            continue
        if lname == expected:
            installer = asset
        else:
            asset_ver = normalize_version(match.group("ver"))
            cur_ver = normalize_version(version)
            priority = 0 if asset_ver == cur_ver else 1
            fallbacks.append(((priority, -int(asset.get("size") or 0)), asset))
    if installer is None and fallbacks:
        fallbacks.sort(key=lambda pair: pair[0])
        installer = fallbacks[0][1]
    return installer, checksums


def fetch_latest_release(
    etag: Optional[str] = None,
    timeout: float = 10.0,
    *,
    channel: str = "stable",
) -> CheckResponse:
    """Fetch the newest release and decide whether an update is available.

    ``stable`` uses ``/releases/latest`` and ignores pre-releases.  ``beta``
    reads the releases list and accepts the newest pre-release as well.  The
    request is always unconditional: GitHub's ETag for the latest endpoint has
    been observed to stay the same after a new release is published.
    """
    beta = str(channel or "stable").strip().lower() in ("beta", "nightly", "prerelease")
    data: Optional[dict] = None
    new_etag: Optional[str] = etag
    try:
        session = _session()
        if beta:
            url = GITHUB_LATEST_API.rsplit("/latest", 1)[0]
            response = session.get(url, headers=None, timeout=timeout)
        else:
            response = session.get(GITHUB_LATEST_API, headers=None, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 — network errors are expected (offline)
        log.info("Update check skipped (network error): %s", exc)
        return CheckResponse(status="error", error=str(exc))

    if beta and response.status_code == 200:
        try:
            raw = response.json()
        except Exception as exc:  # noqa: BLE001
            return CheckResponse(status="error", error=f"Invalid JSON: {exc}")
        if isinstance(raw, list):
            candidates = [
                item for item in raw
                if isinstance(item, dict) and not item.get("draft")
            ]
            data = candidates[0] if candidates else None
        elif isinstance(raw, dict):
            data = raw
        if data is None:
            return CheckResponse(status="latest", etag=None, http_status=200)
        new_etag = None
    else:
        if response.status_code == 304:
            # Should not happen for an unconditional request; never report a
            # stale cache as "up to date".
            log.warning("Update check got an unexpected HTTP 304.")
            return CheckResponse(
                status="error", http_status=304, error="Unexpected HTTP 304 Not Modified"
            )
        if response.status_code == 404:
            # No published release yet — treat as "up to date".
            return CheckResponse(status="latest", http_status=404)
        if response.status_code != 200:
            log.info("Update check failed: HTTP %s", response.status_code)
            return CheckResponse(
                status="error", http_status=response.status_code, error=f"HTTP {response.status_code}"
            )
        try:
            data = response.json()
        except Exception as exc:  # noqa: BLE001
            return CheckResponse(status="error", error=f"Invalid JSON: {exc}")
        new_etag = response.headers.get("ETag") or etag

    if not isinstance(data, dict) or data.get("draft") or (data.get("prerelease") and not beta):
        return CheckResponse(status="latest", etag=new_etag, http_status=200)

    tag = str(data.get("tag_name") or "").strip()
    version = normalize_version(tag)
    if not version or not is_newer(version, APP_VERSION):
        return CheckResponse(status="latest", etag=new_etag, http_status=200)

    assets = data.get("assets") or []
    installer, checksums = _pick_installer(assets, version)
    info = ReleaseInfo(
        version=version,
        tag=tag,
        notes=str(data.get("body") or "").strip(),
        page_url=str(data.get("html_url") or ""),
        installer_name=str(installer.get("name")) if installer else None,
        installer_url=str(installer.get("browser_download_url")) if installer else None,
        installer_size=int(installer.get("size") or 0) if installer else 0,
        checksums_url=str(checksums.get("browser_download_url")) if checksums else None,
        published_at=str(data.get("published_at") or ""),
    )
    return CheckResponse(status="update", release=info, etag=new_etag, http_status=200)
