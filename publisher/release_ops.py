# DevRoom — publisher/release_ops.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Core logic of the Release Publisher (no Qt imports — unit-testable).

``run_release()`` performs the whole "one button" release pipeline:

    bump app/version.py  →  update CHANGELOG.md  →  snapshot the whole project
    into V<version>/  →  commit + push + tag  →  wait for the Release workflow
    →  finalise the GitHub Release page texts  →  update repo metadata
"""
from __future__ import annotations

import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from app.version import CHECKSUMS_ASSET_NAME, INSTALLER_ASSET_TEMPLATE, TAGLINE
from publisher.github import GitHubClient
from publisher.settings import parse_topics
from publisher.toolchain import find_git, run_cmd

LogFn = Callable[[str], None]
WaitFn = Callable[[float], None]

_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_SNAPSHOT_DIR_RE = re.compile(r"^v?\d+(\.\d+)+$", re.IGNORECASE)
_EXCLUDED_DIRS = {
    ".git", "output", "build", "dist", "__pycache__", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".venv", "venv", "env", ".idea", ".vscode", "node_modules",
    "htmlcov", "team_data", "models",
}
_EXCLUDED_SUFFIXES = (".pyc", ".pyo", ".log", ".zip", ".part", ".gguf", ".db")
_EXCLUDED_FILES = {".coverage", "thumbs.db", ".ds_store", "desktop.ini"}


class ReleaseError(RuntimeError):
    """A user-facing failure of the release pipeline."""


# ── versions ─────────────────────────────────────────────────────────────
def normalize_version_input(value: str) -> str:
    """Validate ``value`` as ``MAJOR.MINOR.PATCH`` (an optional leading ``v`` is stripped)."""
    version = str(value or "").strip().lstrip("vV")
    if not _VERSION_RE.match(version):
        raise ReleaseError(f"Invalid version '{value}'. Use MAJOR.MINOR.PATCH, for example 0.0.3.")
    return version


def next_patch(version: str) -> str:
    """``1.2.3`` → ``1.2.4``."""
    major, minor, patch = (int(p) for p in normalize_version_input(version).split("."))
    return f"{major}.{minor}.{patch + 1}"


def bump_version_py(text: str, version: str) -> str:
    """Return ``app/version.py`` content with APP_VERSION / APP_VERSION_NUMERIC bumped."""
    version = normalize_version_input(version)
    major, minor, patch = (int(p) for p in version.split("."))
    version_re = re.compile(r'^(APP_VERSION\s*=\s*)"[^"]*"', re.MULTILINE)
    numeric_re = re.compile(r"^(APP_VERSION_NUMERIC\s*=\s*)\([^)]*\)", re.MULTILINE)
    if not version_re.search(text) or not numeric_re.search(text):
        raise ReleaseError("app/version.py does not contain APP_VERSION / APP_VERSION_NUMERIC definitions.")
    text = version_re.sub(lambda m: f'{m.group(1)}"{version}"', text, count=1)
    text = numeric_re.sub(lambda m: f"{m.group(1)}({major}, {minor}, {patch}, 0)", text, count=1)
    return text


# ── changelog ────────────────────────────────────────────────────────────
_HEADING_RE = re.compile(r"^##\s+\[?v?([0-9][0-9A-Za-z.\-]*)\]?")
_LINK_RE = re.compile(r"^\[([^\]]+)\]:\s+(\S+)\s*$")


def extract_changelog_section(text: str, version: str) -> str:
    """Return the markdown body of ``## [version]`` inside ``text`` (or '')."""
    try:
        wanted = normalize_version_input(version)
    except ReleaseError:
        return ""
    collected: list[str] = []
    inside = False
    for line in (text or "").replace("\r\n", "\n").split("\n"):
        if line.startswith("## "):
            if inside:
                break
            match = _HEADING_RE.match(line)
            if match and match.group(1).lstrip("vV") == wanted:
                inside = True
            continue
        if inside:
            collected.append(line)
    return "\n".join(collected).strip()


