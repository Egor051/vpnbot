"""Where the page of the template editor is (services/miniapp.py, docs/miniapp.md).

The real DnsService over the in-memory Cloudflare of tests/test_fallback_mode.py; GitHub Pages and
the resolvers are tests/miniapp_fakes.py.

* the page is opened only after the bot has seen it: this one, of a version it knows, over TLS;
* an own domain: which names are refused, the record is written only where nothing is, the wait goes
  on after a restart, ends by itself, by the day's end or by the owner at every step;
* the way back deletes the bot's own record and no other.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from miniapp_fakes import GOOD, PAGES_ADDRESS, Names, Pages
from test_fallback_mode import MAIN, ZONE, Fallback
from test_relay import ADMIN
from test_relay_admin import MODERATOR

from adapters.https_probe import Answer
from services import miniapp as mini
from services.errors import AccessDenied, InvalidOperation, ServiceError
from services.miniapp import (
    BAD_SECONDS,
    DNS,
    FREE_ADDRESS,
    GITHUB,
    GOOD_SECONDS,
    LEAVE,
    PAGES_HOST,
    WAIT,
    WAIT_SECONDS,
    MiniAppService,
    judge,
    pace,
    read_state,
)

pytestmark = pytest.mark.timeout(60)
NAME = f"edit.{ZONE}"
FAR = "app.other.example.org"
PAGE = {"p": 1, "n": "Т"}


class _World:
    def __init__(self, fb: Fallback) -> None:
        self.fb, self.pages, self.names = fb, Pages(), Names(fb.cf)
        self.now = 1_800_000_000.0
        self.shown: list[Any] = []
        self.told: list[tuple[str, str]] = []
        self.site: str | None = f"site.{ZONE}"
        self.cert: tuple[str, ...] | None = (f"cert.{ZONE}", f"*.{ZONE}")
        self.start()

    def start(self) -> None:
        """As after a start of the bot: nothing but the database is left."""
        self.svc = MiniAppService(
            store=self.fb.db, users=self.fb.dns_service.users, audit=self.fb.audit, dns=self.fb.dns_service,  # type: ignore[arg-type]
            doh=self.names, sni=f"sni.{ZONE}", cert_names=lambda: self.cert, site_domain=self._site, ask=self.pages, clock=lambda: self.now)

        async def show(state: Any) -> None:
            self.shown.append(state.wizard)

        async def tell(ended: str, wizard: Any) -> None:
            self.told.append((ended, wizard.name))

        self.svc.show, self.svc.tell = show, tell

    async def _site(self) -> str | None:
        if self.site is None:
            raise ServiceError("no helper", key="site_err_status")
        return self.site

    async def later(self, seconds: float) -> None:
        self.now += seconds
        await self.svc.tick()

    async def waiting(self, name: str = NAME) -> None:
        """The wizard waits for *name*: GitHub knows it, the record is there."""
        await self.svc.begin(ADMIN, name)
        self.pages.custom = name
        step = await self.svc.github_done(ADMIN)
        if step.plan is not None:
            await self.svc.write_record(ADMIN)
        assert (await self.svc.state()).wizard.step == WAIT  # type: ignore[union-attr]

    def records(self) -> list[tuple[str, str, str, bool]]:
        return [(r["type"], r["name"], r["content"], r["proxied"]) for r in self.fb.cf.records.values()]


@pytest.fixture
async def world(tmp_path: Path) -> Any:
    (tmp_path / "miniapp").mkdir()  # tests/test_miniapp_screens.py has another database beside it
    fb = await Fallback(tmp_path / "miniapp").start()
    yield _World(fb)
    await fb.close()


async def _refused(call: Any, key: str) -> InvalidOperation:
    with pytest.raises(InvalidOperation) as refused:
        await call
    assert refused.value.key == key
    return refused.value


# ── the page ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("answer", "said"), [
    (Answer("", 200, "", GOOD), ("", "")),
    (Answer("", 404), ("off", "")),
    (Answer("", 301, "https://app.example.net/x"), ("moved", "app.example.net")),
    (Answer("", 302, "/other"), ("moved", "")),
    (Answer("tls"), ("tls", "tls")),
    (Answer("timeout"), ("network", "timeout")),
    (Answer("", 503), ("status", "503")),
    (Answer("size", 200), ("foreign", "")),
    (Answer("", 200, "", b"<html>"), ("foreign", "")),
    (Answer("", 200, "", b"\xff\xfe"), ("foreign", "")),
    (Answer("", 200, "", b"[]"), ("foreign", "")),
    (Answer("", 200, "", b'{"app": "another", "protocols": [1]}'), ("foreign", "")),
    (Answer("", 200, "", json.dumps({"app": mini.APP, "protocols": [98, 99, True, "3"]}).encode()), ("protocol", "98, 99")),
    (Answer("", 200, "", b'{"app": "vpnbot-template-editor", "protocols": [1, 2]}'), ("protocol", "1, 2")),
], ids=["ours", "404", "moved", "moved-here", "tls", "timeout", "503", "large", "html", "binary", "list", "another", "newer", "not-published-yet"])
def test_what_an_answer_says_of_the_page(answer: Answer, said: tuple[str, str]) -> None:
    assert judge(answer) == said


async def test_the_page_of_this_checkout_is_the_one_the_bot_expects() -> None:
    body = (Path(__file__).resolve().parent.parent / "miniapp" / mini.MARKER).read_bytes()
    assert len(body) < mini.ASK_BYTES and judge(Answer("", 200, "", body)) == ("", "")


async def test_the_button_is_there_once_the_page_was_seen_and_gone_with_it(world: _World) -> None:
    world.pages.on = False
    assert not await world.svc.ready()
    await world.svc.tick()
    assert (await world.svc.state()).check.fault == "off" and not await world.svc.ready()
    assert (await _refused(world.svc.open_url(ADMIN, PAGE), "mapp_off_off")).params == {"seen": ""}
    # The owner switched Pages on: the bot notices by itself.
    world.pages.on = True
    asked = len(world.pages.asked)
    await world.later(BAD_SECONDS - 1)
    assert len(world.pages.asked) == asked
    await world.later(1)
    assert await world.svc.ready() and world.pages.asked[-1] == (FREE_ADDRESS + mini.MARKER, None)
    url = await world.svc.open_url(ADMIN, PAGE)
    assert url.startswith(FREE_ADDRESS + "#t=")
    # Gone: seen by the rare look, or by the press before it.
    world.pages.on = False
    assert await world.svc.open_url(ADMIN, PAGE) == url, "seen a moment ago"
    world.now += mini.FRESH_SECONDS + 1
    await _refused(world.svc.open_url(ADMIN, PAGE), "mapp_off_off")
    assert not await world.svc.ready()
    world.pages.on = True
    await world.svc.recheck(ADMIN)
    assert await world.svc.ready()
    asked = len(world.pages.asked)
    await world.later(GOOD_SECONDS - 1)
    assert len(world.pages.asked) == asked


async def test_a_template_too_large_for_an_address_is_refused(world: _World) -> None:
    noise = "".join(hashlib.sha256(bytes([n])).hexdigest() for n in range(200))  # does not get smaller by packing
    await _refused(world.svc.open_url(ADMIN, {"p": 1, "n": noise}), "mapp_err_long")


async def test_only_the_superadmin(world: _World) -> None:
    svc = world.svc
    for call in (svc.recheck(MODERATOR), svc.open_url(MODERATOR, PAGE), svc.check_name(MODERATOR, NAME), svc.begin(MODERATOR, NAME),
                 svc.github_done(MODERATOR), svc.write_record(MODERATOR), svc.repeat(MODERATOR), svc.cancel(MODERATOR),
                 svc.leave_plan(MODERATOR), svc.leave(MODERATOR)):
        with pytest.raises(AccessDenied):
            await call
    assert not world.pages.asked and not world.records()


@pytest.mark.parametrize("raw", ["", "{", "[]", '{"host": "a b"}', '{"wizard": {"step": "x"}}', '{"check": {"nope": 1}}', '{"record": 5}'])
def test_a_damaged_state_is_the_free_address(raw: str) -> None:
    state = read_state(raw)
    assert state.address == FREE_ADDRESS and not state.ready and state.wizard is None


async def test_switched_off_with_the_subscriptions(world: _World) -> None:
    world.svc.enabled = False
    await world.svc.tick()
    assert not world.pages.asked and not await world.svc.ready()


# ── an own domain: the name ──────────────────────────────────────────────────


@pytest.mark.parametrize(("typed", "key"), [
    ("", "mapp_err_name"), ("no", "mapp_err_name"), ("a b.example.net", "mapp_err_name"), ("https://x.example.net/path", "mapp_err_name"),
    ("198.51.100.4", "mapp_err_name"), ("*.example.org", "mapp_err_name"), (f"{'a' * 64}.example.org", "mapp_err_name"),
    (PAGES_HOST, "mapp_err_name_github"), ("x.github.io", "mapp_err_name_github"), ("example.org", "mapp_err_name_apex"),
    (ZONE, "mapp_err_name_apex"), (f"sni.{ZONE}", "mapp_err_name_bot"), (f"cert.{ZONE}", "mapp_err_name_cert"),
    (f"site.{ZONE}", "mapp_err_name_site"), (f"www.site.{ZONE}", "mapp_err_name_site"), (f"held.{ZONE}", "mapp_err_name_taken"),
    (f"mail.{ZONE}", "mapp_err_name_taken"), ("busy.example.org", "mapp_err_name_taken"), (f"ru1.{ZONE}", "mapp_err_name_bot"),
])
async def test_a_name_that_cannot_be_taken(world: _World, typed: str, key: str) -> None:
    await world.fb.relay("ru1")
    world.fb.cf.add(f"held.{ZONE}", "192.0.2.5")
    world.fb.cf.add(f"mail.{ZONE}", "v=spf1", rtype="TXT")
    world.names.others["busy.example.org"] = "192.0.2.6"
    before = world.records()
    await _refused(world.svc.begin(ADMIN, typed), key)
    assert (await world.svc.state()).wizard is None and world.records() == before


async def test_a_name_beside_the_vpns_own_is_allowed_with_a_warning(world: _World) -> None:
    assert (await world.svc.check_name(ADMIN, f" HTTPS://{NAME.upper()}/ ")).name == NAME
    assert (await world.svc.check_name(ADMIN, NAME)).related.endswith(ZONE)
    assert (await world.svc.check_name(ADMIN, FAR)).related == ""
    world.site = None  # the site's helper cannot say: DNS still does
    assert (await world.svc.check_name(ADMIN, NAME)).name == NAME


# ── an own domain: from the name to the switch ───────────────────────────────


async def test_the_zone_is_seen_and_the_bot_writes_the_record(world: _World) -> None:
    await world.svc.recheck(ADMIN)
    await world.svc.begin(ADMIN, NAME)
    assert await world.svc.ready(), "nothing has changed at GitHub yet, as far as the bot sees"
    # «Готово» before the name is there: nothing goes to DNS, it could be taken by somebody else.
    await _refused(world.svc.github_done(ADMIN), "mapp_err_github")
    assert (await world.svc.state()).wizard.step == GITHUB and not world.records()  # type: ignore[union-attr]
    world.pages.custom = NAME
    step = await world.svc.github_done(ADMIN)
    assert step.plan is not None and step.plan.after is not None and not world.records()
    assert (step.plan.after.type, step.plan.after.name, step.plan.after.content, step.plan.after.proxied) == ("CNAME", NAME, PAGES_HOST, False)
    assert not await world.svc.ready()
    await _refused(world.svc.open_url(ADMIN, PAGE), "mapp_err_moving")

    state = await world.svc.write_record(ADMIN)
    assert world.records() == [("CNAME", NAME, PAGES_HOST, False)]
    assert state.record is not None and state.record.id in world.fb.cf.records and state.wizard is not None
    await world.svc.shown_at(ADMIN, 55)
    await world.svc.tick()
    assert [(w.found, w.message_id) for w in world.shown] == [("tls", 55)] and not world.told
    world.pages.certified.add(NAME)
    await world.later(59)
    assert len(world.shown) == 1
    await world.later(1)
    now = await world.svc.state()
    assert (now.host, now.wizard, now.address) == (NAME, None, f"https://{NAME}/") and now.ready
    assert world.told == [("done", NAME)]
    assert (await world.svc.open_url(ADMIN, PAGE)).startswith(f"https://{NAME}/#t=")
    assert [a for a in world.fb.audit.actions() if "miniapp" in a] == ["miniapp_domain_on"]


async def test_the_zone_is_not_seen_and_the_owner_writes_the_record(world: _World) -> None:
    await world.svc.begin(ADMIN, FAR)
    world.pages.custom = FAR
    step = await world.svc.github_done(ADMIN)
    assert step == mini.DnsStep() and not world.records()
    await world.svc.tick()
    world.names.others[FAR] = "192.0.2.9"
    await world.later(60)
    world.names.others[FAR] = PAGES_ADDRESS
    await world.later(60)
    world.pages.certified.add(FAR)
    await world.later(60)
    assert [w.found for w in world.shown] == ["dns", "dns_other", "tls"] and world.told == [("done", FAR)]
    # Not the bot's record: the way back does not touch it.
    assert (await world.svc.state()).record is None and await world.svc.leave_plan(ADMIN) is None


async def test_without_a_token_the_owner_writes_the_record(world: _World) -> None:
    world.fb.token_file.path.unlink()
    await world.svc.begin(ADMIN, NAME)
    world.pages.custom = NAME
    assert await world.svc.github_done(ADMIN) == mini.DnsStep()


async def test_the_owner_may_go_on_when_the_bot_does_not_see_the_name_at_github(world: _World) -> None:
    await world.svc.begin(ADMIN, NAME)
    step = await world.svc.github_done(ADMIN, sure=True)
    assert step.plan is not None and (await world.svc.state()).wizard.step == DNS  # type: ignore[union-attr]


async def test_github_is_asked_for_the_name_before_it_is_in_dns(world: _World) -> None:
    """The free address may not lead there yet: GitHub's own server is asked for the name."""
    world.pages.custom = NAME
    assert await world.svc.at_github(NAME) and not await world.svc.at_github(FAR)
    world.pages.answer = Answer("", 200, "", GOOD)  # the free address does not redirect
    assert await world.svc.at_github(FAR)
    world.pages.answer = Answer("", 301, "https://another.example.org/")
    assert not await world.svc.at_github(FAR)


