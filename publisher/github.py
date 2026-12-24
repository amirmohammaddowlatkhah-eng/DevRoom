# DevRoom — publisher/github.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Minimal GitHub REST API client used by the Release Publisher.

Only the endpoints needed to publish a release are wrapped.  The token can come
from the publisher's settings, the ``GITHUB_TOKEN`` / ``GH_TOKEN`` environment
variables, or an existing GitHub CLI login (``gh auth token``).
"""
from __future__ import annotations

import os
from typing import Any, Optional

import requests

from app.version import APP_NAME
from publisher.toolchain import gh_auth_token

API_ROOT = "https://api.github.com"
USER_AGENT = f"{APP_NAME}-ReleasePublisher"
API_VERSION = "2022-11-28"

# Checks that a token can use to publish releases (shown in the UI).
REQUIRED_SCOPES = ("repo",)
RECOMMENDED_SCOPES = ("workflow",)


class GitHubError(RuntimeError):
    """An error returned by the GitHub API (or the network)."""

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.message = message
        self.status = status


def resolve_token(entered: str = "") -> tuple[str, str]:
    """Return ``(token, source)``.

    Order: the token typed in the publisher → ``GITHUB_TOKEN`` → ``GH_TOKEN`` →
    ``gh auth token`` (GitHub CLI login).
    """
    token = (entered or "").strip()
    if token:
        return token, "publisher settings"
    for env_name in ("GITHUB_TOKEN", "GH_TOKEN"):
        value = os.environ.get(env_name, "").strip()
        if value:
            return value, f"{env_name} environment variable"
    cli = gh_auth_token()
    if cli:
        return cli, "GitHub CLI (gh auth token)"
    return "", ""


class GitHubClient:
    """Small wrapper around the GitHub REST API for one repository."""

    def __init__(self, token: str, owner: str, repo: str, timeout: float = 30.0, session: Any = None):
        self.token = (token or "").strip()
        self.owner = (owner or "").strip()
        self.repo = (repo or "").strip()
        self.timeout = timeout
        self.session = session or requests.Session()

    # ── plumbing ─────────────────────────────────────────────────────────
    def _url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        return API_ROOT + path

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": USER_AGENT,
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        ok: tuple[int, ...] = (200, 201, 204),
        allow_404: bool = False,
    ) -> Any:
        try:
            response = self.session.request(
                method,
                self._url(path),
                headers=self._headers(),
                params=params,
                json=json_body,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise GitHubError(f"Network error while calling GitHub: {exc}") from exc

        if response.status_code == 404 and allow_404:
            return None
        if response.status_code not in ok:
            message = ""
            try:
                payload = response.json()
                if isinstance(payload, dict):
                    message = str(payload.get("message") or "")
                    errors = payload.get("errors")
                    if errors:
                        message += f" ({errors})"
            except Exception:  # noqa: BLE001
                message = (response.text or "")[:200]
            raise GitHubError(
                f"GitHub API {method} {path} failed with HTTP {response.status_code}: {message or 'unknown error'}",
                status=response.status_code,
            )
        if response.status_code == 204 or not (response.text or "").strip():
            return None
        try:
            return response.json()
        except ValueError:
            return None

    def _repo_path(self, suffix: str = "") -> str:
        return f"/repos/{self.owner}/{self.repo}{suffix}"

    # ── account / repository ─────────────────────────────────────────────
    def get_user(self) -> dict[str, Any]:
        data = self._request("GET", "/user")
        return data if isinstance(data, dict) else {}

    def get_repo(self) -> Optional[dict[str, Any]]:
        data = self._request("GET", self._repo_path(), allow_404=True)
        return data if isinstance(data, dict) else None

    def check_scopes(self) -> tuple[Optional[list[str]], str]:
        """Best-effort OAuth scopes of the token (``X-OAuth-Scopes`` header).

        Returns ``(scopes, note)``.  Fine-grained tokens return ``(None, note)``.
        """
        try:
            response = self.session.request(
                "GET", self._url("/user"), headers=self._headers(), timeout=self.timeout
            )
            header = response.headers.get("X-OAuth-Scopes")
            if header is not None:
                scopes = [s.strip() for s in header.split(",") if s.strip()]
                return scopes, ""
            return None, "fine-grained token (scopes are managed on GitHub)"
        except Exception as exc:  # noqa: BLE001
            return None, f"could not read scopes: {exc}"

    def update_repo(self, payload: dict[str, Any]) -> dict[str, Any]:
        data = self._request("PATCH", self._repo_path(), json_body=payload)
        return data if isinstance(data, dict) else {}

    def replace_topics(self, topics: list[str]) -> dict[str, Any]:
        data = self._request("PUT", self._repo_path("/topics"), json_body={"names": list(topics)})
        return data if isinstance(data, dict) else {}

    # ── releases ─────────────────────────────────────────────────────────
    def get_release_by_tag(self, tag: str) -> Optional[dict[str, Any]]:
        data = self._request("GET", self._repo_path(f"/releases/tags/{tag}"), allow_404=True)
        return data if isinstance(data, dict) else None

    def list_releases(self, per_page: int = 100) -> list[dict[str, Any]]:
        """All releases of the repository (drafts included when authenticated)."""
        data = self._request("GET", self._repo_path("/releases"), params={"per_page": per_page})
        return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []

    # ── GitHub Pages (part of the "take everything offline" switch) ──────
    def get_pages(self) -> Optional[dict[str, Any]]:
        data = self._request("GET", self._repo_path("/pages"), allow_404=True)
        return data if isinstance(data, dict) else None

    def delete_pages(self) -> None:
        self._request("DELETE", self._repo_path("/pages"), ok=(204, 404))

    def create_pages(self, payload: dict[str, Any]) -> dict[str, Any]:
        data = self._request("POST", self._repo_path("/pages"), json_body=payload, ok=(201, 409))
        return data if isinstance(data, dict) else {}

    def find_release(self, tag: str) -> Optional[dict[str, Any]]:
        """Find a release by tag, including drafts (``/releases/tags`` skips drafts)."""
        release = self.get_release_by_tag(tag)
        if release is not None:
            return release
        releases = self._request("GET", self._repo_path("/releases"), params={"per_page": 50})
        if isinstance(releases, list):
            for item in releases:
                if isinstance(item, dict) and item.get("tag_name") == tag:
                    return item
        return None

    def create_release(self, payload: dict[str, Any]) -> dict[str, Any]:
        data = self._request("POST", self._repo_path("/releases"), json_body=payload)
        return data if isinstance(data, dict) else {}

    def update_release(self, release_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        data = self._request("PATCH", self._repo_path(f"/releases/{release_id}"), json_body=payload)
        return data if isinstance(data, dict) else {}

    # ── actions (workflow runs) ──────────────────────────────────────────
    def list_workflow_runs(self, head_sha: str | None = None, per_page: int = 30) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"per_page": per_page}
        if head_sha:
            params["head_sha"] = head_sha
        data = self._request("GET", self._repo_path("/actions/runs"), params=params)
        runs = data.get("workflow_runs", []) if isinstance(data, dict) else []
        return [r for r in runs if isinstance(r, dict)]

    def get_workflow_run(self, run_id: int) -> dict[str, Any]:
        data = self._request("GET", self._repo_path(f"/actions/runs/{run_id}"))
        return data if isinstance(data, dict) else {}

    def list_run_jobs(self, run_id: int) -> list[dict[str, Any]]:
        data = self._request("GET", self._repo_path(f"/actions/runs/{run_id}/jobs"), params={"per_page": 100})
        jobs = data.get("jobs", []) if isinstance(data, dict) else []
        return [j for j in jobs if isinstance(j, dict)]
