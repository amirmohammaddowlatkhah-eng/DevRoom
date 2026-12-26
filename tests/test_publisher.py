# DevRoom — tests/test_publisher.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Unit tests for the Release Publisher (no network, no Qt required)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from publisher import release_ops as ops  # noqa: E402
from publisher.github import GitHubClient, GitHubError  # noqa: E402
from publisher.settings import DEFAULTS, load_settings, parse_topics, save_settings  # noqa: E402


# ── versions ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize("raw,expected", [("0.0.3", "0.0.3"), ("v1.2.3", "1.2.3"), (" v10.20.30 ", "10.20.30")])
def test_normalize_version_input(raw, expected):
    assert ops.normalize_version_input(raw) == expected


@pytest.mark.parametrize("bad", ["", "1.2", "1.2.3.4", "abc", "1.2.x", "v"])
def test_normalize_version_input_rejects(bad):
    with pytest.raises(ops.ReleaseError):
        ops.normalize_version_input(bad)


def test_next_patch():
    assert ops.next_patch("1.2.3") == "1.2.4"
    assert ops.next_patch("v1.9.9") == "1.9.10"
    assert ops.next_patch("2.10.99") == "2.10.100"


def test_bump_version_py():
    text = (ROOT / "app" / "version.py").read_text(encoding="utf-8")
    bumped = ops.bump_version_py(text, "1.4.2")
    assert 'APP_VERSION = "1.4.2"' in bumped
    assert "APP_VERSION_NUMERIC = (1, 4, 2, 0)" in bumped
    assert 'GITHUB_OWNER = "amirmohammaddowlatkhah-eng"' in bumped  # untouched
    assert ops.bump_version_py(bumped, "1.4.2") == bumped  # idempotent
    with pytest.raises(ops.ReleaseError):
        ops.bump_version_py("# nothing here\n", "1.0.0")


# ── changelog ────────────────────────────────────────────────────────────
SAMPLE = """# Changelog

Intro line.

## [Unreleased]

_Nothing yet._

## [0.0.1] - 2026-12-24

First release.

- item one

[Unreleased]: https://github.com/o/r/compare/v0.0.1...HEAD
[0.0.1]: https://github.com/o/r/releases/tag/v0.0.1
"""


def test_upsert_changelog_inserts_new_section_with_links():
    out = ops.upsert_changelog(SAMPLE, "0.0.3", "2026-12-25", "### Added\n\n- Shiny thing", "o", "r")
    assert "## [0.0.3] - 2026-12-25" in out
    assert out.index("## [Unreleased]") < out.index("## [0.0.3]") < out.index("## [0.0.1]")
    assert "### Added\n\n- Shiny thing" in out
    assert "[Unreleased]: https://github.com/o/r/compare/v0.0.3...HEAD" in out
    assert "[0.0.3]: https://github.com/o/r/releases/tag/v0.0.3" in out
    assert out.index("[0.0.3]:") < out.index("[0.0.1]:")
    assert out.endswith("[0.0.1]: https://github.com/o/r/releases/tag/v0.0.1\n")
    assert ops.extract_changelog_section(out, "0.0.3") == "### Added\n\n- Shiny thing"


def test_upsert_changelog_replaces_existing_section():
    first = ops.upsert_changelog(SAMPLE, "0.0.3", "2026-12-25", "### Added\n\n- Old", "o", "r")
    second = ops.upsert_changelog(first, "0.0.3", "2026-12-26", "### Fixed\n\n- New", "o", "r")
    assert second.count("## [0.0.3]") == 1
    assert "Old" not in second
    assert "## [0.0.3] - 2026-12-26" in second
    assert "### Fixed\n\n- New" in second
    assert second.count("[0.0.3]: https://github.com/o/r/releases/tag/v0.0.3") == 1
    assert ops.extract_changelog_section(second, "0.0.1").startswith("First release.")


def test_upsert_changelog_empty_and_rejects_empty_notes():
    out = ops.upsert_changelog("", "1.0.0", "2027-01-01", "- hello", "o", "r")
    assert out.startswith("# Changelog")
    assert "## [1.0.0] - 2027-01-01" in out
    with pytest.raises(ops.ReleaseError):
        ops.upsert_changelog(SAMPLE, "0.0.3", "2026-12-25", "   ", "o", "r")