@pytest.mark.parametrize("late", [False, True], ids=["before-the-plan", "under-the-plan"])
async def test_a_record_that_appeared_meanwhile_is_never_replaced(world: _World, late: bool) -> None:
    await world.svc.begin(ADMIN, NAME)
    world.pages.custom = NAME
    if late:
        assert (await world.svc.github_done(ADMIN)).plan is not None
    world.fb.cf.add(NAME, "192.0.2.7")
    refused = await _refused(world.svc.write_record(ADMIN) if late else world.svc.github_done(ADMIN), "mapp_err_name_taken")
    assert refused.params["record"] == "A 192.0.2.7" and world.records() == [("A", NAME, "192.0.2.7", False)]


async def test_the_right_record_is_there_already(world: _World) -> None:
    world.fb.cf.add(NAME, PAGES_HOST, rtype="CNAME")
    await world.waiting()
    assert len(world.records()) == 1 and (await world.svc.state()).record is None
    assert await world.svc.leave_plan(ADMIN) is None, "the bot did not write it"


async def test_a_write_that_failed_is_tried_again(world: _World) -> None:
    await world.svc.begin(ADMIN, NAME)
    world.pages.custom = NAME
    await world.svc.github_done(ADMIN)
    world.fb.cf.fail_writes.add(NAME)
    await _refused(world.svc.write_record(ADMIN), "dns_err_api")
    assert (await world.svc.state()).wizard.step == DNS  # type: ignore[union-attr]
    world.fb.cf.fail_writes.clear()
    assert (await world.svc.write_record(ADMIN)).wizard.step == WAIT  # type: ignore[union-attr]


