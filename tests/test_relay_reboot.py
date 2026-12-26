"""The relay's scheduled reboot, offset from main's (docs/relay.md «Scheduled reboot»).

1. scripts/vpn-relay-reboot: `render` (the timer drop-in from RELAY_REBOOT_OFFSET_MIN),
   `slot`, and `check` — the ExecCondition= that skips a run while an update, a rollback,
   a deploy or an SSH port migration runs (locks held for real, a stub systemctl).
2. The repo files: the template, the guard drop-in, main's timer, the registry and the
   invariants of both roles; the constants of the helper, the agent and the bot agree.
3. scripts/deploy.sh: render=reboot-offset through the fake host of
   tests/test_deploy_host_state.py — installed, re-rendered on a new offset (the timer
   restarted), an invalid offset stops Phase 1 with nothing changed; hc_registry_lines.
4. The agent (v11): reboot-offset-set — .env, the drop-in through the installed helper,
   daemon-reload + try-restart, the rollback; `reboot` and the host's timers in status.
5. The bot: the slots (by id, the relay that carries the others last), the service (set, auto, the pairing),
   the card's lines and the panel's buttons.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from i18n import t
from services.errors import InvalidOperation
from services.relay_reboot import (
    REBOOT_BASE_MIN,
    REBOOT_DAYS,
    REBOOT_OFFSET_DEFAULT,
    REBOOT_OFFSET_MAX,
    last_slot,
    next_slot,
    pairing_slot,
    parse_offset,
    reboot_slots,
    reboot_status_of,
    slot_time,
)

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts" / "vpn-relay-reboot"
DEPLOY_SH = ROOT / "scripts" / "deploy.sh"
TEMPLATE = ROOT / "deploy" / "host" / "systemd" / "even-day-reboot-relay-offset.conf"
GUARD = ROOT / "deploy" / "host" / "systemd" / "even-day-reboot-relay-guard.conf"
MAIN_TIMER = ROOT / "deploy" / "host" / "systemd" / "even-day-reboot.timer"
INVARIANTS = ROOT / "deploy" / "host" / "invariants.list"
DROPIN_DST = "/etc/systemd/system/even-day-reboot.timer.d/10-vpnrelay-offset.conf"
GUARD_DST = "/etc/systemd/system/even-day-reboot.service.d/10-vpnrelay-guard.conf"
MAIN_GUARD = ROOT / "deploy" / "host" / "systemd" / "even-day-reboot-main-guard.conf"
MAIN_GUARD_DST = "/etc/systemd/system/even-day-reboot.service.d/10-vpn-bot-guard.conf"

pytestmark = pytest.mark.timeout(60)


# --------------------------------------------------------------------------- #
# 1. The helper
# --------------------------------------------------------------------------- #
def _helper(tmp: Path, *args: str, selftest: bool = True, units: dict[str, str] | None = None
            ) -> subprocess.CompletedProcess[str]:
    """The helper with a stub systemctl first on PATH (is-active: *units*, else inactive)."""
    stub = tmp / "stub"
    stub.mkdir(exist_ok=True)
    cases = "".join(f'  {u}) echo {s};;\n' for u, s in (units or {}).items())
    (stub / "systemctl").write_text(
        f'#!/bin/bash\n[[ "$1" == is-active ]] || exit 0\ncase "$2" in\n{cases}  *) echo inactive; exit 3;;\nesac\n',
        encoding="utf-8")
    (stub / "systemctl").chmod(0o755)
    env = {"PATH": f"{stub}:{os.environ.get('PATH', '/usr/bin:/bin')}", "LANG": "C.UTF-8"}
    if selftest:
        env["VPN_RELAY_REBOOT_SELFTEST"] = "1"
    return subprocess.run([sys.executable, "-I", str(HELPER), *args], capture_output=True, text=True,
                          env=env, timeout=30, check=False)


def _render(tmp: Path, env_text: str | None) -> subprocess.CompletedProcess[str]:
    env = tmp / "dot.env"
    if env_text is not None:
        env.write_text(env_text, encoding="utf-8")
    return _helper(tmp, "render", "--template", str(TEMPLATE), "--env", str(env))


@pytest.mark.parametrize(("env_text", "time"), [
    pytest.param(None, "01:30", id="no_env_file"),
    pytest.param("NODE_ROLE=relay\n", "01:30", id="absent"),
    pytest.param("RELAY_REBOOT_OFFSET_MIN=\n", "01:30", id="empty"),
    pytest.param("RELAY_REBOOT_OFFSET_MIN=0\n", "01:00", id="zero"),
    pytest.param("RELAY_REBOOT_OFFSET_MIN=90\n", "02:30", id="ninety"),
    pytest.param('export RELAY_REBOOT_OFFSET_MIN = "120"  # the last\n', "03:00", id="export_quoted_comment"),
    pytest.param("RELAY_REBOOT_OFFSET_MIN=30\nRELAY_REBOOT_OFFSET_MIN=45\n", "01:45", id="last_wins"),
    pytest.param("RELAY_REBOOT_OFFSET_MIN=360\n", "07:00", id="max"),
])
def test_render_writes_the_slot(tmp_path: Path, env_text: str | None, time: str) -> None:
    proc = _render(tmp_path, env_text)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == TEMPLATE.read_text(encoding="utf-8").replace("@REBOOT_TIME@", time)
    lines = [ln for ln in proc.stdout.splitlines() if ln and not ln.startswith("#")]
    assert lines == ["[Timer]", "OnCalendar=", f"OnCalendar=*-*-05,10,15,20,25,30 {time}:00 UTC"]


@pytest.mark.parametrize("value", ["361", "-5", "abc", "1.5", "30m", "00090", "99999"])
def test_render_refuses_a_bad_offset_and_writes_nothing(tmp_path: Path, value: str) -> None:
    proc = _render(tmp_path, f"RELAY_REBOOT_OFFSET_MIN={value}\n")
    assert proc.returncode == 2 and proc.stdout == "", proc
    assert "RELAY_REBOOT_OFFSET_MIN" in proc.stderr and "0..360" in proc.stderr


def test_render_needs_exactly_one_placeholder(tmp_path: Path) -> None:
    for text in ("[Timer]\nOnCalendar=*-*-05 01:00:00\n", "[Timer]\n@REBOOT_TIME@ @REBOOT_TIME@\n"):
        tpl = tmp_path / "t.conf"
        tpl.write_text(text, encoding="utf-8")
        proc = _helper(tmp_path, "render", "--template", str(tpl), "--env", str(tmp_path / "none"))
        assert proc.returncode == 2 and proc.stdout == "", proc


def test_slot_says_where_the_value_comes_from(tmp_path: Path) -> None:
    env = tmp_path / "dot.env"
    env.write_text("RELAY_REBOOT_OFFSET_MIN=60\n", encoding="utf-8")
    proc = _helper(tmp_path, "slot", "--env", str(env))
    assert proc.stdout.splitlines() == ["offset_min=60", "time=02:00",
                                        "calendar=*-*-05,10,15,20,25,30 02:00:00 UTC", "source=env"]
    proc = _helper(tmp_path, "slot", "--env", str(tmp_path / "none"))
    assert "offset_min=30" in proc.stdout and "source=default" in proc.stdout


@contextlib.contextmanager
def _held(path: Path) -> Iterator[None]:
    """*path* locked by this process the way the agent / deploy.sh lock it (flock)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _check(tmp: Path, units: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return _helper(tmp, "check", "--root", str(tmp / "root"), units=units)


def test_check_lets_the_reboot_run_on_a_quiet_host(tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "run").mkdir(parents=True)
    # Lock files that nobody holds are free (the agent leaves its lock file behind).
    for name in ("vpn-relay-agent.lock", "vpn-bot-deploy.lock", "vpn-bot-ssh-migration.lock"):
        (root / "run" / name).write_text("", encoding="utf-8")
    proc = _check(tmp_path)
    assert proc.returncode == 0 and "rebooting" in proc.stdout, proc


@pytest.mark.parametrize(("lock", "why"), [
    pytest.param("run/vpn-relay-agent.lock", "an agent call holds", id="agent"),
    pytest.param("run/vpn-bot-deploy.lock", "a deploy holds", id="deploy"),
    pytest.param("run/vpn-bot-ssh-migration.lock", "an SSH port migration step holds", id="ssh_migration"),
])
def test_check_skips_the_run_while_a_lock_is_held(tmp_path: Path, lock: str, why: str) -> None:
    with _held(tmp_path / "root" / lock):
        proc = _check(tmp_path)
    assert proc.returncode == 1 and why in proc.stdout and "SKIPPED" in proc.stdout, proc
    # Released: the next slot reboots.
    assert _check(tmp_path).returncode == 0


@pytest.mark.parametrize("unit", ["vpn-relay-update.service", "vpn-bot-deploy.service", "vpn-pkg-update.service"])
@pytest.mark.parametrize("state", ["active", "activating"])
def test_check_skips_the_run_while_an_update_or_a_deploy_runs(tmp_path: Path, unit: str, state: str) -> None:
    proc = _check(tmp_path, units={unit: state})
    assert proc.returncode == 1 and f"{unit} is running" in proc.stdout, proc


@pytest.mark.parametrize(("data", "rc"), [
    pytest.param({"phase": 1, "hold": False}, 1, id="phase1"),
    pytest.param({"phase": 1}, 1, id="phase1_no_hold_key"),
    pytest.param({"phase": 1, "hold": True}, 0, id="phase1_parked"),
    pytest.param({"phase": 2}, 0, id="finished"),
    pytest.param({"phase": 0}, 0, id="cancelled"),
    pytest.param("garbage", 0, id="garbage"),
])
def test_check_and_the_ssh_port_migration(tmp_path: Path, data: Any, rc: int) -> None:
    state = tmp_path / "root" / "var/lib/vpn-bot/ssh-migration.json"
    state.parent.mkdir(parents=True)
    state.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    proc = _check(tmp_path)
    assert proc.returncode == rc, proc
    if rc:
        assert "phase 1" in proc.stdout


def _engine(tmp: Path, body: str) -> None:
    """vpn-pkg-update on the fake relay: only its reboot-guard is asked."""
    path = tmp / "root/usr/local/sbin/vpn-pkg-update"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/bash\n[[ "$*" == reboot-guard ]] || exit 97\n{body}\n', encoding="utf-8")
    path.chmod(0o755)


@pytest.mark.parametrize(("body", "rc", "said"), [
    pytest.param("echo '{\"busy\": false, \"reasons\": []}'", 0, "rebooting", id="nothing_against_it"),
    pytest.param("echo '{\"busy\": true, \"reasons\": [{\"key\": \"kernel\", \"text\": \"amneziawg is not installed by "
                 "dkms for 6.8.0-9\"}]}'; exit 1", 1, "amneziawg is not installed by dkms for 6.8.0-9", id="the_kernel"),
    pytest.param("echo Traceback; exit 1", 1, "reboot-guard failed (exit 1)", id="no_verdict"),
])
def test_check_asks_the_packages_engine(tmp_path: Path, body: str, rc: int, said: str) -> None:
    """Main's own condition holds on a relay too: a kernel the last upgrade left without the
    amneziawg module is not booted by the schedule."""
    _engine(tmp_path, body)
    proc = _check(tmp_path)
    assert proc.returncode == rc and said in proc.stdout, proc


def test_check_refuses_the_test_seam_outside_a_test(tmp_path: Path) -> None:
    proc = _helper(tmp_path, "check", "--root", str(tmp_path), selftest=False)
    assert proc.returncode == 2 and "test seam" in proc.stderr


# --------------------------------------------------------------------------- #
# 2. The repo files agree
# --------------------------------------------------------------------------- #
def _registry() -> list[list[str]]:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    body = text[text.index("MANAGED_HOST_FILES=(") :].split("\n)\n", 1)[0].splitlines()[1:]
    return [ln.strip().strip('"').split("|") for ln in body if ln.strip().startswith('"')]


def _load_helper() -> Any:
    import importlib.machinery
    import importlib.util

    loader = importlib.machinery.SourceFileLoader("vpn_relay_reboot_for_tests", str(HELPER))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_the_constants_of_the_helper_the_agent_and_the_bot_agree() -> None:
    from test_vpn_relay_agent import agent

    helper = _load_helper()
    timer = MAIN_TIMER.read_text(encoding="utf-8")
    days, base = re.search(r"^OnCalendar=(\S+) ([0-9]{2}):([0-9]{2}):00 UTC$", timer, re.M).group(1, 2)  # type: ignore[union-attr]
    assert helper.DAYS == days == "*-*-" + ",".join(f"{d:02d}" for d in REBOOT_DAYS)
    assert helper.BASE_MINUTES == REBOOT_BASE_MIN == int(base) * 60
    assert helper.DEFAULT_OFFSET == agent.REBOOT_OFFSET_DEFAULT == REBOOT_OFFSET_DEFAULT
    assert helper.MAX_OFFSET == agent.REBOOT_OFFSET_MAX == REBOOT_OFFSET_MAX
    assert helper.KEY == agent.REBOOT_OFFSET_KEY == "RELAY_REBOOT_OFFSET_MIN"
    assert agent.REBOOT_TEMPLATE_REL == str(TEMPLATE.relative_to(ROOT))
    assert agent.REBOOT_HELPER == "/usr/local/sbin/vpn-relay-reboot"
    assert str(agent.REBOOT_DROPIN) == DROPIN_DST and str(agent.REBOOT_GUARD) == GUARD_DST
    # Main's Persistent=false holds on the relay too: the drop-in does not touch it.
    assert "Persistent=false" in timer
    assert "Persistent" not in TEMPLATE.read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="needs systemd-analyze")