def test_extract_changelog_section_from_repo():
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "First public release" in ops.extract_changelog_section(text, "0.0.1")
    assert ops.extract_changelog_section(text, "9.9.9") == ""


# ── release body ─────────────────────────────────────────────────────────
def test_compose_release_body_placeholders():
    body = ops.compose_release_body(
        "### Added\n\n- Feature {version} stays literal in the notes",
        "---\n**Download:** `{installer}`\n**Repo:** {repo_url} · {tagline}",
        version="0.0.3",
        owner="o",
        repo="r",
    )
    # placeholders are only expanded in the footer — notes are written verbatim
    assert body.startswith("### Added\n\n- Feature {version} stays literal in the notes")
    assert "`DevRoom-Setup-0.0.3.exe`" in body
    assert "https://github.com/o/r" in body
    assert "MADE IN IRAN! · Created by SoloDev" in body
    assert body.endswith("\n")
    # footer-less body
    assert ops.compose_release_body("Notes", "", version="1.0.0") == "Notes\n"


# ── snapshots ────────────────────────────────────────────────────────────
def _make_project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    files = {
        "main.py": "print('hi')\n",
        "app/version.py": (ROOT / "app" / "version.py").read_text(encoding="utf-8"),
        "publisher/ui.py": "# publisher\n",
        "publish_release.py": "# launcher\n",
        "docs/readme.md": "doc\n",
        ".github/workflows/release.yml": "name: Release\n",
        ".gitignore": "/V[0-9]*/\n",
        ".git/HEAD": "ref: refs/heads/main\n",
        "output/DevRoom/DevRoom.exe": "binary",
        "build/x.txt": "build",
        "resources/llama-cpu/llama-server.exe": "big",
        "resources/keep.txt": "keep",
        "models/big.gguf": "model",
        "app/__pycache__/version.cpython-313.pyc": "cache",
        "server.log": "log",
        "V0.0.1/old.py": "old snapshot",
    }
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def test_snapshot_project_copies_everything_needed_and_excludes_junk(tmp_path):
    root = _make_project(tmp_path)
    dest = ops.snapshot_project(root, "0.0.3")
    assert dest == root / "V0.0.3"
    copied = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
    assert "main.py" in copied
    assert "app/version.py" in copied
    assert "publisher/ui.py" in copied and "publish_release.py" in copied  # the publisher travels with every version
    assert ".github/workflows/release.yml" in copied
    assert "resources/keep.txt" in copied
    for junk in (".git/HEAD", "output/DevRoom/DevRoom.exe", "build/x.txt", "resources/llama-cpu/llama-server.exe",
                 "models/big.gguf", "app/__pycache__/version.cpython-313.pyc", "server.log", "V0.0.1/old.py"):
        assert junk not in copied, junk
    # re-snapshotting replaces the folder
    (dest / "stale.txt").write_text("x", encoding="utf-8")
    ops.snapshot_project(root, "0.0.3")
    assert not (dest / "stale.txt").exists()
    # a second snapshot must not be nested inside the first one
    dest3 = ops.snapshot_project(root, "0.0.3")
    assert not (dest3 / "V0.0.3").exists()


def test_list_snapshots_sorted(tmp_path):
    root = _make_project(tmp_path)
    ops.snapshot_project(root, "0.0.3")
    ops.snapshot_project(root, "0.10.0")
    assert [p.name for p in ops.list_snapshots(root)] == ["V0.10.0", "V0.0.3", "V0.0.1"]


def test_repo_gitignore_ignores_snapshots():
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "/V[0-9]*/" in ignore


# ── settings ─────────────────────────────────────────────────────────────
def test_settings_roundtrip(tmp_path):
    target = tmp_path / "publisher.json"
    loaded = load_settings(target)
    assert loaded == DEFAULTS
    loaded["token"] = "abc"
    loaded["owner"] = "me"
    loaded["unknown-key"] = 1
    save_settings(loaded, target)
    again = load_settings(target)
    assert again["token"] == "abc" and again["owner"] == "me"
    assert "unknown-key" not in again


def test_settings_tolerates_broken_file(tmp_path):
    target = tmp_path / "publisher.json"
    target.write_text("{not json", encoding="utf-8")
    assert load_settings(target) == DEFAULTS


