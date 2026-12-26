"""The bot's own releases on GitHub (services/fleet.py, docs/fleet-update.md).

The list of releases names the last one; drafts and prereleases are left out. A relay does not read
that list: it moves to the highest tag there is, made with a release or without one, so the tags are
read too (``tags``, ``relay_takes``). `compare` says how many commits
``main`` is ahead: the main server moves to ``origin/main``, not to the tag. No token: 60 requests an
hour for this address, the answers are kept for a while.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from adapters.github_releases import API, GithubError, Transport, aiohttp_transport

TAG_RE = re.compile(r"v(\d{1,4})\.(\d{1,4})\.(\d{1,4})")
# The relay's rule: scripts/vpn-relay-agent RELEASE_TAG_RE and latest_release (tests/test_relay_release_tag.py).
RELAY_TAG_RE = re.compile(r"v[0-9]+(?:\.[0-9]+){1,3}")
SHA_RE = re.compile(r"[0-9a-f]{40}")
CACHE_SECONDS = 600.0
CACHE_MAX = 16
# Releases of GitHub's first page that are looked at.
PER_PAGE = 20
BODY_MAX = 125_000
# What scripts/release.py adds after docs/releases/vX.Y.Z.md: nothing for a server that is there.
INSTALL_HEADING = "### Установка на новый сервер"


@dataclass(frozen=True, slots=True)
class BotRelease:
    tag: str
    # YYYY-MM-DD ("" when GitHub did not say).
    published: str
    # docs/releases/vX.Y.Z.md (Markdown).
    body: str
    url: str


def version_of(text: str) -> tuple[int, int, int] | None:
    """(3, 7, 0) of «v3.7.0» and of `git describe`'s «v3.7.0-12-gabc»; None for anything else."""
    found = re.match(r"v(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?![\d.])", text)
    return (int(found[1]), int(found[2]), int(found[3])) if found else None


def relay_takes(tags: Iterable[str]) -> str:
    """The tag that a relay picks out of these ("": none is a release's)."""
    found = sorted(tag for tag in tags if RELAY_TAG_RE.fullmatch(tag))   # as `git tag --sort=refname`: of equal ones the first
    return max(found, key=lambda tag: tuple(map(int, tag[1:].split("."))), default="")


def newest(body: object) -> BotRelease | None:
    if not isinstance(body, list):
        raise GithubError("GitHub answered something that is not a release list")
    found: list[BotRelease] = []
    for item in body:
        if not isinstance(item, dict) or item.get("draft") or item.get("prerelease"):
            continue
        tag, published, notes, url = (item.get(key) for key in ("tag_name", "published_at", "body", "html_url"))
        if not isinstance(tag, str) or not TAG_RE.fullmatch(tag):
            continue
        found.append(BotRelease(tag, published[:10] if isinstance(published, str) else "", notes.partition(INSTALL_HEADING)[0][:BODY_MAX] if isinstance(notes, str) else "",
                                url if isinstance(url, str) and url.startswith("https://github.com/") else ""))
    return max(found, key=lambda release: version_of(release.tag) or (0, 0, 0), default=None)


def _sha(ref: object) -> str:
    """What a ref of GitHub's points at ("": it did not say)."""
    found = ref.get("object") if isinstance(ref, dict) else None
    sha = found.get("sha") if isinstance(found, dict) else None
    return sha if isinstance(sha, str) and SHA_RE.fullmatch(sha) else ""


class BotReleases:
    def __init__(self, repo: Callable[[], tuple[str, str]], transport: Transport | None = None,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        self._repo = repo
        self._transport = transport or aiohttp_transport
        self._monotonic = monotonic
        self._cache: dict[str, tuple[float, Any]] = {}

    async def _get(self, path: str, params: dict[str, str]) -> Any:
        owner, name = self._repo()
        reply = await self._transport(f"{API}/{owner}/{name}/{path}", params)
        if reply.status != 200:
            raise GithubError(f"GitHub: HTTP {reply.status}", status=reply.status)
        return reply.body

    async def _cached(self, key: str, path: str, params: dict[str, str], *, fresh: bool = False) -> Any:
        now = self._monotonic()
        kept = self._cache.get(key)
        if kept is not None and not fresh and now - kept[0] < CACHE_SECONDS:
            return kept[1]
        self._cache.pop(key, None)   # what it said is not true any more, whatever comes now
        body = await self._get(path, params)
        while len(self._cache) >= CACHE_MAX:
            self._cache.pop(next(iter(self._cache)))
        self._cache[key] = (now, body)
        return body

    async def latest(self, *, fresh: bool = False) -> BotRelease | None:
        return newest(await self._cached("releases", "releases", {"per_page": str(PER_PAGE)}, fresh=fresh))

    async def head(self, *, fresh: bool = False) -> str:
        """The commit `main` is at: what every update runs, a relay's too (its redeploy.sh)."""
        sha = _sha(await self._cached("main", "git/ref/heads/main", {}, fresh=fresh))
        if not sha:
            raise GithubError("GitHub did not name the commit of main")
        return sha

    async def tags(self, *, fresh: bool = False) -> dict[str, str]:
        """Every tag v… and what it points at (a commit or, for an annotated tag, its object): another
        answer for the same name — somebody moved the tag. GitHub gives them all at once."""
        body = await self._cached("tags", "git/matching-refs/tags/v", {}, fresh=fresh)
        if not isinstance(body, list):
            raise GithubError("GitHub answered something that is not a list of tags", status=200)
        return {str(one.get("ref")).removeprefix("refs/tags/"): _sha(one) for one in body if isinstance(one, dict)}

    async def ahead(self, base: str, head: str = "main", *, fresh: bool = False) -> int:
        """How many commits *head* has that *base* has not."""
        # The second page: the first one carries the changed files with their diffs.
        body = await self._cached(f"{base}...{head}", f"compare/{base}...{head}", {"per_page": "1", "page": "2"}, fresh=fresh)
        count = body.get("ahead_by") if isinstance(body, dict) else None
        if type(count) is not int:
            raise GithubError("GitHub did not compare the versions")
        return count