def _split_changelog(text: str) -> tuple[list[str], list[str]]:
    """Split a changelog into body lines and trailing link-reference lines."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    heading_idx = [i for i, line in enumerate(lines) if line.startswith("## ")]
    after_headings = (heading_idx[-1] + 1) if heading_idx else 0
    link_idx = [i for i in range(after_headings, len(lines)) if _LINK_RE.match(lines[i].strip())]
    if not link_idx:
        return lines, []
    first = link_idx[0]
    tail = [ln.strip() for ln in lines[first:] if ln.strip() and _LINK_RE.match(ln.strip())]
    return lines[:first], tail


def upsert_changelog(
    text: str,
    version: str,
    date_str: str,
    notes: str,
    owner: str = "",
    repo: str = "",
) -> str:
    """Insert or replace the ``## [version] - date`` section of CHANGELOG.md."""
    version = normalize_version_input(version)
    notes = (notes or "").strip()
    if not notes:
        raise ReleaseError("Release notes cannot be empty — they become the CHANGELOG entry.")
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        raw = "# Changelog\n\nAll notable changes to this project are documented in this file.\n"
    body, links = _split_changelog(raw)

    block = [f"## [{version}] - {date_str}", ""] + notes.split("\n") + [""]

    headings = [i for i, line in enumerate(body) if line.startswith("## ")]
    existing = None
    unreleased = None
    for idx, start in enumerate(headings):
        match = _HEADING_RE.match(body[start])
        end = headings[idx + 1] if idx + 1 < len(headings) else len(body)
        if match and match.group(1).lstrip("vV") == version:
            existing = (start, end)
        if body[start].strip().lower().startswith("## [unreleased"):
            unreleased = (start, end)

    if existing is not None:
        start, end = existing
        body = body[:start] + block + body[end:]
    else:
        if unreleased is not None:
            pos = unreleased[1]
        elif headings:
            pos = headings[0]
        else:
            pos = len(body)
        head = body[:pos]
        while head and not head[-1].strip():
            head.pop()
        tail = body[pos:]
        body = head + ([""] if head else []) + block + tail
        while body and not body[-1].strip():
            body.pop()

    while body and not body[-1].strip():
        body.pop()

    result = "\n".join(body)
    if links:
        repo_url = f"https://github.com/{owner}/{repo}" if owner and repo else ""
        new_links: list[str] = []
        version_line = f"[{version}]: {repo_url}/releases/tag/v{version}" if repo_url else ""
        inserted = False
        for line in links:
            match = _LINK_RE.match(line)
            if not match:
                continue
            name, url = match.group(1), match.group(2)
            if name == version:
                continue
            if name.lower() == "unreleased":
                if repo_url:
                    url = f"{repo_url}/compare/v{version}...HEAD"
                new_links.append(f"[Unreleased]: {url}")
                continue
            if not inserted and version_line:
                new_links.append(version_line)
                inserted = True
            new_links.append(f"[{name}]: {url}")
        if version_line and not inserted:
            new_links.append(version_line)
        result = result + "\n\n" + "\n".join(new_links)
    return result.rstrip("\n") + "\n"


# ── release page texts ───────────────────────────────────────────────────
def format_template(text: str, values: dict[str, str]) -> str:
    """Replace ``{name}`` placeholders without touching other braces in markdown."""
    result = str(text or "")
    for key, value in values.items():
        result = result.replace("{" + key + "}", str(value))
    return result


def compose_release_body(
    notes: str,
    footer: str,
    *,
    version: str,
    tag: str = "",
    owner: str = "",
    repo: str = "",
    installer_name: str | None = None,
) -> str:
    """Final GitHub Release body: notes + footer with placeholders filled in."""
    version = str(version or "").strip().lstrip("vV") or "0.0.0"
    tag = tag or f"v{version}"
    installer = installer_name or INSTALLER_ASSET_TEMPLATE.format(version=version)
    values = {
        "version": version,
        "tag": tag,
        "installer": installer,
        "checksums": CHECKSUMS_ASSET_NAME,
        "owner": owner,
        "repo": repo,
        "repo_url": f"https://github.com/{owner}/{repo}" if owner and repo else "",
        "tagline": TAGLINE,
    }
    parts = [str(notes or "").strip()]
    footer_text = format_template(footer, values).strip()
    if footer_text:
        parts.append(footer_text)
    return "\n\n".join(p for p in parts if p).strip() + "\n"


# ── project snapshots (V<version>/) ──────────────────────────────────────
def _snapshot_ignore(root: Path):
    def ignore(dirpath: str, names: list[str]) -> set[str]:
        rel = Path(dirpath).resolve().relative_to(root)
        ignored: set[str] = set()
        for name in names:
            lname = name.lower()
            if (Path(dirpath) / name).is_dir():
                if lname in _EXCLUDED_DIRS or _SNAPSHOT_DIR_RE.match(name):
                    ignored.add(name)
                elif rel.parts[:1] == ("resources",) and lname.startswith("llama-"):
                    ignored.add(name)
            elif lname in _EXCLUDED_FILES or lname.endswith(_EXCLUDED_SUFFIXES):
                ignored.add(name)
        return ignored

    return ignore