async def test_the_wait_goes_on_after_a_restart(world: _World) -> None:
    await world.waiting()
    await world.svc.shown_at(ADMIN, 9)
    await world.svc.tick()
    world.start()
    world.pages.certified.add(NAME)
    await world.later(60)
    assert world.told == [("done", NAME)] and (await world.svc.state()).host == NAME


async def test_a_foreign_page_or_another_version_is_not_switched_to(world: _World) -> None:
    await world.waiting()
    world.pages.certified.add(NAME)
    world.pages.body = b"<html>somebody</html>"
    await world.svc.tick()
    world.pages.body = json.dumps({"app": mini.APP, "protocols": [9]}).encode()
    await world.later(60)
    assert [(w.found, w.seen) for w in world.shown] == [("foreign", ""), ("protocol", "9")]
    assert (await world.svc.state()).host == ""


async def test_the_day_is_up_then_again_or_not(world: _World) -> None:
    await world.waiting()
    looks = 0
    while not world.told:
        await world.later(60)
        looks += 1
        assert looks < 1600
    assert len(world.shown) < 160, "rarer with time"
    assert world.told == [("over", NAME)] and world.shown[-1].over and world.shown[-1].found == "tls"
    asked = len(world.pages.asked)
    await world.later(3600)
    assert len(world.pages.asked) == asked, "nothing is looked at any more"
    assert not await world.svc.ready(), "the free address may lead to the name by now"
    world.pages.certified.add(NAME)
    await world.svc.repeat(ADMIN)
    await world.svc.tick()
    assert world.told[-1] == ("done", NAME)


