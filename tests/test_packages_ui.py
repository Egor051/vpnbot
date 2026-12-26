"""«📦 Пакеты» — bot/packages_views.py and bot/handlers/admin_packages.py (docs/packages.md).

* The screens in both locales: the hosts, a broken source, unattended-upgrades, a reboot
  required (and BLOCKED by amneziawg's DKMS), the notices per mode, a relay's report — a
  refusal with the reason an update gives (dns / egress), the kept conffiles, a damaged
  run.json from a relay never breaks the text.
* The handlers: SUPERADMIN only; main's upgrade is the wizard's ``packages`` mode behind
  TOTP ``wizard_packages`` (never while another run is active); a relay's is
  ``packages_relay``; the setting cycles behind ``packages_settings``; «all relays» go the
  one that carries the others' traffic last.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.types import InlineKeyboardMarkup
from test_admin_wizard_handlers import Callback, FakeTotp, FakeWizard, Users, fsm, wizard_run
from test_packages_service import ADMIN, CHECK, World, managed, run_status, summary

from bot import packages_notice_views as nv
from bot import packages_plan_views as ppv
from bot import packages_views as pv
from bot.fsm.states import TotpStates
from bot.handlers import admin_packages, common
from bot.wizard_views import repair_rows
from i18n import t, use_locale
from services.errors import ServiceError
from services.packages import (
    TRACK_KIND,
    HostPackages,
    PackagesSettings,
    UpgradePlan,
    main_packages,
)
from services.packages_notices import PackagesNotice, RelayRunReport
from services.service_text import DETAILS_OPEN, ServiceText, say
from services.tracked_ops import TrackedOp
from services.wizard import Item, StatusSnapshot

pytestmark = pytest.mark.timeout(30)

UID = 77


def host(**over: Any) -> HostPackages:
    data = main_packages({**CHECK, **over})
    assert data is not None
    return data


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_the_screens_render_in_both_locales(lang: str) -> None:
    main = replace(host(), reboot_required=True, reboot_reasons=("kernel", "glibc"), reboot_blocked=True,
                   reboot_why="amneziawg is not installed by dkms for 6.8.0-1", unattended=True, uu_last_run="2026-12-18 06:31:12",
                   uu_recent=("2026-12-18 06:31:12: libssl3, openssl",))
    relays = [(managed(3, "ru3", summary()), pv_host(3)), (managed(4, "ru4", None), None)]
    with use_locale(lang):
        menu = pv.packages_text(main, relays, PackagesSettings("auto_security", 3, 2))
        screen = pv.host_text(main, "main")
        relay_screen = pv.host_text(None, "ru4")
    assert "ru3" in menu and "ru4" in menu and "06:00–08:00" in menu and "(03:00–05:00 UTC)" in menu
    assert "openssl" in screen and "linux-image-generic" in screen and "curl" in screen
    assert "packagecloud.io/ookla/speedtest-cli" in screen, "a broken source is a line of its own"
    assert "amneziawg is not installed by dkms" in screen and "libssl3, openssl" in screen
    assert "ru4" in relay_screen


def pv_host(relay_id: int) -> HostPackages:
    from services.packages import relay_packages

    found = relay_packages(managed(relay_id, f"ru{relay_id}", summary()))
    assert found is not None
    return found


def test_the_host_keyboard() -> None:
    main = replace(host(), reboot_required=True)
    data = [b.callback_data for row in pv.host_keyboard(main, "main").inline_keyboard for b in row]
    assert data == ["pkg:chk:main", "pkg:go:main:all", "pkg:go:main:nored", "pkg:go:main:green", "pkg:go:main:security",
                    "pkg:ai:main", "wiz:start:reboot", "pkg:menu"]
    data = [b.callback_data for row in pv.host_keyboard(pv_host(3), "3").inline_keyboard for b in row]
    assert data == ["pkg:chk:3", "pkg:go:3:all", "pkg:go:3:security", "pkg:menu"], "a relay: no reboot button; no labels: two sets"
    broken = replace(pv_host(3), repair=True, repair_scope="all")
    data = [b.callback_data for row in pv.host_keyboard(broken, "3").inline_keyboard for b in row]
    assert data[:2] == ["pkg:chk:3", "pkg:fix:3:all"] and t("packages_repair_line") in pv.host_text(broken, "ru3")


INTERRUPTED = "E: dpkg was interrupted, you must manually run 'dpkg --configure -a' to correct the problem."
HALF_DONE = ServiceText("dpkg reports packages not installed or configured (libssl3) — press «🩹 Доделать» first («📦 Пакеты ОС»)",
                        "dpkg_reports_packages_not_installed_configur", {"out": "libssl3"})


@pytest.mark.parametrize(("lang", "button"), [("ru", "«🩹 Доделать»"), ("en", "«🩹 Finish it»")])
def test_a_half_done_dpkg_is_answered_with_the_button_that_finishes_it(lang: str, button: str) -> None:
    """The text names «🩹 Доделать», never a command, and the button is under it."""
    plan = UpgradePlan(3, "ru3", "all", packages=(), count=2, blocks=(HALF_DONE,))
    silent = replace(pv_host(3), error=INTERRUPTED)
    with use_locale(lang):
        # apt's own words are retold in Russian only; the button is there in both.
        for text in (say(HALF_DONE), ppv.plan_text(plan, checked=""), *([say(INTERRUPTED)] if lang == "ru" else [])):
            assert button in text.split(DETAILS_OPEN)[0] and "--configure" not in text.split(DETAILS_OPEN)[0]
    data = [b.callback_data for row in ppv.plan_keyboard(plan).inline_keyboard for b in row]
    assert data == ["pkg:fix:3:all", "pkg:h:3", "pkg:menu"]
    assert "pkg:fix:3:security" in [b.callback_data for row in pv.host_keyboard(silent, "3").inline_keyboard for b in row]
    older = replace(plan, blocks=("dpkg reports packages not installed or configured (libssl3) — `dpkg --configure -a` first",))
    assert ppv.plan_keyboard(older).inline_keyboard[0][0].callback_data == "pkg:fix:3:all", "an agent before this text"
    other = replace(plan, blocks=("no space left on device",))
    assert [b.callback_data for row in ppv.plan_keyboard(other).inline_keyboard for b in row] == ["pkg:h:3", "pkg:menu"]


def test_a_relay_without_traffic_leads_to_its_page() -> None:
    markup = pv.report_keyboard(report("traffic", remaining=1))
    assert markup is not None and markup.inline_keyboard[0][0].callback_data == "admin:relay:3"
    assert f"«{t('btn_relay_page')}»" in pv.report_text(report("traffic", remaining=1))


def test_the_menu_says_how_old_each_check_is() -> None:
    now = int(time.time())
    main = replace(host(), checked_at=now - 5 * 60)
    relay = replace(pv_host(3), checked_at=now - 3 * 3600)
    text = pv.packages_text(main, [(managed(3, "ru3", summary()), relay)], PackagesSettings())
    assert t("packages_ago_minutes", n=5) in text and t("packages_ago_hours", n=3) in text
    first = pv.packages_keyboard(main, [], PackagesSettings()).inline_keyboard[0][0]
    assert (first.text, first.callback_data) == (t("btn_packages_reload"), "pkg:menu")
    assert [pv.ago_text(now - s) for s in (-30, 5, 3 * 86400)] == [
        t("packages_ago_now"), t("packages_ago_now"), t("packages_ago_days", n=3)]


def test_a_skipped_reboot_notice_offers_to_finish() -> None:
    broken = replace(pv_host(3), repair=True, repair_scope="all", reboot_skip_at=1766000000, reboot_skip=("dpkg_audit",))
    notice = PackagesNotice("reboot_skipped", broken, PackagesSettings())
    assert actions(notice) == ["pkg:fix:3:all", "pkg:h:3"]
    assert t("say_packages_skip_dpkg_audit") in nv.notice_text(notice)


@pytest.mark.parametrize(("over", "offers"), [
    pytest.param({"kind": "done", "run": {"state": "failed", "reason": "unit"}}, True, id="killed"),
    pytest.param({"kind": "refused", "reason": "dpkg_audit"}, True, id="half_configured"),
    pytest.param({"kind": "done", "run": {"state": "failed", "reason": "disk"}}, False, id="no_space"),
    pytest.param({"kind": "refused", "reason": "failed", "error": INTERRUPTED}, True, id="dpkg_said_so"),
    pytest.param({"kind": "done", "run": {"state": "ok"}}, False, id="ok"),
])
def test_the_report_offers_to_finish_only_what_can_be(over: dict[str, Any], offers: bool) -> None:
    markup = pv.report_keyboard(report(**over))
    assert markup is not None
    data = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert data == (["pkg:fix:3:security"] if offers else []) + ["pkg:menu"]


def actions(notice: PackagesNotice) -> list[str]:
    """What can be done about it: above «🔔 Настроить» and «✅ Ок», which are under every notice."""
    *rows, tune, ok = nv.notice_keyboard(notice).inline_keyboard
    assert [b.callback_data for b in (*tune, *ok)] == ["pkg:ntf", "notice:ok"]
    return [b.callback_data or "" for row in rows for b in row]


@pytest.mark.parametrize("mode", ["manual", "auto_security"])
def test_an_updates_notice_offers_to_install_them(mode: str) -> None:
    notice = PackagesNotice("updates", host(), PackagesSettings(mode))
    assert actions(notice) == ["pkg:go:main:all", "pkg:go:main:security", "pkg:h:main"]
    text = nv.notice_text(notice)
    assert "2" in text  # security + kernel security
    if mode == "auto_security":
        assert "03:00–05:00 UTC" in text


def test_a_reboot_notice() -> None:
    needed = replace(host(), reboot_required=True, reboot_reasons=("kernel",))
    notice = PackagesNotice("reboot", needed, PackagesSettings())
    assert actions(notice) == ["wiz:start:reboot", "pkg:h:main"]
    blocked = PackagesNotice("reboot_blocked", replace(needed, reboot_blocked=True, reboot_why="no module"), PackagesSettings())
    assert "no module" in nv.notice_text(blocked) and actions(blocked) == ["wiz:start:selfcheck", "pkg:h:main"], "nothing to reboot into: the module first"
    relay = replace(pv_host(3), reboot_required=True, reboot_reasons=("glibc",))
    notice = PackagesNotice("reboot", relay, PackagesSettings())
    assert actions(notice) == ["pkg:h:3"]
    assert t("packages_notice_reboot_relay") in nv.notice_text(notice)


def test_unattended_upgrades_is_said_in_the_notice() -> None:
    notice = PackagesNotice("updates", replace(host(), unattended=True), PackagesSettings("auto_security"))
    assert t("packages_notice_uu") in nv.notice_text(notice)


def report(kind: str, **over: Any) -> RelayRunReport:
    base: dict[str, Any] = dict(kind=kind, relay_id=3, relay="ru3", scope="security", chat_id=1, message_id=2)
    base.update(over)
    return RelayRunReport(**base)


@pytest.mark.parametrize("reason", ["dns", "egress"])
def test_a_refusal_without_a_network_gives_the_updates_reason(reason: str) -> None:
    text = pv.report_text(report("refused", reason=reason, error="this relay does not resolve github.com", remaining=2))
    assert t(f"deploy_reason_{reason}") in text and "github.com" in text
    assert t("packages_relay_remaining", n=2) in text


def test_a_done_report_lists_the_kept_conffiles_and_the_reboot() -> None:
    run = {"state": "ok", "installed": ["openssl 3", "libssl3 3"], "conffiles": ["/etc/ssl/openssl.cnf"],
           "restarts": {"restarted": ["xray.service"], "failed": ["nginx.service"]},
           "failed_units": ["nginx.service", "old.service"], "failed_before": ["old.service"], "system_state": "degraded",
           "reboot": {"required": True, "reasons": ["glibc"]}, "kernel": {"reboot_blocked": True, "why": "no awg"}}
    text = pv.report_text(report("done", run=run))
    for part in ("/etc/ssl/openssl.cnf", "xray.service", "nginx.service", t("say_system_state_degraded"), "no awg"):
        assert part in text
    failed = pv.report_text(report("done", run={"state": "failed", "reason": "apt_failed", "message": "dpkg <error>"}))
    assert t("say_packages_fail_apt_failed") in failed and "&lt;error&gt;" in failed


@pytest.mark.parametrize("run", [
    {"state": "running", "step": "upgrade", "done": "x", "planned": None},
    {"state": "ok", "installed": "not a list", "restarts": [], "reboot": "yes", "kernel": 5, "failed_units": "x"},
    {},
], ids=["progress", "done", "empty"])
def test_a_damaged_run_json_from_a_relay_never_breaks_the_text(run: dict[str, Any]) -> None:
    kind = "progress" if run.get("state") == "running" else "done"
    assert "ru3" in pv.report_text(report(kind, run=run))
    assert "ru3" in pv.report_text(report("lost", outcome="unconfirmed"))


# ── the handlers ─────────────────────────────────────────────────────────────
class PkgWizard(FakeWizard):
    def __init__(self) -> None:
        super().__init__()
        self.raw: list[Any] = []

    async def start(self, actor: int, mode: str, raw: Any = None, **kw: Any) -> Any:
        self.raw.append(raw)
        return await super().start(actor, mode, raw, **kw)


@pytest.fixture(autouse=True)
def _private(monkeypatch: pytest.MonkeyPatch) -> None:
    async def ok(*_: Any) -> bool:
        return True

    async def edit(message: Any, text: str, **_: Any) -> bool:
        message.edits.append(text)
        return True

    async def answer(callback: Any, text: str | None = None, show_alert: bool | None = None, **_: Any) -> None:
        callback.alerts.append((text, show_alert))

    monkeypatch.setattr(admin_packages, "ensure_private_callback", ok)
    monkeypatch.setattr(admin_packages, "safe_edit_message_text", edit)
    monkeypatch.setattr(admin_packages, "safe_callback_answer", answer)
    monkeypatch.setattr(common, "safe_edit_message_text", edit)


def env(tmp_path: Path, *, totp: bool = False, superadmin: bool = True, relays: list[Any] | None = None) -> Any:
    world = World(tmp_path, relays)
    world.write_check()
    wizard = PkgWizard()
    world.svc.wizard = wizard  # type: ignore[assignment]
    # The handlers act as UID; the world's superadmin is ADMIN.
    world.svc.users = Users(superadmin)  # type: ignore[assignment]
    services = SimpleNamespace(packages=world.svc, wizard=wizard, totp=FakeTotp(totp), users=Users(superadmin))
    return world, services


async def test_only_a_superadmin_reaches_the_screen(tmp_path: Path) -> None:
    _world, services = env(tmp_path, superadmin=False)
    cb = Callback("pkg:menu")
    await admin_packages.packages_menu(cb, fsm(), services)  # type: ignore[arg-type]
    assert cb.message.edits == [] and cb.alerts[-1][1] is True


async def test_the_menu_and_a_host(tmp_path: Path) -> None:
    _world, services = env(tmp_path, relays=[managed(3, "ru3", summary())])
    cb = Callback("pkg:menu")
    await admin_packages.packages_menu(cb, fsm(), services)  # type: ignore[arg-type]
    assert "ru3" in cb.message.edits[-1]
    cb = Callback("pkg:h:3")
    await admin_packages.packages_host(cb, services)  # type: ignore[arg-type]
    assert "ru3" in cb.message.edits[-1]
    cb = Callback("pkg:h:9")
    await admin_packages.packages_host(cb, services)  # type: ignore[arg-type]
    assert [show for _, show in cb.alerts] == [True], "a relay that is gone: said, not lost behind an empty answer"


async def test_a_relays_fresh_check_is_what_the_screen_shows(tmp_path: Path) -> None:
    """«Проверить» on a relay: the screen shows the check that just ran, not the summary
    of the agent's last status (it carries the fresh one only at the next poll)."""
    world, services = env(tmp_path, relays=[managed(3, "ru3", summary(security=2))])
    fresh = {**CHECK, "checked_at": 1766100000,
             "packages": [{"name": f"lib{i}", "from": "1", "to": "2", "security": True, "kernel": False}
                          for i in range(7)],
             "counts": {"security": 7, "kernel": 0, "other": 0, "kernel_security": 0}}
    world.relays.checks[3] = fresh
    cb = Callback("pkg:chk:3")
    await admin_packages.packages_check_relay(cb, services)  # type: ignore[arg-type]
    assert world.relays.calls == ["check 3 True"]
    text = cb.message.edits[-1]
    assert "lib0" in text and t("packages_refreshed") in text
    assert t("packages_counts", security=7, kernel=0, other=0) in text


