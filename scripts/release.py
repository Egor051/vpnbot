#!/usr/bin/env python3
"""Decide on, build and publish a release (.github/workflows/release.yml, docs/releasing.md).

    python3 scripts/release.py check       # the release PR, before the push: no network, changes nothing
    python3 scripts/release.py decide      # the workflow's read-only job: is there a release to make?
    python3 scripts/release.py publish     # the workflow's one job that may write
    python3 scripts/release.py installer --repo DIR --rev REV --out DIR
                                           # install.sh + SHA256SUMS (release-installer.yml too)

A tag is what the servers follow the moment it exists: relays deploy the newest one
(latest_release in scripts/vpn-relay-agent, relay_latest_release in scripts/deploy.sh) and
install.sh installs the release GitHub calls latest. So a tag is made in one way only: GitHub
makes it when a finished draft is published, on the commit CI was green on.

The commit is always the one CI tested, never "main as it is now". A commit merged after the
release commit still carries the same version, and before the tag exists it looks just like a
release commit; earlier_release_commit() tells them apart.

Everything about a commit is read out of git (`git show <sha>:<path>`); nothing of it is run,
only `bash -n` parses its install.sh. GitHub is reached through `gh api`, the token is in
GH_TOKEN. What the owner reads (reasons, the summary) is in Russian, like the release texts.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import subprocess  # noqa: S404 — fixed argv lists (git, gh, bash -n), never a shell
import sys
import time
import tomllib
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal

DEFAULT_REPO = "Egor051/vpnbot"
MAIN = "main"
CI_WORKFLOW = "ci.yml"
WORKFLOWS_DIR = ".github/workflows"
INSTALLER = "scripts/install.sh"
# install.sh hands the first superadmin over to this module: a commit without it is not installable.
CLAIM_MODULE = "services/superadmin_claim.py"
ASSETS = ("install.sh", "SHA256SUMS")

VERSION_RE = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}")
# The servers' RELEASE TAG RULE (scripts/vpn-relay-agent; tests/test_release.py compares the two):
# a stray `v3.7` or `v3.7.0.1` counts for them, so it counts here.
RELEASE_TAG_RE = re.compile(r"v[0-9]+(?:\.[0-9]+){1,3}")
SHA_RE = re.compile(r"[0-9a-f]{40}")
SHORT_SHA_RE = re.compile(r"[0-9a-f]{7,40}")

SECTIONS = ("Добавлено", "Безопасность", "Изменено", "Исправлено")
# What a template leaves behind. `<...>` and `{...}` are not here: real texts have them.
UNFILLED_RE = re.compile(
    r"\b(?:TODO|TBD|FIXME|XXX)\b|\bX\.Y\.Z\b|\b(?:YYYY-MM-DD|ГГГГ-ММ-ДД)\b|\bЗАПОЛНИТ[ЕЬ]\b|<!--|\?\?\?"
)
# GitHub refuses a release body over 125 000 characters. Counted in bytes, so it holds
# however GitHub counts; the rest of the limit is for what release_body() appends.
NOTES_LIMIT = 120_000

VERIFY_TRIES = 6
VERIFY_PAUSE = 10.0
GET_TRIES = 3
GET_PAUSE = 5.0
# install.sh is ~100 KB: a download over this is not our file.
DOWNLOAD_LIMIT = 8 * 1024 * 1024
MAX_PAGES = 50
# How far back earlier_release_commit() looks for the commit that brought the version.
HISTORY_LIMIT = 500


class ReleaseError(RuntimeError):
    """A reason to stop, in words for the owner."""


class GitHubError(ReleaseError):
    def __init__(self, message: str, status: int | None) -> None:
        super().__init__(message)
        self.status = status


# --------------------------------------------------------------------------- #
# git and GitHub
# --------------------------------------------------------------------------- #
class Git:
    """Reads commits of a clone. The working tree is never consulted."""

    def __init__(self, repo: Path) -> None:
        self.repo = repo

    def _run(self, *args: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(  # noqa: S603 — argv list, no shell
            ["git", "-C", str(self.repo), *args], capture_output=True, check=False, timeout=120,  # noqa: S607
        )

    def _out(self, *args: str) -> bytes:
        done = self._run(*args)
        if done.returncode != 0:
            raise ReleaseError(f"git {args[0]}: {done.stderr.decode('utf-8', 'replace').strip()}")
        return done.stdout

    def resolve(self, rev: str) -> str | None:
        """The full sha of the commit *rev* names, or None."""
        done = self._run("rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{commit}}")
        sha = done.stdout.decode("ascii", "replace").strip()
        return sha if done.returncode == 0 and SHA_RE.fullmatch(sha) else None

    def show(self, rev: str, path: str) -> bytes | None:
        """The file at that commit, or None when the commit does not have it."""
        if self._run("cat-file", "-e", f"{rev}:{path}").returncode != 0:
            return None
        return self._out("cat-file", "blob", f"{rev}:{path}")

    def on_main(self, sha: str) -> bool:
        return self._run("merge-base", "--is-ancestor", sha, f"refs/remotes/origin/{MAIN}").returncode == 0

    def before(self, sha: str) -> list[str]:
        """main's earlier states, newest first: the first-parent line under *sha*."""
        out = self._out("rev-list", "--first-parent", f"--max-count={HISTORY_LIMIT + 1}", sha)
        return out.decode("ascii").split()[1:]

    def workflows_changed_since(self, sha: str) -> list[str]:
        """The workflow files of *sha* that main now has in another form, or not at all."""
        out = self._out("diff", "--name-only", "--no-renames", "--diff-filter=AM",
                        f"refs/remotes/origin/{MAIN}", sha, "--", WORKFLOWS_DIR)
        return out.decode("utf-8", "replace").split("\n")[:-1]

    def tags(self) -> list[str]:
        return self._out("tag", "-l", "v*").decode("utf-8", "replace").split("\n")[:-1]


