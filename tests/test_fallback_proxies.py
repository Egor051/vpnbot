"""SOCKS5 (and MTProto) through the spare server (docs/proxy.md).

Main's IPv4 is banned at the Russian border, the DNS names point at a relay abroad, which
still reaches main. The proxies were handed out as SOCKS5_HOST:SOCKS5_PORT — main's address,
dead for users in Russia. Pinned here:

* **One source of the address** (services/proxy_endpoint.py): while the names are at a spare
  that forwards the port, every proxy a user sees — host, port, ``socks5://``, the
  ``t.me/socks`` link, the MTProto ``t.me/proxy`` links, the stats — carries the spare's
  IPv4; otherwise SOCKS5_HOST. Credentials never change.
* **The ports are open beforehand**: every external relay forwards them, as optional ones, for
  as long as the failover is in use (services/relay_failover.py) — a switch sends no agent
  anything.
* **The preflight**: a proxy row of its own; an unreachable main:SOCKS5_PORT is a warning about
  the PROXY — never a VPN switch that does not happen, and never a spare that looks unable to
  reach main on 443.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from relay_world import SOCKS_PORT, Roles, roles_world
from test_fallback_mode import MAIN, SPARE, SPARE2, ZONE, Fallback, _ready
from test_relay import ADMIN

from bot.fallback import preflight_text, proxy_line, proxy_notice_text, report_text
from bot.formatters import socks5_proxy_text
from i18n import t
from models.dto import ProxyAccess
from models.enums import ProxyAccessStatus, ProxyAccessType
from services.fallback import FallbackService, check_reaches
from services.proxy_endpoint import ProxyEndpoint, ProxyEndpoints

pytestmark = pytest.mark.timeout(60)


class Modules:
    def __init__(self) -> None:
        self.on = {"socks5": True, "mtproto": True}

    async def is_enabled(self, name: str) -> bool:
        return self.on.get(name, True)


@pytest.fixture
async def fb(tmp_path: Path) -> Any:
    world = await Fallback(tmp_path).start(socks5_enabled=True, socks5_host=MAIN, socks5_port=SOCKS_PORT)
    world.endpoints = ProxyEndpoints(world.settings)
    world.modules = Modules()
    world.service = FallbackService(
        repo=world.repo, relays_repo=world.relays_repo, relays=world.relay_service, users=world.service.users,
        audit=world.audit, clock=world.service.clock, settings=world.settings, token_file=world.token_file,
        dns_service=world.dns_service, doh=world.service._doh, sleep=world.service._sleep,
        monotonic=world.service._monotonic, verify_timeout=20.0, verify_interval=5.0,
        endpoints=world.endpoints, modules=world.modules,
    )
    yield world
    await world.close()


def _access(kind: ProxyAccessType, payload: dict[str, object]) -> ProxyAccess:
    return ProxyAccess(
        id=1, owner_user_id=7, username="u", access_type=kind, status=ProxyAccessStatus.ACTIVE, payload=payload,
        public_payload={"host": MAIN, "port": SOCKS_PORT}, created_by=7, created_at="t", updated_at="t",
        last_shown_at=None, revoked_at=None, deleted_at=None, revoked_by=None, deleted_by=None, reason=None,
        error=None,
    )


# ── one source of the address ─────────────────────────────────────────────────


def test_a_proxy_is_rendered_with_the_spare_and_with_socks5_host_otherwise(tmp_path: Path) -> None:
    from test_relay import _settings

    settings = _settings(tmp_path, socks5_enabled=True, socks5_host=MAIN, socks5_port=SOCKS_PORT,
                         mtproto_enabled=True, mtproto_host=MAIN, mtproto_port=8443)
    endpoints = ProxyEndpoints(settings)
    socks = _access(ProxyAccessType.SOCKS5, {"host": MAIN, "port": SOCKS_PORT, "login": "u_1", "password": "p&w",
                                             "url": f"socks5://u_1:p@{MAIN}:{SOCKS_PORT}"})
    mt = _access(ProxyAccessType.MTPROTO, {"host": MAIN, "port": 8443, "secret": "ab" * 16})
    assert endpoints.socks5() == ProxyEndpoint(MAIN, SOCKS_PORT, via_spare=False)
    text = socks5_proxy_text(endpoints.current(socks).payload)
    assert f"<code>{MAIN}</code>" in text and SPARE not in text
    endpoints.set_via_spare({"socks5": SPARE, "mtproto": SPARE})
    shown = endpoints.current(socks)
    assert shown.payload["host"] == SPARE and shown.payload["port"] == SOCKS_PORT
    assert shown.payload["url"] == f"socks5://u_1:p%26w@{SPARE}:{SOCKS_PORT}"
    assert shown.payload["tg_link"] == f"https://t.me/socks?server={SPARE}&port={SOCKS_PORT}&user=u_1&pass=p%26w"
    assert (shown.payload["login"], shown.payload["password"]) == ("u_1", "p&w"), "credentials untouched"
    assert shown.public_payload["host"] == SPARE
    text = socks5_proxy_text(shown.payload)
    assert f"<code>{SPARE}</code>" in text and MAIN not in text and "t.me/socks" in text
    mt_shown = endpoints.current(mt).payload
    assert mt_shown["link"] == f"https://t.me/proxy?server={SPARE}&port=8443&secret={'ab' * 16}"
    assert str(mt_shown["link_dd"]).endswith(f"secret=dd{'ab' * 16}")
    endpoints.set_via_spare({})
    assert endpoints.current(socks).payload["host"] == MAIN, "the names are back at main: SOCKS5_HOST again"


def test_the_templates_do_not_read_the_proxy_host_settings() -> None:
    """ONE source: nothing that renders a proxy reads SOCKS5_HOST / MTPROTO_HOST itself."""
    root = Path(__file__).resolve().parents[1]
    for path in ("bot/formatters.py", "bot/handlers/proxy.py", "bot/keyboards/proxy.py"):
        text = (root / path).read_text(encoding="utf-8")
        assert "settings.socks5_host" not in text and "settings.mtproto_host" not in text, path
    for path, kind in (("services/socks5.py", "socks5"), ("services/mtproto.py", "mtproto")):
        text = (root / path).read_text(encoding="utf-8")
        assert f"{kind}_host}}" not in text, f"{path}: a link built from the setting, not the endpoint"
        assert f'"host": self.settings.{kind}_host' not in text, path
        assert f"self.endpoints.{kind}()" in text, path


# ── the ports, and what a switch moves ────────────────────────────────────────


@pytest.fixture
async def world(tmp_path: Path) -> Any:
    w = await roles_world(tmp_path, mtproto_enabled=True, mtproto_host=MAIN, mtproto_port=8443)
    w.modules = w.service.modules = Modules()
    yield w
    await w.close()


def _open(world: Roles, address: str) -> tuple[set[int], set[int]]:
    """(the ports the relay forwards, those of them it may lack an answer on)."""
    relay = world.sim.hosts[address]
    return set(relay.tcp), set(relay.optional)


async def test_every_external_relay_has_the_ports_before_a_switch_and_only_while_the_failover_is_on(world: Roles) -> None:
    await world.add("he1", SPARE, "external", agent="17")
    world.cf.add(ZONE, MAIN)
    await world.service.prepare_origin(ADMIN, "origin.example.net")
    await world.service.add_name(ADMIN, ZONE)
    await world.failover.enable(ADMIN)
    assert _open(world, SPARE) == ({443, 2096, 8443, SOCKS_PORT}, {8443, SOCKS_PORT})
    # One added later gets them by itself, before it can be the spare.
    await world.add("he2", SPARE2, "external", agent="17")
    await world.failover.apply_all(None)
    assert _open(world, SPARE2) == _open(world, SPARE)
    # A module switched off: its port goes, the others stay.
    world.modules.on["socks5"] = False
    await world.failover.apply_all(None)
    assert _open(world, SPARE) == ({443, 2096, 8443}, {8443})
    world.modules.on["mtproto"] = False
    await world.failover.apply_all(None)
    assert _open(world, SPARE2) == ({443, 2096}, set())


async def _forwards(fb: Any, *tcp: int) -> None:
    """The spare of *fb* with these ports open, both in the bot's copy and by its status."""
    spare = next(iter((await fb.service.overview(ADMIN)).spares), None) or await _ready(fb)
    await fb.relays_repo.update_agent_forward(spare.id, target_host="origin.example.net", tcp_ports=tcp, udp_ports=(443,))
    fb.client.replies["status"] = fb.status_reply(tcp=list(tcp), lines=[f"vpn-relay-apply: ok: TCP connect {MAIN}:{p}" for p in tcp])