async def test_main_with_totp_asks_the_code_first(tmp_path: Path) -> None:
    _world, services = env(tmp_path, totp=True)
    state = fsm()
    await admin_packages.packages_go_main(Callback("pkg:go:main:security"), state, services)  # type: ignore[arg-type]
    assert services.wizard.started == []
    assert await state.get_state() == TotpStates.gate_code.state
    data = await state.get_data()
    assert data["totp_action"] == "wizard_packages"


async def test_main_starts_the_wizards_packages_plan(tmp_path: Path) -> None:
    _world, services = env(tmp_path)
    cb = Callback("pkg:go:main:all")
    await admin_packages.packages_go_main(cb, fsm(), services)  # type: ignore[arg-type]
    assert services.wizard.started == [("packages", {"chat_id": UID, "message_id": 10})]
    assert services.wizard.raw == [{"scope": "all", "risk": "-"}]
    assert cb.message.edits, "the screen became the run's message"


async def test_main_while_another_run_is_active(tmp_path: Path) -> None:
    _world, services = env(tmp_path)
    services.wizard.running = wizard_run(id=9, mode="update")
    cb = Callback("pkg:go:main:security")
    await admin_packages.packages_go_main(cb, fsm(), services)  # type: ignore[arg-type]
    assert services.wizard.started == [] and cb.alerts[-1][1] is True


