"""The bot's half of the wildcard certificate (docs/certificate.md): the names it asks for, what
the subscription's certificate covers, and that no client gets an address outside it."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cert_fakes import OPENSSL, make_pair
from relay_world import RU1, RU2, SUB_PORT, Roles
from test_admin_cert_ui import World, _callbacks, _fsm, report
from test_admin_fallback_ui import FakeCallback
from test_fallback_mode import ZONE, Fallback
from test_relay import ADMIN
from test_relay_failover_monitor import Told, _ready
from test_relay_failover_monitor import told as told  # noqa: PLC0414 — a fixture
from test_relay_failover_monitor import world as world  # noqa: PLC0414 — a fixture

import bot.handlers.admin_resilience as ui
from adapters.shell_runner import ShellResult, ShellRunner
from bot.cert_views import issue_text, offer_keyboard, offer_text, screen_text
from bot.handlers import admin_cert
from bot.keyboards.admin_resilience import more_keyboard
from bot.resilience import Screen, more_text, plan_text
from i18n import t
from repositories.failover import FailoverRepository
from services.cert import CertStatus
from services.cert_coverage import META_OFFERED, OFFER_DELAY_SECONDS, OFFER_SECONDS, CertCoverage, WildcardOffer
from services.first_setup import FirstSetupService
from services.relay_failover_monitor import alert_keyboard, report_text
from services.relay_health import AdminsUnreachable
from utils.dns_names import covers, fold_names, with_wildcard

pytestmark = pytest.mark.timeout(120)
D = "vpn.example.net"
WILD = f"*.{ZONE}"


# --------------------------------------------------------------------------- #
# The names
# --------------------------------------------------------------------------- #
def test_a_wildcard_covers_one_label() -> None:
    san = [D, f"*.{D}"]
    assert covers(san, f"relay.{D}") and covers(san, D) and covers(san, f"RELAY.{D}.")
    assert not covers(san, f"a.b.{D}") and not covers(san, "example.net") and not covers([f"*.{D}"], D)


def test_the_domains_wildcard_replaces_the_names_it_covers() -> None:
    names = with_wildcard([D, f"www.{D}", f"api.{D}", "other.example.net"])
    assert names == [D, f"www.{D}", f"api.{D}", "other.example.net", f"*.{D}"], "the server's domain, not its zone"
    assert fold_names(names) == ([D, "other.example.net", f"*.{D}"], [f"www.{D}", f"api.{D}"])
    assert fold_names([f"www.{D}", f"*.{D}"], keep=[f"www.{D}"])[1] == []
    assert with_wildcard([f"*.{D}"]) == [f"*.{D}", D]


def test_the_helpers_follow_the_same_two_rules() -> None:
    """The root helpers cannot import utils/dns_names.py: the functions' bodies are compared."""
    import ast

    root = Path(__file__).resolve().parents[1]

    def body(path: str, name: str) -> str:
        tree = ast.parse((root / path).read_text(encoding="utf-8"))
        found = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
        return ast.dump(ast.Module(body=[n for n in found.body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))],
                                   type_ignores=[]))

    for name in ("covers", "fold_names"):
        assert body("scripts/wizard/vpn-bot-wizard-lib", name) == body("utils/dns_names.py", name), name
    assert body("scripts/vpn-bot-cert", "covers") == body("utils/dns_names.py", "covers")


# --------------------------------------------------------------------------- #
# What the certificate covers
# --------------------------------------------------------------------------- #
@pytest.mark.skipif(OPENSSL is None, reason="needs the openssl binary")
async def test_the_names_are_read_from_the_file_and_stand_while_it_cannot_be_read(tmp_path: Path) -> None:
    fb = await Fallback(tmp_path).start()
    try:
        repo = FailoverRepository(fb.db)
        shell = CountingShell()
        path = tmp_path / "fullchain.pem"
        coverage = CertCoverage(path=path, repo=repo, shell=shell)
        assert await coverage.refresh() is False and coverage.covers(D) is None, "nothing known is not «covered»"
        shutil.copy(make_pair(tmp_path / "one", [D])[0], path)
        assert await coverage.refresh() is True and coverage.covers(D) is True and coverage.covers(f"ru.{D}") is False
        assert await coverage.refresh() is False and shell.runs == 1, "read again only when the file changes"
        shutil.copy(make_pair(tmp_path / "two", [D, f"*.{D}"])[0], path)
        assert await coverage.refresh() is True and coverage.covers(f"ru.{D}") is True
        # The file is gone or damaged, also after a restart of the bot: the last answer stands.
        path.write_text("not a certificate", encoding="utf-8")
        assert await coverage.refresh() is False and coverage.covers(f"ru.{D}") is True
        os.unlink(path)
        again = CertCoverage(path=path, repo=repo, shell=shell)
        await again.refresh()
        assert again.covers(f"ru.{D}") is True and await repo.cert_names() == (D, f"*.{D}")
    finally:
        await fb.close()