class GitHub:
    """`gh api` for one repository. call() is the one place that reaches the API."""

    def __init__(self, repo: str) -> None:
        self.repo = repo

    def call(self, method: str, url: str, *, payload: Any = None, upload: Path | None = None,
             accept: str = "application/vnd.github+json") -> bytes:
        argv = ["gh", "api", "--method", method, "-H", f"Accept: {accept}", url]
        stdin: bytes | None = None
        if upload is not None:
            argv += ["-H", "Content-Type: application/octet-stream", "--input", str(upload)]
        elif payload is not None:
            argv += ["--input", "-"]
            stdin = json.dumps(payload).encode("utf-8")
        try:
            done = subprocess.run(argv, input=stdin, capture_output=True, check=False, timeout=180)  # noqa: S603
        except subprocess.TimeoutExpired:
            raise GitHubError(f"GitHub: {method} {url}: нет ответа за 180 с", None) from None
        if done.returncode != 0:
            text = done.stderr.decode("utf-8", "replace").strip()
            status = re.search(r"\(HTTP (\d{3})\)", text)
            raise GitHubError(f"GitHub: {method} {url}: {text[:2000]}", int(status.group(1)) if status else None)
        return done.stdout

    def get(self, path: str, *, accept: str = "application/vnd.github+json") -> bytes:
        """A read, repeated when GitHub or the network failed. Writes are never repeated here:
        a write whose answer was lost may have been done, and the next run looks first."""
        for left in range(GET_TRIES - 1, -1, -1):
            try:
                return self.call("GET", f"repos/{self.repo}/{path}", accept=accept)
            except GitHubError as exc:
                if left == 0 or (exc.status is not None and exc.status < 500 and exc.status != 429):
                    raise
                time.sleep(GET_PAUSE)
        raise AssertionError("unreachable")

    def pages(self, path: str) -> Iterator[dict[str, Any]]:
        for page in range(1, MAX_PAGES + 1):
            items = json.loads(self.get(f"{path}?per_page=100&page={page}"))
            yield from items
            if len(items) < 100:
                return
        raise ReleaseError(f"GitHub: {path}: больше {MAX_PAGES} страниц")

    def tags(self) -> dict[str, str]:
        """Every tag -> the commit it names (an annotated tag is already followed)."""
        return {item["name"]: item["commit"]["sha"] for item in self.pages("tags")}

    def releases(self) -> list[dict[str, Any]]:
        """Drafts too, but only for a token that may write."""
        return list(self.pages("releases"))

    def ci_runs(self, query: str) -> list[dict[str, Any]]:
        """CI's runs for pushes to this repository's own main."""
        path = f"actions/workflows/{CI_WORKFLOW}/runs?event=push&branch={MAIN}&per_page=100&{query}"
        return [
            run for run in json.loads(self.get(path))["workflow_runs"]
            if run["event"] == "push" and run["head_branch"] == MAIN
            and (run.get("head_repository") or {}).get("full_name") == self.repo
        ]

    def download_public(self, tag: str, name: str) -> bytes:
        """A release file the way a server gets it: the public URL, no token."""
        url = f"https://github.com/{self.repo}/releases/download/{tag}/{name}"
        with urllib.request.urlopen(url, timeout=60) as answer:
            data: bytes = answer.read(DOWNLOAD_LIMIT + 1)
        return data


