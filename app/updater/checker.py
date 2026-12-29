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
    CHECKSUMS_SIGNATURE_ASSET_NAME,
    GITHUB_LATEST_API,
    GITHUB_OWNER,
    GITHUB_REPO,
)
from app.updater.versioning import (
    is_newer,
    normalize_version,
    parse_version,
    version_key,
)

log = logging.getLogger("devroom.updater")

USER_AGENT = f"{APP_NAME}-Updater/{APP_VERSION} (+https://github.com/{GITHUB_OWNER}/{GITHUB_REPO})"
_INSTALLER_RE = re.compile(r"^DevRoom-Setup-(?P<ver>.+)\.exe$", re.IGNORECASE)
_DELTA_RE = re.compile(
    r"^DevRoom-Delta-(?P<from>.+?)-to-(?P<to>.+)\.zip$", re.IGNORECASE
)
_MANDATORY_MARKERS = ("[mandatory]", "[required]", "<!-- mandatory -->")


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
    signature_url: Optional[str] = None
    published_at: str = ""
    mandatory: bool = False
    delta_name: Optional[str] = None
    delta_url: Optional[str] = None
    delta_size: int = 0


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


def _select_newest_candidate(candidates: list[dict]) -> Optional[dict]:
    """Pick the highest non-draft release from GitHub's ``/releases`` list.

    GitHub orders releases by creation time, not by version, so a stable
    release created after a newer beta would otherwise hide that beta.
    """
    best: Optional[dict] = None
    best_key: Optional[tuple] = None
    for item in candidates:
        parsed = parse_version(item.get("tag_name"))
        if parsed is None:
            continue
        numbers, prerelease = parsed
        rank = (numbers, 0 if prerelease else 1)
        # On equal version/rank keep the first (most recently created) entry.
        if best_key is None or rank > best_key:
            best, best_key = item, rank
    return best if best is not None else (candidates[0] if candidates else None)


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


def _pick_installer(
    assets: list[dict], version: str
) -> tuple[Optional[dict], Optional[dict], Optional[dict]]:
    """Choose the installer, checksums and checksums-signature assets."""
    installer = None
    expected = f"devroom-setup-{version}.exe".lower()
    fallbacks: list[tuple[tuple[int, int], dict]] = []
    checksums = None
    signature = None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        lname = name.lower()
        if lname == CHECKSUMS_SIGNATURE_ASSET_NAME.lower():
            signature = asset
            continue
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
    return installer, checksums, signature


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
            data = _select_newest_candidate(candidates)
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
    # Keep the pre-release tag for identity/comparison: v0.0.9-beta is not
    # the same release as v0.0.9 (the latter is still offered as an upgrade).
    version = version_key(tag)
    if not version or not is_newer(version, APP_VERSION):
        return CheckResponse(status="latest", etag=new_etag, http_status=200)

    assets = data.get("assets") or []
    installer, checksums, signature = _pick_installer(assets, version)
    delta = _pick_delta(assets, version)
    body = str(data.get("body") or "").strip()
    name = str(data.get("name") or "")
    lowered = f"{name}\n{body}".lower()
    info = ReleaseInfo(
        version=version,
        tag=tag,
        notes=body,
        page_url=str(data.get("html_url") or ""),
        installer_name=str(installer.get("name")) if installer else None,
        installer_url=str(installer.get("browser_download_url")) if installer else None,
        installer_size=int(installer.get("size") or 0) if installer else 0,
        checksums_url=str(checksums.get("browser_download_url")) if checksums else None,
        signature_url=str(signature.get("browser_download_url")) if signature else None,
        published_at=str(data.get("published_at") or ""),
        mandatory=any(marker in lowered for marker in _MANDATORY_MARKERS),
        delta_name=str(delta.get("name")) if delta else None,
        delta_url=str(delta.get("browser_download_url")) if delta else None,
        delta_size=int(delta.get("size") or 0) if delta else 0,
    )
    return CheckResponse(status="update", release=info, etag=new_etag, http_status=200)


def _pick_delta(assets: list[dict], version: str) -> Optional[dict]:
    """Find an optional delta patch from the running version to ``version``."""
    want_from = normalize_version(APP_VERSION)
    want_to = normalize_version(version)
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        match = _DELTA_RE.match(name)
        if not match:
            continue
        if (
            normalize_version(match.group("from")) == want_from
            and normalize_version(match.group("to")) == want_to
        ):
            return asset
    return None