@pytest.mark.parametrize(
    ("which", "utc_time"),
    [pytest.param("main", "01:00:00", id="main_timer"), pytest.param("relay", "02:30:00", id="relay_drop_in_90")],
)
def test_the_calendar_is_utc_whatever_the_host_zone(which: str, utc_time: str) -> None:
    # On a host set to Moscow time (UTC+3) the run is still at 01:00 UTC (main) and
    # 01:00 + 90 min = 02:30 UTC (a relay); without the zone systemd read the same lines
    # as Moscow time: 22:00 and 23:30 UTC the day before.
    text = MAIN_TIMER.read_text(encoding="utf-8") if which == "main" else _rendered("02:30")
    line = next(ln for ln in text.splitlines() if ln.startswith("OnCalendar=*"))
    assert line.endswith(" UTC"), line
    proc = subprocess.run(  # noqa: S603 — fixed argv
        ["systemd-analyze", "calendar", line.removeprefix("OnCalendar=")],  # noqa: S607
        capture_output=True, text=True, timeout=30, check=False,
        env={**os.environ, "TZ": "Europe/Moscow", "LC_ALL": "C"},
    )
    assert proc.returncode == 0, proc.stderr
    utc = next(ln for ln in proc.stdout.splitlines() if "(in UTC):" in ln)
    assert utc.rstrip().endswith(f"{utc_time} UTC"), proc.stdout


