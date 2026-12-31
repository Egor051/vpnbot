"""Xray, AWG and SOCKS5 come back by themselves (services/backend_recovery.py), the message about a
fault and its buttons (bot/backend_health_views.py, bot/handlers/backend_buttons.py). The clocks are
the tests' own: nothing here waits."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from bot import backend_health_views as views
from bot.app import _startup_reconcile_keys
from bot.handlers import backend_buttons
from bot.handlers.common import service_error_text
from i18n import t, use_locale
from models.dto import ShellResult
from models.enums import ProxyAccessType, VpnKeyStatus, VpnKeyType
from services.backend_health import (
    AWG_PEER_WITHOUT_KEY,
    CREATE_NOT_UNDONE,
    STARTUP_FAILED,
    UNKNOWN_AWG_PEER,
    UNKNOWN_AWG_RUNTIME_PEER,
    UNKNOWN_XRAY_CLIENT,
    BackendHealth,
    BackendType,
    entry_tag,
    unknown_entry,
)
from services.backend_recovery import META_KEY, BackendRecovery, Incident, RecoveryTarget
from services.errors import InvalidOperation, NotFound
from services.relay_health import AdminsUnreachable
from test_backend_drift_reconciliation import (
    _Audit,
    _awg_adapter,
    _awg_key,
    _awg_service,
    _AwgShell,
    _manual_awg_peer,
    _repo,
    _write_awg_config,
    _write_xray_config,
    _xray_adapter,
    _xray_key,
    _xray_service,
)

XRAY, AWG, SOCKS5 = VpnKeyType.XRAY, VpnKeyType.AWG, ProxyAccessType.SOCKS5
START = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)
ADMIN = 1


class Store:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    async def get_meta(self, key: str) -> str | None:
        return self.data.get(key)

    async def set_meta(self, key: str, value: str) -> None:
        self.data[key] = value


class Systemd:
    """Units by name; ``start`` revives those in *heals*."""

    def __init__(self) -> None:
        self.state: dict[str, str] = {}
        self.heals: set[str] = set()
        self.calls: list[str] = []

    async def is_active(self, unit: str) -> ShellResult:
        state = self.state.get(unit, "active")
        return ShellResult(("systemctl",), 0 if state == "active" else 3, state, "")

    async def reset_failed(self, unit: str) -> ShellResult:
        self.calls.append(f"reset-failed {unit}")
        return ShellResult(("systemctl",), 0, "", "")

    async def start(self, unit: str) -> ShellResult:
        self.calls.append(f"start {unit}")
        if unit in self.heals:
            self.state[unit] = "active"
        return ShellResult(("systemctl",), 0 if unit in self.heals else 1, "", "")


class Notifier:
    def __init__(self) -> None:
        self.said: list[tuple[Any, ...]] = []
        self.unreachable = False

    async def failed(self, backend: BackendType, mark: Any, unit: str, state: str, at: datetime) -> None:
        if self.unreachable:
            raise AdminsUnreachable("nobody")
        self.said.append(("failed", backend, mark.unknown.name if mark.unknown else mark.reason, state, at))

    async def recovered(self, backend: BackendType, incident: Incident, seconds: int, unit: str) -> None:
        if self.unreachable:
            raise AdminsUnreachable("nobody")
        self.said.append(("recovered", backend, seconds, incident.attempts, incident.starts, tuple(incident.removed)))

    @property
    def kinds(self) -> list[str]:
        return [item[0] for item in self.said]


class Lab:
    """The service over a fake host. ``answers[backend]``: what its reconcile returns, or does."""

    def __init__(self, tmp_path: Path, *, store: Store | None = None, can_start: bool = True) -> None:
        self.seconds = 0.0
        self.health = BackendHealth()
        self.systemd = Systemd()
        self.store = store or Store()
        self.notifier = Notifier()
        self.off: set[str] = set()
        self.at_work = False
        self.runs: list[str] = []
        self.answers: dict[BackendType, Any] = {}
        self.interfaces = tmp_path / "net"
        self.interfaces.mkdir(exist_ok=True)

        def reconcile(backend: BackendType) -> Any:
            async def run() -> dict[str, int]:
                self.runs.append(backend.value)
                answer = self.answers.get(backend, {"checked": 1, "recovered": 0, "failed": 0})
                return answer() if callable(answer) else answer
            return run

        async def module_on(name: str) -> bool:
            return name not in self.off

        async def busy() -> bool:
            return self.at_work

        self.service = BackendRecovery(
            health=self.health,
            targets={
                XRAY: RecoveryTarget("xray", "xray", reconcile(XRAY)),
                AWG: RecoveryTarget("awg", "awg-quick@awg0", reconcile(AWG), interface="awg0"),
                SOCKS5: RecoveryTarget("socks5", "danted", reconcile(SOCKS5)),
            },
            systemd=self.systemd, store=self.store, module_on=module_on, busy=busy, can_start=can_start,
            notifier=self.notifier, clock=lambda: self.seconds, now=self.now, interfaces=self.interfaces,
        )

    def now(self) -> datetime:
        return START + timedelta(seconds=self.seconds)

    async def after(self, seconds: float) -> None:
        self.seconds += seconds
        await self.service.tick()

    def fail(self, backend: BackendType = XRAY, reason: str = STARTUP_FAILED, **kwargs: Any) -> None:
        self.health.mark_degraded(backend, reason, **kwargs)


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    return Lab(tmp_path)


# ── the mark ──────────────────────────────────────────────────────────────────


def test_a_mark_is_cleared_only_by_its_own_generation() -> None:
    health = BackendHealth()
    health.mark_degraded(XRAY, STARTUP_FAILED)
    first = health.mark_of(XRAY)
    health.mark_degraded(XRAY, STARTUP_FAILED)
    second = health.mark_of(XRAY)
    assert first is not None and second is not None
    assert second.generation > first.generation and second.since == first.since, "one fault, whatever is marked again"
    assert not health.clear(XRAY, first.generation) and health.mark_of(XRAY) is second
    assert health.clear(XRAY, second.generation) and health.mark_of(XRAY) is None
    health.require_mutation_allowed(XRAY)


@pytest.mark.parametrize("language", ["ru", "en"])
def test_a_refusal_says_when_the_bot_tries_again(language: str) -> None:
    health = BackendHealth()
    health.mark_degraded(XRAY, STARTUP_FAILED)
    health.mark_degraded(AWG, UNKNOWN_AWG_PEER, unknown=unknown_entry("10.0.0.9", "key"))
    health.mark_degraded(ProxyAccessType.MTPROTO, CREATE_NOT_UNDONE)

    def refusal(backend: BackendType) -> tuple[str | None, str]:
        with pytest.raises(InvalidOperation) as caught:
            health.require_mutation_allowed(backend)
        with use_locale(language):
            return caught.value.key, service_error_text(caught.value)

    assert refusal(XRAY)[0] == "backend_degraded_blocked_soon"
    health.plan_attempt(XRAY, START)
    key, text = refusal(XRAY)
    assert key == "backend_degraded_blocked" and "13:00" in text
    assert refusal(AWG)[0] == "backend_degraded_blocked_unknown"
    assert refusal(ProxyAccessType.MTPROTO)[0] == "backend_degraded_blocked_start"
    health.mark_healthy(XRAY)
    health.mark_degraded(XRAY, STARTUP_FAILED)
    assert refusal(XRAY)[0] == "backend_degraded_blocked_soon", "the time of the last fault is not told"


async def test_the_start_keeps_the_reason_the_reconcile_gave() -> None:
    health = BackendHealth()

    async def finds_a_stranger() -> dict[str, int]:
        health.mark_degraded(XRAY, UNKNOWN_XRAY_CLIENT, unknown=unknown_entry("bob", "u"))
        return {"checked": 1, "failed": 1}

    async def fails() -> dict[str, int]:
        return {"checked": 1, "failed": 1}

    await _startup_reconcile_keys(SimpleNamespace(  # type: ignore[arg-type]
        xray=SimpleNamespace(startup_reconcile=finds_a_stranger), awg=SimpleNamespace(startup_reconcile=fails),
        backend_health=health, audit=_Audit(),
    ))
    xray, awg = health.mark_of(XRAY), health.mark_of(AWG)
    assert xray is not None and xray.unknown is not None and xray.unknown.name == "bob"
    assert awg is not None and awg.reason == STARTUP_FAILED


# ── the attempts ──────────────────────────────────────────────────────────────


async def test_a_failed_start_is_reconciled_again_and_told_once_each_way(lab: Lab) -> None:
    lab.fail()
    await lab.after(0)
    assert lab.runs == [] and lab.notifier.said == [("failed", XRAY, STARTUP_FAILED, "running", START + timedelta(seconds=60))]
    await lab.after(59)
    assert lab.runs == []
    await lab.after(1)
    assert lab.runs == ["xray"] and lab.health.mark_of(XRAY) is None
    assert lab.notifier.kinds == ["failed", "recovered"]
    assert lab.notifier.said[1][3:] == (1, 0, ())
    for _ in range(3):
        await lab.after(3600)
    assert lab.runs == ["xray"] and len(lab.notifier.said) == 2 and lab.systemd.calls == []


async def test_what_a_backend_was_not_told_is_done_once_it_is_back(lab: Lab) -> None:
    """The people stopped or returned while it was down (services/access_state.py, settle_due)."""
    marks: list[object] = []

    async def settle() -> None:
        marks.append(lab.health.mark_of(XRAY))
        raise RuntimeError("the database is locked")

    lab.service.after_ok = settle
    lab.answers[XRAY] = {"checked": 1, "recovered": 0, "failed": 1}
    lab.fail()
    await lab.after(0)
    await lab.after(60)
    assert lab.runs == ["xray"] and marks == []
    lab.answers[XRAY] = {"checked": 1, "recovered": 1, "failed": 0}
    await lab.after(3600)
    assert marks == [None], "after the mark is gone: a marked backend takes no change"
    assert lab.health.mark_of(XRAY) is None and lab.notifier.kinds == ["failed", "recovered"], "its failure is not the backend's"


async def test_the_pauses_are_1_2_5_10_then_30_minutes_and_nothing_is_repeated(lab: Lab) -> None:
    lab.answers[XRAY] = {"checked": 1, "failed": 1}
    lab.fail()
    await lab.after(0)
    when_run = []
    for _ in range(4 * 90):
        before = len(lab.runs)
        await lab.after(15)
        if len(lab.runs) > before:
            when_run.append(int(lab.seconds) // 60)
    assert when_run == [1, 3, 8, 18, 48, 78]
    assert lab.notifier.kinds == ["failed"]
    planned = next(s.next_attempt for s in lab.health.snapshot() if s.backend_type == XRAY)
    assert planned == START + timedelta(minutes=108)


async def test_a_crashed_reconcile_counts_as_a_failed_attempt(lab: Lab) -> None:
    def crash() -> dict[str, int]:
        raise RuntimeError("config is gone")

    lab.answers[XRAY] = crash
    lab.fail()
    await lab.after(0)
    await lab.after(60)
    assert lab.health.mark_of(XRAY) is not None
    lab.answers.clear()
    await lab.after(120)
    assert lab.health.mark_of(XRAY) is None and lab.notifier.said[-1][3] == 2


async def test_an_error_that_comes_during_the_check_is_not_wiped_by_its_success(lab: Lab) -> None:
    def passes_while_an_issue_fails() -> dict[str, int]:
        lab.fail(XRAY, CREATE_NOT_UNDONE)
        return {"checked": 1, "failed": 0}

    lab.answers[XRAY] = passes_while_an_issue_fails
    lab.fail(XRAY, CREATE_NOT_UNDONE)
    await lab.after(0)
    await lab.after(60)
    mark = lab.health.mark_of(XRAY)
    assert mark is not None and mark.reason == CREATE_NOT_UNDONE, "the same reason, another error"
    assert lab.notifier.kinds == ["failed"]
    lab.answers.clear()
    await lab.after(120)
    assert lab.health.mark_of(XRAY) is None


async def test_the_check_waits_for_the_key_that_is_being_issued(tmp_path: Path) -> None:
    db, repo = await _repo(tmp_path)
    try:
        config = tmp_path / "xray.json"
        _write_xray_config(config)
        lab = Lab(tmp_path)
        xray = _xray_service(tmp_path, repo, _xray_adapter(config), _Audit(), lab.health)
        lab.service._targets = {XRAY: RecoveryTarget("xray", "xray", xray.startup_reconcile)}
        lab.fail()
        async with xray._lock:  # held by create, revoke and delete for their whole run
            check = asyncio.create_task(lab.service.check_now())
            for _ in range(50):
                await asyncio.sleep(0)
            assert not check.done() and lab.health.mark_of(XRAY) is not None
        assert await check == {XRAY: "ok"} and lab.health.mark_of(XRAY) is None
    finally:
        await db.close()


async def test_a_removed_protocol_and_a_module_that_is_off_are_left_alone(lab: Lab) -> None:
    for backend in (XRAY, AWG, SOCKS5):
        lab.fail(backend)
    lab.health.mark_uninstalled(XRAY)
    lab.off.add("awg")
    lab.systemd.state = {"xray": "inactive", "awg-quick@awg0": "inactive"}
    await lab.after(0)
    await lab.after(60)
    assert lab.runs == ["socks5"] and lab.systemd.calls == []
    assert {item[1] for item in lab.notifier.said} == {SOCKS5}
    assert await lab.service.check_now() == {XRAY: "off", AWG: "off", SOCKS5: "ok"}


async def test_a_module_switched_off_during_a_fault_ends_it_without_a_message(lab: Lab) -> None:
    lab.fail(AWG)
    await lab.after(0)
    lab.off.add("awg")
    await lab.after(60)
    assert lab.notifier.kinds == ["failed"] and json.loads(lab.store.data[META_KEY]) == {}


async def test_a_protocol_that_was_never_installed_is_not_a_fault(lab: Lab, tmp_path: Path) -> None:
    target = lab.service.targets[XRAY]
    lab.service._targets = {XRAY: dataclasses.replace(target, config=tmp_path / "config.json")}
    lab.systemd.state["xray"] = "inactive"
    assert await lab.service.check_now() == {XRAY: "off"}
    assert lab.health.mark_of(XRAY) is None and lab.systemd.calls == [] and lab.runs == []
    lab.fail()  # keys without a config: that is one
    assert await lab.service.check_now() == {XRAY: "failed"} and lab.systemd.calls != []


async def test_nothing_is_tried_or_told_while_the_wizard_or_a_removal_is_at_work(lab: Lab) -> None:
    lab.at_work = True
    lab.fail()
    await lab.after(0)
    await lab.after(600)
    assert lab.runs == [] and lab.notifier.said == []
    assert set((await lab.service.check_now()).values()) == {"busy"}
    lab.at_work = False
    await lab.after(15)
    assert lab.runs == ["xray"] and lab.notifier.kinds == ["failed", "recovered"]


# ── the unit ──────────────────────────────────────────────────────────────────


async def test_a_unit_that_is_down_is_started_and_the_owner_hears_it(lab: Lab) -> None:
    lab.systemd.state["xray"] = "failed"
    lab.systemd.heals.add("xray")
    lab.fail()
    await lab.after(0)
    assert lab.notifier.said[0][3] == "down"
    await lab.after(60)
    assert lab.systemd.calls == ["reset-failed xray", "start xray"] and lab.runs == ["xray"]
    assert lab.notifier.said[-1][3:5] == (1, 1)


async def test_a_unit_that_does_not_come_up_is_started_three_times_an_hour_at_most(lab: Lab) -> None:
    lab.systemd.state["danted"] = "failed"
    lab.fail(SOCKS5)
    await lab.after(0)
    for _ in range(4 * 59):
        await lab.after(15)
    assert lab.systemd.calls.count("start danted") == 3
    for _ in range(4 * 120):
        await lab.after(15)
    starts = lab.systemd.calls.count("start danted")
    assert 3 < starts <= 9
    assert lab.runs == [], "nothing to reconcile with while the service is down"
    assert lab.health.mark_of(SOCKS5) is not None and lab.notifier.kinds == ["failed"]


@pytest.mark.parametrize("state", ["active", "reloading", "activating", ""], ids=["active", "reloading", "activating", "no_answer"])
async def test_a_unit_that_is_not_down_is_never_touched(lab: Lab, state: str) -> None:
    lab.systemd.state["xray"] = state
    lab.fail()
    await lab.after(0)
    await lab.after(60)
    assert lab.systemd.calls == []
    assert lab.runs == ([] if state == "activating" else ["xray"])


async def test_an_awg_interface_that_exists_is_a_running_unit(lab: Lab) -> None:
    (lab.interfaces / "awg0").mkdir()
    lab.systemd.state["awg-quick@awg0"] = "inactive"
    lab.fail(AWG)
    await lab.after(0)
    await lab.after(60)
    assert lab.systemd.calls == [] and lab.runs == ["awg"]


async def test_the_helper_model_cannot_start_a_unit(tmp_path: Path) -> None:
    lab = Lab(tmp_path, can_start=False)
    lab.systemd.state["xray"] = "failed"
    lab.fail()
    await lab.after(0)
    await lab.after(60)
    assert lab.systemd.calls == [] and lab.runs == []
    lab.systemd.state["xray"] = "active"
    await lab.after(120)
    assert lab.health.mark_of(XRAY) is None


# ── over a restart of the bot ─────────────────────────────────────────────────


async def test_a_restart_repeats_nothing_and_keeps_the_time(lab: Lab, tmp_path: Path) -> None:
    lab.answers[XRAY] = {"checked": 1, "failed": 1}
    lab.fail()
    await lab.after(0)
    await lab.after(60)
    since = lab.health.mark_of(XRAY).since  # type: ignore[union-attr]

    again = Lab(tmp_path, store=lab.store)
    again.seconds = 600
    again.fail()  # the start failed as well
    await again.after(0)
    assert again.notifier.said == []
    await again.after(60)
    kind, _, seconds, attempts, *_ = again.notifier.said[0]
    assert (kind, attempts) == ("recovered", 2)
    assert seconds == max(0, int((again.now() - since).total_seconds())) and json.loads(again.store.data[META_KEY]) == {}


async def test_a_fault_that_a_restart_ended_is_told_as_over(lab: Lab, tmp_path: Path) -> None:
    lab.fail()
    await lab.after(0)
    again = Lab(tmp_path, store=lab.store)
    await again.after(0)
    await again.after(15)
    assert again.notifier.kinds == ["recovered"] and again.runs == []


@pytest.mark.parametrize("stored", ["{", "[]", '{"xray": 5}', '{"xray": {"since": "?"}}'], ids=["cut", "list", "number", "date"])
async def test_a_damaged_record_is_a_new_beginning(lab: Lab, stored: str) -> None:
    lab.store.data[META_KEY] = stored
    lab.fail()
    await lab.after(0)
    await lab.after(60)
    assert lab.notifier.kinds == ["failed", "recovered"]


async def test_what_nobody_got_is_told_later(lab: Lab) -> None:
    lab.notifier.unreachable = True
    lab.answers[XRAY] = {"checked": 1, "failed": 1}
    lab.fail()
    await lab.after(0)
    lab.notifier.unreachable = False
    await lab.after(15)
    assert lab.notifier.said == [], "not every fifteen seconds"
    await lab.after(300)
    assert lab.notifier.kinds == ["failed"]


async def test_a_fault_nobody_heard_of_ends_in_silence(lab: Lab) -> None:
    lab.notifier.unreachable = True
    lab.fail()
    await lab.after(0)
    await lab.after(60)
    lab.notifier.unreachable = False
    await lab.after(600)
    assert lab.health.mark_of(XRAY) is None and lab.notifier.said == []


# ── a client no key owns ──────────────────────────────────────────────────────


async def test_an_unknown_client_is_told_even_after_the_fault_was_but_not_twice(lab: Lab) -> None:
    def stranger() -> dict[str, int]:
        lab.fail(XRAY, UNKNOWN_XRAY_CLIENT, unknown=unknown_entry("bob", "u1"))
        return {"checked": 1, "failed": 1}

    lab.fail()
    await lab.after(0)
    lab.answers[XRAY] = stranger
    for pause in (60, 120, 300, 600):
        await lab.after(pause)
    assert [item[2] for item in lab.notifier.said] == [STARTUP_FAILED, "bob"]


async def test_the_xray_client_is_removed_through_the_adapter(tmp_path: Path) -> None:
    db, repo = await _repo(tmp_path)
    try:
        key = await _xray_key(repo, VpnKeyStatus.ACTIVE)
        config = tmp_path / "xray.json"
        stranger = "00000000-0000-4000-8000-000000000222"
        _write_xray_config(config, clients=[
            {"id": key.uuid, "email": key.email_label, "flow": "xtls-rprx-vision"}, {"id": stranger, "email": "bob@home"},
        ], short_ids=["abcd"])
        lab, audit = Lab(tmp_path), _Audit()
        xray = _xray_service(tmp_path, repo, _xray_adapter(config), audit, lab.health)
        lab.service._targets = {XRAY: RecoveryTarget("xray", "xray", xray.startup_reconcile)}
        assert (await xray.startup_reconcile())["failed"] == 1
        mark = lab.health.mark_of(XRAY)
        assert mark is not None and mark.unknown is not None and (mark.unknown.name, mark.unknown.tag) == ("bob@home", entry_tag(stranger))
        await lab.after(0)

        with pytest.raises(InvalidOperation) as owned:
            await xray.remove_unknown_client(ADMIN, entry_tag(str(key.uuid)))
        assert owned.value.key == "err_backend_unknown_owned"
        assert await xray.remove_unknown_client(ADMIN, mark.unknown.tag) == "bob@home"
        assert [client["id"] for client in _xray_adapter(config).list_clients()] == [key.uuid]
        assert audit.actions.count("xray_unknown_client_removed") == 1 and stranger not in str(audit.items)
        assert await lab.service.entry_removed(XRAY, "bob@home") == "ok"
        assert lab.notifier.said[-1][0] == "recovered" and lab.notifier.said[-1][-1] == ("bob@home",)
        for gone in (mark.unknown.tag, ""):
            with pytest.raises(NotFound):
                await xray.remove_unknown_client(ADMIN, gone)
    finally:
        await db.close()


async def test_the_awg_peer_is_removed_from_the_config_and_the_interface(tmp_path: Path) -> None:
    db, repo = await _repo(tmp_path)
    try:
        key = await _awg_key(repo, VpnKeyStatus.ACTIVE)
        config = tmp_path / "awg.conf"
        orphan_block = "\n# vpn-bot peer start key_id=999 owner=100 label=awg_Zz9kQ\n[Peer]\nAllowedIPs = 10.0.0.7/32\n# vpn-bot peer end key_id=999\n"
        _write_awg_config(config, _manual_awg_peer("public-manual", "10.0.0.9") + orphan_block)
        shell, health, audit = _AwgShell({"public-manual": "10.0.0.9/32"}), BackendHealth(), _Audit()
        awg = _awg_service(tmp_path, repo, _awg_adapter(config, shell), audit, health)
        said = []
        for _ in range(3):
            await awg.startup_reconcile()
            mark = health.mark_of(AWG)
            if mark is None or mark.unknown is None:
                break
            said.append((mark.reason, mark.unknown.name))
            await awg.remove_unknown_peer(ADMIN, mark.unknown.tag)
            health.mark_healthy(AWG)
        assert sorted(said) == sorted([(UNKNOWN_AWG_PEER, "10.0.0.9"), (AWG_PEER_WITHOUT_KEY, "awg_Zz9kQ")])
        text = config.read_text(encoding="utf-8")
        assert "public-manual" not in text and "key_id=999" not in text and "public-manual" not in shell.runtime
        assert "public-manual" not in str(audit.items) and audit.actions.count("awg_unknown_peer_removed") == 2
        with pytest.raises(NotFound):
            await awg.remove_unknown_peer(ADMIN, entry_tag("public-manual"))
        # One that only the running interface has: found, named by its address, and taken out of there.
        shell.runtime["public-ghost"] = "10.0.0.11/32"
        for _ in range(3):  # the background repeats the check; the audit does not
            assert (await awg.startup_reconcile())["failed"] == 1
        ghost = health.mark_of(AWG)
        assert ghost is not None and ghost.reason == UNKNOWN_AWG_RUNTIME_PEER and ghost.unknown == unknown_entry("10.0.0.11", "public-ghost")
        assert audit.actions.count("awg_startup_drift_degraded") == 3
        assert await awg.remove_unknown_peer(ADMIN, ghost.unknown.tag) == "10.0.0.11" and "public-ghost" not in shell.runtime
        assert key.public_key and key.public_key in text, "the bot's own key is where it was"
    finally:
        await db.close()


# ── what the owner reads and presses ──────────────────────────────────────────


@pytest.mark.parametrize("language", ["ru", "en"])
@pytest.mark.parametrize("state", ["running", "down", "starting", "unknown"])
def test_the_fault_message_answers_what_where_and_what_next(language: str, state: Any) -> None:
    health = BackendHealth()
    health.mark_degraded(XRAY, STARTUP_FAILED)
    mark = health.mark_of(XRAY)
    assert mark is not None
    with use_locale(language):
        text, markup = views.fault_message(XRAY, mark, "xray", state, START)
        assert "13:00" in text and "<code>xray</code>" in text
        assert [b.text for row in markup.inline_keyboard for b in row] == [t("btn_backend_check")]
        health.mark_degraded(XRAY, UNKNOWN_XRAY_CLIENT, unknown=unknown_entry("<b>bob</b>" * 20, "u1"))
        mark = health.mark_of(XRAY)
        assert mark is not None
        text, markup = views.fault_message(XRAY, mark, "xray", state, START)
        assert "&lt;b&gt;bob" in text and "<b>bob" not in text and len(text) < 1500
        remove, again = [b for row in markup.inline_keyboard for b in row]
        assert remove.callback_data == f"bh:rm:xray:{entry_tag('u1')}" and len(remove.text) < 80
        assert (again.text, again.callback_data) == (t("btn_backend_check_again"), "bh:check")


def test_the_recovery_message_says_how_long_and_what_was_done() -> None:
    with use_locale("ru"):
        text = views.recovered_text(XRAY, Incident(START, "fault", attempts=3, starts=1, removed=["bob"]), 3900, "xray")
        assert "1 ч 5 мин" in text and "запустил службу" in text and "bob" in text and "3" in text
        assert [views.lasted(s) for s in (30, 240, 90000, 2 * 86400 + 60)] == ["меньше минуты", "4 мин", "1 дн. 1 ч", "2 дн. 1 мин"]


class Msg:
    def __init__(self) -> None:
        self.message_id = 10
        self.chat = SimpleNamespace(id=ADMIN, type="private")
        self.edits: list[tuple[str, Any]] = []


class Press:
    def __init__(self, data: str) -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=ADMIN)
        self.message = Msg()
        self.alerts: list[str | None] = []

    async def answer(self, text: str | None = None, **_: Any) -> None:
        self.alerts.append(text)

    @property
    def last(self) -> tuple[str, list[str]]:
        text, markup = self.message.edits[-1]
        return text, [b.callback_data for row in markup.inline_keyboard for b in row]


@pytest.fixture
def panel(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> Any:
    async def yes(*_: Any, **__: Any) -> bool:
        return True

    async def edit(message: Any, text: str, reply_markup: Any = None, **_: Any) -> bool:
        message.edits.append((text, reply_markup))
        return True

    async def no_modules() -> list[Any]:
        return []

    async def superadmin(actor: int) -> None:
        return None

    async def healthy(**_: Any) -> Any:
        return SimpleNamespace(overall="ok", checks=())

    monkeypatch.setattr(backend_buttons, "ensure_private_callback", yes)
    monkeypatch.setattr(backend_buttons, "safe_edit_message_text", edit)
    monkeypatch.setattr(views, "run_bot_health", healthy)
    monkeypatch.setattr(views, "system_diagnostics_text", lambda result, disabled_modules: "DIAGNOSTICS")
    removed: list[tuple[int, str]] = []

    async def remove(actor: int, tag: str) -> str:
        if lab.answers.get("refuse"):  # type: ignore[call-overload]
            raise NotFound("gone", key="err_backend_unknown_gone")
        removed.append((actor, tag))
        lab.answers.pop(XRAY, None)
        return "bob"

    settings = SimpleNamespace(
        xray_service_name="xray", awg_interface="awg0", socks5_enabled=False, mtproto_enabled=False, hysteria2_enabled=False,
        privilege_helpers_enabled=False, xray_apply_mode="restart",
    )
    return SimpleNamespace(
        settings=settings, db=None, totp=None, backend_health=lab.health, backend_recovery=lab.service, removed=removed,
        users=SimpleNamespace(require_superadmin=superadmin), modules=SimpleNamespace(get_all=no_modules),
        xray=SimpleNamespace(remove_unknown_client=remove), awg=SimpleNamespace(),
    )


async def test_check_now_repeats_the_start_and_shows_the_diagnostics(lab: Lab, panel: Any) -> None:
    lab.fail()
    press = Press("bh:check")
    await backend_buttons.backend_check(press, panel)
    text, data = press.last
    assert lab.runs == ["xray", "awg", "socks5"] and lab.health.mark_of(XRAY) is None
    assert t("backend_check_ok", label="Xray") in text and "DIAGNOSTICS" in text
    assert data == ["bh:check", "admin:grp:mon"]

    lab.answers[AWG] = {"checked": 1, "failed": 1}
    await backend_buttons.backend_check(press, panel)
    assert t("backend_check_failed", label="AWG") in press.last[0]
    assert lab.health.mark_of(AWG) is not None, "found by the button, kept by the background"


async def test_the_unknown_client_goes_after_a_confirmation(lab: Lab, panel: Any) -> None:
    tag = entry_tag("u1")

    def stranger() -> dict[str, int]:
        lab.fail(XRAY, UNKNOWN_XRAY_CLIENT, unknown=unknown_entry("bob", "u1"))
        return {"checked": 1, "failed": 1}

    lab.answers[XRAY] = stranger
    stranger()
    press = Press(f"bh:rm:xray:{tag}")
    await backend_buttons.backend_unknown_remove(press, None, panel)
    text, data = press.last
    assert "bob" in text and data == [f"bh:rmok:xray:{tag}", "admin:diagnostics"] and panel.removed == []

    lab.answers["refuse"] = True  # type: ignore[index]
    refused = Press(f"bh:rmok:xray:{tag}")
    await backend_buttons.backend_unknown_remove(refused, None, panel)
    assert t("err_backend_unknown_gone") in refused.last[0] and f"bh:rm:xray:{tag}" in refused.last[1]
    lab.answers.pop("refuse")  # type: ignore[call-overload]

    done = Press(f"bh:rmok:xray:{tag}")
    await backend_buttons.backend_unknown_remove(done, None, panel)
    assert panel.removed == [(ADMIN, tag)] and lab.health.mark_of(XRAY) is None
    assert t("backend_unknown_done", name="<code>bob</code>") in done.last[0] and t("backend_check_ok", label="Xray") in done.last[0]

    late = Press(f"bh:rm:xray:{tag}")
    await backend_buttons.backend_unknown_remove(late, None, panel)
    assert late.message.edits == [] and late.alerts == [t("err_backend_unknown_gone")]


async def test_a_code_stands_before_the_removal(lab: Lab, panel: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    lab.fail(XRAY, UNKNOWN_XRAY_CLIENT, unknown=unknown_entry("bob", "u1"))
    asked: list[dict[str, Any]] = []

    async def gate(*_: Any, **kwargs: Any) -> bool:
        asked.append(kwargs)
        return False

    monkeypatch.setattr(backend_buttons, "require_totp_in_place", gate)
    await backend_buttons.backend_unknown_remove(Press(f"bh:rmok:xray:{entry_tag('u1')}"), None, panel)
    assert panel.removed == [] and asked[0]["action"] == "backend_unknown_remove"
    assert t("backend_unknown_confirm_code") in asked[0]["screen"]
    resume = SimpleNamespace(services=panel, user=SimpleNamespace(id=ADMIN), data=asked[0]["resume"], message=Msg())
    await backend_buttons.backend_unknown_remove_resume(resume)  # type: ignore[arg-type]
    assert panel.removed == [(ADMIN, entry_tag("u1"))]


def test_the_diagnostics_say_what_the_bot_does_about_each_fault() -> None:
    health = BackendHealth()
    assert views.attention_lines(health) == []
    health.mark_degraded(XRAY, STARTUP_FAILED)
    health.mark_degraded(AWG, UNKNOWN_AWG_PEER, unknown=unknown_entry("10.0.0.9", "k"))
    health.mark_degraded(SOCKS5, STARTUP_FAILED)
    health.mark_degraded(ProxyAccessType.MTPROTO, STARTUP_FAILED)
    health.mark_degraded(VpnKeyType.HYSTERIA2, "silent")
    health.plan_attempt(XRAY, START)
    lines = "\n".join(views.attention_lines(health, {"socks5"}))
    assert "13:00" in lines and "10.0.0.9" in lines and "MTProto" in lines and "SOCKS5" not in lines and "Hysteria2" not in lines


# ── what a fault left undone ──────────────────────────────────────────────────


@pytest.mark.parametrize("refused", [True, False], ids=["degraded", "the_removal_failed"])
@pytest.mark.parametrize("backend", [XRAY, AWG], ids=["xray", "awg"])
async def test_a_key_of_a_blocked_user_does_not_come_back_with_the_backend(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: VpnKeyType, refused: bool) -> None:
    """The check brings back what an ACTIVE key lacks: one that was to go with its owner is none by then."""
    db, repo = await _repo(tmp_path)
    try:
        lab, audit = Lab(tmp_path), _Audit()
        config = tmp_path / "live.conf"
        service: Any
        if backend == XRAY:
            key = await _xray_key(repo, VpnKeyStatus.ACTIVE)
            _write_xray_config(config, clients=[{"id": key.uuid, "email": key.email_label, "flow": "xtls-rprx-vision"}], short_ids=["abcd"])
            service = _xray_service(tmp_path, repo, _xray_adapter(config), audit, lab.health)
            revoke, remove = service.revoke_xray_key_system, "_remove_xray_access"
        else:
            key = await _awg_key(repo, VpnKeyStatus.ACTIVE)
            _write_awg_config(config, "")
            service = _awg_service(tmp_path, repo, _awg_adapter(config, _AwgShell({})), audit, lab.health)
            assert (await service.startup_reconcile())["failed"] == 0, "an ACTIVE key without its peer gets it back"
            revoke, remove = service.revoke_awg_key_system, "_remove_awg_access"
        lab.service._targets = {backend: RecoveryTarget(backend.value, backend.value, service.startup_reconcile)}
        mine = str(key.uuid if backend == XRAY else key.public_key)
        assert mine in config.read_text(encoding="utf-8")

        async def broken(*_: Any) -> None:
            raise RuntimeError("the reload failed")

        async def status() -> VpnKeyStatus:
            now = await repo.get_by_id(key.id)
            assert now is not None
            return now.status

        if refused:
            lab.fail(backend)
        real = getattr(service, remove)
        if not refused:
            monkeypatch.setattr(service, remove, broken)
        for owed, left in ((False, VpnKeyStatus.ACTIVE), (True, VpnKeyStatus.PENDING_REVOKE)):
            with pytest.raises((InvalidOperation, RuntimeError)):
                await revoke(key.id, actor_user_id=ADMIN, owed=owed)
            assert await status() == left
        monkeypatch.setattr(service, remove, real)
        lab.fail(backend)
        await lab.after(0)
        await lab.after(60)
        assert lab.health.mark_of(backend) is None and await status() == VpnKeyStatus.REVOKED
        assert mine not in config.read_text(encoding="utf-8")
    finally:
        await db.close()


async def test_the_rest_of_a_block_is_revoked_by_the_button(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from adapters.clock import ClockProvider
    from bot.handlers import admin
    from models.dto import TelegramUserProfile
    from models.enums import UserRole
    from repositories.audit_log import AuditLogRepository
    from repositories.users import UserRepository
    from services.audit import AuditService
    from services.users import UserService
    from test_backend_drift_reconciliation import _settings

    async def yes(*_: Any, **__: Any) -> bool:
        return True

    async def edit(message: Any, text: str, reply_markup: Any = None, **_: Any) -> bool:
        message.edits.append((text, reply_markup))
        return True

    monkeypatch.setattr(admin, "ensure_private_callback", yes)
    monkeypatch.setattr(admin, "safe_edit_message_text", edit)
    db, keys = await _repo(tmp_path)
    try:
        users = UserRepository(db)
        for uid, role in ((ADMIN, UserRole.SUPERADMIN), (2, UserRole.MODERATOR), (3, UserRole.MODERATOR)):
            await users.upsert_profile(TelegramUserProfile(uid, f"u{uid}", f"U{uid}"), role, "now")
        service = UserService(users=users, settings=_settings(tmp_path), clock=ClockProvider(),
                              audit=AuditService(AuditLogRepository(db), ClockProvider()))
        key = await _xray_key(keys, VpnKeyStatus.ACTIVE)
        health = BackendHealth()
        health.mark_degraded(XRAY, STARTUP_FAILED)

        async def revoke(actor: int, key_id: int) -> Any:
            health.require_mutation_allowed(XRAY)
            await keys.mark_revoked(key_id, actor, "now")
            return await keys.get_by_id(key_id)

        service.attach_key_management(keys, {XRAY: revoke})

        async def can_request_trial(user_id: int) -> bool:
            return True

        services: Any = SimpleNamespace(users=service, trial_access=SimpleNamespace(can_request_trial=can_request_trial), totp=None)
        with pytest.raises(InvalidOperation) as early:
            await service.finish_block(ADMIN, 100)
        assert early.value.key == "err_finish_block_not_blocked"
        assert len((await service.block_user(ADMIN, 100)).errors) == 1
        assert (await service.inspect_unblock_risk(ADMIN, 100)).can_finish_block

        press = Press("admin:block:finish:100")
        await admin.admin_finish_block(press, services)  # type: ignore[arg-type]
        text, data = press.last
        assert t("btn_finish_block") in text and data[0] == "admin:block:finish:100"

        health.mark_healthy(XRAY)
        press.from_user.id = 2  # whoever may block may finish it
        await admin.admin_finish_block(press, services)  # type: ignore[arg-type]
        text, data = press.last
        assert text == t("user_blocked_success", keys=1, proxies=0) and "admin:block:finish:100" not in data
        revoked = await keys.get_by_id(key.id)
        assert revoked is not None and revoked.status == VpnKeyStatus.REVOKED
        risk = await service.inspect_unblock_risk(ADMIN, 100)
        assert not risk.has_warning and not risk.can_finish_block
        with pytest.raises(Exception, match="другого модератора"):
            await service.finish_block(2, 3)
    finally:
        await db.close()


async def test_a_module_that_did_not_go_completely_is_tried_again_by_a_button(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import test_admin_modules_ui as modules_ui

    async def yes(*_: Any, **__: Any) -> bool:
        return True

    monkeypatch.setattr(modules_ui.handlers, "ensure_private_callback", yes)
    db, services, _keys, _ids = await modules_ui._world(tmp_path, fail_on={1})
    try:
        lab = Lab(tmp_path)
        lab.fail()
        services.backend_health, services.backend_recovery = lab.health, lab.service
        press = modules_ui._Callback("admin:module:disable:xray:exec")
        await modules_ui.handlers.admin_module_disable_exec(press, services)
        assert lab.runs == ["xray"] and lab.health.mark_of(XRAY) is None, "a degraded backend is checked before the purge"
        text, markup = press.message.sent[-1]
        first = markup.inline_keyboard[0][0]
        assert t("btn_module_disable_again") in text
        assert (first.text, first.callback_data) == (t("btn_module_disable_again"), "admin:module:disable:xray:exec")
        lab.fail()
        await modules_ui.handlers.admin_module_disable_exec(press, services)
        assert lab.runs == ["xray", "xray"], "the module is off by now, and it is checked all the same"
    finally:
        await db.close()