async def test_a_switch_moves_the_proxy_and_back_and_asks_no_agent_to_change(fb: Any) -> None:
    await _forwards(fb, 443, 2096, SOCKS_PORT)
    report = await fb.service.enable(ADMIN)
    assert report.complete
    assert not [c for c in fb.client.calls if c["request"].startswith("apply")]
    assert fb.endpoints.socks5() == ProxyEndpoint(SPARE, SOCKS_PORT, via_spare=True)
    assert [(r.kind, r.port, r.ok) for r in report.proxies] == [("socks5", SOCKS_PORT, True)]
    assert t("fb_route_on", proxy="SOCKS5", port=SOCKS_PORT) in report_text(report)
    overview = await fb.service.overview(ADMIN)
    assert overview.proxies == (("socks5", fb.endpoints.socks5()),)
    assert proxy_line(*overview.proxies[0]) == t("fb_proxy_via_relay", proxy="SOCKS5", address=f"<code>{SPARE}:{SOCKS_PORT}</code>")
    assert overview.proxy_notice == ("socks5",), "the users may want the new address — offered, not sent"
    fb.modules.on["socks5"] = False
    await fb.service.refresh_state()
    assert fb.endpoints.socks5() == ProxyEndpoint(MAIN, SOCKS_PORT) and await fb.service.proxy_notice() == ()
    fb.modules.on["socks5"] = True
    await fb.service.refresh_state()
    back = await fb.service.disable(ADMIN)
    assert fb.endpoints.socks5() == ProxyEndpoint(MAIN, SOCKS_PORT, via_spare=False)
    assert [(r.kind, r.ok) for r in back.proxies] == [("socks5", True)]
    assert t("fb_route_off", proxy="SOCKS5", port=SOCKS_PORT) in report_text(back)