def test_the_template_and_the_guard() -> None:
    tpl = TEMPLATE.read_text(encoding="utf-8")
    assert tpl.count("@REBOOT_TIME@") == 1
    settings = [ln for ln in tpl.splitlines() if ln and not ln.startswith("#")]
    assert settings == ["[Timer]", "OnCalendar=", "OnCalendar=*-*-05,10,15,20,25,30 @REBOOT_TIME@:00 UTC"]
    guard = [ln for ln in GUARD.read_text(encoding="utf-8").splitlines() if ln and not ln.startswith("#")]
    assert guard == ["[Service]", "ExecCondition=/usr/local/sbin/vpn-relay-reboot check"]
    assert '"scripts/vpn-relay-reboot|/usr/local/sbin/vpn-relay-reboot|required|relay"' in DEPLOY_SH.read_text(
        encoding="utf-8")


def test_the_relay_registry_carries_the_reboot_and_main_keeps_its_own() -> None:
    relay = {e[1]: e for e in _registry() if e[5] == "relay"}
    main = {e[1]: e for e in _registry() if e[5] == "main"}
    unit = "/etc/systemd/system/even-day-reboot"
    for dst in (f"{unit}.service", f"{unit}.timer"):
        assert relay[dst] == [*main[dst][:5], "relay"]
    assert relay[GUARD_DST] == ["deploy/host/systemd/even-day-reboot-relay-guard.conf", GUARD_DST, "0644",
                                "root:root", "unit", "relay"]
    assert relay[DROPIN_DST] == ["deploy/host/systemd/even-day-reboot-relay-offset.conf", DROPIN_DST, "0644",
                                 "root:root", "unit", "relay", "render=reboot-offset;restart=even-day-reboot.timer"]
    # main: the two units as before, no drop-in of the relay's — and its own guard: the
    # reboot is skipped while an OS packages upgrade runs (docs/packages.md).
    assert main[f"{unit}.service"] == ["deploy/host/systemd/even-day-reboot.service", f"{unit}.service", "0644",
                                       "root:root", "unit", "main"]
    assert main[f"{unit}.timer"] == ["deploy/host/systemd/even-day-reboot.timer", f"{unit}.timer", "0644",
                                     "root:root", "unit", "main"]
    assert main[MAIN_GUARD_DST] == ["deploy/host/systemd/even-day-reboot-main-guard.conf", MAIN_GUARD_DST, "0644",
                                    "root:root", "unit", "main"]
    assert GUARD_DST not in main and DROPIN_DST not in main and MAIN_GUARD_DST not in relay


def test_mains_guard_waits_for_the_packages_upgrade() -> None:
    guard = [ln for ln in MAIN_GUARD.read_text(encoding="utf-8").splitlines() if ln and not ln.startswith("#")]
    assert guard == ["[Service]", "ExecCondition=/usr/local/sbin/vpn-pkg-update reboot-guard"]
    # The engine is installed on main (and on every relay) by the same registry.
    assert '"scripts/vpn-pkg-update|/usr/local/sbin/vpn-pkg-update|required"' in DEPLOY_SH.read_text(encoding="utf-8")


def test_host_check_expects_the_timer_on_both_roles() -> None:
    lines = [ln for ln in INVARIANTS.read_text(encoding="utf-8").splitlines() if "even-day-reboot.timer" in ln]
    keys = {tuple(ln.split("|")[:4]) for ln in lines}
    for role in ("main", "relay"):
        assert (role, "unit-prop:even-day-reboot.timer:UnitFileState", "-", "enabled") in keys
        assert (role, "unit-prop:even-day-reboot.timer:ActiveState", "-", "active") in keys


def test_the_agent_never_counts_the_host_timers_among_the_relay_units() -> None:
    """uninstall stops the relay's unit set: never the host's reboot or host-check."""
    from test_vpn_relay_agent import agent

    names = agent.checkout_unit_names(ROOT)
    assert names and not set(agent.HOST_TIMERS) & set(names)
    assert not any(agent.INSTALLED_UNIT_RE.fullmatch(u) for u in agent.HOST_TIMERS)


# --------------------------------------------------------------------------- #
# 3. deploy.sh: render=reboot-offset
# --------------------------------------------------------------------------- #
from test_deploy_host_state import BOTH, PHASE1, Lab  # noqa: E402