async def test_a_relay_with_totp_asks_packages_relay(tmp_path: Path) -> None:
    world, services = env(tmp_path, totp=True, relays=[managed(3, "ru3", summary())])
    state = fsm()
    await admin_packages.packages_go(Callback("pkg:ok:3:security"), state, services)  # type: ignore[arg-type]
    assert (await state.get_data())["totp_action"] == "packages_relay"
    assert not [c for c in world.relays.calls if c.startswith("upgrade")]


async def test_a_relay_starts_there(tmp_path: Path) -> None:
    world, services = env(tmp_path, relays=[managed(3, "ru3", summary())])
    world.relays.statuses[3] = [{"run": {"state": "ok", "started_at": 0}, "unit": "inactive"}]
    cb = Callback("pkg:ok:3:all")
    await admin_packages.packages_go(cb, fsm(), services)  # type: ignore[arg-type]
    assert world.relays.calls[:2] == ["before 3", f"upgrade 3 all {UID}"]
    await world.settle()


async def test_of_all_relays_the_one_that_carries_the_others_goes_last(tmp_path: Path) -> None:
    world, services = env(tmp_path, relays=[managed(2, "he2", summary()), managed(5, "ru5", summary()), managed(3, "ru3", summary())])
    from services.relays import RelayPackagesRefused

    world.relays.carrying = {2}
    for relay_id in (2, 3, 5):
        world.relays.upgrade[relay_id] = RelayPackagesRefused("busy", refused="busy", relay=str(relay_id))
    await admin_packages.packages_all_relays(Callback("pkg:allok:security"), fsm(), services)  # type: ignore[arg-type]
    assert [c.split()[1] for c in world.relays.calls if c.startswith("upgrade")] == ["3", "5", "2"]