def snapshot_project(root: str | Path, version: str, dest: str | Path | None = None) -> Path:
    """Copy the whole project (including this publisher) into ``root/V<version>/``."""
    root_path = Path(root).resolve()
    version = normalize_version_input(version)
    target = Path(dest).resolve() if dest else root_path / f"V{version}"
    if target == root_path:
        raise ReleaseError("Snapshot folder cannot be the project root itself.")
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(root_path, target, ignore=_snapshot_ignore(root_path))
    return target


def list_snapshots(root: str | Path) -> list[Path]:
    """Existing ``V<version>`` snapshot folders, newest version first."""
    root_path = Path(root)

    def key(path: Path):
        try:
            return tuple(int(p) for p in path.name[1:].split("."))
        except ValueError:
            return (0,)

    found = [p for p in root_path.iterdir() if p.is_dir() and re.match(r"^V\d+\.\d+\.\d+$", p.name)]
    return sorted(found, key=key, reverse=True)


# ── release request ──────────────────────────────────────────────────────
@dataclass
class ReleaseRequest:
    root: str | Path
    version: str
    title: str
    notes: str
    owner: str
    repo: str
    token: str = ""
    footer: str = ""
    branch: str = "main"
    draft: bool = False
    prerelease: bool = False
    make_latest: bool = True
    save_snapshot: bool = True
    update_metadata: bool = False
    description: str = ""
    homepage: str = ""
    topics: Any = field(default_factory=list)
    overwrite_existing: bool = False
    wait_for_workflow: bool = True
    workflow_timeout: float = 1800.0
    poll_interval: float = 8.0


# ── git helpers ──────────────────────────────────────────────────────────
def _git(git: str, root: Path, args: list[str], *, check: bool = True):
    result = run_cmd([git] + list(args), cwd=root, timeout=600)
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise ReleaseError(f"git {' '.join(args[:3])} failed:\n{detail[-900:]}")
    return result


def _out(result) -> str:
    return (result.stdout or "").strip()


def pick_release_run(runs: list[dict[str, Any]], head_sha: str) -> Optional[dict[str, Any]]:
    """Newest Release-workflow run for ``head_sha`` (None when it has not started yet)."""
    candidates = []
    for run in runs:
        if run.get("head_sha") != head_sha:
            continue
        name = str(run.get("name") or "").lower()
        path = str(run.get("path") or "").lower()
        if "release" in name or path.endswith("release.yml"):
            candidates.append(run)
    if not candidates:
        return None
    candidates.sort(key=lambda r: (str(r.get("created_at") or ""), int(r.get("id") or 0)), reverse=True)
    return candidates[0]


def failed_step_summary(client: GitHubClient, run_id: int) -> str:
    """Short list of failed workflow steps (best effort)."""
    try:
        jobs = client.list_run_jobs(run_id)
    except Exception:  # noqa: BLE001
        return ""
    lines: list[str] = []
    for job in jobs:
        for step in job.get("steps") or []:
            if step.get("conclusion") in ("failure", "timed_out"):
                lines.append(f"- {job.get('name', 'job')} / {step.get('name', 'step')}")
    return ("Failed steps:\n" + "\n".join(lines[:8])) if lines else ""


# ── public access switch (take everything offline / back online) ─────────
_PAGES_KEYS = ("build_type", "source", "https_enforced", "public", "cname")