OPTS = "render=reboot-offset;restart=even-day-reboot.timer"
LAB_DROPIN = "etc/systemd/system/even-day-reboot.timer.d/10-vpnrelay-offset.conf"


def _reboot_lab(tmp_path: Path, offset: str | None) -> tuple[Lab, Path]:
    lab = Lab(tmp_path)
    (lab.repo / "scripts").mkdir(parents=True, exist_ok=True)
    shutil.copy2(HELPER, lab.repo / "scripts" / "vpn-relay-reboot")
    dst = lab.add("unit", LAB_DROPIN, TEMPLATE.read_text(encoding="utf-8"), opts=OPTS,
                  src="deploy/host/systemd/even-day-reboot-relay-offset.conf")
    lab.env_file.write_text("BOT_TOKEN=x\n" + (f"RELAY_REBOOT_OFFSET_MIN={offset}\n" if offset else ""),
                            encoding="utf-8")
    return lab, dst


def _rendered(time: str) -> str:
    return TEMPLATE.read_text(encoding="utf-8").replace("@REBOOT_TIME@", time)


def test_the_deploy_installs_the_rendered_slot(tmp_path: Path) -> None:
    lab, dst = _reboot_lab(tmp_path, "90")
    proc = lab.run(BOTH, SIDECAR_ACTIVE_WAIT="2")
    assert proc.returncode == 0 and "PHASE2-OK" in proc.stdout, proc.stdout
    assert dst.read_text(encoding="utf-8") == _rendered("02:30")
    assert "systemctl daemon-reload" in lab.mutating_systemctl()


def test_a_new_offset_re_renders_and_restarts_the_running_timer(tmp_path: Path) -> None:
    lab, dst = _reboot_lab(tmp_path, "120")
    lab.put(LAB_DROPIN, _rendered("01:30"))
    lab.flag("even-day-reboot.timer.active", "active")
    proc = lab.run(BOTH, SIDECAR_ACTIVE_WAIT="2")
    assert proc.returncode == 0 and "PHASE2-OK" in proc.stdout, proc.stdout
    assert dst.read_text(encoding="utf-8") == _rendered("03:00")
    sc = lab.mutating_systemctl()
    assert sc.index("systemctl daemon-reload") < sc.index("systemctl restart even-day-reboot.timer"), sc


def test_the_same_slot_is_synced(tmp_path: Path) -> None:
    lab, _dst = _reboot_lab(tmp_path, None)
    lab.put(LAB_DROPIN, _rendered("01:30"))
    proc = lab.run(BOTH, SIDECAR_ACTIVE_WAIT="2")
    assert proc.returncode == 0 and "PHASE2-OK" in proc.stdout, proc.stdout
    assert "would install/update" not in proc.stdout
    assert not [ln for ln in lab.mutating_systemctl() if "even-day-reboot" in ln]


def test_an_invalid_offset_stops_phase1_with_nothing_changed(tmp_path: Path) -> None:
    lab, dst = _reboot_lab(tmp_path, "999")
    lab.put(LAB_DROPIN, _rendered("01:30"))
    proc = lab.run(PHASE1)
    assert proc.returncode != 0 and "PHASE1-OK" not in proc.stdout, proc.stdout
    assert "RELAY_REBOOT_OFFSET_MIN" in proc.stdout and "cannot-render" in proc.stdout
    assert dst.read_text(encoding="utf-8") == _rendered("01:30")
    assert lab.mutating_systemctl() == []


def test_the_host_check_reads_the_rendered_copy(tmp_path: Path) -> None:
    lab, _dst = _reboot_lab(tmp_path, "60")
    proc = lab.run('hc_registry_lines "$APP_DIR"\n')
    line = next(ln for ln in proc.stdout.splitlines() if ln.endswith(f"|{OPTS}"))
    src = line.split("|")[0]
    assert src.startswith("/") and Path(src).read_text(encoding="utf-8") == _rendered("02:00")


# --------------------------------------------------------------------------- #
# 4. The agent
# --------------------------------------------------------------------------- #
from test_vpn_relay_agent import Host  # noqa: E402
from test_vpn_relay_agent import agent as agent_module  # noqa: E402

SHOW = ("LoadState=loaded\nUnitFileState=enabled\nActiveState=active\nNextElapseUSecRealtime=@1766197800\n"
        "TimersCalendar={ OnCalendar=*-*-05,10,15,20,25,30 @TIME@:00 UTC ; next_elapse=@1766197800 }")


def _agent_host(tmp_path: Path, *, timer: bool = True, fail: str = "", active: bool = True) -> Host:
    host = Host(tmp_path)
    host.pair(paired=True)
    if timer:
        (host.root / "etc/systemd/system/even-day-reboot.timer").write_text(
            MAIN_TIMER.read_text(encoding="utf-8"), encoding="utf-8")
        tpl = host.root / "opt/vpn-service" / TEMPLATE.relative_to(ROOT)
        tpl.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(TEMPLATE, tpl)
    dropin = host.root / DROPIN_DST.lstrip("/")
    original = host.stubs

    def stubs() -> None:
        original()
        # The installed helper is the repo's (the agent runs it by its /usr/local/sbin name).
        host.stub("vpn-relay-reboot", f'exec "{sys.executable}" -I "{HELPER}" "$@"\n')
        show = SHOW.replace("@TIME@", "02:30")
        host.stub(
            "systemctl",
            f'if [[ "$1" == show ]]; then\n'
            f'  if [[ -f "{dropin}" ]]; then t=$(sed -n "s/^OnCalendar=.* \\([0-9][0-9]:[0-9][0-9]\\):00 UTC$/\\1/p" "{dropin}")\n'
            f'  else t=01:00; fi\n'
            f'  printf "%s\\n" "{show}" | sed "s/02:30/$t/"; exit 0\nfi\n'
            f'[[ "$1" == "{fail}" ]] && exit 1\n'
            f'case "$1" in is-active) echo {"active" if active else "inactive"};; esac\nexit 0\n',
        )

    host.stubs = stubs  # type: ignore[method-assign]
    return host


def _env(host: Host) -> str:
    return host.env_path.read_text(encoding="utf-8")