# --------------------------------------------------------------------------- #
# The version, CHANGELOG.md, the release text
# --------------------------------------------------------------------------- #
Reader = Callable[[str], bytes | None]


def reader(git: Git, sha: str) -> Reader:
    return lambda path: git.show(sha, path)


def _text(read: Reader, path: str) -> str | None:
    data = read(path)
    return None if data is None else data.decode("utf-8", "replace")


def project_version(read: Reader) -> str:
    text = _text(read, "pyproject.toml")
    try:
        version = tomllib.loads(text or "")["project"]["version"]
    except (tomllib.TOMLDecodeError, KeyError, TypeError) as exc:
        raise ReleaseError(f"pyproject.toml: не прочитать [project] version ({exc!r})") from None
    return str(version)


def version_key(tag_or_version: str) -> tuple[int, ...]:
    """The servers' order (_release_key of scripts/vpn-relay-agent)."""
    return tuple(int(part) for part in tag_or_version.removeprefix("v").split("."))


def newest_tag(tags: Mapping[str, str] | list[str]) -> str | None:
    return max((tag for tag in tags if RELEASE_TAG_RE.fullmatch(tag)), key=version_key, default=None)


def notes_path(version: str) -> str:
    return f"docs/releases/v{version}.md"


def _changelog_sections(text: str) -> list[tuple[str, str]]:
    """(heading line, body) of every `## ` section. The `[x]: url` list at the end is not a body."""
    sections: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        if line.startswith("## "):
            sections.append((line.rstrip(), []))
        elif sections and not re.match(r"\[[^\]]+\]: ", line):
            sections[-1][1].append(line)
    return [(heading, "\n".join(lines).strip()) for heading, lines in sections]


def _is_date(value: str) -> bool:
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def release_date(changelog: str, version: str) -> str | None:
    """The date in `## [3.7.0](url) — 2026-12-30`, or None: no such section, or no real date."""
    pattern = re.compile(rf"## \[{re.escape(version)}\](?:\([^)]*\))? — (\S+)")
    for heading, _ in _changelog_sections(changelog):
        match = pattern.fullmatch(heading)
        if match and _is_date(match.group(1)):
            return match.group(1)
    return None


def changelog_problems(changelog: str, version: str) -> list[str]:
    problems = []
    if release_date(changelog, version) is None:
        problems.append(f"в CHANGELOG.md нет датированного раздела `## [{version}](…) — ГГГГ-ММ-ДД`")
    unreleased = [body for heading, body in _changelog_sections(changelog) if heading == "## [Unreleased]"]
    if len(unreleased) != 1:
        problems.append("в CHANGELOG.md должен быть ровно один раздел `## [Unreleased]`")
    elif unreleased[0]:
        problems.append(f"раздел [Unreleased] в CHANGELOG.md не пуст: эти изменения уже в коммите, "
                        f"перенесите их в раздел {version}")
    return problems