async def test_a_spare_without_the_port_switches_the_vpn_and_leaves_the_proxys_address(fb: Any) -> None:
    await _ready(fb)
    report = await fb.service.enable(ADMIN)
    assert report.complete, "the VPN switched all the same"
    assert [(r.kind, r.ok) for r in report.proxies] == [("socks5", False)]
    assert t("fb_route_failed", proxy="SOCKS5", port=SOCKS_PORT) in report_text(report)
    assert fb.endpoints.socks5() == ProxyEndpoint(MAIN, SOCKS_PORT), "users keep the address they had"
    assert await fb.service.proxy_notice() == ()


async def test_mtproto_follows_the_same_code(fb: Any) -> None:
    fb.settings = replace(fb.settings, mtproto_enabled=True, mtproto_host=MAIN, mtproto_port=8443)
    fb.service.settings = fb.settings
    fb.endpoints.settings = fb.settings
    await _forwards(fb, 443, 2096, 8443)
    await fb.service.enable(ADMIN)
    assert fb.endpoints.mtproto() == ProxyEndpoint(SPARE, 8443, via_spare=True)
    assert fb.endpoints.socks5() == ProxyEndpoint(MAIN, SOCKS_PORT), "each by its own port"


# ── the preflight ─────────────────────────────────────────────────────────────


async def test_check_shows_the_proxy_row_and_tolerates_its_failure(fb: Any) -> None:
    await _ready(fb)
    preflight = await fb.service.preflight(ADMIN)
    [row] = [item for item in preflight.items if item.key.startswith("fb_pf_proxy")]
    assert row.key == "fb_pf_proxy_not_forwarded" and row.warning and not row.ok and preflight.passed
    await _forwards(fb, 443, 2096, SOCKS_PORT)
    fb.client.replies["status"] = fb.status_reply(rc=13, tcp=[443, 2096, SOCKS_PORT], lines=[
        f"vpn-relay-apply: ok: TCP connect {MAIN}:443", f"vpn-relay-apply: ok: TCP connect {MAIN}:2096",
        f"vpn-relay-apply: FAIL: TCP connect {MAIN}:{SOCKS_PORT} failed: connection refused",
    ])
    preflight = await fb.service.preflight(ADMIN)
    items = {item.key: item for item in preflight.items}
    assert items["fb_pf_reach"].ok, "a dead danted is not a spare that cannot reach main on 443"
    assert not items["fb_pf_proxy_reach"].ok and items["fb_pf_proxy_reach"].warning
    assert preflight.passed
    text = preflight_text(preflight)
    assert "⚠️ " + t("fb_pf_proxy_reach", proxy="SOCKS5", name="he1", main=MAIN, port=SOCKS_PORT) in text


