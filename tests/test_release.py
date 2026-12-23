"""scripts/release.py — which merge becomes a release, and how it is published (docs/releasing.md).

A tag is what relays and install.sh follow the moment it exists, so what is pinned here:

* a release is made of the commit CI tested, only when that commit is in order, and never of
  a commit merged after the release commit;
* the tag appears with the publication of a finished draft and at no earlier step: whichever
  step fails, no tag exists, and the next run goes on with the same draft;
* a published release is never changed; a dry run writes nothing at all;
* docs/releases/vX.Y.Z.md of the current version is ready to be published.

GitHub is FakeGitHub (it plays the server behind GitHub.call and refuses any write to a
published release), the clone is FakeGit; one test runs the real git on a tiny repository,
one the real `gh api` argv against a stub.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tomllib
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPO = "Egor051/vpnbot"
# The last release made by hand: it and the older ones have no docs/releases/ file.
LAST_WITHOUT_NOTES = (3, 6, 0)

pytestmark = pytest.mark.timeout(60)


def _load(name: str, path: Path) -> ModuleType:
    import sys

    loader = SourceFileLoader(name, str(path))
    spec = spec_from_loader(loader.name, loader)
    assert spec is not None
    module = module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up
    loader.exec_module(module)
    return module


release = _load("vpnbot_release_script", ROOT / "scripts" / "release.py")

NOTES = """## 3.7.0 — 2026-12-30

Минорный релиз. Схема БД не меняется.

> **При обновлении:** сначала главный сервер, затем каждый relay.

### Добавлено

* **Новая кнопка:** делает `/root/deploy-<ts>.log` и `{rand}` понятнее.

### Исправлено

