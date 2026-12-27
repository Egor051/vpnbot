"""The wizard's «repair» mode (scripts/wizard/vpn-bot-wizard-repair, docs/repair.md) on a fake host:
what the self-check offers for an item, and one action of the fixed list for it. systemd, ufw, the
journal and apt are stubs on a state directory; VPN_BOT_WIZARD_SELFTEST keeps the rest under
tmp_path."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import os
import sqlite3
import stat
import sys
import tarfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from test_wizard_helpers import LAUNCHER, Host

from services.wizard import parse_status

pytestmark = pytest.mark.timeout(120)

SECRET = "123456789:BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
SYSTEMCTL = r'''
last="${@: -1}"
drop() { grep -v "^$1 " "$SD/failed" > "$SD/failed.new" 2>/dev/null; mv "$SD/failed.new" "$SD/failed"; }
up() { if [ -f "$SD/breaks-$1" ]; then echo failed > "$SD/state-$1"; echo "$1 loaded failed failed x" >> "$SD/failed"; exit 1; fi
       echo active > "$SD/state-$1"; }
case "$*" in
  "--failed"*) cat "$SD/failed" 2>/dev/null || true ;;
  "show -p User vpn-bot.service") echo "User=$(cat "$SD/user" 2>/dev/null)" ;;
  "show "*) echo "LoadState=$(cat "$SD/load-$last" 2>/dev/null || echo loaded)"
            echo "ActiveState=$(cat "$SD/state-$last" 2>/dev/null || echo inactive)"
            echo "Type=simple"; echo "Result=success" ;;
  "reset-failed "*) drop "$last" ;;
  "start --no-block "*) : ;;
  "start "*|"restart "*) up "$last" ;;
  "is-enabled "*) cat "$SD/enabled-$2" 2>/dev/null || { echo disabled; exit 1; } ;;
  "stop warp-routes.service "*) [ -f "$SD/held" ] || rm -f "$SD/egress" ;;
  "list-units"*|"is-active "*|"stop "*) : ;;
  *) echo "unexpected: $*"; exit 1 ;;
esac
'''
UFW = r'''
case "$1" in
  listeners) cat "$SD/listeners" 2>/dev/null || { echo "listener=ok|tcp|443|*|xray: allowed"; echo "listeners=ok"; } ;;
  plan) cat "$SD/ufw-plan" ;;
  apply) cat "$SD/ufw-apply" 2>/dev/null; exit "$(cat "$SD/ufw-rc" 2>/dev/null || echo 0)" ;;
esac
'''


class RepairHost(Host):
    def __init__(self, tmp: Path) -> None:
        super().__init__(tmp)
        self.sd = self.bin.parent
        self.app = self.file("/opt/vpn-service")
        self.stub("systemctl", SYSTEMCTL)
        self.stub("vpn-bot-ufw-apply", UFW)
        self.stub("vpn-bot-db-perms", f'chmod 700 "{self.app}/data"; chmod 600 "{self.app}/data/vpn.db"\n')
        self.stub("git", 'cat "$SD/dirty" 2>/dev/null || true\n')
        self.stub("journalctl", 'case "$*" in *-u*) cat "$SD/journal" 2>/dev/null || true ;; esac\n')
        self.stub("apt-get", f'rm -f "{self.file("/var/cache/apt/archives")}"/*.deb\n')
        self.stub("ip", 'case "$*" in *"route get"*) echo "192.0.2.1 dev $(cat "$SD/egress" 2>/dev/null || echo eth0)" ;; esac\n')
        self.say("failed", "")

    def say(self, name: str, text: str) -> None:
        (self.sd / name).write_text(text, encoding="utf-8")

    def fail(self, *units: str) -> None:
        self.say("failed", "".join(f"{unit} loaded failed failed A unit\n" for unit in units))

    def warp(self, enabled: int = 1) -> None:
        self.file("/etc/amnezia").mkdir(parents=True, exist_ok=True)
        self.file("/etc/amnezia/out-warp.conf").write_text("[Interface]\nAddress = 198.51.100.7/32\n", encoding="utf-8")
        with sqlite3.connect(self.app / "data" / "vpn.db") as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS warp_settings (id INTEGER PRIMARY KEY, enabled INTEGER)")
            conn.execute("INSERT OR REPLACE INTO warp_settings VALUES (1, ?)", (enabled,))
        conn.close()

    def start(self, run: int, phase: str, action: str, unit: str = "", origin: int = 0) -> Any:
        return self.launcher("run", "--mode", "repair", "--run", str(run), "--phase", phase, "--param", f"action={action}",
                             "--param", f"unit={unit}", "--param", f"origin={origin}")

    def repair(self, action: str, unit: str = "", run: int = 5) -> Any:
        """Plan and execute."""
        plan = self.start(run, "plan", action, unit)
        assert plan.returncode == 0, self.last(run)
        return self.start(run, "execute", action, unit)

    def last(self, run: int = 5) -> str:
        return next((str(e.get("text")) for e in reversed(self.events(run)) if e["event"] == "result"), "")

    def said(self, run: int = 5) -> str:
        return "\n".join(str(e.get("text")) for e in self.events(run) if e["event"] == "result")

    def outcome(self, run: int = 5) -> str:
        return next(str(e.get("outcome")) for e in reversed(self.events(run)) if e["event"] == "finished")

    def items(self, run: int = 5) -> dict[str, dict[str, Any]]:
        return {e["key"]: e for e in self.events(run) if e["event"] == "item"}

    def selfcheck(self, run: int = 1) -> dict[str, dict[str, Any]]:
        assert self.launcher("run", "--mode", "selfcheck", "--run", str(run), "--phase", "execute").returncode == 0
        return self.items(run)

    def changed_units(self) -> list[str]:
        return [line for line in self.calls_of("systemctl") if line.split()[1] in ("start", "restart", "stop")]


@pytest.fixture
def host(tmp_path: Path) -> RepairHost:
    return RepairHost(tmp_path)


# --------------------------------------------------------------------------- #
# What the self-check says about an item
# --------------------------------------------------------------------------- #
def test_a_healthy_host_offers_nothing(host: RepairHost) -> None:
    assert not [key for key, item in host.selfcheck().items() if "fix" in item or "units" in item]


def test_every_failed_unit_says_whose_it_is_and_why_it_fell(host: RepairHost) -> None:
    host.fail("xray.service", "cups.service", "systemd-networkd.service", "ssh.service", "warp-routes.service",
              "even-day-reboot.service", "dbus.service")
    host.say("journal", f"starting\nbad token {SECRET}\n")
    units = {u["unit"]: u for u in host.selfcheck()["failed_units"]["units"]}
    assert {name: u["class"] for name, u in units.items()} == {
        "xray.service": "managed", "cups.service": "foreign", "systemd-networkd.service": "protected", "ssh.service": "protected",
        "warp-routes.service": "warp", "even-day-reboot.service": "foreign", "dbus.service": "protected"}
    assert units["xray.service"]["why"][0] == "starting"
    assert SECRET not in json.dumps(host.events(1)), "a secret in the journal stays on the host"


def test_the_items_name_what_repairs_them(host: RepairHost) -> None:
    host.root.chmod(0o700)
    (host.app / ".env").write_text("RELAY_ENABLED=true\n", encoding="utf-8")
    (host.app / ".env").chmod(0o666)
    host.file("/usr/local/sbin/helper-a").write_text("old\n", encoding="utf-8")
    host.say("listeners", "listener=FAIL|tcp|9000|*|nc listens\nlisteners=fail\n")
    host.stub("openssl", 'echo "notAfter=Jan  1 00:00:00 2020 GMT"\n')
    host.file("/etc/hysteria").mkdir(parents=True)
    host.file("/etc/hysteria/cert.pem").write_text("x", encoding="utf-8")
    items = host.selfcheck()
    host.root.chmod(0o755)
    fixes = {key.partition(":")[0]: item.get("fix") for key, item in items.items() if item["level"] != "green"}
    assert fixes["root_dir"] == ["root_dir"] and fixes["perms"] == ["perms"] and fixes["helpers"] == ["helpers"]
    assert fixes["listeners"] == ["ufw"] and fixes["legacy_env"] == ["legacy_env"] and fixes["cert"] == ["cert"]


# --------------------------------------------------------------------------- #
# Units
# --------------------------------------------------------------------------- #
def test_our_failed_unit_starts_and_its_item_is_checked_again(host: RepairHost) -> None:
    host.fail("xray.service", "cups.service")
    done = host.repair("unit_start", "xray.service")
    assert done.returncode == 0 and host.outcome() == "succeeded", host.last()
    assert host.changed_units() == ["systemctl start xray.service"]
    again = host.items()["failed_units"]
    assert [u["unit"] for u in again["units"]] == ["cups.service"], "the other one stays in the report"
    assert set(host.items()) == {"failed_units"}, "only this item is checked"


def test_a_unit_that_falls_again_shows_the_end_of_its_journal(host: RepairHost) -> None:
    host.fail("xray.service")
    host.say("breaks-xray.service", "")
    host.say("journal", f"reading the config\nunknown field, token {SECRET}\n")
    assert host.repair("unit_start", "xray.service").returncode != 0
    said = next(str(e["text"]) for e in host.events(5) if e["event"] == "result" and e.get("verdict") == "failed")
    assert "did not start" in said and "unknown field" in said and SECRET not in said


@pytest.mark.parametrize("unit", ["ssh.service", "ssh.socket", "systemd-networkd.service", "systemd-resolved.service", "dbus.service",
                                  "even-day-reboot.service", "cups.service", "vpn-bot.service", "awg-quick@out-warp.service"])
def test_a_unit_that_is_not_ours_to_start_is_refused(host: RepairHost, unit: str) -> None:
    host.fail(unit)
    assert host.start(5, "plan", "unit_start", unit).returncode != 0
    assert "Nothing was changed" in host.last() and host.changed_units() == []


def test_only_the_timer_of_the_periodic_reboot_may_start(host: RepairHost) -> None:
    (host.app / "deploy").mkdir()
    (host.app / "deploy" / "managed-units.list").write_text("even-day-reboot.timer  # the timer\neven-day-reboot.service\n", encoding="utf-8")
    host.fail("even-day-reboot.timer", "even-day-reboot.service")
    assert host.repair("unit_start", "even-day-reboot.timer").returncode == 0, host.last()
    assert host.start(6, "plan", "unit_start", "even-day-reboot.service").returncode != 0
    assert host.changed_units() == ["systemctl start even-day-reboot.timer"]


def test_somebody_elses_unit_only_loses_its_mark(host: RepairHost) -> None:
    host.fail("cups.service")
    assert host.repair("unit_reset", "cups.service").returncode == 0, host.last()
    assert host.changed_units() == [] and "systemctl reset-failed cups.service" in host.calls_of("systemctl")
    assert host.items()["failed_units"]["level"] == "green"


@pytest.mark.parametrize("unit", ["xray", "../x.service", "a b.service", "x.service;reboot", "-x.service", "$(reboot).service"])
def test_a_name_that_is_no_unit_never_reaches_the_helper(host: RepairHost, unit: str) -> None:
    done = host.run([str(LAUNCHER), "launch", "--mode", "repair", "--run", "5", "--phase", "plan", "--param", "action=unit_start",
                     "--param", f"unit={unit}"])
    assert done.returncode == 2 and host.calls_of("systemd-run") == []


# --------------------------------------------------------------------------- #
# Permissions and helpers
# --------------------------------------------------------------------------- #
def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_the_spare_bits_go_and_the_contents_stay(host: RepairHost) -> None:
    env = host.app / ".env"
    before = env.read_bytes()
    env.chmod(0o666)
    (host.app / "data" / "vpn.db").chmod(0o644)
    assert host.repair("perms").returncode == 0, host.last()
    assert mode(env) == 0o640 and mode(host.app / "data" / "vpn.db") == 0o600 and env.read_bytes() == before
    assert host.items()["perms"]["level"] == "green"


def test_perms_that_do_not_take_are_given_back(host: RepairHost) -> None:
    env = host.app / ".env"
    env.chmod(0o666)
    host.stub("vpn-bot-db-perms", 'echo "refused"; exit 2\n')
    assert host.repair("perms").returncode != 0
    assert host.outcome() == "rolled_back" and mode(env) == 0o666
    assert host.items()["perms"]["level"] == "red", "the report shows what is there now"


def test_the_check_after_a_rollback_takes_the_place_of_the_one_before_it(host: RepairHost) -> None:
    """The check of a failed repair and the one after its rollback are both in the run's status."""
    (host.app / "data" / "vpn.db").chmod(0o644)
    host.stub("vpn-bot-db-perms", "exit 0\n")  # it says yes and does nothing
    assert host.repair("perms").returncode != 0
    assert host.outcome() == "rolled_back"
    events = host.events(5)
    assert [e["key"] for e in events if e["event"] == "item"].count("perms") == 2
    assert [(i.key, i.level) for i in parse_status("\n".join(map(json.dumps, events))).items] == [("perms", "red")]


