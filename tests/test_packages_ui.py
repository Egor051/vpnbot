"""«📦 Пакеты» — bot/packages_views.py and bot/handlers/admin_packages.py (docs/packages.md).

* The screens in both locales: the hosts, a broken source, unattended-upgrades, a reboot
  required (and BLOCKED by amneziawg's DKMS), the notices per mode, a relay's report — a
  refusal with the reason an update gives (dns / egress), the kept conffiles, a damaged
  run.json from a relay never breaks the text.
* The handlers: SUPERADMIN only; main's upgrade is the wizard's ``packages`` mode behind
  TOTP ``wizard_packages`` (never while another run is active); a relay's is
  ``packages_relay``; the setting cycles behind ``packages_settings``; «all relays» go the
  edges first and the hub last.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_admin_wizard_handlers import Callback, FakeTotp, FakeWizard, Users, fsm, wizard_run
from test_packages_service import ADMIN, CHECK, World, managed, summary

from bot import packages_views as pv
from bot.fsm.states import TotpStates
from bot.handlers import admin_packages
from i18n import t, use_locale
from services.packages import HostPackages, PackagesNotice, PackagesSettings, RelayRunReport, main_packages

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
    assert "ru3" in menu and "ru4" in menu and "03:00–05:00 UTC" in menu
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
    assert data == ["pkg:go:main:security", "pkg:go:main:all", "wiz:start:reboot", "pkg:menu"]
    data = [b.callback_data for row in pv.host_keyboard(pv_host(3), "3").inline_keyboard for b in row]
    assert data == ["pkg:chk:3", "pkg:go:3:security", "pkg:go:3:all", "pkg:menu"], "a relay: no reboot button"


@pytest.mark.parametrize(("mode", "buttons"), [
    ("notify", ["pkg:h:main"]),
    ("confirm", ["pkg:go:main:security", "pkg:go:main:all", "pkg:h:main"]),
    ("auto_security", ["pkg:go:main:security", "pkg:go:main:all", "pkg:h:main"]),
])
def test_an_updates_notice_has_the_buttons_its_mode_allows(mode: str, buttons: list[str]) -> None:
    notice = PackagesNotice("updates", host(), PackagesSettings(mode))
    assert [b.callback_data for row in pv.notice_keyboard(notice).inline_keyboard for b in row] == buttons
    text = pv.notice_text(notice)
    assert "2" in text  # security + kernel security
    if mode == "auto_security":
        assert "03:00–05:00 UTC" in text


def test_a_reboot_notice() -> None:
    blocked = replace(host(), reboot_required=True, reboot_reasons=("kernel",), reboot_blocked=True, reboot_why="no module")
    notice = PackagesNotice("reboot", blocked, PackagesSettings("notify"))
    assert [b.callback_data for row in pv.notice_keyboard(notice).inline_keyboard for b in row] == ["wiz:start:reboot", "pkg:h:main"]
    assert "no module" in pv.notice_text(notice)
    relay = replace(pv_host(3), reboot_required=True, reboot_reasons=("glibc",))
    notice = PackagesNotice("reboot", relay, PackagesSettings("notify"))
    assert [b.callback_data for row in pv.notice_keyboard(notice).inline_keyboard for b in row] == ["pkg:h:3"]
    assert t("packages_notice_reboot_relay") in pv.notice_text(notice)


def test_unattended_upgrades_is_said_in_the_notice() -> None:
    notice = PackagesNotice("updates", replace(host(), unattended=True), PackagesSettings("auto_security"))
    assert t("packages_notice_uu") in pv.notice_text(notice)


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
    assert cb.alerts[-1][1] is True, "a relay that is gone"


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
    assert t("packages_class_security", n=7, names="x").split("x")[0] in text


async def test_main_with_totp_asks_the_code_first(tmp_path: Path) -> None:
    _world, services = env(tmp_path, totp=True)
    state = fsm()
    await admin_packages.packages_go(Callback("pkg:go:main:security"), state, services)  # type: ignore[arg-type]
    assert services.wizard.started == []
    assert await state.get_state() == TotpStates.gate_code.state
    data = await state.get_data()
    assert data["totp_action"] == "wizard_packages"


async def test_main_starts_the_wizards_packages_plan(tmp_path: Path) -> None:
    _world, services = env(tmp_path)
    cb = Callback("pkg:go:main:all")
    await admin_packages.packages_go(cb, fsm(), services)  # type: ignore[arg-type]
    assert services.wizard.started == [("packages", {"chat_id": UID, "message_id": 10})]
    assert services.wizard.raw == [{"scope": "all"}]
    assert cb.message.edits, "the screen became the run's message"


async def test_main_while_another_run_is_active(tmp_path: Path) -> None:
    _world, services = env(tmp_path)
    services.wizard.running = wizard_run(id=9, mode="update")
    cb = Callback("pkg:go:main:security")
    await admin_packages.packages_go(cb, fsm(), services)  # type: ignore[arg-type]
    assert services.wizard.started == [] and cb.alerts[-1][1] is True


async def test_a_relay_with_totp_asks_packages_relay(tmp_path: Path) -> None:
    world, services = env(tmp_path, totp=True, relays=[managed(3, "ru3", summary())])
    state = fsm()
    await admin_packages.packages_go(Callback("pkg:go:3:security"), state, services)  # type: ignore[arg-type]
    assert (await state.get_data())["totp_action"] == "packages_relay"
    assert not [c for c in world.relays.calls if c.startswith("upgrade")]


async def test_a_relay_starts_there(tmp_path: Path) -> None:
    world, services = env(tmp_path, relays=[managed(3, "ru3", summary())])
    world.relays.statuses[3] = [{"run": {"state": "ok", "started_at": 0}, "unit": "inactive"}]
    cb = Callback("pkg:go:3:all")
    await admin_packages.packages_go(cb, fsm(), services)  # type: ignore[arg-type]
    assert world.relays.calls[:2] == ["before 3", f"upgrade 3 all {UID}"]
    await world.settle()


async def test_all_relays_go_the_edges_first_and_the_hub_last(tmp_path: Path) -> None:
    hub = replace(managed(2, "hub", summary()), role="hub")
    world, services = env(tmp_path, relays=[hub, managed(5, "ru5", summary()), managed(3, "ru3", summary())])
    from services.relays import RelayPackagesRefused

    for relay_id in (2, 3, 5):
        world.relays.upgrade[relay_id] = RelayPackagesRefused("busy", refused="busy", relay=str(relay_id))
    await admin_packages.packages_all_relays(Callback("pkg:all:security"), fsm(), services)  # type: ignore[arg-type]
    assert [c.split()[1] for c in world.relays.calls if c.startswith("upgrade")] == ["3", "5", "2"]


async def test_the_setting_cycles_behind_its_totp(tmp_path: Path) -> None:
    world, services = env(tmp_path, totp=True)
    state = fsm()
    await admin_packages.packages_settings(Callback("pkg:mode"), state, services)  # type: ignore[arg-type]
    assert (await state.get_data())["totp_action"] == "packages_settings"
    assert (await world.svc.settings()).mode == "off", "nothing changed before the code"


async def test_the_setting_cycles(tmp_path: Path) -> None:
    _world, services = env(tmp_path)
    for data, expect in (("pkg:mode", ("notify", 3, 2)), ("pkg:mode", ("confirm", 3, 2)), ("pkg:win", ("confirm", 4, 2)),
                         ("pkg:winh", ("confirm", 4, 3))):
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