def notes_problems(text: str, version: str, released: str | None) -> list[str]:
    """What is wrong with docs/releases/vX.Y.Z.md. *released* is the date in CHANGELOG.md."""
    path = notes_path(version)
    if not text.strip():
        return [f"{path} пуст"]
    problems = []
    heading, _, rest = text.strip().partition("\n")
    match = re.fullmatch(rf"## {re.escape(version)} — (\S+)", heading.rstrip())
    if match is None:
        problems.append(f"{path}: первая строка должна быть `## {version} — ГГГГ-ММ-ДД`, а там `{heading.rstrip()}`")
    elif released is not None and match.group(1) != released:
        problems.append(f"{path}: дата {match.group(1)}, а в CHANGELOG.md {released}")

    intro, *sections = re.split(r"^### ", rest, flags=re.M)
    if not intro.strip():
        problems.append(f"{path}: нет вступления (что за релиз и что важно перед обновлением)")
    names = []
    for section in sections:
        name, _, body = section.partition("\n")
        names.append(name.strip())
        if not body.strip():
            problems.append(f"{path}: раздел «{name.strip()}» пуст")
    if not set(names) & set(SECTIONS):
        problems.append(f"{path}: нет ни одного раздела из «{'», «'.join(SECTIONS)}»")

    unfilled = sorted({found.group(0) for found in UNFILLED_RE.finditer(text)})
    if unfilled:
        problems.append(f"{path}: незаполненные места: {', '.join(unfilled)}")
    if "Full Changelog" in text or "Полный список:" in text:
        problems.append(f"{path}: уберите ссылку на полный список изменений — её добавляет workflow")
    size = len(text.encode("utf-8"))
    if size > NOTES_LIMIT:
        problems.append(f"{path}: {size} байт, а можно не больше {NOTES_LIMIT} (лимит GitHub на текст релиза)")
    return problems


def content_problems(read: Reader, version: str) -> list[str]:
    """What the commit itself lacks to be released as *version*."""
    changelog = _text(read, "CHANGELOG.md") or ""
    problems = changelog_problems(changelog, version)
    notes = _text(read, notes_path(version))
    if notes is None:
        problems.append(f"нет файла с текстом релиза {notes_path(version)}")
    else:
        problems += notes_problems(notes, version, release_date(changelog, version))
    return problems


def install_command(repo: str) -> str:
    """The command of docs/install.md."""
    base = f"https://github.com/{repo}/releases/latest/download"
    return (f"curl -fsSLO {base}/install.sh && curl -fsSLO {base}/SHA256SUMS "
            "&& sha256sum -c --ignore-missing SHA256SUMS && sudo bash install.sh")


def release_body(read: Reader, repo: str, version: str, previous: str | None) -> str:
    """docs/releases/vX.Y.Z.md, then the install command and the links to every change."""
    notes = _text(read, notes_path(version))
    released = release_date(_text(read, "CHANGELOG.md") or "", version)
    if notes is None or released is None:
        raise ReleaseError(f"нет текста релиза {version}")
    tag, url = f"v{version}", f"https://github.com/{repo}"
    anchor = f"{version.replace('.', '')}--{released}"
    links = f"Полный список: [CHANGELOG.md]({url}/blob/{tag}/CHANGELOG.md#{anchor})"
    if previous is not None:
        links += f" · **Full Changelog**: {url}/compare/{previous}...{tag}"
    return (
        f"{notes.strip()}\n\n"
        f"### Установка на новый сервер\n\n```bash\n{install_command(repo)}\n```\n\n"
        f"{links}\n"
    )


# --------------------------------------------------------------------------- #
# Is there a release to make?
# --------------------------------------------------------------------------- #
CIState = Literal["success", "pending", "failure", "none"]
CI_WORDS: dict[CIState, str] = {
    "success": "зелёный", "pending": "ещё идёт", "failure": "не зелёный", "none": "не запускался",
}


@dataclass(frozen=True)
class Verdict:
    """release — make it; nothing — an ordinary merge; refuse — a new version that may not go out."""

    action: Literal["release", "nothing", "refuse"]
    sha: str
    version: str
    reasons: tuple[str, ...] = ()


def ci_state(gh: GitHub, sha: str) -> CIState:
    """CI of the push of this very commit to main (a re-run is the same run, its last attempt)."""
    runs = [run for run in gh.ci_runs(f"head_sha={sha}") if run["head_sha"] == sha]
    if not runs:
        return "none"
    run = max(runs, key=lambda item: int(item["run_number"]))
    if run["status"] != "completed":
        return "pending"
    return "success" if run["conclusion"] == "success" else "failure"