def test_the_databases_own_modes_come_back_too(host: RepairHost) -> None:
    db = host.app / "data" / "vpn.db"
    db.chmod(0o644)
    was = mode(db.parent)
    host.stub("vpn-bot-db-perms", f'chmod 700 "{db.parent}"; chmod 600 "{db}"; echo "refused"; exit 2\n')
    assert host.repair("perms").returncode != 0
    assert host.outcome() == "rolled_back" and (mode(db), mode(db.parent)) == (0o644, was)


def _elsewhere(host: RepairHost, contents: bytes = b"SQLite format 3\0rest") -> Path:
    """docs/operations.md: DB_PERMS_DATA_ROOT in .env; the helper takes it from its environment."""
    db = host.file("/srv/vpnbot/vpn.db")
    db.parent.mkdir(parents=True)
    db.write_bytes(contents)
    db.chmod(0o644)
    env = host.app / ".env"
    env.write_text(env.read_text(encoding="utf-8") + "DB_PATH=/srv/vpnbot/vpn.db\nDB_PERMS_DATA_ROOT=/srv/vpnbot\n", encoding="utf-8")
    host.stub("vpn-bot-db-perms", f'[ "$DB_PATH $DB_PERMS_DATA_ROOT" = "/srv/vpnbot/vpn.db /srv/vpnbot" ] || exit 2\nchmod 700 "{db.parent}"; chmod 600 "{db}"\n')
    return db