def test_reboot_offset_set_writes_env_and_the_drop_in(tmp_path: Path) -> None:
    host = _agent_host(tmp_path)
    rc, payload = host.run("reboot-offset-set minutes=90")
    assert rc == 0, payload
    assert "RELAY_REBOOT_OFFSET_MIN=90\n" in _env(host) and "RELAY_FORWARD_TCP_PORTS=443" in _env(host)
    dropin = host.root / DROPIN_DST.lstrip("/")
    assert dropin.read_text(encoding="utf-8") == _rendered("02:30")
    assert oct(dropin.stat().st_mode & 0o777) == "0o644"
    calls = host.host_calls()
    render = next(i for i, c in enumerate(calls) if c.startswith("vpn-relay-reboot render"))
    assert render < calls.index("systemctl daemon-reload") < calls.index("systemctl try-restart even-day-reboot.timer")
    assert payload["reboot_applied"] is True
    reboot = payload["reboot"]
    assert (reboot["offset_min"], reboot["source"], reboot["time"], reboot["dropin"]) == (90, "env", "02:30", True)
    assert reboot["timer"] == {"load": "loaded", "enabled": "enabled", "active": "active", "calendar": "02:30",
                               "next": 1766197800}


def test_reboot_offset_set_before_the_timer_changes_env_only(tmp_path: Path) -> None:
    host = _agent_host(tmp_path, timer=False)
    rc, payload = host.run("reboot-offset-set minutes=60")
    assert rc == 0 and payload["reboot_applied"] is False, payload
    assert "RELAY_REBOOT_OFFSET_MIN=60\n" in _env(host)
    assert not (host.root / DROPIN_DST.lstrip("/")).exists()
    assert not [c for c in host.host_calls() if c.startswith(("vpn-relay-reboot", "systemctl daemon-reload"))]


@pytest.mark.parametrize("step", ["daemon-reload", "try-restart"])
def test_a_failed_step_puts_env_and_the_drop_in_back(tmp_path: Path, step: str) -> None:
    host = _agent_host(tmp_path, fail=step)
    dropin = host.root / DROPIN_DST.lstrip("/")
    dropin.parent.mkdir(parents=True, exist_ok=True)
    dropin.write_text(_rendered("01:30"), encoding="utf-8")
    before = _env(host)
    rc, payload = host.run("reboot-offset-set minutes=200")
    assert rc == 4 and "restored" in payload["error"] and step in payload["error"], payload
    assert _env(host) == before and dropin.read_text(encoding="utf-8") == _rendered("01:30")
    # The timer ran before: the rollback starts it again (a failed try-restart may have
    # stopped it), after the old drop-in is loaded.
    calls = host.host_calls()
    failed = calls.index(f"systemctl {step}" + (" even-day-reboot.timer" if step == "try-restart" else ""))
    assert calls.index("systemctl start even-day-reboot.timer") > failed
    assert calls[failed + 1:].index("systemctl daemon-reload") < calls[failed + 1:].index(
        "systemctl start even-day-reboot.timer")


def test_a_rollback_does_not_start_a_timer_that_was_stopped(tmp_path: Path) -> None:
    host = _agent_host(tmp_path, fail="try-restart", active=False)
    rc, payload = host.run("reboot-offset-set minutes=200")
    assert rc == 4 and "restored" in payload["error"], payload
    assert "systemctl start even-day-reboot.timer" not in host.host_calls()


def test_a_timer_that_does_not_start_again_is_named_in_the_error(tmp_path: Path) -> None:
    host = _agent_host(tmp_path)
    original = host.stubs

    def stubs() -> None:
        original()
        # try-restart and start fail, the rest succeeds.
        host.stub("systemctl", 'case "$1" in try-restart|start) echo "no such thing" >&2; exit 1;; '
                               'is-active) echo active;; esac\nexit 0\n')

    host.stubs = stubs  # type: ignore[method-assign]
    rc, payload = host.run("reboot-offset-set minutes=200")
    assert rc == 4 and "even-day-reboot.timer did not start again (exit 1)" in payload["error"], payload


def test_a_first_drop_in_that_fails_is_removed_again(tmp_path: Path) -> None:
    host = _agent_host(tmp_path, fail="daemon-reload")
    rc, _ = host.run("reboot-offset-set minutes=30")
    assert rc == 4 and not (host.root / DROPIN_DST.lstrip("/")).exists()
    assert "RELAY_REBOOT_OFFSET_MIN" not in _env(host)


@pytest.mark.parametrize("request_line", ["reboot-offset-set minutes=361", "reboot-offset-set minutes=999",
                                          "reboot-offset-set minutes=030"])
def test_an_offset_out_of_range_is_refused(tmp_path: Path, request_line: str) -> None:
    host = _agent_host(tmp_path)
    before = _env(host)
    rc, payload = host.run(request_line)
    assert rc == 2 and "0..360" in payload["error"], payload
    assert _env(host) == before and not [c for c in host.host_calls() if not c.startswith("logger")]


def test_reboot_offset_set_needs_a_pairing(tmp_path: Path) -> None:
    host = _agent_host(tmp_path)
    host.pair(paired=False)
    rc, _ = host.run("reboot-offset-set minutes=30")
    assert rc == 3 and "RELAY_REBOOT_OFFSET_MIN" not in _env(host)


def test_status_carries_the_reboot_and_the_host_timers(tmp_path: Path) -> None:
    host = _agent_host(tmp_path)
    host.env_path.write_text(_env(host) + "RELAY_REBOOT_OFFSET_MIN=abc\n", encoding="utf-8")
    rc, payload = host.run("status")
    assert rc == 0, payload
    assert payload["agent"] == agent_module.AGENT_VERSION
    assert payload["reboot"]["source"] == "invalid" and payload["reboot"]["offset_min"] is None
    assert payload["units"]["even-day-reboot.timer"] == "active"
    assert payload["units"]["vpn-bot-host-check.timer"] == "active"
    assert reboot_status_of(payload) is not None


# --------------------------------------------------------------------------- #
# 5. The bot
# --------------------------------------------------------------------------- #
def _r(*ids: int) -> list[Any]:
    return [SimpleNamespace(id=relay_id) for relay_id in ids]


def test_slots_go_by_id_and_the_one_that_carries_the_others_is_last() -> None:
    assert reboot_slots(_r(5, 3, 9)) == {3: 30, 5: 60, 9: 90}
    assert reboot_slots(_r(5, 3, 9), 5) == {3: 30, 9: 60, 5: 90}
    assert reboot_slots([]) == {}
    assert reboot_slots(_r(1), 7) == {1: 30}, "one that is not there moves nobody"
    # More relays than six hours hold at 30 min: an even step, never two on one slot.
    many = reboot_slots(_r(*range(1, 16), 99), 4)
    assert len(set(many.values())) == 16 and max(many.values()) <= REBOOT_OFFSET_MAX and many[4] == max(many.values())


