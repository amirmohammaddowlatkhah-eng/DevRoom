# DevRoom — AI-Native Python IDE
# Copyright (c) DevRoom Contributors
# Licensed under the GNU General Public License v3.0 (see LICENSE).
# Free & open source — forever. "MADE IN IRAN! · Created by SoloDev"
"""
Single source of truth for the DevRoom version and release channel.

Everything (UI, Windows exe metadata, installer, updater, CI) reads the
version from here so a release is bumped in exactly one place.

Version format:  MAJOR.MINOR.PATCH   (SemVer, e.g. "0.0.1")
Git tag format:  vMAJOR.MINOR.PATCH  (e.g. "v0.0.1")
"""
from __future__ import annotations

APP_NAME = "DevRoom"

# ── Current version ──────────────────────────────────────────────────────
APP_VERSION = "0.0.8"
APP_VERSION_NUMERIC = (0, 0, 8, 0)   # Windows FILEVERSION / PRODUCTVERSION

# ── Release channel (GitHub) ─────────────────────────────────────────────
GITHUB_OWNER = "amirmohammaddowlatkhah-eng"
GITHUB_REPO = "DevRoom"
GITHUB_REPO_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}"
GITHUB_RELEASES_PAGE = f"{GITHUB_REPO_URL}/releases"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases"
GITHUB_LATEST_API = f"{GITHUB_RELEASES_API}/latest"

# Release asset naming convention (produced by .github/workflows/release.yml)
INSTALLER_ASSET_TEMPLATE = "DevRoom-Setup-{version}.exe"
CHECKSUMS_ASSET_NAME = "checksums.txt"
CHECKSUMS_SIGNATURE_ASSET_NAME = "checksums.txt.minisig"

# Minisign public key used by the auto-updater to authenticate checksums.txt.
# The matching secret key is stored only in the GitHub Actions secret
# MINISIGN_SECRET_KEY (never in the repository). Rotating the key means
# updating this string and the secret together.
MINISIGN_PUBLIC_KEY = (
    "untrusted comment: minisign public key 4412B7A512C3A316\n"
    "RWQWo8MSpbcSRICzZALn+wpYQkv2XxHbv43sh3c8Yr4EzZNfXlGtCmvY\n"
)

# Shown in the About dialog and installer metadata.
TAGLINE = "MADE IN IRAN! · Created by SoloDev"
COPYRIGHT = "Copyright (c) DevRoom Contributors · GPL-3.0-or-later"