class CountingShell(ShellRunner):
    runs = 0

    async def run(self, *args: Any, **kw: Any) -> ShellResult:
        self.runs += 1
        return await super().run(*args, **kw)


# --------------------------------------------------------------------------- #
# The backup address
# --------------------------------------------------------------------------- #
async def _screen(world: Roles) -> Screen:
    return await ui.read_screen(SimpleNamespace(relay_failover=world.failover), ADMIN)  # type: ignore[arg-type]


async def _given(world: Roles) -> tuple[str | None, str]:
    return world.failover.backup_host, await world.repo.sub_backup_host()


async def test_an_address_the_certificate_does_not_cover_is_not_given_until_it_does(world: Roles) -> None:
    world.coverage.san = [ZONE, f"www.{ZONE}"]
    await world.add("ru1", RU1, "internal")
    await world.failover.set_backup(ADMIN, True)
    assert await _given(world) == (None, "") and SUB_PORT in world.sim.hosts[RU1].tcp, "the relay is ready all the same"
    screen = await _screen(world)
    assert t("rf_line_backup_uncovered", host=f"<code>ru1.{ZONE}</code>") in more_text(screen)
    assert "cert:wild" in _callbacks(more_keyboard(screen))
    assert await world.failover.client_hosts() == [f"ru1.{ZONE}"], "asked for with the wildcard, probed after the issue"
    # Issued: given without another button.
    world.coverage.san = [ZONE, WILD]
    await world.failover.wizard_finished(SimpleNamespace(mode="selfcheck"))  # type: ignore[arg-type]
    assert await _given(world) == (None, "")
    await world.failover.wizard_finished(SimpleNamespace(mode="cert"))  # type: ignore[arg-type]
    assert await _given(world) == (f"ru1.{ZONE}", f"ru1.{ZONE}")
    assert "cert:wild" not in _callbacks(more_keyboard(await _screen(world)))


async def test_the_first_covered_relay_serves_and_a_renewal_without_the_name_takes_it_back(world: Roles) -> None:
    world.coverage.san = [ZONE, f"ru2.{ZONE}"]
    await world.add("ru1", RU1, "internal")
    ru2 = await world.add("ru2", RU2, "internal")
    await world.failover.set_backup(ADMIN, True)
    assert (await _given(world))[0] == f"ru2.{ZONE}"
    await world.relay_service.update(ADMIN, ru2.id, host=f"a.b.{ZONE}")
    assert (await _given(world))[0] is None, "a relay whose host changed is judged again"
    world.coverage.san = [ZONE, WILD]
    await world.failover.cert_renewed()  # a health pass
    assert (await _given(world))[0] == f"ru1.{ZONE}", "a wildcard does not cover two labels"
    world.coverage.san = [ZONE]
    await world.failover.cert_renewed()
    assert await _given(world) == (None, "")


async def test_an_unreadable_certificate_keeps_the_address_and_adds_no_new_one(world: Roles) -> None:
    ru1 = await world.add("ru1", RU1, "internal")
    await world.failover.set_backup(ADMIN, True)
    given = (f"ru1.{ZONE}", f"ru1.{ZONE}")
    assert await _given(world) == given
    world.coverage.san = world.coverage.names = None
    await world.failover.refresh()
    assert await _given(world) == given
    await world.relay_service.update(ADMIN, ru1.id, host=f"new.{ZONE}")
    assert await _given(world) == (None, "")
    overview = await world.failover.overview(ADMIN)
    assert overview.uncovered == f"new.{ZONE}" and not overview.cert_known
    assert t("rf_line_backup_unread", host=f"<code>new.{ZONE}</code>") in more_text(await _screen(world))


async def test_the_check_from_russia_names_the_certificate_and_leads_to_the_plan(world: Roles, told: Told) -> None:
    await _ready(world)
    world.coverage.san = [ZONE]
    await world.failover.refresh()
    report_ = await told.checks().run()
    assert report_ is not None and [p.key for p in report_.problems] == ["backup_cert"]
    text = report_text(report_)
    assert f"ru1.{ZONE}" in text and t("rf_ru_backup_off") not in text
    assert _callbacks(alert_keyboard(report_))[0] == "cert:wild"
    world.coverage.san = [ZONE, WILD]
    await world.failover.refresh()
    report_ = await told.checks().run()
    assert report_ is not None and not report_.problems and "cert:wild" not in _callbacks(alert_keyboard(report_))


async def test_switching_it_on_without_the_name_says_what_it_waits_for(world: Roles) -> None:
    world.coverage.san = [ZONE]
    await world.add("ru1", RU1, "internal")
    await world.add("he2", "198.51.100.77", "external")
    plan = await world.failover.plan(ADMIN)
    assert plan.adds_backup == f"ru1.{ZONE}"
    assert t("rf_backup_after_reissue", host=f"<code>ru1.{ZONE}</code>") in plan_text(plan, world.failover.config)
    services = SimpleNamespace(relay_failover=world.failover, users=world.failover.users, totp=None, ru_checks=None)
    cb = FakeCallback("admin:ft:bk:ok")
    await ui.backup_toggle(cb, _fsm(), services)  # type: ignore[arg-type]
    text, markup = cb.message.edits[-1]
    assert t("rf_backup_on_waits") in text and "cert:wild" in _callbacks(markup)