def test_the_pairing_slot_is_one_nobody_runs() -> None:
    # Relays 1, 2, 3 at 30, 60, 90, the last one (7) at 120; 2 goes and 4 comes. Its place
    # is the third (90), which 3 still runs: it takes 60, the slot nobody has.
    relays = _r(1, 3, 4, 7)
    assert pairing_slot(relays, 4, [30, 90], 7) == 60
    # Nothing in the way: the place's own slot.
    assert pairing_slot(relays, 4, [30, 60], 7) == 90
    # The last one's place is never handed out (the pairing moves it there); every other
    # slot run by hand: the place's own, as «auto» would set it.
    assert pairing_slot(_r(1, 2, 9), 2, [30, 60], 9) == 60
    assert pairing_slot(_r(1), 1, []) == 30


def test_the_last_one_goes_after_every_other_as_it_runs() -> None:
    # The others at 30, 60, 90, 120 and the last at 150; the middle two go, a new one comes
    # and takes 90. The places say 120 — where a surviving one still runs: the last goes a
    # step after the latest of them instead (150, where it is).
    relays = _r(1, 4, 5, 9)
    slots = reboot_slots(relays, 9)
    assert slots[9] == 120
    assert last_slot(relays, slots, [30, 120, 90], 9) == {9: 150}
    # The others all before its place: the place's own slot.
    assert last_slot(relays, slots, [30, 60, 90], 9) == {9: 120}
    assert last_slot(relays, slots, [350], 9) == {9: REBOOT_OFFSET_MAX}, "never past 360"
    assert last_slot(relays, slots, [30], None) == last_slot(relays, slots, [30], 77) == {}


@pytest.mark.parametrize(("text", "minutes"), [("0", 0), (" 90 ", 90), ("360", 360)])
def test_parse_offset(text: str, minutes: int) -> None:
    assert parse_offset(text) == minutes


@pytest.mark.parametrize("text", ["361", "-1", "1.5", "abc", "", "007", "30 мин"])
def test_parse_offset_refuses(text: str) -> None:
    with pytest.raises(InvalidOperation) as caught:
        parse_offset(text)
    assert caught.value.key == "relay_reboot_bad_offset"


def test_slot_time_and_the_next_run() -> None:
    assert [slot_time(m) for m in (0, 30, 95, 360)] == ["01:00", "01:30", "02:35", "07:00"]
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    assert next_slot(30, now) == datetime(2026, 12, 20, 1, 30, tzinfo=UTC)
    assert next_slot(30, datetime(2026, 12, 20, 1, 29, tzinfo=UTC)) == datetime(2026, 12, 20, 1, 30, tzinfo=UTC)
    # After the 30th: the 5th of the next month (February has no 30th).
    assert next_slot(0, datetime(2027, 1, 30, 2, 0, tzinfo=UTC)) == datetime(2027, 2, 5, 1, 0, tzinfo=UTC)
    assert next_slot(0, datetime(2027, 2, 26, 0, 0, tzinfo=UTC)) == datetime(2027, 3, 5, 1, 0, tzinfo=UTC)


@pytest.mark.parametrize("raw", [None, "x", {"offset_min": True}, {"offset_min": 999, "time": "25:99:00"}])
def test_garbage_reboot_facts_read_safely(raw: Any) -> None:
    status = reboot_status_of({"reboot": raw})
    if not isinstance(raw, dict):
        assert status is None
    else:
        assert status is not None and status.offset_min is None and status.time is None


from relay_fakes import pair  # noqa: E402
from stage_log import StageLog
from services.relay_ssh import AgentReply  # noqa: E402
from services.relays import AGENT_REBOOT_OFFSET, RelayAgentError  # noqa: E402
from test_relay import ADMIN  # noqa: E402
from test_relay_agents import PUBLIC_HOST, RELAY_IP, TARGET, World, _hello  # noqa: E402


def _facts(minutes: int, *, calendar: str | None = None, enabled: str = "enabled") -> dict[str, Any]:
    time = slot_time(minutes)
    return {"offset_min": minutes, "source": "env", "time": time, "dropin": True, "guard": True,
            "timer": {"load": "loaded", "enabled": enabled, "active": "active",
                      "calendar": calendar or time, "next": 1766197800}}


def _ok_set(minutes: int, applied: bool = True) -> AgentReply:
    return AgentReply(0, {"ok": True, "cmd": "reboot-offset-set", "agent": "11", "reboot_applied": applied,
                          "reboot": _facts(minutes)})


@pytest.fixture
async def world(tmp_path: Path) -> Any:
    w = await World(tmp_path).start()
    w.client.replies["hello"] = _hello(agent=str(AGENT_REBOOT_OFFSET), reboot=_facts(30))
    w.client.replies["reboot-offset-set"] = _ok_set(30)
    w.sent = []
    original = w.client.call

    async def call(host: str, port: int, request: str, **kw: Any) -> AgentReply:
        w.sent.append(request)
        if request.startswith("reboot-offset-set "):
            minutes = int(request.rsplit("=", 1)[1])
            w.client.replies["reboot-offset-set"] = _ok_set(minutes)
        return await original(host, port, request, **kw)

    w.client.call = call
    yield w
    await w.close()


async def _paired(world: Any, name: str) -> Any:
    issued = await world.service.issue_new(ADMIN, name=name, host=PUBLIC_HOST, target_host=TARGET)
    outcome = await pair(world.service, ADMIN, issued.pairing.id, f"{RELAY_IP}:22")
    return outcome.relay


async def test_the_pairing_gives_the_new_relay_its_slot(world: Any) -> None:
    first = await _paired(world, "ru2")
    assert "reboot-offset-set minutes=30" in world.sent
    world.sent.clear()
    second = await _paired(world, "ru3")
    assert world.sent.count("reboot-offset-set minutes=60") == 1
    stored = reboot_status_of((await world.relay_repo.get_by_id(second.id)).agent.last_status)
    assert stored is not None and stored.offset_min == 60
    rows = [r for r in world.audit.rows if r["action"] == "relay_reboot_slots_pushed"]
    assert rows[-1]["details"]["set"] == {"ru3": 60}
    assert first.id < second.id