def take_everything_offline(client: GitHubClient, log: Optional[LogFn] = None) -> dict[str, Any]:
    """Hide the whole project from the public: private repository + Pages off.

    A private repository hides the source code, every release, installer
    download, changelog, issue and wiki page from everyone except the owner
    and collaborators.  GitHub Pages (when enabled) is also unpublished and its
    configuration is remembered so :func:`restore_public_access` can bring
    everything back exactly as it was.  Installed DevRoom copies simply stop
    seeing updates while the repository is private (their check gets a 404).
    """
    emit: LogFn = log or (lambda _msg: None)
    info = client.get_repo()
    if info is None:
        raise ReleaseError("Repository not found or the token cannot access it.")
    state: dict[str, Any] = {
        "active": True,
        "was_private": bool(info.get("private")),
        "pages": None,
        "taken_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    had_pages = bool(info.get("has_pages"))
    if had_pages:
        pages = client.get_pages()
        if pages is not None:
            state["pages"] = {k: pages[k] for k in _PAGES_KEYS if k in pages}
            client.delete_pages()
            emit("GitHub Pages unpublished (configuration saved for restore).")
    if info.get("private"):
        emit("Repository was already private — nothing to hide.")
    else:
        client.update_repo({"private": True})
        emit("Repository switched to PRIVATE — source, releases, downloads and issues are now hidden from the public.")
    if not info.get("private") and not had_pages:
        emit("Everything is offline: there is no public repository access left.")
    return state


def restore_public_access(
    client: GitHubClient, state: Optional[dict[str, Any]] = None, log: Optional[LogFn] = None
) -> dict[str, Any]:
    """Undo :func:`take_everything_offline`: public repository + Pages back."""
    emit: LogFn = log or (lambda _msg: None)
    state = state or {}
    info = client.get_repo()
    if info is None:
        raise ReleaseError("Repository not found or the token cannot access it.")
    was_private = bool(state.get("was_private", False))
    if info.get("private") != was_private:
        client.update_repo({"private": was_private})
    if was_private:
        emit("Repository is private again (that was its state before it was taken offline).")
    else:
        emit("Repository is PUBLIC again — source, releases and downloads are visible to everyone.")
    pages = state.get("pages")
    if pages:
        payload: dict[str, Any] = {"build_type": pages.get("build_type") or "legacy"}
        source = pages.get("source")
        if isinstance(source, dict) and source.get("branch"):
            payload["source"] = {"branch": source["branch"], "path": source.get("path") or "/"}
        if pages.get("cname"):
            payload["cname"] = pages["cname"]
        try:
            client.create_pages(payload)
            emit("GitHub Pages re-enabled.")
        except Exception as exc:  # noqa: BLE001 — repo is already public; report the Pages issue
            emit(f"Repository is public, but GitHub Pages could not be re-enabled automatically: {exc}")
    return {"active": False, "was_private": was_private, "restored_at": time.strftime("%Y-%m-%d %H:%M:%S")}


def release_status_label(release: dict[str, Any], latest_id: Any = None) -> str:
    """Human status of a GitHub release dict: Draft / Pre-release / Latest / Published."""
    if release.get("draft"):
        return "Draft"
    if release.get("prerelease"):
        return "Pre-release"
    if latest_id is not None and release.get("id") == latest_id:
        return "Latest"
    return "Published"


def release_has_installer_asset(release: dict[str, Any]) -> bool:
    """True when the release carries the DevRoom installer asset."""
    for asset in release.get("assets") or []:
        name = str(asset.get("name") or "")
        if name.startswith("DevRoom-Setup-") and name.lower().endswith(".exe"):
            return True
    return False


# ── the one-button pipeline ──────────────────────────────────────────────
def run_release(
    req: ReleaseRequest,
    *,
    log: Optional[LogFn] = None,
    wait: Optional[WaitFn] = None,
    client: Optional[GitHubClient] = None,
    git_exe: Optional[str] = None,
    today: Optional[str] = None,
) -> dict[str, Any]:
    """Publish ``req.version`` end to end and return a result summary."""
    emit: LogFn = log or (lambda _msg: None)
    sleep: WaitFn = wait or time.sleep

    root = Path(req.root).resolve()
    version = normalize_version_input(req.version)
    tag = f"v{version}"
    title = (req.title or "").strip() or f"DevRoom {tag}"
    notes = (req.notes or "").strip()
    owner = (req.owner or "").strip()
    repo = (req.repo or "").strip()
    branch = (req.branch or "").strip() or "main"

    # ── 1. validate input ────────────────────────────────────────────────
    if not notes:
        raise ReleaseError("Release notes (the text of the release page) cannot be empty.")
    if not owner or not repo:
        raise ReleaseError("Repository owner and name are required.")
    if not (req.token or "").strip():
        raise ReleaseError("A GitHub token is required (enter one or log in with the GitHub CLI).")

    # ── 2. preflight ─────────────────────────────────────────────────────
    git = git_exe or find_git()
    if not git:
        raise ReleaseError("Git was not found. Install Git for Windows or set GIT_PATH.")
    if not (root / ".git").exists():
        raise ReleaseError(f"{root} is not a git repository (no .git folder).")
    emit(f"Project: {root}")
    emit(f"Release: {title}  ({tag})  →  {owner}/{repo}@{branch}")

    if not _out(_git(git, root, ["config", "user.email"], check=False)):
        raise ReleaseError("Git identity is missing. Run: git config user.email you@example.com and git config user.name You")
    if _git(git, root, ["remote", "get-url", "origin"], check=False).returncode != 0:
        raise ReleaseError("This repository has no 'origin' remote.")
    if req.save_snapshot and _git(git, root, ["check-ignore", "-q", f"V{version}"], check=False).returncode != 0:
        raise ReleaseError(
            f"'{root / f'V{version}'}' is not ignored by git. Add the line '/V[0-9]*/' to .gitignore first "
            "so snapshots never end up in the repository."
        )

    client = client or GitHubClient(req.token.strip(), owner, repo)
    user = client.get_user()
    if not user:
        raise ReleaseError("GitHub rejected the token (no user returned). Check the token and try again.")
    emit(f"Authenticated on GitHub as @{user.get('login', '?')}")
    repo_info = client.get_repo()
    if repo_info is None:
        raise ReleaseError(f"Repository {owner}/{repo} was not found or the token cannot access it.")
    if not (repo_info.get("permissions") or {}).get("push", False):
        emit("WARNING: GitHub does not report push permission for this token — pushing may fail.")

    local_tag = _git(git, root, ["rev-parse", "-q", "--verify", f"refs/tags/{tag}"], check=False)
    local_tag_sha = _out(local_tag) if local_tag.returncode == 0 else ""
    remote_tag = _out(_git(git, root, ["ls-remote", "--tags", "origin", f"refs/tags/{tag}"], check=False))
    existing_release = client.find_release(tag)
    tag_exists = bool(local_tag_sha or remote_tag or existing_release)
    if tag_exists and not req.overwrite_existing:
        raise ReleaseError(
            f"Tag or release {tag} already exists. Enable 'Overwrite existing tag & release (re-run build)' "
            "to replace it, or choose a new version number."
        )

    # ── 3. apply version + changelog ─────────────────────────────────────
    version_file = root / "app" / "version.py"
    if not version_file.is_file():
        raise ReleaseError(f"app/version.py not found in {root}.")
    old_version_text = version_file.read_text(encoding="utf-8")
    new_version_text = bump_version_py(old_version_text, version)
    if new_version_text != old_version_text:
        version_file.write_text(new_version_text, encoding="utf-8")
        emit(f"app/version.py bumped to {version}")

    date_str = today or time.strftime("%Y-%m-%d")
    changelog_file = root / "CHANGELOG.md"
    old_changelog = changelog_file.read_text(encoding="utf-8") if changelog_file.is_file() else ""
    new_changelog = upsert_changelog(old_changelog, version, date_str, notes, owner, repo)
    if new_changelog != old_changelog:
        changelog_file.write_text(new_changelog, encoding="utf-8")
        emit(f"CHANGELOG.md updated with the [{version}] section ({date_str})")

    # ── 4. snapshot the whole project (incl. this publisher) ─────────────
    snapshot_path: Optional[Path] = None
    if req.save_snapshot:
        snapshot_path = snapshot_project(root, version)
        files = [p for p in snapshot_path.rglob("*") if p.is_file()]
        size_mb = sum(p.stat().st_size for p in files) / (1024 * 1024)
        emit(f"Snapshot saved: {snapshot_path.name}/  ({len(files)} files, {size_mb:.1f} MB) — includes publisher/")

    # ── 5. commit, push, tag ─────────────────────────────────────────────
    _git(git, root, ["add", "-A"])
    staged = _git(git, root, ["diff", "--cached", "--quiet"], check=False)
    if staged.returncode != 0:
        _git(git, root, ["commit", "-m", f"Release {tag}"])
        emit(f"Committed: Release {tag}")
    else:
        emit("Nothing new to commit.")
    head_sha = _out(_git(git, root, ["rev-parse", "HEAD"]))
    emit(f"HEAD = {head_sha[:10]}")

    push = _git(git, root, ["push", "origin", f"HEAD:refs/heads/{branch}"], check=False)
    if push.returncode != 0:
        detail = (push.stderr or push.stdout or "").strip()
        raise ReleaseError(f"git push to {branch} failed:\n{detail[-900:]}")
    emit(f"Pushed to origin/{branch}")

    tag_cmd = ["tag"]
    if req.overwrite_existing and local_tag_sha:
        tag_cmd.append("-f")
    tag_cmd += ["-a", tag, "-m", f"DevRoom {tag}"]
    _git(git, root, tag_cmd)
    tag_push = _git(git, root, ["push"] + (["--force"] if req.overwrite_existing else []) + ["origin", f"refs/tags/{tag}"], check=False)
    if tag_push.returncode != 0:
        detail = (tag_push.stderr or tag_push.stdout or "").strip()
        raise ReleaseError(f"Could not push tag {tag}:\n{detail[-900:]}")
    emit(f"Tag {tag} pushed — GitHub Actions is building the release …")

    # ── 6. wait for the Release workflow ─────────────────────────────────
    run: Optional[dict[str, Any]] = None
    waited = False
    if req.wait_for_workflow:
        waited = True
        deadline = time.monotonic() + max(60.0, float(req.workflow_timeout))
        while True:
            run = pick_release_run(client.list_workflow_runs(head_sha=head_sha), head_sha)
            if run is not None:
                break
            if time.monotonic() > deadline:
                raise ReleaseError("Timed out waiting for the Release workflow to start. Check the repository's Actions tab.")
            sleep(req.poll_interval)
        run_id = int(run["id"])
        emit(f"Workflow run #{run_id}: {run.get('html_url', '')}")
        last = None
        while True:
            status = run.get("status")
            conclusion = run.get("conclusion")
            if status != last:
                emit(f"Workflow status: {status}" + (f" ({conclusion})" if conclusion else ""))
                last = status
            if status == "completed":
                break
            if time.monotonic() > deadline:
                raise ReleaseError(
                    f"The Release workflow did not finish within {int((req.workflow_timeout or 1800) // 60)} minutes.\n"
                    f"Run: {run.get('html_url', '')}"
                )
            sleep(req.poll_interval)
            run = client.get_workflow_run(run_id)
        if run.get("conclusion") != "success":
            details = failed_step_summary(client, run_id)
            raise ReleaseError(
                f"GitHub Actions build failed ({run.get('conclusion')}).\n{details}\nRun: {run.get('html_url', '')}".strip()
            )
        emit("Workflow finished successfully — installer + checksums.txt uploaded.")

    # ── 7. finalise the GitHub Release page texts ────────────────────────
    body = compose_release_body(notes, req.footer, version=version, tag=tag, owner=owner, repo=repo)
    payload: dict[str, Any] = {
        "name": title,
        "body": body,
        "draft": bool(req.draft),
        "prerelease": bool(req.prerelease),
    }
    payload["make_latest"] = "true" if (req.make_latest and not req.draft and not req.prerelease) else "false"

    release = None
    attempts = 8 if waited else 1
    for attempt in range(attempts):
        release = client.find_release(tag)
        if release is not None:
            break
        if attempt + 1 < attempts:
            sleep(3.0)
    if release is not None:
        release = client.update_release(int(release["id"]), payload)
        emit("Release page texts updated (title, notes, footer, page flags).")
    else:
        create_payload = dict(payload, tag_name=tag)
        if not waited:
            emit("WARNING: publishing the release page directly — no build assets are attached "
                 "when 'Wait for GitHub Actions' is disabled.")
        release = client.create_release(create_payload)
        emit("Release page created on GitHub.")

    # ── 8. repository metadata (description / homepage / topics) ─────────
    if req.update_metadata:
        meta: dict[str, Any] = {}
        if (req.description or "").strip():
            meta["description"] = req.description.strip()
        if (req.homepage or "").strip():
            meta["homepage"] = req.homepage.strip()
        if meta:
            client.update_repo(meta)
        topics = parse_topics(req.topics)
        if topics:
            client.replace_topics(topics)
        emit(f"Repository page updated ({', '.join(meta.keys()) or 'no text fields'}; {len(topics)} topics).")

    release_url = str((release or {}).get("html_url") or f"https://github.com/{owner}/{repo}/releases/tag/{tag}")
    result = {
        "version": version,
        "tag": tag,
        "title": title,
        "release_id": (release or {}).get("id"),
        "release_url": release_url,
        "run_url": (run or {}).get("html_url", "") if run else "",
        "run_id": (run or {}).get("id") if run else None,
        "snapshot": str(snapshot_path) if snapshot_path else "",
        "commit": head_sha,
        "branch": branch,
        "draft": bool(req.draft),
        "prerelease": bool(req.prerelease),
        "owner": owner,
        "repo": repo,
    }
    emit(f"Release {tag} published: {release_url}")
    return result