@pytest.fixture(autouse=True)
def _private(monkeypatch: pytest.MonkeyPatch) -> None:
    async def yes(*_: Any) -> bool:
        return True

    monkeypatch.setattr(ui, "ensure_private_callback", yes)
    monkeypatch.setattr(admin_cert, "ensure_private_callback", yes)


# --------------------------------------------------------------------------- #
# The button of the wildcard reissue
# --------------------------------------------------------------------------- #
@pytest.fixture
async def cert_world(tmp_path: Path) -> Any:
    fb = await Fallback(tmp_path).start()
    yield World(fb, tmp_path, report(adopted=True))
    await fb.close()


async def test_the_button_goes_straight_to_the_plan_with_every_name_clients_get(
        cert_world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    original = cert_world.wizard.start

    async def start(actor: int, mode: str, raw: Any = None, **kw: Any) -> Any:
        seen.append(dict(raw or {}))
        return await original(actor, mode, raw, **kw)

    async def hosts() -> list[str]:
        return [f"ru1.{ZONE}", f"a.b.{ZONE}", "ru.example.com"]

    monkeypatch.setattr(cert_world.wizard, "start", start)
    cert_world.cert.client_hosts = hosts
    cb = FakeCallback("cert:wild")
    await admin_cert.cert_wildcard(cb, _fsm(), cert_world.services)  # type: ignore[arg-type]
    # ru.example.com is in no zone of the token: it would refuse the whole plan.
    assert seen == [{"action": "issue", "names": f"{ZONE},www.{ZONE},{WILD},a.b.{ZONE}", "zone": ZONE,
                     "hosts": f"ru1.{ZONE},a.b.{ZONE},ru.example.com"}]
    assert cb.message.edits, "the run's screen, its plan next"


async def test_the_screen_says_the_wildcard_is_missing_and_what_the_request_leaves_out(cert_world: World) -> None:
    cb = FakeCallback("cert:menu")
    await admin_cert.cert_menu(cb, _fsm(), cert_world.services)  # type: ignore[arg-type]
    text, markup = cb.message.edits[-1]
    assert t("cert_no_wildcard", wildcard=f"<code>{WILD}</code>") in text and "cert:wild" in _callbacks(markup)
    data = report(adopted=True)
    data["domains"][0].update(names=[ZONE, WILD], san=[ZONE, WILD])
    has = CertStatus(raw=data)
    assert has.missing_wildcard is None and WILD in screen_text(has, [], token_fp=None)
    text = issue_text([ZONE, f"www.{ZONE}", WILD], has)
    assert t("cert_issue_dropped", names=f"www.{ZONE}") in text


async def test_the_reissue_is_offered_once_per_domain_and_never_started(cert_world: World) -> None:
    now, sent, deaf = [0.0], [], [True]
    offer = WildcardOffer(cert=cert_world.cert, store=cert_world.fb.db, monotonic=lambda: now[0])

    async def notify(domain: str, wildcard: str) -> None:
        if deaf[0]:
            raise AdminsUnreachable("nobody")
        sent.append((domain, wildcard))

    offer.notify = notify
    await offer.tick()
    assert cert_world.runner.calls == [], "not while the bot starts"
    now[0] += OFFER_DELAY_SECONDS
    with pytest.raises(AdminsUnreachable):
        await offer.tick()
    assert await cert_world.fb.db.get_meta(META_OFFERED) is None, "nobody saw it: offered again"
    deaf[0] = False
    for _ in range(3):
        now[0] += OFFER_SECONDS
        assert await offer.tick() is False
    assert sent == [(ZONE, WILD)] and cert_world.wizard.started == []
    assert WILD in offer_text(ZONE, WILD) and _callbacks(offer_keyboard(WILD))[0] == "cert:wild"
    # Without a token there is nothing to issue with.
    await cert_world.fb.db.set_meta(META_OFFERED, "")
    cert_world.fb.token_file.delete()
    now[0] += OFFER_SECONDS
    await offer.tick()
    assert len(sent) == 1


async def test_the_first_setup_issues_the_domain_with_its_wildcard() -> None:
    asked: list[Any] = []

    async def status(_actor: int) -> CertStatus:
        return CertStatus(raw={"consumers": []})

    async def start(_actor: int, action: str, *, names: list[str], **_: Any) -> None:
        asked.append((action, names))

    async def wait_run(_view: Any, _step: str, starter: Any) -> bool:
        await starter()
        return False

    setup = SimpleNamespace(cert=SimpleNamespace(status=status, start=start), _wait_run=wait_run)
    view = SimpleNamespace(child=None, domain=D, states={}, notes={}, chat_id=ADMIN)
    await FirstSetupService._step_cert(setup, view, ADMIN)  # type: ignore[arg-type]
    assert asked == [("issue", [D, f"*.{D}"])]