def _carries(world: Any, monkeypatch: pytest.MonkeyPatch, relay_id: int) -> None:
    """The others' traffic goes through that relay. (With the names really at it a pairing goes
    through it too: tests/test_relay_jump.py.)"""
    async def last() -> int:
        return relay_id

    monkeypatch.setattr(world.service, "_last_to_reboot", last)


async def test_the_spare_server_reboots_last(world: Any) -> None:
    spare, other = await _paired(world, "he2"), await _paired(world, "ru3")
    await world.relay_repo.set_location(spare.id, "external", now="now", updated_by=None)
    assert await world.service.reboot_slots(ADMIN) == {spare.id: 30, other.id: 60}
    await world.db.set_meta("failover_mode", "on")
    await world.db.set_meta("failover_spare", str(spare.id))
    assert await world.service.reboot_slots(ADMIN) == {other.id: 30, spare.id: 60}


async def _offset(world: Any, relay_id: int) -> int | None:
    status = reboot_status_of((await world.relay_repo.get_by_id(relay_id)).agent.last_status)
    assert status is not None
    return status.offset_min


async def test_a_new_relay_moves_the_one_that_carries_the_traffic_to_the_end(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    spare = await _paired(world, "he2")
    _carries(world, monkeypatch, spare.id)
    world.sent.clear()
    new = await _paired(world, "ru3")
    # The new one takes 30, the spare moves to 60 — both told once.
    assert sorted(r for r in world.sent if r.startswith("reboot-offset-set")) == [
        "reboot-offset-set minutes=30", "reboot-offset-set minutes=60"]
    assert await _offset(world, spare.id) == 60 and new.id > spare.id


async def test_a_pairing_after_a_removal_takes_a_slot_nobody_runs(world: Any) -> None:
    await _paired(world, "ru2")
    second = await _paired(world, "ru3")
    await _paired(world, "ru4")
    world.client.replies["uninstall"] = AgentReply(0, {"ok": True, "uninstall": {"ok": True}})
    await world.service.delete(ADMIN, second.id, with_keys=False)
    world.sent.clear()
    fourth = await _paired(world, "ru5")
    # Its place is the third (90), which ru4 still runs: it takes ru3's 60, nobody else moves.
    assert [r for r in world.sent if r.startswith("reboot-offset-set")] == ["reboot-offset-set minutes=60"]
    stored = reboot_status_of((await world.relay_repo.get_by_id(fourth.id)).agent.last_status)
    assert stored is not None and stored.offset_min == 60


async def test_a_pairing_after_removals_keeps_the_carrying_one_after_every_other(
    world: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    spare = await _paired(world, "he2")
    _carries(world, monkeypatch, spare.id)
    others = [await _paired(world, f"ru{n}") for n in range(2, 6)]  # 30, 60, 90, 120; the spare 150
    assert await _offset(world, spare.id) == 150
    world.client.replies["uninstall"] = AgentReply(0, {"ok": True, "uninstall": {"ok": True}})
    for gone in others[1:3]:
        await world.service.delete(ADMIN, gone.id, with_keys=False)
    world.sent.clear()
    await _paired(world, "ru6")
    # The new one takes 90 (its place, nobody runs it); the places would put the spare on
    # 120, where ru5 still runs: it stays at 150, after every other, and is not called.
    assert [r for r in world.sent if r.startswith("reboot-offset-set")] == ["reboot-offset-set minutes=90"]
    assert await _offset(world, spare.id) == 150


async def test_an_older_agent_gets_no_slot_and_the_pairing_stands(world: Any) -> None:
    world.client.replies["hello"] = _hello(agent="10")
    relay = await _paired(world, "ru2")
    assert relay.agent is not None and not [r for r in world.sent if r.startswith("reboot-offset-set")]
    with pytest.raises(RelayAgentError) as caught:
        await world.service.set_reboot_offset(ADMIN, relay.id, 90)
    assert caught.value.key == "relay_reboot_agent_old"


async def test_a_failed_slot_does_not_undo_the_pairing(world: Any) -> None:
    async def boom(host: str, port: int, request: str, **kw: Any) -> AgentReply:
        if request.startswith("reboot-offset-set"):
            return AgentReply(4, {"ok": False, "error": "disk full"})
        return await original(host, port, request, **kw)

    original = world.client.call
    world.client.call = boom
    relay = await _paired(world, "ru2")
    assert relay.agent is not None
    rows = [r for r in world.audit.rows if r["action"] == "relay_reboot_slots_pushed"]
    assert rows and rows[-1]["details"]["failed"] == {"ru2": "disk full"}


async def test_set_reboot_offset_keeps_the_answer_and_audits(world: Any) -> None:
    relay = await _paired(world, "ru2")
    before = (await world.relay_repo.get_by_id(relay.id)).agent.last_status_at
    outcome = await world.service.set_reboot_offset(ADMIN, relay.id, 125)
    assert outcome.applied and outcome.minutes == 125 and outcome.reboot is not None
    assert world.sent[-1] == "reboot-offset-set minutes=125"
    stored = await world.relay_repo.get_by_id(relay.id)
    assert reboot_status_of(stored.agent.last_status).offset_min == 125  # type: ignore[union-attr]
    # Only `reboot` was replaced: the status keeps its time (the rest is no newer).
    assert stored.agent.last_status_at == before and stored.agent.last_status.get("target_host") == TARGET
    rows = [r for r in world.audit.rows if r["action"] == "relay_reboot_offset_set"]
    assert rows[-1]["details"] == {"name": "ru2", "minutes": 125, "ok": True, "applied": True}
    with pytest.raises(InvalidOperation):
        await world.service.set_reboot_offset(ADMIN, relay.id, 361)


async def test_an_agent_that_does_not_know_the_request_is_named(world: Any) -> None:
    relay = await _paired(world, "ru2")

    async def old(host: str, port: int, request: str, **kw: Any) -> AgentReply:
        return AgentReply(2, {"ok": False, "error": "refused: not an agent command"})

    world.client.call = old
    with pytest.raises(RelayAgentError) as caught:
        await world.service.set_reboot_offset(ADMIN, relay.id, 60)
    assert caught.value.key == "relay_reboot_agent_old"


async def test_auto_puts_every_relay_in_order_and_skips_what_is_there(world: Any) -> None:
    a = await _paired(world, "ru2")
    b = await _paired(world, "ru3")
    await world.service.set_reboot_offset(ADMIN, a.id, 200)
    world.sent.clear()
    stages = StageLog()
    pushes = await world.service.auto_reboot_offsets(ADMIN, on_stage=stages)
    assert stages == [("relays", 0, 2), ("relays", 1, 2)]
    assert [(p.relay.id, p.minutes, p.unchanged, p.outcome is not None) for p in pushes] == [
        (a.id, 30, False, True), (b.id, 60, True, False)]
    assert world.sent == ["reboot-offset-set minutes=30"]


async def test_the_card_shows_the_slot_and_what_is_wrong(world: Any) -> None:
    from bot.relays import reboot_lines

    status = reboot_status_of({"reboot": _facts(90)})
    lines = reboot_lines(status)
    assert len(lines) == 1 and "05:30 МСК (02:30 UTC)" in lines[0] and "20.12 05:30 МСК" in lines[0]
    lines = reboot_lines(reboot_status_of({"reboot": _facts(90, calendar="01:30", enabled="disabled")}))
    assert any("04:30 МСК (01:30 UTC)" in ln for ln in lines) and any("disabled/active" in ln for ln in lines)
    invalid = reboot_status_of({"reboot": {**_facts(30), "offset_min": None, "source": "invalid", "time": None}})
    assert reboot_lines(invalid) == [t("relay_reboot_warn_invalid")]
    not_installed = reboot_status_of({"reboot": {**_facts(30), "timer": {"load": "not-found"}, "source": "default"}})
    assert reboot_lines(not_installed) == [t("relay_agent_status_reboot_not_installed", time="04:30 МСК (01:30 UTC)", offset=30,
                                             default=t("relay_agent_status_reboot_default"))]
    assert reboot_lines(None) == []


import bot.handlers.admin_relays as panel  # noqa: E402
from bot.fsm.states import AdminRelayStates  # noqa: E402
from bot.keyboards.admin_relays import relay_card_keyboard  # noqa: E402
from test_relay_admin import _Callback, _Message, _State, _Users  # noqa: E402


class _Chat(_Message):
    def __init__(self, text: str | None = None) -> None:
        super().__init__(text)
        self.replies: list[_Message] = []

    async def answer(self, text: str, reply_markup: Any = None, **kwargs: object) -> _Message:  # type: ignore[override]
        reply = _Message()
        reply.sent.append((text, reply_markup))
        self.replies.append(reply)
        return reply


def _buttons(markup: Any) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row]


@pytest.fixture
def panel_services(world: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    async def allow(*args: object, **kwargs: object) -> bool:
        return True

    monkeypatch.setattr(panel, "ensure_private_callback", allow)
    monkeypatch.setattr(panel, "ensure_private_message", allow)
    return SimpleNamespace(users=_Users(), relays=world.service)


async def test_the_screen_and_the_whole_flow(world: Any, panel_services: Any) -> None:
    relay = await _paired(world, "ru2")
    stored = await world.relay_repo.get_by_id(relay.id)
    assert f"admin:relay:{relay.id}:ag:rbt" in _buttons(relay_card_keyboard(stored))
    screen = _Callback(f"admin:relay:{relay.id}:ag:rbt")
    await panel.relay_reboot(screen, _State(), panel_services)  # type: ignore[arg-type]
    assert "ru2" in screen.message.last_text and "01:30" in screen.message.last_text
    assert _buttons(screen.message.sent[-1][1]) == [f"admin:relay:{relay.id}:ag:rbt:set",
                                                    f"admin:relay:{relay.id}:ag:rbt:auto", f"admin:relay:{relay.id}"]
    state = _State()
    await panel.relay_reboot_set(_Callback(f"admin:relay:{relay.id}:ag:rbt:set"), state, panel_services)  # type: ignore[arg-type]
    assert state.state == AdminRelayStates.reboot_offset and state.data["relay_id"] == relay.id
    bad = _Chat("400")
    await panel.relay_reboot_input(bad, state, panel_services)  # type: ignore[arg-type]
    assert "360" in bad.replies[-1].sent[-1][0] and state.state == AdminRelayStates.reboot_offset
    chat = _Chat("150")
    await panel.relay_reboot_input(chat, state, panel_services)  # type: ignore[arg-type]
    assert state.state is None
    text = chat.replies[-1].sent[-1][0]
    assert t("relay_reboot_done", name="ru2", time="06:30 МСК (03:30 UTC)", minutes=150, days=t("reboot_days")) in text
    assert world.sent[-1] == "reboot-offset-set minutes=150"
    # «Отмена» leads back to the screen, which ends the typed step.
    state = _State()
    await state.set_state(AdminRelayStates.reboot_offset)
    await panel.relay_reboot(_Callback(f"admin:relay:{relay.id}:ag:rbt"), state, panel_services)  # type: ignore[arg-type]
    assert state.state is None


async def test_an_older_agent_is_told_on_the_button(world: Any, panel_services: Any) -> None:
    world.client.replies["hello"] = _hello(agent="10")
    relay = await _paired(world, "ru2")
    screen = _Callback(f"admin:relay:{relay.id}:ag:rbt")
    await panel.relay_reboot(screen, _State(), panel_services)  # type: ignore[arg-type]
    assert f"admin:relay:{relay.id}:ag:rbt:set" not in _buttons(screen.message.sent[-1][1])
    state = _State()
    callback = _Callback(f"admin:relay:{relay.id}:ag:rbt:set")
    await panel.relay_reboot_set(callback, state, panel_services)  # type: ignore[arg-type]
    assert callback.alerts and "«⬆️" in callback.alerts[0] and state.state is None


async def test_auto_for_all_relays(world: Any, panel_services: Any) -> None:
    first = await _paired(world, "ru2")
    second = await _paired(world, "ru3")
    await world.service.set_reboot_offset(ADMIN, second.id, 10)
    callback = _Callback(f"admin:relay:{first.id}:ag:rbt:auto")
    await panel.relay_reboot_auto(callback, _State(), panel_services)  # type: ignore[arg-type]
    text = callback.message.last_text
    assert t("relay_reboot_auto_unchanged", name=f"{first.label} · {first.name}", time="04:30 МСК (01:30 UTC)") in text
    assert t("relay_reboot_auto_set", name=f"{second.label} · {second.name}", time="05:00 МСК (02:00 UTC)", minutes=60) in text

    async def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("the database is locked")

    world.service.auto_reboot_offsets = broken
    failed = _Callback(f"admin:relay:{first.id}:ag:rbt:auto")
    await panel.relay_reboot_auto(failed, _State(), panel_services)  # type: ignore[arg-type]
    assert failed.message.last_text.startswith("❌ "), "«работаю…» never stays hanging"