def test_parse_topics():
    topics = parse_topics("AI IDE, python_ide,  Local LLM , ai-ide, ---, C++, " + ", ".join(f"t{i}" for i in range(30)))
    assert topics[:4] == ["ai-ide", "python-ide", "local-llm", "c"]
    assert len(topics) <= 20 and len(set(topics)) == len(topics)


# ── GitHub client (fake session) ─────────────────────────────────────────
class _Resp:
    def __init__(self, status=200, data=None, headers=None, text=None):
        self.status_code = status
        self._data = data
        self.headers = headers or {}
        self.text = text if text is not None else ("{}" if data is not None else "")

    def json(self):
        if self._data is None:
            raise ValueError("no json")
        return self._data


class _Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, headers=None, params=None, json=None, timeout=None):
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "params": params, "json": json})
        return self.responses.pop(0)


def test_client_release_and_topics_calls():
    session = _Session([
        _Resp(404, {"message": "Not Found"}),
        _Resp(200, [{"id": 5, "tag_name": "v0.0.3", "draft": True}]),
        _Resp(200, {"id": 5, "html_url": "https://github.com/o/r/releases/tag/v0.0.3"}),
        _Resp(204),
    ])
    client = GitHubClient("tok", "o", "r", session=session)
    rel = client.find_release("v0.0.3")
    assert rel["id"] == 5  # found through the list endpoint (draft releases 404 on /tags)
    updated = client.update_release(5, {"name": "T", "body": "B"})
    assert updated["id"] == 5
    client.replace_topics(["ai-ide", "python-ide"])
    assert session.calls[0]["headers"]["Authorization"] == "Bearer tok"
    assert session.calls[1]["params"] == {"per_page": 50}
    assert session.calls[2]["method"] == "PATCH" and session.calls[2]["url"].endswith("/releases/5")
    assert session.calls[3]["method"] == "PUT" and session.calls[3]["json"] == {"names": ["ai-ide", "python-ide"]}


def test_client_error_message():
    session = _Session([_Resp(422, {"message": "Validation Failed", "errors": ["bad"]})])
    client = GitHubClient("tok", "o", "r", session=session)
    with pytest.raises(GitHubError) as info:
        client.create_release({"tag_name": "v1"})
    assert info.value.status == 422 and "Validation Failed" in str(info.value)


def test_pick_release_run():
    runs = [
        {"id": 1, "name": "CI", "path": ".github/workflows/ci.yml", "head_sha": "abc", "created_at": "2026-01-01T00:00:00Z"},
        {"id": 2, "name": "Release", "path": ".github/workflows/release.yml", "head_sha": "abc", "created_at": "2026-01-01T00:00:05Z"},
        {"id": 3, "name": "Release", "path": ".github/workflows/release.yml", "head_sha": "abc", "created_at": "2026-01-01T00:10:00Z"},
        {"id": 4, "name": "Release", "path": ".github/workflows/release.yml", "head_sha": "zzz", "created_at": "2026-01-01T00:20:00Z"},
    ]
    assert ops.pick_release_run(runs, "abc")["id"] == 3
    assert ops.pick_release_run(runs, "nope") is None
    assert ops.pick_release_run([], "abc") is None


# ── run_release pipeline (fake git + fake GitHub client) ──────────────────
class _FakeClient:
    def __init__(self, token, owner, repo, **kwargs):
        self.owner, self.repo = owner, repo
        self.release = None
        self.calls = []
        self.run = {"id": 77, "name": "Release", "path": ".github/workflows/release.yml", "head_sha": "", "status": "completed",
                    "conclusion": "success", "html_url": "https://github.com/o/r/actions/runs/77", "created_at": "2026-01-01T00:00:00Z"}
        self.fail_run = False
        self.info = {"full_name": f"{self.owner}/{self.repo}", "permissions": {"push": True}, "private": False, "has_pages": False}
        self.pages = None

    # API used by run_release
    def get_user(self):
        return {"login": "tester"}

    def get_repo(self):
        return self.info

    def get_pages(self):
        self.calls.append(("get_pages", None))
        return self.pages

    def delete_pages(self):
        self.calls.append(("delete_pages", None))
        self.pages = None

    def create_pages(self, payload):
        self.calls.append(("create_pages", payload))
        self.pages = payload
        return payload

    def find_release(self, tag):
        return self.release

    def get_release_by_tag(self, tag):
        return self.release if self.release and not self.release.get("draft") else None

    def list_workflow_runs(self, head_sha=None, per_page=30):
        # the fake run belongs to whatever commit the pipeline reports
        self.run["head_sha"] = head_sha
        return [dict(self.run)]

    def get_workflow_run(self, run_id):
        self.calls.append(("get_workflow_run", run_id))
        return dict(self.run)

    def list_run_jobs(self, run_id):
        return [{"name": "Build", "steps": [{"name": "Build DevRoom.exe", "conclusion": "failure"}]}]

    def update_release(self, release_id, payload):
        self.release = dict(self.release or {"id": release_id}, **payload)
        self.calls.append(("update_release", payload))
        return self.release

    def create_release(self, payload):
        self.release = dict({"id": 99, "html_url": f"https://github.com/{self.owner}/{self.repo}/releases/tag/{payload['tag_name']}"}, **payload)
        self.calls.append(("create_release", payload))
        return self.release

    def update_repo(self, payload):
        self.calls.append(("update_repo", payload))
        self.info.update(payload)
        return dict(self.info)

    def replace_topics(self, topics):
        self.calls.append(("replace_topics", topics))
        return {}