* **Старая ошибка** больше не появляется.
"""


def _changelog(version: str = "3.7.0", unreleased: str = "", released: str = "2026-12-30") -> str:
    return (
        f"# Changelog\n\n## [Unreleased]\n{unreleased}\n"
        f"## [{version}](https://github.com/{REPO}/releases/tag/v{version}) — {released}\n\n### Added\n\n- A button.\n\n"
        f"## [3.6.0](https://github.com/{REPO}/releases/tag/v3.6.0) — 2026-12-23\n\n- Old.\n\n"
        f"[Unreleased]: https://github.com/{REPO}/compare/v{version}...HEAD\n"
    )


def _files(version: str = "3.7.0", *, notes: str | None = NOTES, changelog: str | None = None, **more: str) -> dict[str, str]:
    files = {
        "pyproject.toml": f'[project]\nname = "vpnbot"\nversion = "{version}"\n',
        "CHANGELOG.md": _changelog(version) if changelog is None else changelog,
        "scripts/install.sh": "#!/usr/bin/env bash\necho установка\n",
        "services/superadmin_claim.py": "",
        **more,
    }
    if notes is not None:
        files[f"docs/releases/v{version}.md"] = notes
    return files


def _sha(number: int) -> str:
    return f"{number:x}" * 40


BASE, RELEASE, NEXT = _sha(1), _sha(2), _sha(3)


class FakeGit(release.Git):  # type: ignore[misc, name-defined]
    """main as a list of (sha, files), oldest first."""

    def __init__(self, *line: tuple[str, dict[str, str]], changed: list[str] | None = None) -> None:
        self.line = [sha for sha, _ in line]
        self.files = dict(line)
        self.changed = changed or []

    def resolve(self, rev: str) -> str | None:
        return next((sha for sha in self.files if sha.startswith(rev)), None)

    def show(self, rev: str, path: str) -> bytes | None:
        text = self.files[rev].get(path)
        return None if text is None else text.encode()

    def on_main(self, sha: str) -> bool:
        return sha in self.line

    def before(self, sha: str) -> list[str]:
        return self.line[: self.line.index(sha)][::-1]

    def workflows_changed_since(self, sha: str) -> list[str]:
        return self.changed


class FakeGitHub(release.GitHub):  # type: ignore[misc, name-defined]
    """The server side of the calls release.py makes."""

    def __init__(self, tags: dict[str, str] | None = None, ci: dict[str, str] | None = None) -> None:
        super().__init__(REPO)
        self.tag_map = {"v3.6.0": BASE, "v3.5.1": _sha(9)} if tags is None else tags
        self.published: list[dict[str, Any]] = [self._release(1, "v3.6.0", BASE, draft=False)]
        self.drafts: list[dict[str, Any]] = []
        self.assets: dict[int, dict[str, Any]] = {}
        self.latest = "v3.6.0"
        # sha -> conclusion, or "" while it runs
        self.ci = {BASE: "success", RELEASE: "success", NEXT: "success"} if ci is None else ci
        self.writes: list[str] = []
        self.fail: dict[str, Exception] = {}  # "VERB what" -> raised instead of the answer
        self.on_write: dict[str, Any] = {}
        self.next_id = 100

    @staticmethod
    def _release(number: int, tag: str, target: str, *, draft: bool) -> dict[str, Any]:
        return {"id": number, "tag_name": tag, "target_commitish": target, "draft": draft, "body": "",
                "html_url": f"https://github.com/{REPO}/releases/{number}"}

    def runs(self) -> list[dict[str, Any]]:
        return [
            {"head_sha": sha, "event": "push", "head_branch": "main", "run_number": number,
             "head_repository": {"full_name": REPO}, "conclusion": conclusion or None,
             "status": "completed" if conclusion else "in_progress"}
            for number, (sha, conclusion) in enumerate(self.ci.items())
        ][::-1]

    def _write(self, what: str) -> None:
        self.writes.append(what)
        if what in self.on_write:
            self.on_write[what]()
        if what in self.fail:
            raise self.fail[what]

    def _draft(self, number: int) -> dict[str, Any]:
        assert number not in {item["id"] for item in self.published}, "a write to a published release"
        return next(item for item in self.drafts if item["id"] == number)

    def call(self, method: str, url: str, *, payload: Any = None, upload: Path | None = None,
             accept: str = "") -> bytes:
        parts = urlsplit(url)
        assert parts.netloc in {"", "uploads.github.com"}
        path = parts.path.strip("/").removeprefix(f"repos/{REPO}/")
        query = {key: value[0] for key, value in parse_qs(parts.query).items()}
        if method == "GET":
            return self._get(path, query, accept)
        if method == "POST" and path == "releases":
            self._write("create draft")
            assert payload["draft"] is True
            self.next_id += 1
            self.drafts.append({**self._release(self.next_id, "", "", draft=True), **payload})
            return json.dumps(self.drafts[-1]).encode()
        if method == "POST":
            number = int(re.fullmatch(r"releases/(\d+)/assets", path).group(1))  # type: ignore[union-attr]
            self._draft(number)
            assert parts.netloc == "uploads.github.com" and upload is not None
            self.next_id += 1
            name = query["name"]
            assert name not in {a["name"] for a in self.assets.values() if a["release"] == number}, "already there"
            asset = {"id": self.next_id, "name": name, "release": number, "data": upload.read_bytes()}
            self.assets[self.next_id] = asset  # a failed upload leaves a stub behind, as GitHub does
            self._write(f"upload {name}")
            return json.dumps({"id": asset["id"], "name": name}).encode()
        if method == "DELETE":
            number = int(path.removeprefix("releases/assets/"))
            self._draft(self.assets[number]["release"])
            self._write(f"delete {self.assets[number]['name']}")
            del self.assets[number]
            return b""
        assert method == "PATCH", method
        draft = self._draft(int(path.removeprefix("releases/")))
        if payload["draft"]:
            self._write("update draft")
            draft.update(payload)
        else:
            self._write("publish")
            draft.update(payload)
            self.drafts.remove(draft)
            self.published.append(draft)
            self.tag_map.setdefault(draft["tag_name"], draft["target_commitish"])  # an existing tag wins
            self.latest = draft["tag_name"] if payload["make_latest"] == "true" else self.latest
        return json.dumps(draft).encode()

    def _get(self, path: str, query: dict[str, str], accept: str) -> bytes:
        def page(items: list[Any]) -> bytes:
            size, number = int(query["per_page"]), int(query["page"])
            return json.dumps(items[size * (number - 1): size * number]).encode()

        if path == "tags":
            return page([{"name": name, "commit": {"sha": sha}} for name, sha in self.tag_map.items()])
        if path == "releases":
            return page(self.drafts + self.published)
        if path == "releases/latest":
            return json.dumps({"tag_name": self.latest}).encode()
        if path.startswith("actions/workflows/ci.yml/runs"):
            wanted = query.get("head_sha")
            return json.dumps({"workflow_runs": [
                run for run in self.runs()
                if wanted in {None, run["head_sha"]} and query.get("status") in {None, run["conclusion"]}
            ]}).encode()
        if match := re.fullmatch(r"releases/(\d+)/assets", path):
            return page([{"id": a["id"], "name": a["name"]} for a in self.assets.values()
                         if a["release"] == int(match.group(1))])
        assert accept == "application/octet-stream", path
        return bytes(self.assets[int(path.removeprefix("releases/assets/"))]["data"])

    def download_public(self, tag: str, name: str) -> bytes:
        found = next((item for item in self.published if item["tag_name"] == tag), None)
        for asset in self.assets.values():
            if found is not None and asset["release"] == found["id"] and asset["name"] == name:
                return bytes(asset["data"])
        raise OSError("HTTP Error 404: Not Found")


@pytest.fixture(autouse=True)
def pauses(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    # The script's own name `time`, not time.sleep itself: subprocess sleeps through that
    # one while it waits for a child, and on a busy host those pauses would be counted too.
    slept: list[float] = []
    monkeypatch.setattr(release, "time", SimpleNamespace(sleep=slept.append))
    return slept


def _repo(**release_files: Any) -> FakeGit:
    """An old release, then the merge of the release PR."""
    return FakeGit((BASE, _files("3.6.0", notes=None)), (RELEASE, _files(**release_files)))


def _event(sha: str = RELEASE, **override: str) -> dict[str, str]:
    return {"GITHUB_EVENT_NAME": "workflow_run", "GITHUB_REF": "refs/heads/main", "RUN_EVENT": "push",
            "RUN_CONCLUSION": "success", "RUN_BRANCH": "main", "RUN_REPOSITORY": REPO, "RUN_SHA": sha, **override}


def _manual(sha: str = "", dry_run: str = "true", **override: str) -> dict[str, str]:
    return {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main",
            "INPUT_SHA": sha, "INPUT_DRY_RUN": dry_run, **override}


def _decide(env: dict[str, str], git: Any, gh: Any, tmp_path: Path) -> tuple[int, str, str]:
    """(exit code, GITHUB_OUTPUT, the summary)"""
    out, summary = tmp_path / "output", tmp_path / "summary"
    out.write_text("")
    summary.write_text("")
    code = release.cmd_decide({**env, "GITHUB_OUTPUT": str(out), "GITHUB_STEP_SUMMARY": str(summary)}, git, gh)
    return code, out.read_text(), summary.read_text()


def _assert_no_release(gh: FakeGitHub) -> None:
    assert "v3.7.0" not in gh.tag_map
    assert [item["tag_name"] for item in gh.published] == ["v3.6.0"]
    assert gh.latest == "v3.6.0"


# --------------------------------------------------------------------------- #
# The whole way
# --------------------------------------------------------------------------- #
def test_a_merged_release_pr_becomes_a_release(tmp_path: Path) -> None:
    git, gh = _repo(), FakeGitHub()
    code, output, _ = _decide(_event(), git, gh, tmp_path)
    assert (code, output) == (0, f"publish=true\nsha={RELEASE}\n")
    assert gh.writes == []

    assert release.cmd_publish({"RELEASE_SHA": RELEASE}, git, gh, tmp_path / "dist") == 0
    assert gh.writes == ["create draft", "upload install.sh", "upload SHA256SUMS", "publish"]
    assert gh.tag_map["v3.7.0"] == RELEASE and gh.latest == "v3.7.0" and gh.drafts == []
    made = gh.published[-1]
    assert made["name"] == "v3.7.0" and made["prerelease"] is False
    assert made["body"].startswith("## 3.7.0 — 2026-12-30\n\nМинорный релиз.")
    script = gh.download_public("v3.7.0", "install.sh")
    assert script.decode() == git.files[RELEASE]["scripts/install.sh"]
    assert gh.download_public("v3.7.0", "SHA256SUMS").decode() == f"{hashlib.sha256(script).hexdigest()}  install.sh\n"


def test_the_body_ends_with_the_install_command_and_the_links() -> None:
    body = release.release_body(release.reader(_repo(), RELEASE), REPO, "3.7.0", "v3.6.0")
    assert NOTES.strip() in body
    command = release.install_command(REPO)
    assert f"```bash\n{command}\n```" in body
    for doc in ("docs/install.md", "docs/install.ru.md"):
        assert f"\n{command}\n" in (ROOT / doc).read_text(encoding="utf-8"), doc
    assert body.endswith(
        f"Полный список: [CHANGELOG.md](https://github.com/{REPO}/blob/v3.7.0/CHANGELOG.md#370--2026-12-30)"
        f" · **Full Changelog**: https://github.com/{REPO}/compare/v3.6.0...v3.7.0\n"
    )
    assert release.NOTES_LIMIT + len(body.encode()) - len(NOTES.encode()) < 125_000


# --------------------------------------------------------------------------- #
# Nothing to release
# --------------------------------------------------------------------------- #
def test_an_ordinary_merge_ends_quietly(tmp_path: Path) -> None:
    changelog = _changelog("3.6.0", unreleased="\n### Added\n\n- Work in progress.\n")
    git = FakeGit((BASE, _files("3.6.0", notes=None)), (NEXT, _files("3.6.0", notes=None, changelog=changelog)))
    gh = FakeGitHub()
    code, output, summary = _decide(_event(NEXT), git, gh, tmp_path)
    assert (code, output, gh.writes) == (0, "", [])
    assert "Выпускать нечего" in summary and "тег v3.6.0 уже есть" in summary


@pytest.mark.parametrize(("override", "word"), [
    ({"RUN_CONCLUSION": "failure"}, "failure"),
    ({"RUN_CONCLUSION": "cancelled"}, "cancelled"),
    ({"RUN_EVENT": "pull_request"}, "pull_request"),
    ({"RUN_REPOSITORY": "someone/vpnbot"}, "someone/vpnbot"),
    ({"RUN_BRANCH": "feature"}, "feature"),
], ids=["ci-red", "ci-cancelled", "not-a-push", "a-fork", "another-branch"])
def test_a_ci_run_that_is_no_green_push_to_main_is_ignored(override: dict[str, str], word: str, tmp_path: Path) -> None:
    gh = FakeGitHub()
    code, output, summary = _decide(_event(**override), _repo(), gh, tmp_path)
    assert (code, output, gh.writes) == (0, "", [])
    assert "Выпускать нечего" in summary and word in summary


def test_ci_of_a_fork_or_a_pull_request_does_not_count_as_ci_of_the_commit() -> None:
    gh = FakeGitHub()
    for wrong in ({"event": "pull_request"}, {"head_branch": "x"}, {"head_repository": {"full_name": "someone/vpnbot"}},
                  {"head_repository": None}):
        gh.runs = lambda wrong=wrong: [{**run, **wrong} for run in FakeGitHub.runs(gh)]  # type: ignore[method-assign, misc]
        assert release.ci_state(gh, RELEASE) == "none", wrong


# --------------------------------------------------------------------------- #
# A new version that may not go out: a clear reason, nothing written
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(("files", "reason"), [
    ({"version": "3.5.9"}, "версия 3.5.9 не больше последнего тега v3.6.0"),
    ({"version": "3.7"}, "нужна MAJOR.MINOR.PATCH"),
    ({"version": "3.7.0-rc1"}, "нужна MAJOR.MINOR.PATCH"),
    ({"version": "3.07.0"}, "нужна MAJOR.MINOR.PATCH"),
    ({"changelog": _changelog(unreleased="\n### Fixed\n\n- Late.\n")}, "[Unreleased] в CHANGELOG.md не пуст"),
    ({"changelog": _changelog("3.6.1")}, "нет датированного раздела `## [3.7.0]"),
    ({"changelog": _changelog(released="2026-13-40")}, "нет датированного раздела `## [3.7.0]"),
    ({"notes": None}, "нет файла с текстом релиза docs/releases/v3.7.0.md"),
    ({"notes": NOTES.replace("3.7.0", "3.6.0")}, "первая строка должна быть `## 3.7.0"),
], ids=["older-version", "two-numbers", "pre-release", "leading-zero", "unreleased-not-empty", "no-section",
        "no-such-date", "no-notes", "notes-of-another-version"])
def test_a_new_version_that_is_not_in_order_is_refused(files: dict[str, Any], reason: str, tmp_path: Path) -> None:
    git, gh = _repo(**files), FakeGitHub()
    code, output, summary = _decide(_event(), git, gh, tmp_path)
    assert (code, output) == (1, "")
    assert reason in summary
    with pytest.raises(release.ReleaseError, match=re.escape(reason)):
        release.publish(git, gh, RELEASE, tmp_path / "dist")
    assert gh.writes == []
    _assert_no_release(gh)


@pytest.mark.parametrize(("conclusion", "word"), [("failure", "не зелёный"), ("", "ещё идёт"), (None, "не запускался")],
                         ids=["red", "running", "no-run"])
def test_no_release_without_green_ci_on_that_very_commit(conclusion: str | None, word: str, tmp_path: Path) -> None:
    gh = FakeGitHub(ci={BASE: "success"} if conclusion is None else {BASE: "success", RELEASE: conclusion})
    code, output, summary = _decide(_manual(RELEASE, "false"), _repo(), gh, tmp_path)
    assert (code, output, gh.writes) == (1, "", [])
    assert f"CI на коммите {RELEASE} {word}" in summary


def test_a_published_release_whose_tag_was_deleted_is_not_made_again(tmp_path: Path) -> None:
    gh = FakeGitHub()
    gh.published.append(gh._release(7, "v3.7.0", RELEASE, draft=False))
    code, output, summary = _decide(_event(), _repo(), gh, tmp_path)
    assert (code, output, gh.writes) == (1, "", []) and "уже опубликован, а тега нет" in summary


def test_the_servers_tag_rule_is_the_one_compared_with() -> None:
    agent = _load("vpn_relay_agent_for_release", ROOT / "scripts" / "vpn-relay-agent")
    assert release.RELEASE_TAG_RE.pattern == agent.RELEASE_TAG_RE.pattern
    tags = ["v.3.1.0", "v3.6.0", "v3.10", "v3.9.9.9", "v4.0.0-rc1", "v5", "nightly"]
    assert release.newest_tag(tags) == agent.latest_release("\n".join(tags)) == "v3.10"
    assert release.newest_tag(["v.3.1.0"]) is None


# --------------------------------------------------------------------------- #
# main went on after the release PR
# --------------------------------------------------------------------------- #
def test_the_tag_is_on_the_tested_commit_when_main_is_already_ahead(tmp_path: Path) -> None:
    git = _repo()
    late = _files(changelog=_changelog(unreleased="\n### Added\n\n- Next.\n"), **{"scripts/install.sh": "echo later\n"})
    git.line.append(NEXT)
    git.files[NEXT] = late
    gh = FakeGitHub()
    code, output, _ = _decide(_event(), git, gh, tmp_path)
    assert (code, output) == (0, f"publish=true\nsha={RELEASE}\n")
    release.publish(git, gh, RELEASE, tmp_path / "dist")
    assert gh.tag_map["v3.7.0"] == RELEASE
    assert "установка".encode() in gh.download_public("v3.7.0", "install.sh")
    # And the merge that followed is an ordinary one.
    assert release.decide(git, gh, NEXT).action == "nothing"


@pytest.mark.parametrize(("ci", "release_files", "action", "says"), [
    ("", {}, "nothing", "релиз выйдет с него"),
    ("success", {}, "refuse", f"sha={RELEASE}, dry_run=false"),
    ("failure", {}, "release", ""),
    ("success", {"changelog": _changelog(unreleased="\n- Forgotten.\n")}, "release", ""),
], ids=["its-ci-runs", "its-release-failed", "its-ci-failed", "it-was-not-in-order"])
def test_the_version_belongs_to_the_first_commit_that_can_be_released(
    ci: str, release_files: dict[str, Any], action: str, says: str
) -> None:
    """The commit after the release commit has the same version and no tag yet: released from
    there, the tag would carry a PR the release text does not name."""
    git = _repo(**release_files)
    git.line.append(NEXT)
    git.files[NEXT] = _files()
    verdict = release.decide(git, FakeGitHub(ci={RELEASE: ci, NEXT: "success"}), NEXT)
    assert verdict.action == action, verdict
    assert says in " ".join(verdict.reasons)
    assert action == "release" or RELEASE in " ".join(verdict.reasons)


# --------------------------------------------------------------------------- #
# Failures on the way
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("step", ["create draft", "upload install.sh", "upload SHA256SUMS", "publish"])
def test_a_failed_step_leaves_no_tag_and_the_next_run_goes_on_with_the_same_draft(step: str, tmp_path: Path) -> None:
    git, gh = _repo(), FakeGitHub()
    gh.fail[step] = release.GitHubError("GitHub: HTTP 502", 502)
    with pytest.raises(release.ReleaseError, match="502"):
        release.publish(git, gh, RELEASE, tmp_path / "dist")
    _assert_no_release(gh)
    left = [item["id"] for item in gh.drafts]
    assert len(left) == (0 if step == "create draft" else 1)

    gh.fail.clear()
    gh.writes.clear()
    assert release.decide(git, gh, RELEASE).action == "release"
    assert release.publish(git, gh, RELEASE, tmp_path / "dist") == "v3.7.0"
    assert gh.writes[0] == ("update draft" if left else "create draft")
    assert gh.drafts == [] and [item["tag_name"] for item in gh.published] == ["v3.6.0", "v3.7.0"]
    assert not left or gh.published[-1]["id"] == left[0]
    assert gh.tag_map["v3.7.0"] == RELEASE


def test_a_file_that_comes_back_different_is_not_published(tmp_path: Path) -> None:
    gh = FakeGitHub()
    gh.on_write["upload install.sh"] = lambda: gh.assets[gh.next_id].update(data=b"#!/bin/bash\n")
    with pytest.raises(release.ReleaseError, match="не таким, каким был загружен"):
        release.publish(_repo(), gh, RELEASE, tmp_path / "dist")
    _assert_no_release(gh)


def test_a_broken_install_script_stops_before_the_draft(tmp_path: Path) -> None:
    for files, word in (({"scripts/install.sh": "if true; then\n"}, "bash -n"), ({"scripts/install.sh": ""}, "нет scripts/install.sh")):
        gh = FakeGitHub()
        with pytest.raises(release.ReleaseError, match=word):
            release.publish(_repo(**files), gh, RELEASE, tmp_path / "dist")
        assert gh.writes == []


def test_a_draft_that_is_not_clearly_ours_stops_the_release(tmp_path: Path) -> None:
    two = FakeGitHub()
    two.drafts = [two._release(n, "v3.7.0", RELEASE, draft=True) for n in (11, 12)]
    with pytest.raises(release.ReleaseError, match="черновиков v3.7.0 несколько"):
        release.publish(_repo(), two, RELEASE, tmp_path / "dist")
    extra = FakeGitHub()
    extra.drafts = [extra._release(11, "v3.7.0", RELEASE, draft=True)]
    extra.assets[50] = {"id": 50, "name": "notes.pdf", "release": 11, "data": b""}
    with pytest.raises(release.ReleaseError, match=r"лишние файлы: notes\.pdf"):
        release.publish(_repo(), extra, RELEASE, tmp_path / "dist")
    for gh in (two, extra):
        assert not any(write.startswith(("delete", "publish")) for write in gh.writes)
        _assert_no_release(gh)


def test_a_tag_made_by_hand_meanwhile_is_not_published_over(tmp_path: Path) -> None:
    """GitHub would attach the release to the existing tag and ignore target_commitish."""
    gh = FakeGitHub()
    gh.on_write["upload SHA256SUMS"] = lambda: gh.tag_map.update({"v3.7.0": NEXT})
    with pytest.raises(release.ReleaseError, match="появился, пока готовился черновик"):
        release.publish(_repo(), gh, RELEASE, tmp_path / "dist")
    assert "publish" not in gh.writes
    # A re-run says where the tag is instead of calling it done.
    gh.writes.clear()
    with pytest.raises(release.ReleaseError, match=f"указывает на {NEXT}, а не на {RELEASE}"):
        release.publish(_repo(), gh, RELEASE, tmp_path / "dist")
    assert gh.writes == []


def test_after_the_publication_the_release_is_only_looked_at(tmp_path: Path, pauses: list[float]) -> None:
    git, gh = _repo(), FakeGitHub()
    gh.on_write["publish"] = lambda: gh.assets.clear()
    with pytest.raises(release.ReleaseError, match=r"install\.sh не скачивается") as caught:
        release.publish(git, gh, RELEASE, tmp_path / "dist")
    assert "уже виден серверам" in str(caught.value)
    assert len(pauses) == release.VERIFY_TRIES - 1
    assert gh.tag_map["v3.7.0"] == RELEASE and gh.writes[-1] == "publish"


def test_a_rerun_after_the_publication_checks_and_writes_nothing(tmp_path: Path) -> None:
    git, gh = _repo(), FakeGitHub()
    release.publish(git, gh, RELEASE, tmp_path / "dist")
    gh.writes.clear()
    assert release.publish(git, gh, RELEASE, tmp_path / "dist") == "v3.7.0"
    assert gh.writes == []
    gh.latest = "v3.6.0"
    with pytest.raises(release.ReleaseError, match=r"последним релизом помечен v3\.6\.0"):
        release.publish(git, gh, RELEASE, tmp_path / "dist")
    assert gh.writes == []


@pytest.mark.parametrize("status", [403, 404])
def test_a_refused_tag_names_the_workflow_change_behind_it(status: int, tmp_path: Path) -> None:
    git, gh = _repo(), FakeGitHub()
    gh.fail["create draft"] = release.GitHubError(f"gh: HTTP {status}", status)
    with pytest.raises(release.GitHubError):  # nothing to blame: GitHub's own words
        release.publish(git, gh, RELEASE, tmp_path / "dist")
    git.changed = [".github/workflows/ci.yml"]
    with pytest.raises(release.ReleaseError, match=r"\.github/workflows/ci\.yml.*следующий номер"):
        release.publish(git, gh, RELEASE, tmp_path / "dist")


# --------------------------------------------------------------------------- #
# A run by hand
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("dry_run", ["true", "", "False"])
def test_a_dry_run_shows_the_release_and_creates_nothing(dry_run: str, tmp_path: Path) -> None:
    gh = FakeGitHub()
    code, output, summary = _decide(_manual(RELEASE[:7], dry_run), _repo(), gh, tmp_path)
    assert (code, output, gh.writes) == (0, "", [])
    assert "ничего не создано" in summary and "Минорный релиз." in summary and RELEASE in summary
    _assert_no_release(gh)


def test_a_run_by_hand_takes_the_last_green_commit_of_main(tmp_path: Path) -> None:
    git = _repo()
    git.line.append(NEXT)
    git.files[NEXT] = _files()
    elsewhere = _sha(7)  # green once, but not in main any more
    gh = FakeGitHub(ci={BASE: "success", RELEASE: "success", NEXT: "failure", elsewhere: "success"})
    code, output, _ = _decide(_manual(dry_run="false"), git, gh, tmp_path)
    assert (code, output) == (0, f"publish=true\nsha={RELEASE}\n")


@pytest.mark.parametrize(("env", "reason"), [
    (_manual("main; id"), "нет коммита"),
    (_manual("abcdef1"), "нет коммита"),
    (_manual(_sha(8)), "нет в main"),
    (_manual(RELEASE, GITHUB_REF="refs/heads/feature"), "только с ветки main"),
    ({**_event(), "GITHUB_EVENT_NAME": "push"}, "неизвестное событие"),
], ids=["not-a-sha", "unknown-sha", "not-in-main", "from-a-branch", "another-event"])
def test_only_a_commit_of_main_can_be_asked_for(env: dict[str, str], reason: str, tmp_path: Path) -> None:
    git, gh = _repo(), FakeGitHub()
    git.files[_sha(8)] = _files()
    with pytest.raises(release.ReleaseError, match=reason):
        _decide(env, git, gh, tmp_path)
    with pytest.raises(release.ReleaseError, match="RELEASE_SHA"):
        release.cmd_publish({"RELEASE_SHA": _sha(8)}, git, gh, tmp_path / "dist")
    assert gh.writes == []


# --------------------------------------------------------------------------- #
# The release text
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(("text", "problem"), [
    ("\n \n", "пуст"),
    (NOTES.replace("## 3.7.0 — 2026-12-30", "# v3.7.0"), "первая строка"),
    (NOTES.replace("2026-12-30", "2026-12-29"), "дата 2026-12-29, а в CHANGELOG.md 2026-12-30"),
    (NOTES + "* TODO: дописать\n", "незаполненные места: TODO"),
    (NOTES + "<!-- подсказка -->\n", "незаполненные места: <!--"),
    (NOTES + "Обновитесь до vX.Y.Z и X.Y.Z.\n", "незаполненные места: X.Y.Z"),
    (NOTES + "\n### Изменено\n", "раздел «Изменено» пуст"),
    (re.sub(r"(?s)\n\nМинорный.*?\n### ", "\n\n### ", NOTES, count=1), "нет вступления"),
    ("## 3.7.0 — 2026-12-30\n\nТекст.\n\n### Added\n\n* X.\n", "нет ни одного раздела"),
    (NOTES + "\n**Full Changelog**: …\n", "уберите ссылку"),
], ids=["empty", "heading", "date", "todo", "comment", "version", "empty-section", "no-intro", "sections", "footer"])
def test_the_release_text_is_checked(text: str, problem: str) -> None:
    assert problem in " ".join(release.notes_problems(text, "3.7.0", "2026-12-30"))


def test_a_good_text_has_no_problems_and_the_size_is_limited() -> None:
    assert release.notes_problems(NOTES, "3.7.0", "2026-12-30") == []
    long = NOTES + "ж" * (release.NOTES_LIMIT // 2)
    assert "лимит GitHub" in " ".join(release.notes_problems(long, "3.7.0", "2026-12-30"))


def test_the_text_of_the_current_version_is_ready_to_be_published() -> None:
    """docs/releases/vX.Y.Z.md is written in the release PR: missing or unfinished, it fails
    here, before the merge. Every other file there is checked too."""
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    assert release.VERSION_RE.fullmatch(version), version
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    latest = re.search(r"^## \[(\d[^\]]*)\]", changelog, re.M)
    assert latest and latest.group(1) == version, "pyproject.toml and the latest section of CHANGELOG.md differ"
    versions = {path.stem.removeprefix("v") for path in (ROOT / "docs" / "releases").glob("*.md")}
    if release.version_key(version) > LAST_WITHOUT_NOTES:
        assert version in versions, f"write {release.notes_path(version)} (docs/releasing.md)"
    for each in sorted(versions):
        text = (ROOT / release.notes_path(each)).read_text(encoding="utf-8")
        released = release.release_date(changelog, each)
        assert released, f"CHANGELOG.md has no dated section {each}"
        assert release.notes_problems(text, each, released) == []


def test_the_template_in_the_guide_passes_once_filled_in() -> None:
    for guide in ("docs/releasing.md", "docs/releasing.ru.md"):
        template = re.search(r"```markdown\n(.*?)```", (ROOT / guide).read_text(encoding="utf-8"), re.S)
        assert template, guide
        assert "незаполненные места" in " ".join(release.notes_problems(template.group(1), "3.7.0", None)), guide
        filled = re.sub(r"<!--.*?-->", "текст", template.group(1), flags=re.S)
        filled = filled.replace("X.Y.Z", "3.7.0").replace("ГГГГ-ММ-ДД", "2026-12-30")
        assert release.notes_problems(filled, "3.7.0", "2026-12-30") == [], guide


# --------------------------------------------------------------------------- #
# The real git, the real gh argv
# --------------------------------------------------------------------------- #
def _git(repo: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(HOME=str(repo.parent), GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    return subprocess.run(["git", "-C", str(repo), *args], env=env, capture_output=True, text=True, check=True).stdout.strip()


def _commit(repo: Path, files: dict[str, str]) -> str:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "c")
    return _git(repo, "rev-parse", "HEAD")


def test_a_release_pr_in_a_real_repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                           capsys: pytest.CaptureFixture[str]) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "-c", "init.defaultBranch=main", "init", "-q")
    _git(repo, "config", "commit.gpgsign", "false")
    workflow = ".github/workflows/ci.yml"
    base = _commit(repo, _files("3.6.0", notes=None, **{workflow: "a\n"}))
    _git(repo, "tag", "v3.6.0")
    _git(repo, "checkout", "-q", "-b", "release/v3.7.0")
    inner = _commit(repo, _files())
    assert release.main(["check", "--repo", str(repo)], {}) == 0  # what the agent runs before the push
    assert "### Установка на новый сервер" in capsys.readouterr().out
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--no-ff", "--no-edit", "release/v3.7.0")
    merged = _git(repo, "rev-parse", "HEAD")
    later = _commit(repo, {workflow: "b\n"})
    _git(repo, "update-ref", "refs/remotes/origin/main", later)

    git = release.Git(repo)
    assert git.resolve(merged[:9]) == merged and git.resolve("v3.6.0") == base and git.resolve("0" * 40) is None
    assert git.before(later) == [merged, base]  # the merge, not the commit inside the PR
    assert git.on_main(merged) and git.on_main(inner) and not git.on_main(_commit(repo, {"x": "y"}))
    assert git.show(base, "docs/releases/v3.7.0.md") is None
    assert git.workflows_changed_since(merged) == [workflow] and git.workflows_changed_since(later) == []
    assert git.tags() == ["v3.6.0"]

    gh = FakeGitHub(tags={"v3.6.0": base}, ci={merged: "success", later: "success"})
    monkeypatch.setattr(release, "GitHub", lambda _repo: gh)
    output = tmp_path / "output"
    env = {**_event(merged), "GITHUB_REPOSITORY": REPO, "GITHUB_OUTPUT": str(output)}
    assert release.main(["decide", "--repo", str(repo)], env) == 0
    assert output.read_text() == f"publish=true\nsha={merged}\n"
    assert release.main(["publish", "--repo", str(repo), "--out", str(tmp_path / "dist")], {"RELEASE_SHA": merged}) == 0
    assert gh.tag_map["v3.7.0"] == merged
    assert release.main(["decide", "--repo", str(repo)], _event(later)) == 0
    # release-installer.yml builds the same two files.
    assert release.main(["installer", "--repo", str(repo), "--rev", merged, "--out", str(tmp_path / "again")], {}) == 0
    for name in release.ASSETS:
        assert (tmp_path / "again" / name).read_bytes() == gh.download_public("v3.7.0", name)
    subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=tmp_path / "again", check=True, capture_output=True)
    assert release.main(["installer", "--repo", str(repo), "--rev", "nope"], {}) == 1


GH_STUB = """#!/bin/sh
printf '%s\\n' "$@" > "$STUB_DIR/argv"
cat > "$STUB_DIR/stdin"
n=$(cat "$STUB_DIR/left" 2>/dev/null || echo 0)
[ "$n" -gt 0 ] || { printf '[]'; exit 0; }
echo $((n - 1)) > "$STUB_DIR/left"
echo "gh: broken (HTTP $(cat "$STUB_DIR/status"))" >&2
exit 1
"""


def test_the_calls_of_gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pauses: list[float]) -> None:
    stub = tmp_path / "gh"
    stub.write_text(GH_STUB, encoding="utf-8")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("STUB_DIR", str(tmp_path))
    gh = release.GitHub(REPO)

    def argv() -> list[str]:
        return (tmp_path / "argv").read_text(encoding="utf-8").splitlines()

    gh.call("POST", f"repos/{REPO}/releases", payload={"body": "$(id) `x` \n строка"})
    assert argv() == ["api", "--method", "POST", "-H", "Accept: application/vnd.github+json", f"repos/{REPO}/releases",
                      "--input", "-"]
    assert json.loads((tmp_path / "stdin").read_text()) == {"body": "$(id) `x` \n строка"}
    gh.call("POST", "https://uploads.github.com/x?name=install.sh", upload=tmp_path / "install.sh")
    assert argv()[-4:] == ["-H", "Content-Type: application/octet-stream", "--input", str(tmp_path / "install.sh")]

    # A read is repeated when GitHub is at fault, not when the request is; a write never is.
    (tmp_path / "status").write_text("502")
    (tmp_path / "left").write_text("2")
    assert gh.tags() == {} and len(pauses) == 2
    (tmp_path / "left").write_text("3")
    with pytest.raises(release.GitHubError) as caught:
        gh.tags()
    assert caught.value.status == 502 and "HTTP 502" in str(caught.value)
    pauses.clear()
    (tmp_path / "status").write_text("404")
    (tmp_path / "left").write_text("1")
    with pytest.raises(release.GitHubError):
        gh.tags()
    (tmp_path / "status").write_text("502")
    (tmp_path / "left").write_text("1")
    with pytest.raises(release.GitHubError):
        gh.call("DELETE", f"repos/{REPO}/releases/assets/1")
    assert pauses == []