async def test_a_refused_start_takes_the_screens_place(tmp_path: Path) -> None:
    """2026-12-23: «запускается — отчёт появится здесь» stayed for ever; the start had been refused."""
    world, services = env(tmp_path, relays=[managed(3, "ru3", summary())])

    async def refused(*_: Any, **__: Any) -> None:
        raise ServiceError("relay-агенты не подключены", key="relay_agent_unavailable")

    world.svc.start_relays = refused
    for data, handler in (("pkg:ok:3:all", admin_packages.packages_go), ("pkg:allok:all", admin_packages.packages_all_relays)):
        cb = Callback(data)
        await handler(cb, fsm(), services)  # type: ignore[arg-type]
        assert cb.message.edits == ["❌ " + t("relay_agent_unavailable")]


async def test_while_a_relay_upgrades_another_one_is_offered_the_queue(tmp_path: Path) -> None:
    world, services = env(tmp_path, relays=[managed(3, "ru3", summary()), managed(5, "ru5", summary())])
    await world.tracked.put(TrackedOp(kind=TRACK_KIND, target="3", started_at=int(world.clock[0]), initiator=UID, chat_id=UID,
                                      message_id=99, data={"scope": "all", "name": "ru3", "actor": UID, "queue": []}))
    cb = Callback("pkg:ok:5:all")
    await admin_packages.packages_go(cb, fsm(), services)  # type: ignore[arg-type]
    assert len(cb.message.edits) == 1, "nothing of its own started"
    assert "ru3" in cb.message.edits[0] and t("packages_busy_offer") in cb.message.edits[0]
    cb = Callback("pkg:q:5:all")
    await admin_packages.packages_queue(cb, fsm(), services)  # type: ignore[arg-type]
    assert "ru5" in cb.message.edits[-1]
    (op,) = await world.tracked.all()
    assert [(e["id"], e["scope"], e["message_id"]) for e in op.data["queue"]] == [(5, "all", 10)]
    cb = Callback("pkg:ok:5:security")
    await admin_packages.packages_go(cb, fsm(), services)  # type: ignore[arg-type]
    assert t("packages_busy_covered") in cb.message.edits[-1], "it waits already: no second offer"
    assert not [c for c in world.relays.calls if c.startswith("upgrade")]