def _fake_git_factory(root: Path, state: dict):
    """Returns a run_cmd replacement emulating the few git commands run_release uses."""
    def run_cmd(cmd, cwd=None, timeout=None, env=None, input_text=None):
        args = cmd[1:]
        state.setdefault("calls", []).append(args)

        class R:
            returncode = 0
            stdout = ""
            stderr = ""

        r = R()
        if args[0] == "config":
            r.stdout = "tester@example.com" if args[1] == "user.email" else "Tester"
        elif args[0] == "remote":
            r.stdout = "https://example.invalid/o/r.git"
        elif args[0] == "check-ignore":
            r.returncode = 0
        elif args[0] == "rev-parse" and args[1] == "-q":
            r.returncode = 1
        elif args[0] == "rev-parse":
            r.stdout = "deadbeef" * 5
        elif args[0] == "ls-remote":
            r.stdout = ""
        elif args[0] == "diff":
            r.returncode = 1  # something is staged
        elif args[0] == "push" and args[1] == "--force":
            pass
        return r

    return run_cmd


def _project_for_release(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "app").mkdir(parents=True)
    (root / ".git").mkdir()
    (root / ".gitignore").write_text("/V[0-9]*/\n", encoding="utf-8")
    (root / "app" / "version.py").write_text((ROOT / "app" / "version.py").read_text(encoding="utf-8"), encoding="utf-8")
    (root / "CHANGELOG.md").write_text(SAMPLE, encoding="utf-8")
    (root / "main.py").write_text("print('x')\n", encoding="utf-8")
    return root


def test_run_release_end_to_end_with_fakes(monkeypatch, tmp_path):
    root = _project_for_release(tmp_path)
    state: dict = {}
    monkeypatch.setattr(ops, "run_cmd", _fake_git_factory(root, state))
    fake = _FakeClient("tok", "o", "r")

    logs: list[str] = []
    sleeps: list[float] = []
    req = ops.ReleaseRequest(
        root=root, version="0.0.3", title="DevRoom v0.0.3", notes="### Added\n\n- Silent magic",
        footer="**Download:** `{installer}`", owner="o", repo="r", token="tok",
        description="new desc", homepage="https://example.invalid", topics="ai-ide, local-llm",
        update_metadata=True, poll_interval=0.01,
    )
    result = ops.run_release(req, log=logs.append, wait=sleeps.append, client=fake, git_exe="git", today="2026-12-25")

    # files updated
    assert 'APP_VERSION = "0.0.3"' in (root / "app" / "version.py").read_text(encoding="utf-8")
    cl = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [0.0.3] - 2026-12-25" in cl and "- Silent magic" in cl
    # snapshot created and contains the publisher
    assert (root / "V0.0.3" / "app" / "version.py").is_file()
    assert (root / "V0.0.3" / "V0.0.3").exists() is False
    # git calls in order
    gits = [" ".join(c[:2]) for c in state["calls"]]
    assert gits.index("add -A") < gits.index("commit -m") < next(i for i, g in enumerate(gits) if g.startswith("push origin")) < gits.index("tag -a")
    # release created by the workflow then patched with our texts
    assert fake.release["name"] == "DevRoom v0.0.3"
    assert fake.release["body"].startswith("### Added\n\n- Silent magic")
    assert "`DevRoom-Setup-0.0.3.exe`" in fake.release["body"]
    assert fake.release["make_latest"] == "true" and fake.release["draft"] is False
    assert ("update_repo", {"description": "new desc", "homepage": "https://example.invalid"}) in fake.calls
    assert ("replace_topics", ["ai-ide", "local-llm"]) in fake.calls
    assert result["tag"] == "v0.0.3" and result["release_url"].endswith("/v0.0.3")
    assert result["run_id"] == 77 and result["snapshot"].endswith("V0.0.3")