def earlier_release_commit(git: Git, gh: GitHub, sha: str, version: str) -> tuple[str, CIState] | None:
    """The commit this version belongs to, when it is an earlier one than *sha*.

    Merged right after the release PR, *sha* has its version and no tag exists yet: released
    from here, the tag would take in a PR that is not in the release text. The version belongs
    to the first commit of main that can be released: its files are in order and its CI is
    green or still running. A release commit whose CI failed, or whose files were not in order,
    leaves the version to the commit that repairs it.
    """
    same = []
    for commit in git.before(sha):
        try:
            if project_version(reader(git, commit)) != version:
                break
        except ReleaseError:
            break
        same.append(commit)
    for commit in reversed(same):
        if not content_problems(reader(git, commit), version):
            state = ci_state(gh, commit)
            if state in {"success", "pending"}:
                return commit, state
    return None


def decide(git: Git, gh: GitHub, sha: str) -> Verdict:
    read = reader(git, sha)
    version = project_version(read)
    tag = f"v{version}"
    tags = gh.tags()
    if tag in tags:
        return Verdict("nothing", sha, version, (f"тег {tag} уже есть",))

    def refuse(*reasons: str) -> Verdict:
        return Verdict("refuse", sha, version, reasons)

    if not VERSION_RE.fullmatch(version):
        return refuse(f"версия в pyproject.toml — `{version}`, а нужна MAJOR.MINOR.PATCH")
    newest = newest_tag(tags)
    if newest is not None and version_key(version) <= version_key(newest):
        return refuse(f"версия {version} не больше последнего тега {newest}")
    if any(item["tag_name"] == tag and not item["draft"] for item in gh.releases()):
        return refuse(f"релиз {tag} уже опубликован, а тега нет: тег удалили? Восстановите его или поднимите версию")

    earlier = earlier_release_commit(git, gh, sha, version)
    if earlier is not None:
        commit, state = earlier
        belongs = f"версия {version} принадлежит более раннему коммиту {commit}, его CI {CI_WORDS[state]}"
        if state == "pending":
            return Verdict("nothing", sha, version, (f"{belongs}: релиз выйдет с него",))
        return refuse(f"{belongs}, но релиза ещё нет. Если его прогон Release не в очереди, а упал — "
                      f"запустите Release вручную: sha={commit}, dry_run=false")

    reasons = content_problems(read, version)
    state = ci_state(gh, sha)
    if state != "success":
        reasons.append(f"CI на коммите {sha} {CI_WORDS[state]}")
    return refuse(*reasons) if reasons else Verdict("release", sha, version)


# --------------------------------------------------------------------------- #
# The files, the draft, the publication
# --------------------------------------------------------------------------- #
def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_installer(git: Git, rev: str, out: Path) -> dict[str, str]:
    """install.sh of that commit and its SHA256SUMS in *out*; name -> sha256."""
    data = git.show(rev, INSTALLER)
    if not data:
        raise ReleaseError(f"в коммите {rev} нет {INSTALLER}")
    if git.show(rev, CLAIM_MODULE) is None:
        raise ReleaseError(f"в коммите {rev} нет {CLAIM_MODULE}: установщик не сможет выдать ссылку суперадмину")
    out.mkdir(parents=True, exist_ok=True)
    script = out / "install.sh"
    script.write_bytes(data)
    script.chmod(0o755)
    parsed = subprocess.run(["bash", "-n", str(script)], capture_output=True, check=False, timeout=60)  # noqa: S603, S607
    if parsed.returncode != 0:
        raise ReleaseError(f"bash -n {INSTALLER}: {parsed.stderr.decode('utf-8', 'replace').strip()}")
    sums = f"{_sha256(data)}  install.sh\n".encode("ascii")
    (out / "SHA256SUMS").write_bytes(sums)
    return {"install.sh": _sha256(data), "SHA256SUMS": _sha256(sums)}


def _write_refused(git: Git, sha: str, exc: GitHubError) -> ReleaseError:
    """GITHUB_TOKEN may not put a tag on a commit whose workflow files are not main's own
    (docs.github.com, "Create a release"); GitHub says so with a bare 404 or 403."""
    changed = git.workflows_changed_since(sha) if exc.status in {403, 404} else []
    if not changed:
        return exc
    return ReleaseError(
        f"{exc}\nПохоже, причина в том, что после релизного коммита в main изменились {', '.join(changed)}: "
        "GitHub не даёт GITHUB_TOKEN ставить тег на коммит с другими файлами workflow. "
        "Выпустите следующий номер версии новым релизным PR (docs/releasing.ru.md)"
    )


