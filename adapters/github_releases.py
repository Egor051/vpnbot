"""GitHub's release lists of the two cores, for «⬆️ Xray / Hysteria2» (docs/core-update.md).

The bot only LISTS releases here: the versions an admin chooses from, the latest stable one and
the latest prerelease. The root helper scripts/wizard/vpn-bot-wizard-core downloads the chosen
one and checks it. The API is used without a token, which allows 60 requests an hour per IP, so
services/core_update.py caches the pages.

The trap: ``/releases/latest`` is the latest NON-prerelease, and Xray marks many fresh versions
as prereleases. The newest version is therefore found in the list, never in ``/latest``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

import aiohttp

API = "https://api.github.com/repos"
RELEASE_REPOS = {"xray": "XTLS/Xray-core", "hysteria2": "apernet/hysteria"}
# A release tag each core's helper can install (the lib's _TAG_RE): Xray vX.Y.Z,
# Hysteria2 app/vX.Y.Z. Others (hysteria's other modules, a tag with a suffix) are skipped.
TAG_RE = {
    "xray": re.compile(r"^v([0-9]{1,4})\.([0-9]{1,4})\.([0-9]{1,4})$"),
    "hysteria2": re.compile(r"^app/v([0-9]{1,4})\.([0-9]{1,4})\.([0-9]{1,4})$"),
}
PER_PAGE = 30
MAX_PAGE = 20
TIMEOUT_SECONDS = 20.0
# One page of 30 releases with their assets and notes is ~100-300 KiB; anything past this
# bound is not a release list.
_MAX_BODY_BYTES = 4 << 20


class GithubError(Exception):
    """GitHub refused, or could not be reached. ``rate_reset``: when an exhausted rate limit
    resets (epoch seconds), if GitHub said."""

    def __init__(self, message: str, *, status: int = 0, rate_reset: int | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.rate_reset = rate_reset


@dataclass(frozen=True, slots=True)
class Release:
    tag: str
    prerelease: bool
    # YYYY-MM-DD of publication ("" when GitHub did not say).
    published: str
    url: str


@dataclass(frozen=True, slots=True)
class Reply:
    status: int
    body: object
    headers: Mapping[str, str]


Transport = Callable[[str, Mapping[str, str]], Awaitable[Reply]]


def version_tuple(tag: str) -> tuple[int, ...]:
    m = re.search(r"([0-9]+)\.([0-9]+)\.([0-9]+)$", tag)
    return tuple(int(x) for x in m.groups()) if m else ()


def tag_ok(component: str, tag: str) -> bool:
    pattern = TAG_RE.get(component)
    return bool(pattern and pattern.match(tag))


def parse_releases(component: str, body: object) -> list[Release]:
    """GitHub's list → the installable releases of *component*: no drafts, no foreign tags."""
    out: list[Release] = []
    if not isinstance(body, list):
        raise GithubError("GitHub answered something that is not a release list")
    for item in body:
        if not isinstance(item, dict) or item.get("draft"):
            continue
        tag = item.get("tag_name")
        if not isinstance(tag, str) or not tag_ok(component, tag):
            continue
        published = item.get("published_at")
        url = item.get("html_url")
        out.append(Release(
            tag=tag,
            prerelease=bool(item.get("prerelease")),
            published=published[:10] if isinstance(published, str) else "",
            url=url if isinstance(url, str) and url.startswith("https://github.com/") else "",
        ))
    return out


async def aiohttp_transport(url: str, params: Mapping[str, str]) -> Reply:
    """One GET with aiohttp (certificate verified, no redirects, bounded body)."""
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "vpn-bot", "X-GitHub-Api-Version": "2022-11-28"}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS)) as session:
            async with session.get(url, params=dict(params), headers=headers, allow_redirects=False) as response:
                status = response.status
                kept = {k.lower(): v for k, v in response.headers.items()
                        if k.lower() in ("x-ratelimit-remaining", "x-ratelimit-reset", "retry-after")}
                raw = b""
                while len(raw) <= _MAX_BODY_BYTES:
                    chunk = await response.content.read(64 * 1024)
                    if not chunk:
                        break
                    raw += chunk
    except (aiohttp.ClientError, TimeoutError, OSError) as exc:
        raise GithubError(f"GitHub: {type(exc).__name__}: {exc}") from None
    if len(raw) > _MAX_BODY_BYTES:
        raise GithubError("GitHub: the answer is too large", status=status)
    try:
        body: object = json.loads(raw.decode("utf-8")) if raw else None
    except (UnicodeDecodeError, ValueError):
        body = None
    return Reply(status=status, body=body, headers=kept)


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


class GithubReleases:
    def __init__(self, transport: Transport | None = None) -> None:
        self._transport = transport or aiohttp_transport

    async def page(self, component: str, page: int) -> tuple[list[Release], bool]:
        """One page of *component*'s releases, newest first, and whether there is another."""
        if component not in RELEASE_REPOS:
            raise GithubError(f"no release repository for {component!r}")
        if not 1 <= page <= MAX_PAGE:
            raise GithubError(f"page {page} is out of range")
        url = f"{API}/{RELEASE_REPOS[component]}/releases"
        reply = await self._transport(url, {"per_page": str(PER_PAGE), "page": str(page)})
        if reply.status in (403, 429) and (reply.headers.get("x-ratelimit-remaining") == "0" or reply.status == 429):
            raise GithubError("GitHub's rate limit for this server is used up", status=reply.status,
                              rate_reset=_int(reply.headers.get("x-ratelimit-reset")))
        if reply.status != 200:
            message = reply.body.get("message") if isinstance(reply.body, dict) else None
            raise GithubError(f"GitHub: HTTP {reply.status}" + (f": {str(message)[:200]}" if message else ""),
                              status=reply.status)
        releases = parse_releases(component, reply.body)
        more = isinstance(reply.body, list) and len(reply.body) >= PER_PAGE and page < MAX_PAGE
        return releases, more