def test_check_reaches_tolerates_only_the_proxy_ports() -> None:
    base = [f"ok: TCP connect {MAIN}:443", f"ok: TCP connect {MAIN}:2096"]
    dead_proxy = {"check": {"rc": 13, "lines": [*base, f"FAIL: TCP connect {MAIN}:{SOCKS_PORT} failed: x"]}}
    assert check_reaches(dead_proxy, MAIN, [443, 2096], tolerated=[SOCKS_PORT]) == (True, [])
    assert check_reaches(dead_proxy, MAIN, [443, 2096]) == (False, [])
    dead_vpn = {"check": {"rc": 13, "lines": [f"ok: TCP connect {MAIN}:443", f"FAIL: TCP connect {MAIN}:2096 failed: x"]}}
    assert check_reaches(dead_vpn, MAIN, [443, 2096], tolerated=[SOCKS_PORT]) == (False, [2096])


# ── the broadcast (offered, never sent by itself) ─────────────────────────────


async def test_the_notice_names_the_new_address_and_is_cleared(fb: Any) -> None:
    await _forwards(fb, 443, 2096, SOCKS_PORT)
    await fb.service.enable(ADMIN)
    assert await fb.service.proxy_notice() == ("socks5",)
    text = proxy_notice_text(("socks5",), fb.endpoints)
    assert f"{SPARE}:{SOCKS_PORT}" in text and t("fb_proxy_notice_user_tail") in text
    await fb.service.clear_proxy_notice(ADMIN)
    assert await fb.service.proxy_notice() == ()


# ── the broadcast's screens (bot/handlers/admin_fallback.py) ──────────────────


class _Announcements:
    def __init__(self) -> None:
        self.counted: list[Any] = []
        self.sent: list[dict[str, Any]] = []

    async def count_recipients(self, actor: int, *, recipient_filter: Any = None) -> int:
        self.counted.append(recipient_filter)
        return 3

    async def send_to_all(self, **kw: Any) -> Any:
        from services.announcements import AnnouncementResult

        self.sent.append(kw)
        return AnnouncementResult(announcement_id=1, total=3, success=3, failed=0)


class _Bot:
    def __init__(self) -> None:
        self.messages: list[str] = []
        self.marked: list[dict[str, Any]] = []

    async def send_message(self, chat_id: int, text: str, **_: Any) -> Any:
        from types import SimpleNamespace

        self.messages.append(text)
        return SimpleNamespace(message_id=99)

    async def edit_message_reply_markup(self, **kw: Any) -> None:
        self.marked.append(kw)