def test_the_pace() -> None:
    assert [pace(age) for age in (0, 599, 600, 3599, 3600, WAIT_SECONDS * 2)] == [60, 60, 300, 300, 900, 900]


async def test_a_look_that_ends_after_the_cancel_changes_nothing(world: _World) -> None:
    await world.svc.begin(ADMIN, FAR)
    world.pages.custom = FAR
    await world.svc.github_done(ADMIN)
    world.names.others[FAR], look = PAGES_ADDRESS, world.svc._look

    async def slow(address: str) -> tuple[str, str]:
        await world.svc.leave(ADMIN)
        return await look(address)

    world.svc._look = slow  # type: ignore[method-assign]
    world.pages.certified.add(FAR)
    await world.svc.tick()
    state = await world.svc.state()
    assert state.host == "" and state.wizard is not None and state.wizard.step == LEAVE and not world.told


# ── the way back ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("step", [GITHUB, DNS])
async def test_cancelled_before_anything_was_written(world: _World, step: str) -> None:
    await world.svc.begin(ADMIN, NAME)
    if step == DNS:
        world.pages.custom = NAME
        await world.svc.github_done(ADMIN)
    assert await world.svc.cancel(ADMIN)
    assert (await world.svc.state()).wizard is None and not world.records()
    await _refused(world.svc.write_record(ADMIN), "mapp_err_step")
    await _refused(world.svc.leave_plan(ADMIN), "mapp_err_step")
    await world.svc.begin(ADMIN, NAME)