async def test_a_second_press_leaves_the_progress_message_alone(tmp_path: Path) -> None:
    world, services = env(tmp_path, relays=[managed(3, "ru3", summary())])
    await world.tracked.put(TrackedOp(kind=TRACK_KIND, target="3", started_at=int(world.clock[0]), initiator=UID, chat_id=UID,
                                      message_id=10, data={"scope": "all", "name": "ru3", "actor": UID, "queue": []}))
    cb = Callback("pkg:ok:3:all")
    await admin_packages.packages_go(cb, fsm(), services)  # type: ignore[arg-type]
    assert cb.message.edits == [] and cb.alerts == [(t("packages_relay_busy", name="ru3"), True)]


async def test_two_presses_at_once_start_one_upgrade(tmp_path: Path) -> None:
    world, services = env(tmp_path, relays=[managed(3, "ru3", summary())])
    world.relays.statuses[3] = [run_status("ok")]
    first, second = Callback("pkg:ok:3:all"), Callback("pkg:ok:3:all")
    await asyncio.gather(*(admin_packages.packages_go(cb, fsm(), services) for cb in (first, second)))  # type: ignore[arg-type]
    await world.settle()
    assert len([c for c in world.relays.calls if c.startswith("upgrade")]) == 1
    assert not [e for cb in (first, second) for e in cb.message.edits if e.startswith("❌")]