def prepare_draft(gh: GitHub, tag: str, sha: str, body: str) -> dict[str, Any]:
    """The one draft of this tag: the one a failed run left, or a new one."""
    found = [item for item in gh.releases() if item["tag_name"] == tag]
    if any(not item["draft"] for item in found):
        raise ReleaseError(f"релиз {tag} уже опубликован, его workflow не меняет")
    if len(found) > 1:
        raise ReleaseError(f"черновиков {tag} несколько ({', '.join(item['html_url'] for item in found)}): оставьте один")
    fields = {"tag_name": tag, "target_commitish": sha, "name": tag, "body": body, "draft": True, "prerelease": False}
    if found:
        answer = gh.call("PATCH", f"repos/{gh.repo}/releases/{int(found[0]['id'])}", payload=fields)
    else:
        answer = gh.call("POST", f"repos/{gh.repo}/releases", payload=fields)
    draft: dict[str, Any] = json.loads(answer)
    if draft["draft"] is not True or draft["tag_name"] != tag or draft["target_commitish"] != sha:
        raise ReleaseError(f"GitHub сохранил не тот черновик: {draft['html_url']}")
    return draft


def attach_files(gh: GitHub, release_id: int, files: Path, digests: Mapping[str, str]) -> None:
    """Exactly the two files, each downloaded back and compared."""
    present = list(gh.pages(f"releases/{release_id}/assets"))
    strangers = sorted(item["name"] for item in present if item["name"] not in digests)
    if strangers:
        raise ReleaseError(f"в черновике лишние файлы: {', '.join(strangers)}. Удалите их и повторите")
    for item in present:  # a copy left by a failed run, perhaps half uploaded
        gh.call("DELETE", f"repos/{gh.repo}/releases/assets/{int(item['id'])}")
    for name, digest in digests.items():
        url = f"https://uploads.github.com/repos/{gh.repo}/releases/{release_id}/assets?name={name}"
        asset = json.loads(gh.call("POST", url, upload=files / name))
        data = gh.get(f"releases/assets/{int(asset['id'])}", accept="application/octet-stream")
        if _sha256(data) != digest:
            raise ReleaseError(f"{name} скачался из черновика не таким, каким был загружен")


def published_problems(gh: GitHub, tag: str, sha: str, digests: Mapping[str, str]) -> list[str]:
    problems = []
    on = gh.tags().get(tag)
    if on != sha:
        problems.append(f"тег {tag} указывает на {on}, а не на {sha}")
    latest = json.loads(gh.get("releases/latest"))["tag_name"]
    if latest != tag:
        problems.append(f"последним релизом помечен {latest}, а не {tag}")
    for name, digest in digests.items():
        try:
            data = gh.download_public(tag, name)
        except (OSError, http.client.HTTPException) as exc:  # urllib's errors are OSErrors
            problems.append(f"{name} не скачивается: {exc}")
        else:
            if _sha256(data) != digest:
                problems.append(f"{name} скачивается не тем, что собран из {sha}")
    return problems


def verify_published(gh: GitHub, tag: str, sha: str, digests: Mapping[str, str]) -> None:
    """Looks several times: GitHub shows a fresh release with a delay. Changes nothing."""
    problems: list[str] = []
    for attempt in range(VERIFY_TRIES):
        if attempt:
            time.sleep(VERIFY_PAUSE)
        problems = published_problems(gh, tag, sha, digests)
        if not problems:
            return
    raise ReleaseError(f"{tag} уже виден серверам, но проверка не прошла: {'; '.join(problems)}. "
                       "Workflow опубликованное не меняет, посмотрите релиз сами")