def test_run_release_rejects_existing_tag_without_overwrite(monkeypatch, tmp_path):
    root = _project_for_release(tmp_path)
    before = (root / "app" / "version.py").read_text(encoding="utf-8")
    state: dict = {}
    monkeypatch.setattr(ops, "run_cmd", _fake_git_factory(root, state))
    fake = _FakeClient("tok", "o", "r")
    fake.release = {"id": 5, "tag_name": "v0.0.3", "draft": False, "html_url": "u"}
    req = ops.ReleaseRequest(root=root, version="0.0.3", title="T", notes="N", owner="o", repo="r", token="tok")
    with pytest.raises(ops.ReleaseError, match="already exists"):
        ops.run_release(req, client=fake, git_exe="git", wait=lambda s: None)
    assert (root / "app" / "version.py").read_text(encoding="utf-8") == before  # nothing modified


def test_run_release_validation_errors(monkeypatch, tmp_path):
    root = _project_for_release(tmp_path)
    state: dict = {}
    monkeypatch.setattr(ops, "run_cmd", _fake_git_factory(root, state))
    fake = _FakeClient("tok", "o", "r")
    base = dict(root=root, version="0.0.3", title="T", notes="N", owner="o", repo="r", token="tok")
    with pytest.raises(ops.ReleaseError, match="notes"):
        ops.run_release(ops.ReleaseRequest(**dict(base, notes="  ")), client=fake, git_exe="git")
    with pytest.raises(ops.ReleaseError, match="token"):
        ops.run_release(ops.ReleaseRequest(**dict(base, token="")), client=fake, git_exe="git")
    with pytest.raises(ops.ReleaseError, match="Invalid version"):
        ops.run_release(ops.ReleaseRequest(**dict(base, version="x.y")), client=fake, git_exe="git")


def test_run_release_reports_failed_workflow(monkeypatch, tmp_path):
    root = _project_for_release(tmp_path)
    state: dict = {}
    monkeypatch.setattr(ops, "run_cmd", _fake_git_factory(root, state))

    class _FailingClient(_FakeClient):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.run.update({"status": "completed", "conclusion": "failure"})

    fake = _FailingClient("tok", "o", "r")
    req = ops.ReleaseRequest(root=root, version="0.0.3", title="T", notes="N", owner="o", repo="r", token="tok", poll_interval=0.01)
    with pytest.raises(ops.ReleaseError) as info:
        ops.run_release(req, client=fake, git_exe="git", wait=lambda s: None)
    assert "failed" in str(info.value).lower() and "Build DevRoom.exe" in str(info.value)
    assert "actions/runs/77" in str(info.value)


def test_run_release_creates_release_when_not_waiting(monkeypatch, tmp_path):
    root = _project_for_release(tmp_path)
    state: dict = {}
    monkeypatch.setattr(ops, "run_cmd", _fake_git_factory(root, state))
    fake = _FakeClient("tok", "o", "r")
    req = ops.ReleaseRequest(
        root=root, version="0.0.3", title="DevRoom v0.0.3", notes="N", owner="o", repo="r", token="tok",
        wait_for_workflow=False, draft=True, prerelease=True,
    )
    result = ops.run_release(req, client=fake, git_exe="git", wait=lambda s: None)
    created = [c for c in fake.calls if c[0] == "create_release"]
    assert len(created) == 1
    payload = created[0][1]
    assert payload["tag_name"] == "v0.0.3" and payload["draft"] is True and payload["prerelease"] is True
    assert payload["make_latest"] == "false"
    assert result["run_id"] is None