@pytest.mark.parametrize("others", [pytest.param(False, id="roots_env"), pytest.param(True, id="anybodys_env")])
def test_a_database_kept_elsewhere_is_named_in_the_plan_and_told_to_the_helper(host: RepairHost, others: bool) -> None:
    db = _elsewhere(host)
    (host.app / ".env").chmod(0o666 if others else 0o640)
    assert host.start(5, "plan", "perms").returncode == 0, host.last()
    plan = next(str(e["text"]) for e in host.events(5) if e["event"] == "plan")
    assert "/srv/vpnbot/vpn.db" in plan and ("Not only root could change .env" in plan) is others
    assert host.start(5, "execute", "perms").returncode == 0, host.last()
    assert mode(db) == 0o600 and mode(db.parent) == 0o700


def test_the_place_that_was_confirmed_is_the_one_that_changes(host: RepairHost) -> None:
    """Whoever could write .env until this repair names another place after the plan."""
    db = _elsewhere(host)
    assert host.start(5, "plan", "perms").returncode == 0, host.last()
    env = host.app / ".env"
    env.write_text(env.read_text(encoding="utf-8").replace("/srv/vpnbot", "/etc/ssh"), encoding="utf-8")
    assert host.start(5, "execute", "perms").returncode != 0
    assert "done; checking" in host.said(), "the helper was told /srv/vpnbot"
    assert host.outcome() == "rolled_back" and mode(db) == 0o644, "and the check sees that .env says another place"


def test_a_place_that_is_no_database_is_refused(host: RepairHost) -> None:
    db = _elsewhere(host, b"root:x:0:0:root:/root:/bin/bash\n")
    (host.app / ".env").chmod(0o666)
    assert host.start(5, "plan", "perms").returncode != 0
    assert "that is no database" in host.last() and mode(db) == 0o644 and host.calls_of("vpn-bot-db-perms") == []