def publish(git: Git, gh: GitHub, sha: str, files: Path) -> str:
    """Make the release of *sha*; its tag. Every step before the last write leaves no tag."""
    # The world may have moved since the decide job, so it is all looked at again.
    verdict = decide(git, gh, sha)
    tag = f"v{verdict.version}"
    if verdict.action != "release":
        if tag in gh.tags():  # a re-run after the publication, or a tag somebody made meanwhile
            verify_published(gh, tag, sha, build_installer(git, sha, files))
            return tag
        raise ReleaseError("; ".join(verdict.reasons))

    digests = build_installer(git, sha, files)
    body = release_body(reader(git, sha), gh.repo, verdict.version, newest_tag(gh.tags()))
    try:
        draft = prepare_draft(gh, tag, sha, body)
        release_id = int(draft["id"])
        print(f"черновик {tag} на {sha}: {draft['html_url']}")
        attach_files(gh, release_id, files, digests)
        print(f"{' и '.join(digests)} приложены, скачаны обратно, sha256 совпали")
        if tag in gh.tags():  # an existing tag would win over target_commitish
            raise ReleaseError(f"тег {tag} появился, пока готовился черновик: релиз не опубликован")
        gh.call("PATCH", f"repos/{gh.repo}/releases/{release_id}", payload={
            "tag_name": tag, "target_commitish": sha, "draft": False, "prerelease": False, "make_latest": "true",
        })
    except GitHubError as exc:
        raise _write_refused(git, sha, exc) from exc
    verify_published(gh, tag, sha, digests)
    return tag


# --------------------------------------------------------------------------- #
# What started the workflow
# --------------------------------------------------------------------------- #
def ignored_ci_run(env: Mapping[str, str], repo: str) -> str | None:
    """Why the finished CI run is not one to release from, or None. `workflow_run` also fires
    for pull requests, forks' included (a fork's branch may be called main too)."""
    if env.get("RUN_EVENT") != "push":
        return f"CI запускал {env.get('RUN_EVENT')}, а не push"
    if env.get("RUN_REPOSITORY") != repo:
        return f"CI шёл для репозитория {env.get('RUN_REPOSITORY')}, а не {repo}"
    if env.get("RUN_BRANCH") != MAIN:
        return f"CI шёл для ветки {env.get('RUN_BRANCH')}, а не {MAIN}"
    if env.get("RUN_CONCLUSION") != "success":
        return f"CI завершился с результатом {env.get('RUN_CONCLUSION')}"
    return None


def commit_to_release(env: Mapping[str, str], git: Git, gh: GitHub) -> tuple[str | None, str]:
    """(the commit to look at, "") or (None, why there is none)."""
    if env.get("GITHUB_REF") != f"refs/heads/{MAIN}":
        raise ReleaseError(f"Release запускают только с ветки {MAIN}, а не с {env.get('GITHUB_REF')}")
    event = env.get("GITHUB_EVENT_NAME")
    if event == "workflow_run":
        why = ignored_ci_run(env, gh.repo)
        if why is not None:
            return None, why
        wanted = env.get("RUN_SHA", "")
    elif event == "workflow_dispatch":
        wanted = env.get("INPUT_SHA", "").strip().lower()
        if not wanted:
            green = (run["head_sha"] for run in gh.ci_runs("status=success") if run["conclusion"] == "success")
            wanted = next((sha for sha in green if SHA_RE.fullmatch(sha) and git.on_main(sha)), "")
            if not wanted:
                raise ReleaseError(f"в {MAIN} не нашлось коммита с зелёным CI")
    else:
        raise ReleaseError(f"неизвестное событие {event}")
    sha = git.resolve(wanted) if SHORT_SHA_RE.fullmatch(wanted) else None
    if sha is None:
        raise ReleaseError(f"нет коммита `{wanted}`")
    if not git.on_main(sha):
        raise ReleaseError(f"коммита {sha} нет в {MAIN}")
    return sha, ""


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
def _annotate(level: Literal["notice", "warning", "error"], text: str) -> None:
    """A line of the log that GitHub also shows on the run's page."""
    escaped = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    print(f"::{level} title=Release::{escaped}", flush=True)


def _append(env: Mapping[str, str], name: str, text: str) -> None:
    path = env.get(name)
    if path:
        with Path(path).open("a", encoding="utf-8") as handle:
            handle.write(text)