# ── public access switch (Releases & Access tab) ─────────────────────────
def test_take_offline_and_restore_roundtrip():
    fake = _FakeClient("tok", "o", "r")
    fake.info["has_pages"] = True
    fake.pages = {"build_type": "legacy", "source": {"branch": "gh-pages", "path": "/"}, "https_enforced": True}
    logs: list[str] = []

    state = ops.take_everything_offline(fake, log=logs.append)
    assert fake.info["private"] is True and fake.pages is None
    assert state["active"] is True and state["was_private"] is False
    assert state["pages"]["build_type"] == "legacy" and state["pages"]["source"]["branch"] == "gh-pages"
    assert ("update_repo", {"private": True}) in fake.calls
    assert ("delete_pages", None) in fake.calls
    assert any("PRIVATE" in line for line in logs)

    restored = ops.restore_public_access(fake, state, log=logs.append)
    assert fake.info["private"] is False
    assert restored["active"] is False and restored["was_private"] is False
    created = [payload for name, payload in fake.calls if name == "create_pages"]
    assert created and created[0]["build_type"] == "legacy" and created[0]["source"] == {"branch": "gh-pages", "path": "/"}
    assert any("PUBLIC" in line for line in logs)


def test_take_offline_when_already_private_restores_to_private():
    fake = _FakeClient("tok", "o", "r")
    fake.info["private"] = True
    state = ops.take_everything_offline(fake)
    assert state["was_private"] is True and state["pages"] is None
    assert not any(name == "update_repo" for name, _ in fake.calls)  # no needless API call
    restored = ops.restore_public_access(fake, state)
    assert fake.info["private"] is True
    assert restored["was_private"] is True
    assert not any(name == "update_repo" for name, _ in fake.calls)


def test_restore_without_state_makes_repo_public():
    fake = _FakeClient("tok", "o", "r")
    fake.info["private"] = True
    result = ops.restore_public_access(fake, {})
    assert fake.info["private"] is False and result["active"] is False
    assert ("update_repo", {"private": False}) in fake.calls
    assert not any(name == "create_pages" for name, _ in fake.calls)


def test_take_offline_requires_accessible_repo():
    fake = _FakeClient("tok", "o", "r")
    fake.info = None
    with pytest.raises(ops.ReleaseError, match="not found"):
        ops.take_everything_offline(fake)
    with pytest.raises(ops.ReleaseError, match="not found"):
        ops.restore_public_access(fake, {})


def test_release_status_label_and_installer_asset():
    releases = [
        {"id": 3, "tag_name": "v0.0.3-alpha", "draft": True, "prerelease": False, "assets": []},
        {"id": 2, "tag_name": "v0.0.3-rc", "draft": False, "prerelease": True, "assets": []},
        {"id": 1, "tag_name": "v0.0.1", "draft": False, "prerelease": False,
         "assets": [{"name": "DevRoom-Setup-0.0.1.exe"}, {"name": "checksums.txt"}]},
    ]
    assert [ops.release_status_label(r, latest_id=1) for r in releases] == ["Draft", "Pre-release", "Latest"]
    assert ops.release_status_label(releases[2], latest_id=None) == "Published"
    assert ops.release_has_installer_asset(releases[2]) is True
    assert ops.release_has_installer_asset(releases[1]) is False


def test_client_lists_releases_and_manages_pages():
    session = _Session([
        _Resp(200, [{"id": 1, "tag_name": "v0.0.1", "draft": False}, {"id": 2, "tag_name": "v0.0.3", "draft": True}]),
        _Resp(200, {"url": "https://api.github.com/repos/o/r/pages", "build_type": "legacy", "source": {"branch": "main", "path": "/"}}),
        _Resp(204),
        _Resp(201, {"html_url": "https://o.github.io/r/"}),
    ])
    client = GitHubClient("tok", "o", "r", session=session)
    releases = client.list_releases()
    assert [r["tag_name"] for r in releases] == ["v0.0.1", "v0.0.3"]
    pages = client.get_pages()
    assert pages["source"]["branch"] == "main"
    client.delete_pages()
    client.create_pages({"build_type": "legacy", "source": {"branch": "main", "path": "/"}})
    assert session.calls[0]["url"].endswith("/repos/o/r/releases") and session.calls[0]["params"] == {"per_page": 100}
    assert session.calls[1]["url"].endswith("/repos/o/r/pages")
    assert session.calls[2]["method"] == "DELETE"
    assert session.calls[3]["method"] == "POST" and session.calls[3]["json"]["build_type"] == "legacy"