async def test_the_queue_button_after_the_chain_ended_starts_at_once(tmp_path: Path) -> None:
    world, services = env(tmp_path, relays=[managed(5, "ru5", summary())])
    world.relays.statuses[5] = [run_status("ok")]
    cb = Callback("pkg:q:5:all:fix")
    await admin_packages.packages_queue(cb, fsm(), services)  # type: ignore[arg-type]
    await world.settle()
    assert [c for c in world.relays.calls if c.startswith("upgrade")] == [f"upgrade 5 all {UID} repair"]


async def test_repair_goes_to_the_agent_and_to_the_wizard(tmp_path: Path) -> None:
    world, services = env(tmp_path, relays=[managed(3, "ru3", summary())])
    world.relays.statuses[3] = [run_status("ok")]
    await admin_packages.packages_go(Callback("pkg:fix:3:security"), fsm(), services)  # type: ignore[arg-type]
    await world.settle()
    assert f"upgrade 3 security {UID} repair" in world.relays.calls
    await admin_packages.packages_go(Callback("pkg:fix:main:all"), fsm(), services)  # type: ignore[arg-type]
    assert services.wizard.raw == [{"scope": "all", "risk": "-", "repair": "1"}]


LISTED = "0123456789abcdef"
ASKED = {"state": "failed", "reason": "fix_remove", "failed_step": "repair", "message": "to put …", "fix_remove_id": LISTED, "fix_remove": [
    {"name": "thirdparty", "from": "1.0", "risk": "green", "why": ["plain"], "used": []},
    {"name": "nodejs", "from": "18.1", "risk": "yellow", "why": ["used"], "used": ["my-site"]}]}


def datas(markup: Any) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row]


def test_packages_to_remove_are_listed_with_a_button_for_that_list() -> None:
    report = RelayRunReport(relay_id=3, relay="ru3", scope="all", kind="done", chat_id=1, message_id=2, run=ASKED)
    text = pv.report_text(report)
    assert "🟢 <b>thirdparty</b> 1.0" in text and "🟡 <b>nodejs</b> 18.1" in text and "my-site" in text and t("packages_remove_ask") in text
    assert datas(pv.report_keyboard(report))[0] == f"pkg:rm:3:all:{LISTED}"
    for other in ({**ASKED, "fix_remove_id": "x; id"}, {**ASKED, "fix_remove_id": None}):
        assert not [d for d in datas(pv.report_keyboard(replace(report, run=other))) if d.startswith("pkg:rm")]


