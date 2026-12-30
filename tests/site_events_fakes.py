"""The fake host of tests/site_fakes.py with a site whose pages change by a schedule.

The REAL scripts/vpn-bot-site and scripts/vpn-bot-site-events run here in one process (a tick is
one of many in these tests, and a Python per step would be minutes on the production host);
``wizard()`` is the way with real processes. The present is ``host.now``: no test waits.
"""

from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

from site_fakes import DOCROOT, HELPER, ROOT, SiteHost, tree_digest

EVENTS_HELPER = ROOT / "scripts" / "vpn-bot-site-events"
TEMPLATE = ROOT / "deploy" / "site-events-kit" / "template"
SCHEDULE = "_events/schedule.json"
STATE_DIR = "/var/lib/vpn-bot-site"


def load(path: Path, name: str) -> ModuleType:
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


EV = load(EVENTS_HELPER, "vpn_bot_site_events_for_tests")
SITE = load(HELPER, "vpn_bot_site_for_events_tests")
SITE.SELFTEST = True
_run = SITE.run


def _run_in_process(ctx: Any, argv: list[str], **kwargs: Any) -> tuple[int, str]:
    if argv[0] != SITE.EVENTS_HELPER:
        return _run(ctx, argv, **kwargs)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = EV.main(argv[1:])
    return rc, out.getvalue()


SITE.run = _run_in_process


def news(event_id: str, start: str, title: str, **fields: Any) -> dict[str, Any]:
    return {"id": event_id, "kind": "news", "title": title, "start": start, **fields}


EVENTS = [
    news("alpha", "2031-03-01T00:00Z", "Alpha is out", text="First words"),
    news("beta", "2031-06-01T00:00Z", "Beta is out", text="Second words"),
    news("gamma", "2035-01-01T00:00Z", "Gamma of the future", text="Later words"),
]
BLOCK = '<!--ev:each kind="news" limit="2"-->[{{title}}]<!--ev:empty-->quiet<!--ev:end-->'
PAGES = {
    "index.html": f"<html><body><h1>Edge</h1>{BLOCK}</body></html>".encode(),
    "news.html": f"<html><body><h1>News</h1>{BLOCK}</body></html>".encode(),
    "about.html": b'<html><body><a href="news.html">News</a></body></html>',
    "css/style.css": b"body{margin:0}",
}


def schedule(events: list[dict[str, Any]] | None = None, **top: Any) -> bytes:
    return json.dumps({"version": 1, "events": EVENTS if events is None else events, **top}).encode()


def site(events: list[dict[str, Any]] | None = None, **pages: bytes) -> dict[str, bytes]:
    """The files of an archive with a schedule."""
    return {**PAGES, **{name.replace("__", "/") + ".html": body for name, body in pages.items()}, SCHEDULE: schedule(events)}


def shown(*titles: str) -> dict[str, bytes]:
    """The docroot of site() while these titles are on it, the newest first."""
    body = "".join(f"[{t}]" for t in titles) or "quiet"
    return {**PAGES, "index.html": f"<html><body><h1>Edge</h1>{body}</body></html>".encode(),
            "news.html": f"<html><body><h1>News</h1>{body}</body></html>".encode()}


class EventsHost(SiteHost):
    def __init__(self, tmp: Path, **kwargs: Any) -> None:
        super().__init__(tmp, **kwargs)
        self.now = "2031-01-01T00:00:00Z"
        wrapper = self.bin / "vpn-bot-site-events"
        wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} -I {EVENTS_HELPER} \"$@\"\n", encoding="utf-8")
        wrapper.chmod(0o755)

    def base_env(self, **extra: str) -> dict[str, str]:
        return super().base_env(**{"VPN_BOT_SITE_SELFTEST_NOW": self.now, **extra})

    def helper(self, *args: str, **extra: str) -> tuple[int, dict[str, Any], str]:
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.base_env(**extra), clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                rc = SITE.main([*args, "--json"])
            except SITE.StepFailed:     # a tick cut off in the middle: nothing after it ran
                rc = 1
        objects = [json.loads(ln) for ln in out.getvalue().splitlines() if ln.startswith("{")]
        return rc, next((o for o in reversed(objects) if "event" not in o), {}), out.getvalue()

    def tick(self, now: str = "", **extra: str) -> dict[str, Any]:
        """One run of the timer at *now*: its answer (`did`), after exit 0."""
        self.now = now or self.now
        rc, result, out = self.helper("events-tick", **extra)
        assert rc == 0, out
        return result

    def resume(self, run_id: int) -> tuple[int, dict[str, Any]]:
        rc, plan, _ = self.helper("plan", "resume", "--run", str(run_id))
        if rc != 0:
            return rc, plan
        for args in (("apply", "--expect-plan", str(plan["sha256"])), ("verify",), ("commit",)):
            rc, result, _ = self.helper(args[0], "--run", str(run_id), *args[1:])
            if rc != 0:
                return rc, result
        return rc, plan

    # -------------------------------------------------------------- what is there
    @property
    def live(self) -> dict[str, Any]:
        """`events` of the live version in state.json."""
        return dict((self.state().get("current") or {}).get("events") or {})

    def sources(self) -> list[str]:
        base = self.file(f"{STATE_DIR}/sources")
        return sorted(p.name for p in base.iterdir()) if base.is_dir() else []

    def everything(self) -> dict[str, bytes]:
        """The docroot, the state and the sources: what a refused or undone run leaves as it was."""
        return {**self.tree(), **{f"{STATE_DIR}/{rel}": body for rel, body in self.tree(STATE_DIR).items()
                                  if rel.startswith("sources/") or rel == "state.json"}}

    def assert_healthy(self) -> None:
        """The screen shows no 🟡, nothing is left beside the docroot, no source without a version."""
        _, status, _ = self.helper("status")
        assert status["current"]["modified"] is False
        assert self.state()["current"]["tree"] == tree_digest(self.tree())
        assert [p.name for p in self.file(DOCROOT).parent.iterdir()] == [DOCROOT.rsplit("/", 1)[1]]
        state = self.state()
        named = {(r.get("events") or {}).get("source") for r in [state["current"], *state["releases"]]} - {None}
        assert set(self.sources()) == named


def text_of(tree: Mapping[str, bytes]) -> str:
    return b"\n".join([*tree.values(), *(rel.encode() for rel in tree)]).decode(errors="replace")


def years(events: ModuleType, base: Path, first: str) -> Iterator[str]:
    """Every moment after *first* the site at *base* may change."""
    loaded = events.load_site(base)
    now = events.parse_time(first, "first")
    points = events.moments(loaded)
    points |= events.calendar_moments(loaded, now, max(points))
    yield from (str(events.iso(t)) for t in sorted(points) if t > now)