def test_helpers_come_back_from_a_clean_checkout_with_the_registrys_mode(host: RepairHost) -> None:
    (host.app / "scripts" / "deploy.sh").write_text(
        'OUT_OF_REPO_HELPERS=(\n  "scripts/helper-a|/usr/local/sbin/helper-a|required"\n'
        '  "scripts/helper-b|/usr/local/sbin/helper-b|required|main||0700"\n)\n', encoding="utf-8")
    (host.app / "scripts" / "helper-b").write_text("b\n", encoding="utf-8")
    a, b = host.file("/usr/local/sbin/helper-a"), host.file("/usr/local/sbin/helper-b")
    a.write_text("old\n", encoding="utf-8")
    assert host.repair("helpers").returncode == 0, host.last()
    assert a.read_text(encoding="utf-8") == "#!/bin/sh\necho a\n" and mode(a) == 0o755
    assert b.read_text(encoding="utf-8") == "b\n" and mode(b) == 0o700


def test_helpers_are_not_taken_from_changed_files(host: RepairHost) -> None:
    host.file("/usr/local/sbin/helper-a").write_text("old\n", encoding="utf-8")
    host.say("dirty", " M scripts/helper-a\n")
    assert host.start(5, "plan", "helpers").returncode != 0
    assert "scripts/helper-a" in host.last() and host.file("/usr/local/sbin/helper-a").read_text(encoding="utf-8") == "old\n"


def test_a_helper_that_was_a_link_is_a_link_again_after_a_failure(host: RepairHost) -> None:
    mine = host.file("/root/helper-a.mine")
    mine.parent.mkdir(parents=True, exist_ok=True)
    mine.write_text("mine\n", encoding="utf-8")
    link = host.file("/usr/local/sbin/helper-a")
    link.unlink(missing_ok=True)
    link.symlink_to(mine)
    (host.app / "data" / "vpn.db").chmod(0o644)
    host.stub("vpn-bot-db-perms", "exit 1\n")
    assert host.repair("safe").returncode != 0
    assert host.events(5)[-1]["outcome"] == "rolled_back", host.said()
    assert link.is_symlink() and link.read_text(encoding="utf-8") == mine.read_text(encoding="utf-8") == "mine\n"


@pytest.mark.parametrize("how", ["edited", "committed"])
def test_helpers_changed_after_the_plan_are_not_installed(host: RepairHost, how: str) -> None:
    """Edited by hand (git says so), or another version than the one the plan was made of."""
    old = host.file("/usr/local/sbin/helper-a")
    old.write_text("old\n", encoding="utf-8")
    assert host.start(5, "plan", "helpers").returncode == 0
    (host.app / "scripts" / "helper-a").write_text("half of an edit\n", encoding="utf-8")
    host.say("dirty", " M scripts/helper-a\n" if how == "edited" else "")
    assert host.start(5, "execute", "helpers").returncode != 0
    assert old.read_text(encoding="utf-8") == "old\n"
    assert ("changed by hand" if how == "edited" else "changed since the plan was shown") in host.said()


def test_the_permissions_are_set_by_the_helper_that_was_just_repaired(host: RepairHost) -> None:
    """The one that sets them may be the broken one."""
    good = f'#!/bin/bash\nchmod 700 "{host.app}/data"; chmod 600 "{host.app}/data/vpn.db"\n'
    (host.app / "scripts" / "deploy.sh").write_text(
        'OUT_OF_REPO_HELPERS=(\n  "scripts/vpn-bot-db-perms|/usr/local/sbin/vpn-bot-db-perms|required"\n)\n', encoding="utf-8")
    (host.app / "scripts" / "vpn-bot-db-perms").write_text(good, encoding="utf-8")
    installed = host.file("/usr/local/sbin/vpn-bot-db-perms")
    installed.write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
    installed.chmod(0o755)
    host.stub("vpn-bot-db-perms", f'exec bash "{installed}"\n')
    (host.app / "data" / "vpn.db").chmod(0o644)
    assert host.repair("safe").returncode == 0, host.said()
    assert installed.read_text(encoding="utf-8") == good and mode(host.app / "data" / "vpn.db") == 0o600


def test_the_two_safe_repairs_go_in_one_run(host: RepairHost) -> None:
    (host.app / ".env").chmod(0o666)
    host.file("/usr/local/sbin/helper-a").write_text("old\n", encoding="utf-8")
    assert host.repair("safe").returncode == 0, host.last()
    assert {key: item["level"] for key, item in host.items().items()} == {"perms": "green", "helpers": "green"}


def test_one_safe_repair_that_is_not_needed_is_left_out(host: RepairHost) -> None:
    host.file("/usr/local/sbin/helper-a").write_text("old\n", encoding="utf-8")
    assert host.repair("safe").returncode == 0, host.last()
    assert host.calls_of("vpn-bot-db-perms") == []


def test_nothing_to_repair_is_said(host: RepairHost) -> None:
    for run, action in enumerate(("perms", "helpers", "safe", "root_dir"), 5):
        assert host.start(run, "plan", action).returncode != 0
        assert "nothing to repair" in host.last(run)


# --------------------------------------------------------------------------- #
# The firewall
# --------------------------------------------------------------------------- #
def ufw_plan(*lines: str) -> str:
    return "\n".join(["ufw=present", "active=yes", "policy=incoming|deny|deny", *lines, "deadman=none",
                      "summary=ok=1 add=0 adopt=0 delete=0 keep=0 warn=0 policy_changes=0 enable=no listener_failures=0", ""])