async def test_the_broadcast_is_offered_counted_and_sent_through_the_announcements(
    fb: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from test_admin_fallback_ui import FakeCallback, _callbacks, _failover, _fsm

    from bot.handlers import admin_fallback
    from bot.keyboards.admin_fallback import result_keyboard

    async def yes(*_: Any) -> bool:
        return True

    monkeypatch.setattr(admin_fallback, "ensure_private_callback", yes)
    await _forwards(fb, 443, 2096, SOCKS_PORT)
    await fb.service.enable(ADMIN)
    announcements = _Announcements()
    services = SimpleNamespace(fallback=fb.service, users=fb.service.users, totp=None, settings=fb.settings,
                               announcements=announcements, relay_failover=_failover(fb))
    assert "admin:ft:pxn" in _callbacks(result_keyboard(partial=False, notice=bool(await fb.service.proxy_notice()))), "offered"
    ask = FakeCallback("admin:ft:pxn")
    await admin_fallback.fallback_proxy_notice(ask, services)  # type: ignore[arg-type]
    text, markup = ask.message.edits[-1]
    assert t("fb_proxy_notice_confirm", count=3) in text and f"{SPARE}:{SOCKS_PORT}" in text
    assert announcements.counted[-1].protocols == ("socks5",)
    assert _callbacks(markup)[:2] == ["admin:ft:pxn:ok", "admin:ft:pxn:no"]
    assert announcements.sent == [], "nothing sent before the confirmation"
    bot = _Bot()
    send = FakeCallback("admin:ft:pxn:ok")
    await admin_fallback.fallback_proxy_notice_send(send, _fsm(), services, bot)  # type: ignore[arg-type]
    [sent] = announcements.sent
    assert sent["message_id"] == 99 and sent["recipient_filter"].protocols == ("socks5",)
    assert f"{SPARE}:{SOCKS_PORT}" in bot.messages[-1]
    assert [kw["message_id"] for kw in bot.marked] == [99], "everybody got it: the source may go too"
    assert await fb.service.proxy_notice() == ()
    assert t("fb_proxy_notice_sent", total=3, success=3, failed=0) in send.message.edits[-1][0]


# ── the SOCKS5 card: a link to tap, not a «Telegram key»; MTProto off — nothing of it ──


def test_the_socks5_card_has_a_link_to_tap_not_a_telegram_value() -> None:
    link = f"https://t.me/socks?server={SPARE}&port={SOCKS_PORT}&user=u_1&pass=p%26w"
    text = socks5_proxy_text({"host": SPARE, "port": SOCKS_PORT, "login": "u_1", "password": "p&w",
                              "url": f"socks5://u_1:p%26w@{SPARE}:{SOCKS_PORT}", "tg_link": link})
    href = link.replace("&", "&amp;")
    assert f'<a href="{href}">{t("socks5_tg_link")}</a>' in text
    assert "Telegram:" not in text, "no «Telegram:» value to be taken for a key"
    assert f"<code>{href}</code>" not in text and f"<code>{link}</code>" not in text
    assert "t.me/proxy" not in text and "MTProto" not in text
    from i18n import use_locale

    with use_locale("en"):
        assert f'>{t("socks5_tg_link")}</a>' in socks5_proxy_text({"host": SPARE, "port": SOCKS_PORT, "tg_link": link})
        assert t("socks5_tg_link") == "➕ Add the proxy to Telegram"
    assert "<a " not in socks5_proxy_text({"host": SPARE, "port": SOCKS_PORT, "tg_link": "javascript:alert(1)"})


async def test_mtproto_off_shows_nothing_of_it_in_proxy_or_the_broadcast(fb: Any, tmp_path: Path) -> None:
    from types import SimpleNamespace

    from test_relay import _settings

    from bot.handlers.proxy import _proxy_menu_view

    assert fb.settings.mtproto_enabled is False
    socks = fb.endpoints.current(_access(ProxyAccessType.SOCKS5, {
        "host": MAIN, "port": SOCKS_PORT, "login": "u_1", "password": "pw",
        "url": f"socks5://u_1:pw@{MAIN}:{SOCKS_PORT}", "tg_link": f"https://t.me/socks?server={MAIN}"}))
    stale_mt = fb.endpoints.current(replace(_access(ProxyAccessType.MTPROTO, {
        "host": MAIN, "port": 8443, "secret": "ab" * 16}), id=2))

    class _Proxy:
        async def list_user_accesses(self, user_id: int) -> list[ProxyAccess]:
            return [socks, stale_mt]  # an MTProto access left ACTIVE from before MTProto was switched off

    settings = _settings(tmp_path, socks5_enabled=True, socks5_host=MAIN, socks5_port=SOCKS_PORT, mtproto_enabled=False)
    services = SimpleNamespace(proxy=_Proxy(), settings=settings, modules=Modules())
    text, markup = await _proxy_menu_view(services, 7)  # type: ignore[arg-type]
    assert "SOCKS5" in text and t("socks5_tg_link") in text
    assert "MTProto" not in text and "t.me/proxy" not in text
    assert "proxy:get:mtproto" not in [b.callback_data for row in markup.inline_keyboard for b in row]
    # the broadcast: a stored notice naming MTProto is not offered while MTProto is off
    await _ready(fb)
    await fb.repo.set_setting("fallback_proxy_notice", "mtproto,socks5")
    assert await fb.service.proxy_notice() == ("socks5",)
    notice = proxy_notice_text(await fb.service.proxy_notice(), fb.endpoints)
    assert "MTProto" not in notice and "t.me/proxy" not in notice