def test_mains_plan_asks_with_the_same_button() -> None:
    run = wizard_run(mode="packages", state="failed", phase="plan", params={"scope": "all", "repair": "1"})
    asked = Item("red", f"fix_remove:{LISTED}", "to put …")
    assert datas(InlineKeyboardMarkup(inline_keyboard=repair_rows(run, StatusSnapshot(items=[asked])))) == [
        f"pkg:rm:main:all:{LISTED}", "pkg:fix:main:all"]
    assert datas(InlineKeyboardMarkup(inline_keyboard=repair_rows(run, StatusSnapshot(items=[replace(asked, key="fix_never")])))) == ["pkg:fix:main:all"]


async def test_the_removal_of_a_list_goes_with_its_id(tmp_path: Path) -> None:
    world, services = env(tmp_path, relays=[managed(3, "ru3", summary())])
    world.relays.statuses[3] = [run_status("ok")]
    await admin_packages.packages_go(Callback(f"pkg:rm:3:security:{LISTED}"), fsm(), services)  # type: ignore[arg-type]
    await world.settle()
    assert f"upgrade 3 security {UID} repair remove {LISTED}" in world.relays.calls
    await admin_packages.packages_go(Callback(f"pkg:rm:main:all:{LISTED}"), fsm(), services)  # type: ignore[arg-type]
    assert services.wizard.raw == [{"scope": "all", "risk": "-", "repair": "1", "remove": LISTED}]


async def test_mains_check_only_checks(tmp_path: Path) -> None:
    _world, services = env(tmp_path, totp=True)
    cb = Callback("pkg:chk:main")
    await admin_packages.packages_check_main(cb, services)  # type: ignore[arg-type]
    assert services.wizard.raw == [{"scope": "all", "check": "1", "risk": "-"}], "nothing is installed: no code asked"
    _world, services = env(tmp_path, superadmin=False)
    await admin_packages.packages_check_main(Callback("pkg:chk:main"), services)  # type: ignore[arg-type]
    assert services.wizard.raw == []


async def test_the_setting_cycles_behind_its_totp(tmp_path: Path) -> None:
    world, services = env(tmp_path, totp=True)
    state = fsm()
    await admin_packages.packages_settings(Callback("pkg:mode"), state, services)  # type: ignore[arg-type]
    assert (await state.get_data())["totp_action"] == "packages_settings"
    assert (await world.svc.settings()).mode == "manual", "nothing changed before the code"


async def test_the_setting_cycles(tmp_path: Path) -> None:
    _world, services = env(tmp_path)
    for data, expect in (("pkg:mode", ("auto_security", 3, 2)), ("pkg:mode", ("manual", 3, 2))):
        await admin_packages.packages_settings(Callback(data), fsm(), services)  # type: ignore[arg-type]
        got = await services.packages.settings()
        assert (got.mode, got.window_start, got.window_hours) == expect


def test_the_totp_actions_exist() -> None:
    from bot.totp_gate import DANGEROUS_ACTIONS

    assert {"wizard_packages", "packages_relay", "packages_settings"} <= set(DANGEROUS_ACTIONS)
    assert ADMIN != UID


def test_a_hosts_text_never_shows_a_secret() -> None:
    secret = "s3cr3t-T0ken-value"
    data = main_packages({**CHECK, "sources_broken": [{"source": f"https://u:{secret}@apt.example.com/r stable", "reason": "401"}],
                          "ok": False, "error": f"apt-get -s upgrade failed: https://u:{secret}@apt.example.com/r"})
    assert data is not None
    assert secret not in pv.host_text(data, "main")
    refused = pv.report_text(report("refused", reason="failed", error=f"E: https://u:{secret}@apt.example.com 401"))
    failed = pv.report_text(report("done", run={"state": "failed", "reason": "apt_failed",
                                                "message": f"apt-get exited 100: https://u:{secret}@apt.example.com"}))
    assert secret not in refused and secret not in failed