def test_the_firewall_is_converged_by_its_own_helper(host: RepairHost) -> None:
    host.say("ufw-plan", ufw_plan("rule=add|xray|-|allow 443/tcp|the module is on", "rule=ok|ssh|yes|allow 22/tcp|x",
                                  "listener=FAIL|tcp|9000|*|nc listens on 9000"))
    assert host.repair("ufw").returncode == 0, host.last()
    assert host.calls_of("vpn-bot-ufw-apply").count("vpn-bot-ufw-apply apply") == 1
    plan = next(e["text"] for e in host.events(5) if e["event"] == "plan")
    assert "allow 443/tcp" in plan and "allow 22/tcp" not in plan and "9000/tcp" in plan
    assert "9000/tcp" in host.last(), "a listener nobody knows stays, and it is said why"


@pytest.mark.parametrize(("lines", "said"), [
    pytest.param(("listener=FAIL|tcp|9000|*|nc",), "9000/tcp", id="only_a_foreign_listener"),
    pytest.param(("rule=add|xray|-|allow 443/tcp|x", "deadman=PENDING CONFIRM (reverts at …)"), "already waits", id="a_change_waits"),
    pytest.param((), "nothing to repair", id="nothing"),
])
def test_the_firewall_is_left_alone(host: RepairHost, lines: tuple[str, ...], said: str) -> None:
    text = ufw_plan(*lines)
    host.say("ufw-plan", text.replace("deadman=none\n", "") if any("deadman" in line for line in lines) else text)
    assert host.start(5, "plan", "ufw").returncode != 0
    assert said in host.last() and "vpn-bot-ufw-apply apply" not in host.calls_of("vpn-bot-ufw-apply")


def test_a_firewall_that_did_not_take_everything_is_a_failure(host: RepairHost) -> None:
    host.say("ufw-plan", ufw_plan("rule=add|xray|-|allow 443/tcp|x"))
    host.say("ufw-apply", "vpn-bot-ufw-apply: FAIL: ufw allow 443/tcp failed (rc 1)\n")
    host.say("ufw-rc", "4")
    assert host.repair("ufw").returncode != 0
    assert any("443/tcp failed" in str(e.get("text")) for e in host.events(5) if e["event"] == "result")


