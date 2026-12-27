"""services/packages.py — the OS packages of the main server and the relays (docs/packages.md).

* The setting: manual (the default) / auto_security, the maintenance window (UTC, across
  midnight too); a damaged value reads as the default; every change audited.
* The notices at «все»: a set of updates told ONCE (its digest), a required reboot once per
  reasons (the levels: tests/test_packages_notices.py).
* auto_security: the main server's security updates through the wizard (scheduled,
  confirmed), in the window, once a day — never where unattended-upgrades is on, never while
  another run is active; the relays the same, one at a time.
* A relay chain: one relay at a time; a refusal (dns / egress / the dpkg lock …) is reported
  and the next one goes on; each run followed with services/tracked_ops.py to its verdict —
  across the bot's restart; a unit gone without a verdict is a failure; never confirmed: lost.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import make_relay

from bot.packages_views import window_text
from models.dto import RelayAgent
from services.errors import InvalidOperation, ServiceError
from services.packages import (
    FOLLOW_INTERVAL,
    FOLLOW_LIMIT,
    MAIN,
    META_AUTO,
    META_SETTINGS,
    TICK_EVERY_SECONDS,
    TRACK_KIND,
    UNRESOLVED_INTERVAL,
    PackagesService,
    PackagesSettings,
    judge_run,
    main_packages,
    relay_packages,
)
from services.packages_notices import RelayRunReport, Told
from services.relay_ssh import RelaySshError
from services.relays import RelayDeployDetached, RelayPackagesRefused
from services.tracked_ops import FINISHED, RUNNING, STALE, TrackedOp, TrackedOps

pytestmark = pytest.mark.timeout(60)

ADMIN = 1
# 2026-12-19 03:30 UTC: inside the default window (03:00-05:00)
IN_WINDOW = datetime(2026, 12, 19, 3, 30, tzinfo=UTC).timestamp()
OUT_OF_WINDOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC).timestamp()
STARTED = int(IN_WINDOW) + 100

CHECK: dict[str, Any] = {
    "v": 1, "checked_at": 1766000000, "ok": True, "error": "", "refreshed": True,
    "sources_broken": [{"source": "https://packagecloud.io/ookla/speedtest-cli/ubuntu jammy", "reason": "403  Forbidden"}],
    "update": {"rc": 100, "reached": 2, "ok": True, "error": ""},
    "packages": [
        {"name": "openssl", "from": "1", "to": "2", "security": True, "kernel": False, "archive": "x"},
        {"name": "curl", "from": "1", "to": "2", "security": False, "kernel": False, "archive": "x"},
        {"name": "linux-image-generic", "from": "1", "to": "2", "security": True, "kernel": True, "archive": "x"},
    ],
    "counts": {"security": 1, "kernel": 1, "other": 1, "kernel_security": 1}, "digest": "aaaaaaaaaaaaaaaa",
    "kept_back": [], "held": [], "preflight": [],
    "unattended": {"installed": True, "enabled": False, "last_run": "", "runs": []},
    "reboot": {"required": False, "packages": [], "reasons": []},
    "kernel": {"running": "1", "newest": "1", "new": False, "awg_used": False, "dkms": "", "reboot_blocked": False, "why": ""},
}


def summary(*, security: int = 2, unattended: bool = False, digest: str = "bbbbbbbbbbbbbbbb", reboot: bool = False) -> dict[str, Any]:
    return {"checked_at": 1766000000, "ok": True,
            "counts": {"security": security, "kernel": 0, "other": 1, "kernel_security": 0}, "digest": digest,
            "sources_broken": 0, "unattended": unattended, "reboot_required": reboot,
            "reboot_reasons": ["glibc"] if reboot else [], "reboot_blocked": False}


def managed(relay_id: int, name: str, packages: dict[str, Any] | None) -> Any:
    agent = RelayAgent(ssh_host="192.0.2.1", ssh_port=22, host_key="ssh-ed25519 AAAA", target_host="vpn.example.com",
                       tcp_ports=(443,), udp_ports=(443,), agent_version="14", paired_at="2026-12-01T00:00:00Z",
                       last_status={"packages": packages} if packages is not None else {})
    return replace(make_relay(relay_id, name), agent=agent)


class Meta:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get_meta(self, key: str) -> str | None:
        return self.values.get(key)

    async def set_meta(self, key: str, value: str) -> None:
        self.values[key] = value


class Users:
    async def require_superadmin(self, user_id: int) -> object:
        if user_id != ADMIN:
            raise ServiceError("нет доступа", key="access_denied")
        return object()


class Audit:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def write_best_effort(self, **kw: Any) -> None:
        self.rows.append(kw)


class Wizard:
    def __init__(self) -> None:
        self.starts: list[tuple[Any, ...]] = []
        self.running: Any = None
        self.schedulers: list[Any] = []
        self.ticks: list[Any] = []
        self.after: dict[str, Any] = {}
        self.finished: dict[str, Any] = {}

    async def start(self, actor: int | None, mode: str, params: dict[str, object] | None = None, *,
                    chat_id: int | None = None, message_id: int | None = None, origin: str = "manual",
                    confirmed: bool = False) -> Any:
        self.starts.append((actor, mode, params, origin, confirmed))
        return {"run": len(self.starts)}

    async def active(self) -> Any:
        return self.running

    def installed(self) -> bool:
        return True

    def add_scheduler(self, hook: Any) -> None:
        self.schedulers.append(hook)

    def add_tick_hook(self, hook: Any) -> None:
        self.ticks.append(hook)

    def register_after_success(self, mode: str, hook: Any) -> None:
        self.after[mode] = hook

    def register_after_finish(self, mode: str, hook: Any) -> None:
        self.finished[mode] = hook

    def register_scheduled_report(self, mode: str, hook: Any) -> None:
        self.scheduled = hook


class Relays:
    """The agents: ``upgrade[relay_id]`` — a started_at or an exception; ``statuses[relay_id]``
    — the pkg-status answers in order while the relay's upgrade is watched (the last
    repeats; a ServiceError: unreachable); ``before[relay_id]`` — the answer until then."""

    def __init__(self, relays: list[Any]) -> None:
        self.relays = relays
        self.upgrade: dict[int, int | Exception] = {}
        self.statuses: dict[int, list[Any]] = {}
        self.before: dict[int, Any] = {}
        self.tracked: TrackedOps | None = None
        self.checks: dict[int, dict[str, Any]] = {}
        self.calls: list[str] = []
        self.recorded: dict[int, dict[str, Any]] = {}
        self.carrying: set[int] = set()
        # The labels each request carried; pkg-plan's answers; whether traffic passes (in order,
        # the last repeats).
        self.risks: list[str] = []
        self.plans: dict[int, dict[str, Any] | Exception] = {}
        self.traffic: dict[int, list[bool | None]] = {}

    async def managed_relays(self) -> list[Any]:
        return list(self.relays)

    async def carrying_relays(self) -> set[int]:
        return set(self.carrying)

    async def packages_plan(self, actor: int, relay_id: int, scope: str, *, risk: str = "") -> dict[str, Any]:
        self.calls.append(f"plan {relay_id} {scope}")
        self.risks.append(risk)
        answer = self.plans.get(relay_id, {})
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)

    async def packages_traffic(self, relay_id: int) -> bool | None:
        answers = self.traffic.get(relay_id) or [True]
        return answers.pop(0) if len(answers) > 1 else answers[0]

    async def packages_check(self, actor: int | None, relay_id: int, *, refresh: bool, risk: str = "") -> dict[str, Any]:
        self.calls.append(f"check {relay_id} {refresh}")
        self.risks.append(risk)
        return dict(self.checks.get(relay_id, {}))  # the engine's check (RelayService.packages_check)

    async def record_packages(self, relay_id: int, kept: dict[str, Any]) -> bool:
        self.recorded[relay_id] = kept
        return True

    async def packages_upgrade(self, actor: int | None, relay_id: int, scope: str, *, repair: bool = False,
                               remove: str = "", risk: str = "") -> dict[str, Any]:
        self.risks.append(risk)
        self.calls.append(f"upgrade {relay_id} {scope} {actor}" + (" repair" if repair else "") + (f" remove {remove}" if remove else ""))
        answer = self.upgrade.get(relay_id, STARTED)
        if isinstance(answer, Exception):
            raise answer
        return {"started_at": answer, "scope": scope}

    async def packages_status(self, relay_id: int) -> dict[str, Any] | None:
        assert self.tracked is not None
        if any(op.target == str(relay_id) and op.data.get("pending") is not True for op in await self.tracked.all()):
            self.calls.append(f"status {relay_id}")
            answers = self.statuses.get(relay_id) or [{"run": {}, "unit": "inactive"}]
            answer = answers.pop(0) if len(answers) > 1 else answers[0]
        else:
            self.calls.append(f"before {relay_id}")
            answer = self.before.get(relay_id, {"run": {}, "unit": "inactive"})
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)


class Timer:
    def __init__(self) -> None:
        self.t = 0.0

    def now(self) -> float:
        return self.t

    async def wait(self, event: asyncio.Event, timeout: float) -> bool:
        if event.is_set():
            return True
        self.t += timeout
        await asyncio.sleep(0)
        return False


def run_status(state: str, *, started_at: int = STARTED, unit: str = "active", **extra: Any) -> dict[str, Any]:
    return {"run": {"state": state, "started_at": started_at, "scope": "security", **extra}, "unit": unit}


class World:
    def __init__(self, tmp: Path, relays: list[Any] | None = None) -> None:
        self.meta = Meta()
        self.audit = Audit()
        self.wizard = Wizard()
        self.relays = Relays(relays or [])
        self.clock = [IN_WINDOW]
        self.tracked = TrackedOps(self.meta, clock=lambda: self.clock[0])
        self.relays.tracked = self.tracked
        self.check = tmp / "check.json"
        self.flag = tmp / "reboot-required"
        self.pkgs = tmp / "reboot-required.pkgs"
        self.svc = PackagesService(
            store=self.meta, users=Users(), audit=self.audit,  # type: ignore[arg-type]
            wizard=self.wizard, relays=self.relays, tracked=self.tracked, check_path=self.check,
            reboot_flag=self.flag, reboot_pkgs=self.pkgs, clock=lambda: self.clock[0], timer=Timer(),
        )
        self.notices: list[Told] = []
        self.reports: list[RelayRunReport] = []

        async def notify(notice: Told) -> None:
            self.notices.append(notice)

        async def report(rep: RelayRunReport) -> None:
            self.reports.append(rep)

        self.svc.notify = notify
        self.svc.report = report

    def write_check(self, **changes: Any) -> None:
        self.check.write_text(json.dumps({**CHECK, **changes}), encoding="utf-8")

    async def mode(self, mode: str) -> None:
        await self.svc.set_mode(ADMIN, mode)

    async def level(self, level: str) -> None:
        await self.svc.set_notices(ADMIN, level)

    async def tick(self) -> None:
        self.clock[0] += TICK_EVERY_SECONDS
        await self.svc.tick()

    async def settle(self) -> None:
        """Until every follower (and the ones a chain starts after it) has ended."""
        for _ in range(50):
            await asyncio.sleep(0)
            pending = [task for task in self.tracked._tasks if not task.done()]
            if not pending:
                return
            await asyncio.wait(pending, timeout=10)
        raise AssertionError("the followers never ended")


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


# ── the settings ─────────────────────────────────────────────────────────────
async def test_the_default_is_manual_and_a_damaged_value_reads_as_it(world: World) -> None:
    default = PackagesSettings("manual", 3, 2, notices="important")
    assert await world.svc.settings() == default
    for damaged in ("{not json", "[]", json.dumps({"mode": "yolo", "window_start": 99, "window_hours": 5, "notices": "loud"}),
                    json.dumps({"mode": ["auto_security"], "notices": {"all": 1}})):
        world.meta.values[META_SETTINGS] = damaged
        assert await world.svc.settings() == default


async def test_mode_and_window_are_saved_and_audited(world: World) -> None:
    await world.svc.set_mode(ADMIN, "auto_security")
    await world.svc.set_window(ADMIN, 22, 3)
    assert await world.svc.settings() == PackagesSettings("auto_security", 22, 3)
    assert [r["action"] for r in world.audit.rows] == ["packages_settings_changed"] * 2
    assert world.audit.rows[1]["details"]["changed"] == "window"
    with pytest.raises(InvalidOperation):
        await world.svc.set_mode(ADMIN, "always")
    with pytest.raises(InvalidOperation):
        await world.svc.set_window(ADMIN, 24, 2)
    with pytest.raises(InvalidOperation):
        await world.svc.set_window(ADMIN, 3, 5)
    with pytest.raises(ServiceError):
        await world.svc.set_mode(2, "manual")


def test_the_window_wraps_midnight() -> None:
    s = PackagesSettings("auto_security", 23, 3)
    hours = [h for h in range(24) if s.in_window(datetime(2026, 12, 19, h, 10, tzinfo=UTC))]
    assert hours == [0, 1, 23]
    assert window_text(s) == "02:00–05:00 МСК (23:00–02:00 UTC)"


# ── the checks ───────────────────────────────────────────────────────────────
async def test_the_main_check_and_the_live_reboot_flag(world: World) -> None:
    assert await world.svc.main() is None
    world.write_check(reboot={"required": True, "packages": ["libc6"], "reasons": ["glibc"]})
    host = await world.svc.main()
    assert host is not None and host.reboot_required is False, "the flag is read now: gone means done"
    assert (host.security, host.kernel, host.other, host.security_total, host.total) == (1, 1, 1, 2, 3)
    assert [p.name for p in host.packages] == ["openssl", "curl", "linux-image-generic"] and not host.labelled
    assert host.sources_broken == ("https://packagecloud.io/ookla/speedtest-cli/ubuntu jammy: 403  Forbidden",)
    world.flag.write_text("", encoding="utf-8")
    world.pkgs.write_text("systemd\nlinux-image-6.8.0-1-generic\n", encoding="utf-8")
    host = await world.svc.main()
    assert host is not None and host.reboot_required and host.reboot_reasons == ("kernel", "systemd")


def test_a_relays_summary() -> None:
    host = relay_packages(managed(3, "ru3", summary(reboot=True)))
    assert host is not None and host.key == "relay:3" and host.security_total == 2 and host.reboot_reasons == ("glibc",)
    assert relay_packages(managed(4, "ru4", None)) is None, "an agent before 14 says nothing"
    assert main_packages({}) is None


# ── the notices ──────────────────────────────────────────────────────────────
async def test_a_set_is_told_once_and_a_new_one_again(world: World) -> None:
    await world.level("all")
    world.write_check()
    await world.tick()
    await world.tick()
    assert [(n.kind, n.host.key) for n in world.notices] == [("updates", MAIN)]
    world.write_check(digest="cccccccccccccccc")
    await world.tick()
    assert len(world.notices) == 2
    # not before TICK_EVERY_SECONDS
    world.write_check(digest="dddddddddddddddd")
    await world.svc.tick()
    assert len(world.notices) == 2


async def test_a_notice_no_admin_received_is_told_again(world: World) -> None:
    """The bot's notify goes through deliver_to_admins, which raises when no admin received the
    message: that notice is not remembered (the next pass tells it again), and it does not stop
    the other notices of the pass (as Codex found for the core notice, PR #414)."""
    from services.relay_health import deliver_to_admins

    class Bot:
        def __init__(self) -> None:
            self.down, self.sent = True, []

        async def send_message(self, chat_id: int, text: str, **_: Any) -> None:
            if self.down:
                raise RuntimeError("Telegram is down")
            self.sent.append(text)

    bot = Bot()

    async def notify(notice: Any) -> None:      # bot/app.py's _packages_notify
        await deliver_to_admins(bot, {ADMIN}, f"{notice.kind} {notice.host.key}")  # type: ignore[arg-type]

    world.svc.notify = notify
    await world.level("all")
    world.write_check()
    world.flag.write_text("*** System restart required ***\n")
    await world.tick()
    assert bot.sent == []
    # One delivered, one not: only the delivered one is remembered.
    sent = 0

    async def flaky(notice: Any) -> None:
        nonlocal sent
        sent += 1
        if notice.kind == "reboot":
            raise RuntimeError("no admin received the notice")

    world.svc.notify = flaky
    await world.tick()
    assert sent == 2
    world.svc.notify = notify
    await world.tick()
    assert bot.sent == []
    bot.down = False
    await world.tick()
    assert bot.sent == [f"reboot {MAIN}"], "the delivered set is not told twice"
    await world.tick()
    assert bot.sent == [f"reboot {MAIN}"], "told once it was delivered"


async def test_a_required_reboot_is_told_once_per_reasons(world: World) -> None:
    world.write_check(packages=[], counts={}, digest="")
    await world.level("all")
    world.flag.write_text("", encoding="utf-8")
    world.pkgs.write_text("libc6\n", encoding="utf-8")
    await world.tick()
    await world.tick()
    assert [n.kind for n in world.notices] == ["reboot"]
    world.pkgs.write_text("libc6\nlinux-image-6.8.0-1-generic\n", encoding="utf-8")
    await world.tick()
    assert [n.kind for n in world.notices] == ["reboot", "reboot"]
    world.flag.unlink()
    await world.tick()
    world.flag.write_text("", encoding="utf-8")
    await world.tick()
    assert len(world.notices) == 3, "after a reboot, the next one is told again"


async def test_the_relays_are_told_too(tmp_path: Path) -> None:
    world = World(tmp_path)
    await world.level("all")
    world.relays.relays = [managed(3, "ru3", summary()), managed(4, "ru4", None)]
    await world.tick()
    assert [(n.kind, n.host.key) for n in world.notices] == [("updates", "relay:3")]


# ── auto_security ────────────────────────────────────────────────────────────
async def test_auto_security_runs_the_wizard_once_a_day_in_the_window(world: World) -> None:
    world.write_check()
    await world.mode("auto_security")
    assert await world.svc.maybe_auto_main() is not None
    assert world.wizard.starts == [(None, "packages", {"scope": "security", "risk": "-"}, "scheduled", True)]
    assert await world.svc.maybe_auto_main() is None, "once a day"
    world.clock[0] += 86400
    assert await world.svc.maybe_auto_main() is not None


@pytest.mark.parametrize("case", ["out_of_window", "unattended", "nothing", "active", "manual", "failed_check"])
async def test_auto_security_does_not_run(world: World, case: str) -> None:
    world.write_check(
        unattended={"installed": True, "enabled": case == "unattended", "last_run": "", "runs": []},
        counts={"security": 0, "kernel": 1, "other": 1, "kernel_security": 0} if case == "nothing" else CHECK["counts"],
        ok=case != "failed_check",
    )
    await world.mode("manual" if case == "manual" else "auto_security")
    if case == "out_of_window":
        world.clock[0] = OUT_OF_WINDOW
    if case == "active":
        world.wizard.running = object()
    assert await world.svc.maybe_auto_main() is None
    assert world.wizard.starts == []


async def test_auto_security_upgrades_the_relays_one_at_a_time(tmp_path: Path) -> None:
    world = World(tmp_path, [managed(3, "ru3", summary()), managed(4, "ru4", summary(unattended=True)),
                             managed(5, "ru5", summary(digest="eeeeeeeeeeeeeeee"))])
    world.relays.statuses = {3: [run_status("ok", installed=["openssl"])], 5: [run_status("ok")]}
    await world.mode("auto_security")
    await world.level("all")
    await world.tick()
    await world.settle()
    upgrades = [c for c in world.relays.calls if c.startswith("upgrade")]
    assert upgrades == ["upgrade 3 security None", "upgrade 5 security None"], "ru4 has unattended-upgrades"
    assert [(n.kind, n.relay_id, n.count) for n in world.notices] == [("installed", 3, 1), ("installed", 5, 0)]
    assert world.reports == [], "nobody's chat"
    await world.tick()
    await world.settle()
    assert len([c for c in world.relays.calls if c.startswith("upgrade")]) == 2, "once a day"


@pytest.mark.parametrize("change", ["window_closed", "mode_changed"])
async def test_the_automatic_chain_stops_when_its_window_closes(tmp_path: Path, change: str) -> None:
    """Each relay of an automatic chain starts only while the window is open and the mode is
    still «auto security»: one ends past its end — the next waits for the next window (it is
    not counted as done today); a chain an admin started is not bound to the window."""
    world = World(tmp_path, [managed(3, "ru3", summary()), managed(5, "ru5", summary())])
    await world.mode("auto_security")
    plain = world.relays.packages_status

    async def status(relay_id: int) -> dict[str, Any] | None:
        answer = await plain(relay_id)
        if relay_id == 3 and answer and answer["run"].get("state") == "ok":
            if change == "window_closed":
                world.clock[0] = OUT_OF_WINDOW
            else:
                await world.svc.set_mode(ADMIN, "manual")
        return answer

    world.relays.packages_status = status  # type: ignore[method-assign]
    world.relays.statuses = {3: [run_status("ok")], 5: [run_status("ok")]}
    await world.tick()
    await world.settle()
    assert [c for c in world.relays.calls if c.startswith("upgrade")] == ["upgrade 3 security None"]
    assert await world.tracked.all() == []
    done = json.loads(await world.meta.get_meta(META_AUTO) or "{}")
    assert "relay:3" in done and "relay:5" not in done, "ru5 is due again in the next window"

    # An admin's chain outside the window goes on to the end.
    world.clock[0] = OUT_OF_WINDOW
    world.relays.calls.clear()
    await world.svc.start_relays(ADMIN, [3, 5], "security")
    await world.settle()
    assert [c for c in world.relays.calls if c.startswith("upgrade")] == [f"upgrade 3 security {ADMIN}",
                                                                          f"upgrade 5 security {ADMIN}"]


# ── a relay chain ────────────────────────────────────────────────────────────
async def test_a_refused_relay_is_reported_and_the_next_goes_on(tmp_path: Path) -> None:
    world = World(tmp_path, [managed(3, "ru3", summary()), managed(5, "ru5", summary())])
    world.relays.upgrade[3] = RelayPackagesRefused("this relay does not resolve github.com", refused="dns", relay="ru3")
    world.relays.statuses[5] = [run_status("starting", unit="activating"), run_status("running", step="upgrade"),
                                run_status("ok", installed=["openssl", "libssl3"])]
    await world.svc.start_relays(ADMIN, [3, 5], "security", chat_id=10, message_id=20)
    await world.settle()
    kinds = [(r.kind, r.relay) for r in world.reports]
    refused = world.reports[1]
    assert kinds[:2] == [("progress", "ru3"), ("refused", "ru3")] and refused.reason == "dns" and refused.remaining == 1
    assert ("progress", "ru5") in kinds and kinds[-1] == ("done", "ru5")
    assert world.reports[-1].run["installed"] == ["openssl", "libssl3"] and world.reports[-1].chat_id == 10
    done = [r for r in world.audit.rows if r["action"] == "relay_packages_done"]
    assert len(done) == 1 and done[0]["details"] == {"name": "ru5", "scope": "security", "state": "ok", "reason": "",
                                                     "installed": 2}
    assert await world.tracked.all() == []


async def test_a_lost_start_answer_is_followed_not_reported_refused(tmp_path: Path) -> None:
    """The ssh session of ``pkg-upgrade`` died (RelayDeployDetached): the run may go on on
    the relay, so the chain follows ``pkg-status`` from the bot's start time — done here —
    and only a run that never shows up is «lost» (unconfirmed), never «refused»."""
    world = World(tmp_path, [managed(3, "ru3", summary()), managed(5, "ru5", summary())])
    dropped = RelaySshError("ssh-соединение оборвалось", key="relay_ssh_dropped")
    world.relays.upgrade[3] = RelayDeployDetached(command="pkg-upgrade scope=security", started_at=STARTED,
                                                  cause=dropped)
    world.relays.upgrade[5] = RelayDeployDetached(command="pkg-upgrade scope=security", started_at=STARTED,
                                                  cause=dropped)
    world.relays.statuses[3] = [run_status("running", step="upgrade"), run_status("ok", installed=["openssl"])]
    world.relays.statuses[5] = [run_status("ok", started_at=STARTED - 86400, unit="inactive")]  # an old run only
    await world.svc.start_relays(ADMIN, [3, 5], "security")
    await world.settle()
    final = [(r.kind, r.relay) for r in world.reports if r.kind != "progress"]
    assert final == [("done", "ru3"), ("lost", "ru5")]
    assert world.reports[-1].outcome == "unconfirmed"
    assert await world.tracked.all() == []


@pytest.mark.parametrize("restarted", [False, True], ids=["same_process", "after_a_restart"])
async def test_the_previous_runs_verdict_is_not_the_new_runs(tmp_path: Path, restarted: bool) -> None:
    """Two minutes after a finished run the next start's answer is lost: until the relay writes
    the new run.json its pkg-status still tells the old run — within the clocks' allowance, but
    not this run (its started_at was read before the start)."""
    world = World(tmp_path, [managed(3, "ru3", summary())])
    old = run_status("ok", started_at=int(IN_WINDOW) - 120, unit="inactive", installed=["old"])
    new = int(IN_WINDOW) + 5
    world.relays.before[3] = old
    world.relays.upgrade[3] = RelayDeployDetached(
        command="pkg-upgrade scope=security", started_at=int(IN_WINDOW),
        cause=RelaySshError("ssh-соединение оборвалось", key="relay_ssh_dropped"))
    world.relays.statuses[3] = [old, old, run_status("running", started_at=new),
                                run_status("ok", started_at=new, installed=["openssl"])]
    if restarted:
        await world.tracked.put(TrackedOp(
            kind=TRACK_KIND, target="3", started_at=int(IN_WINDOW), initiator=ADMIN,
            data={"scope": "security", "queue": [], "name": "ru3", "actor": ADMIN, "starting": True,
                  "before": old["run"]["started_at"]}))
        await world.svc._resume((await world.tracked.all())[0])
    else:
        await world.svc.start_relays(ADMIN, [3], "security")
    await world.settle()
    final = [r for r in world.reports if r.kind != "progress"]
    assert [(r.kind, r.run.get("installed")) for r in final] == [("done", ["openssl"])]


async def test_an_answered_start_is_followed_by_the_relays_own_time(tmp_path: Path) -> None:
    """The relay said when its run began: nothing older is that run, whatever the clocks."""
    world = World(tmp_path, [managed(3, "ru3", summary())])
    world.relays.before[3] = RelaySshError("ssh", key="relay_ssh_dropped")  # not read: no matter
    world.relays.statuses[3] = [run_status("ok", started_at=STARTED - 60, installed=["old"]),
                                run_status("ok", installed=["openssl"])]
    await world.svc.start_relays(ADMIN, [3], "security")
    await world.settle()
    assert [(r.kind, r.run.get("installed")) for r in world.reports if r.kind != "progress"] == [("done", ["openssl"])]


async def test_a_second_chain_is_refused_while_one_runs(tmp_path: Path) -> None:
    world = World(tmp_path, [managed(3, "ru3", summary())])
    await world.tracked.put(TrackedOp(kind=TRACK_KIND, target="3", started_at=int(world.clock[0]), initiator=ADMIN))
    with pytest.raises(InvalidOperation) as caught:
        await world.svc.start_relays(ADMIN, [3], "all")
    assert caught.value.key == "packages_relay_busy"
    with pytest.raises(InvalidOperation):
        await world.svc.start_relays(ADMIN, [3], "dist-upgrade")


async def test_two_chains_never_start_together(tmp_path: Path) -> None:
    """Two admins press at once: the second is refused although the first relay has not
    answered yet (its operation is watched from before the start)."""
    world = World(tmp_path, [managed(3, "ru3", summary()), managed(5, "ru5", summary())])
    world.relays.statuses = {3: [run_status("ok")], 5: [run_status("ok")]}
    gate = asyncio.Event()
    plain = world.relays.packages_upgrade

    async def slow(actor: int | None, relay_id: int, scope: str, **_: Any) -> dict[str, Any]:
        await gate.wait()
        return await plain(actor, relay_id, scope)

    world.relays.packages_upgrade = slow  # type: ignore[method-assign]
    first = asyncio.create_task(world.svc.start_relays(ADMIN, [3], "security"))
    second = asyncio.create_task(world.svc.start_relays(ADMIN, [5], "security"))
    done, _pending = await asyncio.wait({first, second}, timeout=1, return_when=asyncio.FIRST_COMPLETED)
    assert done == {second}
    refused = second.exception()
    assert isinstance(refused, InvalidOperation) and refused.key == "packages_relay_busy"
    await world.mode("auto_security")
    await world.tick()  # the window's own chain waits too
    assert [op.target for op in await world.tracked.all()] == ["3"], "a restart now would go on watching it"
    gate.set()
    await first
    await world.settle()
    assert [c for c in world.relays.calls if c.startswith("upgrade")] == [f"upgrade 3 security {ADMIN}"]


async def test_no_chain_starts_between_two_relays_of_another(tmp_path: Path) -> None:
    world = World(tmp_path, [managed(3, "ru3", summary()), managed(5, "ru5", summary()), managed(6, "ru6", summary())])
    world.relays.statuses = {3: [run_status("ok")], 5: [run_status("ok")], 6: [run_status("ok")]}
    refused: list[str] = []

    async def report(rep: RelayRunReport) -> None:
        if rep.kind == "done" and rep.relay_id == 3:
            with pytest.raises(InvalidOperation) as caught:
                await world.svc.start_relays(ADMIN, [6], "security")
            refused.append(caught.value.key or "")

    world.svc.report = report
    await world.svc.start_relays(ADMIN, [3, 5], "security")
    await world.settle()
    assert refused == ["packages_relay_busy"]
    assert [c.split()[1] for c in world.relays.calls if c.startswith("upgrade")] == ["3", "5"]
    await world.svc.start_relays(ADMIN, [6], "security")  # the chain is over: the next one starts
    await world.settle()


async def test_an_upgrade_past_the_limit_holds_the_queue_until_it_ends(tmp_path: Path) -> None:
    """The relay still reports «running» after FOLLOW_LIMIT: told once, watched on (also
    after a restart), no other chain, and the next relay starts only when it has ended."""
    world = World(tmp_path, [managed(3, "ru3", summary()), managed(5, "ru5", summary())])
    asked = int(FOLLOW_LIMIT / FOLLOW_INTERVAL) + 20
    world.relays.statuses = {3: [run_status("running", step="upgrade")] * asked + [run_status("ok")],
                             5: [run_status("ok")]}
    seen: list[tuple[str, int, bool]] = []

    async def report(rep: RelayRunReport) -> None:
        if rep.kind == "progress":
            return
        seen.append((rep.kind, rep.relay_id, rep.waiting))
        if rep.kind == "lost":
            assert [op.target for op in await world.tracked.all()] == ["3"]
            with pytest.raises(InvalidOperation):
                await world.svc.start_relays(ADMIN, [5], "security")
            assert "upgrade 5 security 1" not in world.relays.calls

    world.svc.report = report
    await world.svc.start_relays(ADMIN, [3, 5], "security")
    await world.settle()
    assert seen == [("lost", 3, True), ("done", 3, False), ("done", 5, False)]
    assert await world.tracked.all() == []


@pytest.mark.parametrize("how", ["answers_again", "removed", "a_day"])
async def test_an_unreachable_relay_holds_the_queue_until_its_state_is_known(tmp_path: Path, how: str) -> None:
    """Its start was sent and nothing is heard since: it may be upgrading — or down. The
    others wait until it answers, the admin removes its agent, or a day has passed."""
    world = World(tmp_path, [managed(3, "ru3", summary()), managed(5, "ru5", summary())])
    gone = RelaySshError("нет связи", key="relay_ssh_timeout")
    world.relays.statuses = {3: [gone], 5: [run_status("ok")]}
    timer = world.svc.timer
    waits = 0

    async def wait(event: asyncio.Event, timeout: float) -> bool:
        nonlocal waits
        if timeout == UNRESOLVED_INTERVAL:
            waits += 1
            world.clock[0] += timeout
            if waits == 3 and how == "answers_again":
                world.relays.statuses[3] = [run_status("ok", installed=["openssl"])]
            if waits == 3 and how == "removed":
                world.relays.relays = [r for r in world.relays.relays if r.id != 3]
        return await Timer.wait(timer, event, timeout)  # type: ignore[arg-type]

    timer.wait = wait  # type: ignore[method-assign]
    await world.svc.start_relays(ADMIN, [3, 5], "security")
    await world.settle()
    final = [(r.kind, r.relay, r.waiting, r.stopped) for r in world.reports if r.kind != "progress"]
    upgraded = [c.split()[1] for c in world.relays.calls if c.startswith("upgrade")]
    assert final[0] == ("lost", "ru3", True, False) and waits >= 3
    if how == "answers_again":
        assert final[1:] == [("done", "ru3", False, False), ("done", "ru5", False, False)] and upgraded == ["3", "5"]
    elif how == "removed":
        assert final[1:] == [("done", "ru5", False, False)] and upgraded == ["3", "5"]
    else:
        assert final[1:] == [("lost", "ru3", False, True)] and world.reports[-1].remaining == 1
        assert upgraded == ["3"], "never started on a guess"
    assert await world.tracked.all() == []


async def test_an_unresolved_upgrade_is_watched_on_after_a_restart_without_a_second_alert(tmp_path: Path) -> None:
    world = World(tmp_path, [managed(3, "ru3", summary()), managed(5, "ru5", summary())])
    await world.tracked.put(TrackedOp(
        kind=TRACK_KIND, target="3", started_at=STARTED, initiator=ADMIN,
        data={"scope": "all", "queue": [5], "name": "ru3", "actor": ADMIN, "unresolved": True}))
    world.relays.statuses = {3: [run_status("running"), run_status("ok")], 5: [run_status("ok")]}
    assert await world.tracked.resume_on_startup() == 1
    await world.settle()
    assert [(r.kind, r.relay_id) for r in world.reports if r.kind != "progress"] == [("done", 3), ("done", 5)]


async def test_a_unit_gone_without_a_verdict_is_a_failure(tmp_path: Path) -> None:
    world = World(tmp_path, [managed(3, "ru3", summary())])
    world.relays.statuses[3] = [run_status("running"), run_status("running", unit="failed")]
    await world.svc.start_relays(ADMIN, [3], "all")
    await world.settle()
    last = world.reports[-1]
    assert last.kind == "done" and last.run["state"] == "failed" and last.run["reason"] == "unit"


async def test_a_run_never_confirmed_is_lost(tmp_path: Path) -> None:
    world = World(tmp_path, [managed(3, "ru3", summary())])
    world.relays.statuses[3] = [run_status("ok", started_at=STARTED - 3600)]  # a previous run's verdict
    await world.svc.start_relays(ADMIN, [3], "all")
    await world.settle()
    assert world.reports[-1].kind == "lost" and world.reports[-1].outcome
    assert not [r for r in world.audit.rows if r["action"] == "relay_packages_done"]


async def test_the_bot_restarting_resumes_the_watch(tmp_path: Path) -> None:
    world = World(tmp_path, [managed(3, "ru3", summary())])
    await world.tracked.put(TrackedOp(kind=TRACK_KIND, target="3", started_at=STARTED, initiator=ADMIN, chat_id=10,
                                      message_id=20, data={"scope": "all", "queue": [5], "name": "ru3", "actor": ADMIN}))
    world.relays.statuses[3] = [run_status("ok")]
    world.relays.statuses[5] = [run_status("ok", started_at=STARTED + 100)]
    world.relays.upgrade[5] = STARTED + 100
    assert await world.tracked.resume_on_startup() == 1
    await world.settle()
    done = [(r.relay_id, r.message_id) for r in world.reports if r.kind == "done"]
    assert done == [(3, 20), (5, 20)], "the queue goes on after the restart"
    assert world.relays.calls[0] == "status 3", "resumed: asked at once"


def test_judge_run() -> None:
    assert judge_run({"run": {}, "unit": "inactive"}, 100) == STALE
    assert judge_run(run_status("ok", started_at=10), 1000) == STALE
    assert judge_run(run_status("ok", started_at=1000), 1000) == FINISHED
    assert judge_run(run_status("ok", started_at=1000), 1120) == FINISHED, "the relay's clock may be behind"
    assert judge_run(run_status("ok", started_at=1000), 1120, before=1000) == STALE, "the run before this one"
    assert judge_run(run_status("ok", started_at=1000), 1120, skew=0) == STALE
    assert judge_run(run_status("failed", started_at=1000), 1000) == FINISHED
    assert judge_run(run_status("running", started_at=1000), 1000) == RUNNING
    assert judge_run(run_status("running", started_at=1000, unit="inactive"), 1000) == FINISHED
    assert judge_run(run_status("running", started_at=1000, unit="failed"), 1000) == FINISHED
    for unit in ("unknown", "", "Failed to connect to bus", "deactivating"):
        assert judge_run(run_status("running", started_at=1000, unit=unit), 1000) == RUNNING, "systemd did not say it ended"
    alive = {**run_status("running", started_at=1000, unit="inactive"), "alive": True}
    assert judge_run(alive, 1000) == RUNNING, "its process lives, whatever systemd says"
    assert judge_run(run_status("starting", started_at=1000, unit="inactive"), 1000) == STALE
    assert judge_run(run_status("starting", started_at=1000, unit="activating"), 1000) == RUNNING


# ── the main server's run ────────────────────────────────────────────────────
async def test_start_main_goes_through_the_wizard(world: World) -> None:
    await world.svc.start_main(ADMIN, "all", chat_id=5, message_id=6)
    assert world.wizard.starts == [(ADMIN, "packages", {"scope": "all", "risk": "-"}, "manual", False)]
    with pytest.raises(InvalidOperation):
        await world.svc.start_main(ADMIN, "dist-upgrade")
    with pytest.raises(ServiceError):
        await world.svc.start_main(2, "all")


async def test_the_line_under_a_run_says_a_reboot_is_required(world: World) -> None:
    hook = world.wizard.after["packages"]
    run: Any = SimpleNamespace(params={}, origin="manual", phase="execute")
    assert await hook(run) is None
    world.flag.write_text("", encoding="utf-8")
    world.pkgs.write_text("libc6\n", encoding="utf-8")
    line = await hook(run)
    assert line is not None and "glibc" in line


async def test_the_hooks_are_registered(world: World) -> None:
    assert world.wizard.schedulers == [world.svc.maybe_auto_main]
    assert world.wizard.ticks == [world.svc.tick]
    assert FOLLOW_INTERVAL > 0