def cmd_decide(env: Mapping[str, str], git: Git, gh: GitHub) -> int:
    # Only a manual run can be a dry one, and it is one unless it says exactly "false".
    dry_run = env.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and env.get("INPUT_DRY_RUN") != "false"
    sha, why = commit_to_release(env, git, gh)
    if sha is None:
        _annotate("notice", f"Выпускать нечего: {why}.")
        _append(env, "GITHUB_STEP_SUMMARY", f"Выпускать нечего: {why}.\n")
        return 0
    verdict = decide(git, gh, sha)
    if verdict.action != "release":
        refused = verdict.action == "refuse"
        head = f"Релиз {verdict.version} не выпущен" if refused else "Выпускать нечего"
        for reason in verdict.reasons:
            _annotate("error" if refused else "notice", f"{head}: {reason}.")
        listed = "".join(f"- {reason}\n" for reason in verdict.reasons)
        _append(env, "GITHUB_STEP_SUMMARY", f"### {head}\n\nКоммит `{sha}`\n\n{listed}")
        return 1 if refused else 0

    tag = f"v{verdict.version}"
    head = f"{tag} готов к выпуску, но это dry_run: ничего не создано" if dry_run else f"Выпускаю {tag}"
    _annotate("notice", f"{head}. Коммит {sha}.")
    changed = git.workflows_changed_since(sha)
    if changed:
        _annotate("warning", f"После этого коммита в main изменились {', '.join(changed)}: GitHub может "
                             "отказать GITHUB_TOKEN в создании тега (docs/releasing.ru.md).")
    body = release_body(reader(git, sha), gh.repo, verdict.version, newest_tag(gh.tags()))
    _append(env, "GITHUB_STEP_SUMMARY", f"### {head}\n\nКоммит `{sha}`. Текст релиза:\n\n---\n\n{body}")
    if not dry_run:
        _append(env, "GITHUB_OUTPUT", f"publish=true\nsha={sha}\n")
    return 0


def cmd_publish(env: Mapping[str, str], git: Git, gh: GitHub, files: Path) -> int:
    sha = env.get("RELEASE_SHA", "")
    if not SHA_RE.fullmatch(sha) or git.resolve(sha) != sha or not git.on_main(sha):
        raise ReleaseError(f"RELEASE_SHA: коммита `{sha}` нет в {MAIN}")
    tag = publish(git, gh, sha, files)
    url = f"https://github.com/{gh.repo}/releases/tag/{tag}"
    _annotate("notice", f"{tag} опубликован: {url}")
    _append(env, "GITHUB_STEP_SUMMARY", f"### {tag} опубликован\n\n{url}\n\nКоммит `{sha}`\n")
    return 0


def cmd_check(root: Path, repo: str) -> int:
    """The working tree as a release commit: what it lacks, or the text GitHub will show."""
    def read(path: str) -> bytes | None:
        file = root / path
        return file.read_bytes() if file.is_file() else None

    version = project_version(read)
    newest = newest_tag(Git(root).tags())
    if not VERSION_RE.fullmatch(version):
        problems = [f"версия в pyproject.toml — `{version}`, а нужна MAJOR.MINOR.PATCH"]
    else:
        problems = content_problems(read, version)
        if newest is not None and version_key(version) <= version_key(newest):
            problems.insert(0, f"версия {version} не больше последнего тега {newest}")
    for problem in problems:
        print(f"- {problem}", file=sys.stderr)
    if problems:
        return 1
    print(release_body(read, repo, version, newest))
    return 0


def main(argv: list[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "decide", "publish", "installer"):
        command = commands.add_parser(name)
        command.add_argument("--repo", type=Path, default=Path.cwd(), help="the clone to read")
        if name in {"publish", "installer"}:
            command.add_argument("--out", type=Path, default=Path("dist"), help="where the two files go")
        if name == "installer":
            command.add_argument("--rev", required=True, help="the commit to take install.sh from")
    args = parser.parse_args(argv)
    repo = env.get("GITHUB_REPOSITORY") or DEFAULT_REPO
    git = Git(args.repo)
    try:
        if args.command == "check":
            return cmd_check(args.repo, repo)
        if args.command == "decide":
            return cmd_decide(env, git, GitHub(repo))
        if args.command == "publish":
            return cmd_publish(env, git, GitHub(repo), args.out)
        build_installer(git, args.rev, args.out)
        print((args.out / "SHA256SUMS").read_text(encoding="ascii"), end="")
        return 0
    except ReleaseError as exc:
        _annotate("error", str(exc))
        _append(env, "GITHUB_STEP_SUMMARY", f"### Release остановился\n\n{exc}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