# --------------------------------------------------------------------------- #
# WARP
# --------------------------------------------------------------------------- #
def answer(host: RepairHost, reply: dict[str, Any], run: int = 5, asks: int = 1,
           doing: Callable[[str], None] = lambda what: None) -> threading.Thread:
    """The bot: answers the helper's first *asks* asks, *doing* what each asks for."""
    def work() -> None:
        deadline = time.monotonic() + 20
        done = 0
        while time.monotonic() < deadline and done < asks:
            found = [e for e in host.events(run) if e["event"] == "ask"]
            if len(found) > done:
                ask = found[done]
                doing(str(ask["what"]))
                directory = host.file("/run/vpn-bot/wizard")
                directory.mkdir(parents=True, exist_ok=True)
                directory.chmod(0o700)
                path = directory / f"{run}.{ask['nonce']}.json"
                fd = os.open(path.with_suffix(".tmp"), os.O_WRONLY | os.O_CREAT, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump({**reply, "run": run, "nonce": ask["nonce"], "what": ask["what"]}, fh)
                path.with_suffix(".tmp").rename(path)
                done += 1
            time.sleep(0.02)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread


def test_warp_comes_up_only_through_its_routes(host: RepairHost) -> None:
    host.warp()
    host.fail("warp-routes.service", "awg-quick@out-warp.service")
    host.say("enabled-vpn-bot-warp-split.service", "enabled\n")
    host.start(5, "plan", "warp_routes")
    host.start(5, "execute", "warp_routes")
    assert host.changed_units() == ["systemctl restart warp-routes.service", "systemctl start vpn-bot-warp-split.service",
                                    "systemctl start --no-block warp-routes-reassert.service"]
    assert not [line for line in host.calls.read_text(encoding="utf-8").splitlines() if line.startswith("awg-quick")]


@pytest.mark.parametrize(("fallen", "repaired"), [
    pytest.param("cups.service", True, id="somebody_elses"),
    pytest.param("warp-failsafe.service", False, id="warps_own"),
])
def test_only_warps_own_units_have_a_say_in_its_repair(host: RepairHost, fallen: str, repaired: bool) -> None:
    host.warp()
    host.say("load-vpn-bot-warp-split.service", "not-found")
    host.stub("awg", 'echo 0xca6c\n')
    host.stub("iptables", 'echo "-A POSTROUTING -s 10.0.0.0/24 -o out-warp -j MASQUERADE"\n')
    host.stub("ip", """case "$*" in
  *"route get"*) echo "192.0.2.1 dev eth0" ;;
  *"route show"*) echo "default dev out-warp scope link" ;;
  *"rule show"*) echo "100: from 10.0.0.0/24 lookup 51820" ;;
esac
""")
    assert host.start(5, "plan", "warp_routes").returncode == 0, host.last()
    host.stub("systemctl", SYSTEMCTL.replace('"reset-failed "*) drop "$last"', '"reset-failed "*) :'))
    host.fail(fallen)
    assert (host.start(5, "execute", "warp_routes").returncode == 0) is repaired, host.said()
    assert host.items()["failed_units"]["level"] == "red", "the report still names it"
    assert repaired or "warp-failsafe.service is marked as failed" in host.said()


def test_a_tunnel_that_takes_the_hosts_own_traffic_is_stopped_again(host: RepairHost) -> None:
    host.warp()
    host.fail("warp-routes.service")
    host.say("egress", "out-warp")
    assert host.repair("warp_routes").returncode != 0
    assert host.changed_units()[-1] == "systemctl stop warp-routes.service awg-quick@out-warp.service"
    assert any("the server stays reachable" in str(e.get("text")) for e in host.events(5) if e["event"] == "result")


def test_a_tunnel_that_cannot_be_stopped_is_not_called_stopped(host: RepairHost) -> None:
    host.warp()
    host.fail("warp-routes.service")
    host.say("egress", "out-warp")
    host.say("held", "")
    host.stub("awg-quick", ":\n")
    assert host.repair("warp_routes").returncode != 0
    assert "could not be stopped" in host.said() and "the server stays reachable" not in host.said()


@pytest.mark.parametrize("obeys", [pytest.param(True, id="the_bot_stops_it"), pytest.param(False, id="the_helper_stops_it")])
def test_the_bots_own_tunnel_does_not_keep_the_hosts_traffic(host: RepairHost, obeys: bool) -> None:
    """The same guard for a tunnel without warp-routes.service."""
    host.warp()
    host.say("load-warp-routes.service", "not-found")
    host.stub("awg-quick", '[ "$1" = down ] && rm -f "$SD/egress"\n')

    def bot(what: str) -> None:
        if what == "warp_restart":
            host.say("egress", "out-warp")
        elif obeys:
            (host.sd / "egress").unlink()

    assert host.start(5, "plan", "warp_routes").returncode == 0, host.last()
    thread = answer(host, {"ok": True}, asks=2, doing=bot)
    assert host.start(5, "execute", "warp_routes").returncode != 0
    thread.join(timeout=20)
    assert [e["what"] for e in host.events(5) if e["event"] == "ask"] == ["warp_restart", "warp_off"]
    assert len(host.calls_of("awg-quick")) == (0 if obeys else 1) and not (host.sd / "egress").exists()
    assert "the server stays reachable" in host.said()


def test_a_configuration_at_a_path_of_its_own_is_warp_too(host: RepairHost) -> None:
    host.warp()
    host.file("/etc/amnezia/out-warp.conf").rename(host.file("/etc/amnezia/mine.conf"))
    host.say("load-warp-routes.service", "not-found")
    assert host.start(5, "plan", "warp_routes").returncode != 0 and "not set up" in host.last()
    with (host.app / ".env").open("a", encoding="utf-8") as fh:
        fh.write("\nWARP_CONFIG_PATH=/etc/amnezia/mine.conf\n")
    assert host.start(6, "plan", "warp_routes").returncode == 0, host.last(6)


def test_warp_switched_off_in_the_bot_stays_off(host: RepairHost) -> None:
    host.warp(enabled=0)
    host.fail("warp-routes.service")
    for run, action in enumerate(("warp_routes", "warp_split"), 5):
        assert host.start(run, "plan", action).returncode != 0
        assert "switched off in the bot" in host.last(run)
    assert host.changed_units() == []


@pytest.mark.parametrize("action", ["warp_routes", "warp_split"])
def test_warp_switched_off_after_the_plan_stays_off(host: RepairHost, action: str) -> None:
    host.warp()
    host.fail("warp-routes.service")
    assert host.start(5, "plan", action).returncode == 0, host.last()
    host.warp(enabled=0)
    assert host.start(5, "execute", action).returncode != 0
    assert "switched off in the bot" in host.said() and host.changed_units() == []
    assert not [e for e in host.events(5) if e["event"] == "ask"]


def test_a_server_without_a_way_out_is_not_called_repaired(host: RepairHost) -> None:
    host.warp()
    host.fail("warp-routes.service")
    host.say("load-vpn-bot-warp-split.service", "not-found")
    host.stub("awg", 'echo 0xca6c\n')
    host.stub("iptables", 'echo "-A POSTROUTING -s 10.0.0.0/24 -o out-warp -j MASQUERADE"\n')
    host.stub("ip", """case "$*" in
  *"route get"*from*|*"route get"*mark*) echo "192.0.2.1 dev out-warp" ;;
  *"route get"*) echo "RTNETLINK answers: Network is unreachable" >&2; exit 2 ;;
  *"route show"*) echo "default dev out-warp scope link" ;;
  *"rule show"*) echo "100: from 10.0.0.0/24 lookup 51820" ;;
esac
""")
    assert host.repair("warp_routes").returncode != 0
    assert host.items()["egress"]["level"] == "red" and "no route to" in host.items()["egress"]["text"]


@pytest.mark.parametrize("left", [pytest.param(True, id="the_table_stayed"), pytest.param(False, id="the_table_is_right")])
def test_a_split_that_did_not_reach_the_table_is_not_called_repaired(host: RepairHost, left: bool) -> None:
    """vpn-bot-warp-split says yes and changes nothing without a default route of the WAN: a yellow item is left."""
    host.warp()
    host.file("/etc/vpn-bot").mkdir(parents=True, exist_ok=True)
    host.file("/etc/vpn-bot/warp-split.list").write_text("198.51.100.0/24\n", encoding="utf-8")
    host.stub("awg", 'echo 0xca6c\n')
    host.stub("iptables", 'echo "-A POSTROUTING -s 10.0.0.0/24 -o out-warp -j MASQUERADE"\n')
    host.say("table", "default dev out-warp scope link\n198.51.100.0/24 dev out-warp scope link\n")
    host.stub("ip", """case "$*" in
  *"route get"*) echo "192.0.2.1 dev eth0" ;;
  *"route show table"*) cat "$SD/table" ;;
  *"rule show"*) echo "100: from 10.0.0.0/24 lookup 51820" ;;
esac
""")

    def bot(_what: str) -> None:
        if not left:
            host.say("table", "198.51.100.0/24 dev out-warp scope link\n")

    assert host.start(5, "plan", "warp_split").returncode == 0, host.last()
    thread = answer(host, {"ok": True}, doing=bot)
    done = host.start(5, "execute", "warp_split").returncode
    thread.join(timeout=20)
    assert (done != 0) is left, host.said()
    assert host.items()["warp"]["level"] == ("yellow" if left else "green")
    assert ("the check still finds it" in host.said()) is left


def test_a_warning_after_a_whole_self_check_does_not_replace_it() -> None:
    """The restore: its own items, the self-check with its summary, a yellow word of the installer's."""
    item = {"event": "item", "level": "red", "text": "x"}
    events = [{**item, "key": "schema"}, {**item, "key": "disk"}, {"event": "summary", "red": 1}, {**item, "level": "yellow", "key": "xray"}]
    assert [i.key for i in parse_status("\n".join(map(json.dumps, events))).items] == ["schema", "disk", "xray"]


@pytest.mark.parametrize(("action", "what"), [("warp_split", "warp_split"), ("warp_routes", "warp_restart")])
def test_what_the_bot_owns_the_bot_does(host: RepairHost, action: str, what: str) -> None:
    host.warp()
    host.say("load-warp-routes.service", "not-found")
    assert host.start(5, "plan", action).returncode == 0, host.last()
    thread = answer(host, {"ok": False, "text": "the helper refused"})
    assert host.start(5, "execute", action).returncode != 0
    thread.join(timeout=20)
    assert [e["what"] for e in host.events(5) if e["event"] == "ask"] == [what] and host.changed_units() == []
    assert any("the helper refused" in str(e.get("text")) for e in host.events(5) if e["event"] == "result")


# --------------------------------------------------------------------------- #
# Disk, the root directory
# --------------------------------------------------------------------------- #
def archive(path: Path, *names: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "w:gz") as tar:
        for name in names:
            tar.addfile(tarfile.TarInfo(name), io.BytesIO(b""))


def test_the_space_goes_from_the_journal_apt_and_old_copies_only(host: RepairHost) -> None:
    apt = host.file("/var/cache/apt/archives")
    apt.mkdir(parents=True)
    (apt / "a.deb").write_bytes(os.urandom(4096) * 512)
    configs = host.file("/usr/local/etc/xray")
    configs.mkdir(parents=True)
    copies = [configs / f"config.json.2026-12-{day:02d}T101010_0000.{day}.{'n' * 22}.bak" for day in range(1, 14)]
    for number, path in enumerate(copies):
        path.write_text("{}", encoding="utf-8")
        os.utime(path, (1_800_000_000 + number, 1_800_000_000 + number))
    mine = configs / "config.json.before-i-touched-it.bak"
    mine.write_text("{}", encoding="utf-8")
    root = host.file("/var/lib/vpn-bot-wizard/backups")
    for run in range(100, 123):
        archive(root / str(run) / "backup-20261201T000000Z.tar.gz", "etc/xray.json" if run != 101 else "opt/vpn-service/data/vpn.db")
    assert host.repair("disk", run=500).returncode == 0, host.last(500)
    assert not list(apt.glob("*.deb")) and mine.exists()
    assert [p.exists() for p in copies] == [False] * 3 + [True] * 10, "the newest ten stay"
    left = sorted(int(p.parent.name) for p in root.glob("*/backup-*.tar.gz"))
    assert left == [101, *range(103, 123)], "a backup with the database is never touched"


@pytest.fixture
def repair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """The mode's program in this process, on an empty root."""
    monkeypatch.setenv("VPN_BOT_WIZARD_SELFTEST", "1")
    monkeypatch.setenv("VPN_BOT_WIZARD_ROOT", str(tmp_path))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    for name in ("vpn_bot_wizard_lib", "vpn_bot_wizard_selfcheck"):   # what the program itself loads
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
    loader = importlib.machinery.SourceFileLoader("vpn_bot_wizard_repair_under_test", str(LAUNCHER.parent / "vpn-bot-wizard-repair"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, loader.name, module)
    loader.exec_module(module)
    return module


@pytest.mark.parametrize("level", ["green", "yellow", "red"])
def test_the_journal_goes_only_while_space_is_short(repair: ModuleType, monkeypatch: pytest.MonkeyPatch, level: str) -> None:
    """The bot without root may launch this mode by itself: the history of the server is not its to erase."""
    ran: list[list[str]] = []
    ctx = SimpleNamespace(run_id=5, run=lambda argv, **_: (ran.append(argv), (0, ""))[1])
    monkeypatch.setattr(repair, "tree_size", lambda path, pattern="*": 300 * repair.MIB)
    monkeypatch.setattr(repair.selfcheck, "disk_level", lambda: (level, []))
    assert repair.plan_disk(ctx)["todo"] == (["apt"] if level == "green" else ["journal", "apt"])
    repair.do_disk(ctx, {"todo": ["journal"], "copies": [], "old": []}, {})   # a plan made while it was short
    assert bool(ran) == (level != "green")


def test_no_space_to_free_is_said_with_the_way_out(host: RepairHost) -> None:
    assert host.start(5, "plan", "disk").returncode != 0
    assert "hoster" in host.last()


def test_the_root_directory_and_what_it_brought_down(host: RepairHost) -> None:
    host.fail("xray.service", "cups.service")
    host.root.chmod(0o750)
    assert host.repair("root_dir").returncode == 0, host.last()
    assert mode(host.root) == 0o755 and host.changed_units() == ["systemctl start xray.service"]
    assert host.items()["root_dir"]["level"] == "green" and host.items()["failed_units"]["level"] == "red"


def test_a_plan_changes_nothing_and_execute_needs_one(host: RepairHost) -> None:
    host.fail("xray.service")
    assert host.start(5, "execute", "unit_start", "xray.service").returncode != 0
    assert host.changed_units() == []
    assert host.start(6, "plan", "unit_start", "xray.service", origin=3).returncode == 0
    assert host.changed_units() == [] and next(e["of"] for e in host.events(6) if e["event"] == "origin") == 3


# ── the amneziawg kernel module ──────────────────────────────────────────────
OLD, NEW = "6.8.0-48-generic", "6.8.0-51-generic"
DKMS = r'''
case "$1" in
  status) cat "$SD/dkms" 2>/dev/null ;;
  autoinstall) [ -f "$SD/dkms-fails" ] && { echo "Error! Bad return status for module build"; exit 10; }
               [ -d "$MODULES/$3/build" ] || { echo "no headers for $3"; exit 1; }
               echo "amneziawg/1.0.0, $3, x86_64: installed" >> "$SD/dkms" ;;
esac
'''


class ModuleHost(RepairHost):
    """AmneziaWG in use: the server runs OLD, the next reboot boots NEW."""

    def __init__(self, tmp: Path, *, built: tuple[str, ...] = (OLD,), headers: tuple[str, ...] = (OLD, NEW), loaded: bool = True) -> None:
        super().__init__(tmp)
        for path, text in {"/etc/amnezia/amneziawg/awg0.conf": "[Interface]\n", f"/boot/vmlinuz-{OLD}": "", f"/boot/vmlinuz-{NEW}": ""}.items():
            self.file(path).parent.mkdir(parents=True, exist_ok=True)
            self.file(path).write_text(text, encoding="utf-8")
        modules, module = self.file("/lib/modules"), self.file("/sys/module/amneziawg")
        for kernel in (OLD, NEW):
            (modules / kernel).mkdir(parents=True)
        for kernel in headers:
            (modules / kernel / "build").mkdir()
        module.parent.mkdir(parents=True, exist_ok=True)
        if loaded:
            module.mkdir()
        self.say("dkms", "".join(f"amneziawg/1.0.0, {kernel}, x86_64: installed\n" for kernel in built))
        self.stub("uname", f"echo {OLD}\n")
        self.stub("dkms", f'MODULES="{modules}"\n' + DKMS)
        self.stub("modprobe", f'[ -f "$SD/modprobe-fails" ] && {{ echo "modprobe: FATAL: Module amneziawg not found"; exit 1; }}; mkdir -p "{module}"\n')
        self.stub("apt-get", f'[ -f "$SD/apt-fails" ] && {{ echo "E: Unable to locate package"; exit 100; }}\n'
                             f'k="${{@: -1}}"; mkdir -p "{modules}/${{k#linux-headers-}}/build"\n')


def test_a_module_missing_for_the_next_kernel_is_built_before_the_reboot(tmp_path: Path) -> None:
    host = ModuleHost(tmp_path, headers=(OLD,))
    found = host.selfcheck()["module"]
    assert found["level"] == "yellow" and NEW in found["text"] and found["fix"] == ["awg_module"]
    assert host.repair("awg_module").returncode == 0, host.said()
    assert host.outcome() == "succeeded" and host.items()["module"]["level"] == "green"
    plan = next(e["text"] for e in host.events(5) if e["event"] == "plan")
    assert f"linux-headers-{NEW}" in plan and "awg0" not in plan
    assert [c.split()[-1] for c in host.calls_of("apt-get")] == [f"linux-headers-{NEW}"]
    assert not host.calls_of("modprobe") and not host.changed_units(), "the loaded module and the tunnel are left alone"


def test_a_module_that_is_not_loaded_comes_back_with_awg0(tmp_path: Path) -> None:
    host = ModuleHost(tmp_path, built=(), loaded=False)
    host.say("enabled-awg-quick@awg0.service", "enabled\n")
    host.say("state-awg-quick@awg0.service", "failed\n")
    host.fail("awg-quick@awg0.service")
    found = host.selfcheck()["module"]
    assert found["level"] == "red" and found["fix"] == ["awg_module"]
    assert host.repair("awg_module").returncode == 0, host.said()
    assert host.file("/sys/module/amneziawg").is_dir()
    assert host.changed_units() == ["systemctl start awg-quick@awg0.service"], "WARP is not raised past its routes"


@pytest.mark.parametrize(("flag", "words"), [
    ("dkms-fails", "Bad return status"), ("apt-fails", "Unable to locate package"), ("modprobe-fails", "not found"),
])
def test_a_module_that_does_not_build_says_why(tmp_path: Path, flag: str, words: str) -> None:
    host = ModuleHost(tmp_path, built=(), headers=(OLD,), loaded=False)
    host.say(flag, "")
    assert host.repair("awg_module").returncode != 0
    assert words in host.said() and not host.changed_units()


def test_the_module_is_not_built_without_need_or_without_dkms(tmp_path: Path) -> None:
    host = ModuleHost(tmp_path, built=(OLD, NEW))
    assert host.selfcheck()["module"]["level"] == "green"
    assert host.start(5, "plan", "awg_module").returncode != 0 and "loaded already" in host.said()
    host.stub("dkms", "exit 127\n")
    assert host.start(6, "plan", "awg_module").returncode != 0 and "dkms does not answer" in host.said(6)


def test_a_server_without_amneziawg_hears_nothing_of_the_module(tmp_path: Path) -> None:
    assert "module" not in RepairHost(tmp_path).selfcheck()
