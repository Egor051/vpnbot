"""GitHub Pages and DNS for the tests of the mini app: no network, everything said here."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

from test_fallback_mode import FakeCloudflare

from adapters.cloudflare_dns import DohAnswer
from adapters.https_probe import Answer
from services.miniapp import APP, MARKER, PAGES_HOST
from services.miniapp_state import PROTOCOL

PAGES_ADDRESS = "198.51.100.10"
GOOD = json.dumps({"app": APP, "protocols": list(range(1, PROTOCOL + 1))}).encode()


class Pages:
    """GitHub Pages of the repository, as it answers. *custom*: the domain set there; *certified*: the
    names it has a certificate for; *answer*: what every address answers instead."""

    def __init__(self) -> None:
        self.on, self.custom, self.body = True, "", GOOD
        self.certified: set[str] = set()
        self.answer: Answer | None = None
        self.asked: list[tuple[str, str | None]] = []

    async def __call__(self, url: str, *, via: str | None = None, seconds: float, max_bytes: int, user_agent: str) -> Answer:
        assert url.endswith("/" + MARKER) and seconds <= 15 and max_bytes <= 65536 and "http" not in user_agent
        self.asked.append((url, via))
        parts = urlsplit(url)
        if self.answer is not None:
            return self.answer
        if parts.hostname == PAGES_HOST:
            if not self.on:
                return Answer("", 404)
            return Answer("", 301, f"https://{self.custom}/{MARKER}") if self.custom else Answer("", 200, "", self.body)
        assert (parts.scheme, via) in (("https", None), ("http", PAGES_HOST)), "a name is opened over HTTPS only"
        if via is None and parts.hostname not in self.certified:
            return Answer("tls")
        return Answer("", 200, "", self.body) if self.custom == parts.hostname else Answer("", 404)


class Names:
    """DNS over HTTPS: the records of the fake Cloudflare, and *others* — of zones it does not see."""

    def __init__(self, cloud: FakeCloudflare) -> None:
        self.cloud = cloud
        self.others: dict[str, str] = {}
        self.fresh = True

    async def __call__(self, name: str) -> list[DohAnswer]:
        if name == PAGES_HOST:
            return [DohAnswer("one", (PAGES_ADDRESS,), 60)]
        held: list[Any] = [r for r in self.cloud.records.values() if r["name"] == name and self.fresh]
        found = [PAGES_ADDRESS if r["content"] == PAGES_HOST else r["content"] for r in held if r["type"] in ("A", "CNAME")]
        return [DohAnswer("one", tuple(found or ([self.others[name]] if name in self.others else [])), 60), DohAnswer("two", (), error="HTTP 500")]