@pytest.mark.parametrize("connected", [False, True], ids=["while-waiting", "in-use"])
async def test_the_bots_own_record_goes_and_the_free_address_is_back(world: _World, connected: bool) -> None:
    await world.waiting()
    world.fb.cf.add(ZONE, MAIN)
    if connected:
        world.pages.certified.add(NAME)
        await world.svc.tick()
    await _refused(world.svc.begin(ADMIN, FAR), "mapp_err_busy")
    assert not await world.svc.cancel(ADMIN), "there is a record: it goes by its own plan"
    plan = await world.svc.leave_plan(ADMIN)
    assert plan is not None and plan.before is not None and plan.before.name == NAME and len(world.records()) == 2
    state = await world.svc.leave(ADMIN)
    assert world.records() == [("A", ZONE, MAIN, False)]
    assert (state.host, state.record, state.address) == ("", None, FREE_ADDRESS) and not state.ready
    # The domain still stands at GitHub: the free address leads to it.
    await world.svc.tick()
    assert (world.shown[-1].found, world.shown[-1].seen) == ("moved", NAME)
    world.pages.custom = ""
    await world.later(60)
    assert world.told[-1] == ("back", NAME) and await world.svc.ready() and (await world.svc.state()).wizard is None


@pytest.mark.parametrize("change", ["content", "gone", "no token"])
async def test_a_record_that_is_no_longer_the_bots_stays(world: _World, change: str) -> None:
    await world.waiting()
    (rid,) = world.fb.cf.records
    if change == "content":
        world.fb.cf.records[rid]["content"] = "elsewhere.example.org"
    elif change == "gone":
        del world.fb.cf.records[rid]
    else:
        world.fb.token_file.path.unlink()
    before = world.records()
    assert await world.svc.leave_plan(ADMIN) is None
    state = await world.svc.leave(ADMIN)
    assert world.records() == before and state.wizard is not None and state.wizard.step == LEAVE


async def test_the_owner_may_stop_waiting_for_the_free_address(world: _World) -> None:
    await world.waiting()
    await world.svc.leave(ADMIN)
    assert await world.svc.cancel(ADMIN) and (await world.svc.state()).wizard is None
    world.pages.custom = ""
    await world.later(BAD_SECONDS)
    assert await world.svc.ready() and not world.told
