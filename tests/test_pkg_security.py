"""Who installs a host's security updates — scripts/vpn-pkg-security (docs/packages.md).

* There and back: ONE file of ours in /etc/apt/apt.conf.d switches off only the automatic
  installation; without it Ubuntu installs again. The state says which choice the host carries out.
* A choice is its time: an older one changes nothing, the same one never undoes the guard.
* Not effective (another file outranks ours): refused, everything as it was.
* THE GUARD, without the bot: a week with security updates waiting and none installed — or a week
  without a usable check — and Ubuntu has them back. An installation in between starts the week
  again; a held package does not count; a wrong clock or a damaged state never puts it off for ever.
* A deploy neither writes nor removes the file; its program and timer are on both roles.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from typing import Any

import pytest

from test_pkg_update_engine import eng

pytestmark = pytest.mark.timeout(60)

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts" / "vpn-pkg-security"


def _module() -> Any:
    loader = SourceFileLoader("vpn_pkg_security", str(HELPER))
    spec = spec_from_loader("vpn_pkg_security", loader)
    assert spec is not None
    module = module_from_spec(spec)
    sys.modules["vpn_pkg_security"] = module
    loader.exec_module(module)
    return module


sec = _module()
DAY = 86400
NOW = 1_766_000_000
# apt reads our file unless a later one outranks it ($ROOTFS/beaten).
APT_CONFIG = """#!/bin/bash
conf="$ROOTFS/etc/apt/apt.conf.d/99vpn-bot-security"
[[ -e "$ROOTFS/apt-broken" ]] && exit 100
if [[ -e "$ROOTFS/off-by-hand" ]] || { [[ -s "$conf" ]] && [[ ! -e "$ROOTFS/beaten" ]]; }; then echo "UU='0'"; else echo "UU='1'"; fi
"""


class SecHost:
    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = tmp / "root"
        self.bin = tmp / "bin"
        for path in (self.bin, self.root / "etc/apt/apt.conf.d", self.root / "usr/bin", self.root / "var/lib/vpn-pkg-update"):
            path.mkdir(parents=True)
        (self.root / "usr/bin/unattended-upgrade").write_text("", encoding="utf-8")
        stub = self.bin / "apt-config"
        stub.write_text(APT_CONFIG, encoding="utf-8")
        stub.chmod(0o755)
        monkeypatch.setenv("ROOTFS", str(self.root))
        self.now = float(NOW)
        self.host = sec.Host(root=str(self.root), resolve=lambda name: str(self.bin / name), clock=lambda: self.now)

    def set(self, owner: str, choice: int = NOW) -> dict[str, Any]:
        return dict(sec.set_owner(self.host, owner, choice))

    def watch(self, *, after: float = 0) -> dict[str, Any]:
        self.now += after
        return dict(sec.watch(self.host))

    def check(self, *packages: tuple[str, str], ok: bool = True, held: tuple[str, ...] = (), at: float | None = None) -> None:
        """The daily check: (name, the installed version) of the security updates, one more that is
        not security."""
        rows = [{"name": n, "from": v, "to": f"{v}.1", "security": True} for n, v in packages]
        rows.append({"name": "vim", "from": "8", "to": "9", "security": False})
        (self.root / "var/lib/vpn-pkg-update/check.json").write_text(json.dumps(
            {"ok": ok, "checked_at": int(self.now if at is None else at), "packages": rows, "held": list(held)}), encoding="utf-8")

    @property
    def conf(self) -> Path:
        return self.root / "etc/apt/apt.conf.d/99vpn-bot-security"

    @property
    def state(self) -> dict[str, Any]:
        return dict(json.loads((self.root / "var/lib/vpn-pkg-update/security.json").read_text(encoding="utf-8")))

    def touch(self, name: str) -> None:
        (self.root / name).write_text("", encoding="utf-8")


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SecHost:
    return SecHost(tmp_path, monkeypatch)


# ── there and back ───────────────────────────────────────────────────────────
def test_ubuntu_installs_until_somebody_chooses(host: SecHost) -> None:
    assert host.watch(after=30 * DAY)["owner"] == "ubuntu"
    assert not host.conf.exists() and not (host.root / "var/lib/vpn-pkg-update/security.json").exists()


def test_to_the_bot_and_back(host: SecHost) -> None:
    state = host.set("bot")
    assert (state["owner"], state["choice"], state["since"], state["installed"], state["enabled"]) == ("bot", NOW, NOW, True, False)
    text = host.conf.read_text(encoding="utf-8")
    settings = [line for line in text.splitlines() if line and not line.startswith("//")]
    assert settings == ['APT::Periodic::Unattended-Upgrade "0";'], "the installation alone: the daily refresh of the lists stays"
    assert host.conf.stat().st_mode & 0o777 == 0o644
    assert (host.root / "usr/bin/unattended-upgrade").exists()
    assert host.state == state

    state = host.set("ubuntu", NOW + 60)
    assert (state["owner"], state["choice"], state["enabled"]) == ("ubuntu", NOW + 60, True)
    assert not host.conf.exists()
    assert os.listdir(host.conf.parent) == [], "no temporary file is left behind"


def test_an_older_choice_changes_nothing(host: SecHost) -> None:
    host.set("ubuntu", NOW + 100)
    assert host.set("bot", NOW + 50)["owner"] == "ubuntu"
    assert not host.conf.exists() and host.state["choice"] == NOW + 100


def test_the_same_choice_again_repairs_a_half_done_one(host: SecHost) -> None:
    host.set("bot")
    host.conf.unlink()  # stopped between the state and the file
    assert host.set("bot")["enabled"] is False
    assert host.conf.exists()


@pytest.mark.parametrize("was", ["ubuntu", "bot"])
def test_a_file_that_outranks_ours_refuses_the_change(host: SecHost, was: str) -> None:
    if was == "bot":
        host.set("bot", NOW)
    host.touch("beaten")
    with pytest.raises(sec.Failed) as caught:
        host.set("bot", NOW + 60)
    assert caught.value.args[0].msg == "security_choice_not_effective"
    assert not host.conf.exists(), "Ubuntu installs: no file that says otherwise"
    assert host.state["choice"] != NOW + 60


def test_an_apt_that_does_not_answer_is_no_success(host: SecHost) -> None:
    host.touch("apt-broken")
    with pytest.raises(sec.Failed):
        host.set("bot")
    assert not host.conf.exists() and host.state["owner"] == "ubuntu"


@pytest.mark.parametrize(("owner", "choice"), [("root", NOW), ("bot", 0), ("bot", -5)])
def test_a_choice_that_is_none_is_refused(host: SecHost, owner: str, choice: int) -> None:
    with pytest.raises(sec.Failed):
        host.set(owner, choice)
    assert not host.conf.exists()


# ── the guard ────────────────────────────────────────────────────────────────
def test_the_guard_gives_them_back_after_a_week_without_the_bot(host: SecHost) -> None:
    host.set("bot")
    host.check(("openssl", "3.0.1"), ("linux-image-generic", "5.15.0.130"))
    assert host.watch()["due_at"] == NOW + 7 * DAY
    host.now += 7 * DAY - 60
    host.check(("openssl", "3.0.1"), ("linux-image-generic", "5.15.0.130"))
    assert host.watch()["owner"] == "bot" and host.conf.exists()

    state = host.watch(after=120)
    assert (state["owner"], state["why"], state["restored_at"], state["due_at"]) == ("ubuntu", "waiting", int(host.now), 0)
    assert state["names"] == ["linux-image-generic", "openssl"] and state["enabled"] is True
    assert not host.conf.exists()


def test_what_the_guard_did_stays_until_a_new_choice(host: SecHost) -> None:
    host.set("bot")
    host.check(("openssl", "3.0.1"))
    host.watch()
    restored = host.watch(after=8 * DAY)["restored_at"]
    assert host.watch(after=DAY)["restored_at"] == restored, "told once: it does not move"
    # The bot brings the same choice again (a restart, a lost answer): the guard is right.
    assert host.set("bot")["owner"] == "ubuntu"
    assert not host.conf.exists() and host.state["restored_at"] == restored
    # The admin chose anew.
    state = host.set("bot", NOW + 9 * DAY)
    assert (state["owner"], state["restored_at"], state["why"], state["names"]) == ("bot", 0, "", [])


@pytest.mark.parametrize("after", [
    pytest.param((("curl", "7"),), id="gone"), pytest.param((("openssl", "3.0.2"), ("curl", "7")), id="another_version"),
])
def test_an_installation_starts_the_week_again(host: SecHost, after: tuple[tuple[str, str], ...]) -> None:
    host.set("bot")
    host.check(("openssl", "3.0.1"), ("curl", "7"))
    host.watch()
    host.now += 5 * DAY
    host.check(*after)
    assert host.watch()["due_at"] == NOW + 12 * DAY
    host.now += 6 * DAY
    host.check(*after)
    assert host.watch()["owner"] == "bot"
    assert host.watch(after=DAY + 60)["owner"] == "ubuntu"


def test_a_week_is_counted_from_the_first_that_waits(host: SecHost) -> None:
    host.set("bot")
    host.check()
    assert host.watch()["due_at"] == 0
    host.now += 6 * DAY
    host.check(("curl", "7"))
    assert host.watch()["due_at"] == NOW + 13 * DAY
    host.now += 3 * DAY
    host.check(("curl", "7"), ("openssl", "3.0.1"))
    assert host.watch()["due_at"] == NOW + 13 * DAY


def test_nothing_waits_and_the_bot_keeps_it(host: SecHost) -> None:
    host.set("bot")
    for _ in range(4):
        host.now += 5 * DAY
        host.check(("libc6", "2.35"), held=("libc6",))
        assert host.watch()["owner"] == "bot", "a held package waits by the admin's own word"


@pytest.mark.parametrize("checks", ["none", "failed"])
def test_a_week_without_a_usable_check_gives_them_back(host: SecHost, checks: str) -> None:
    host.set("bot")
    host.now += 7 * DAY - 60
    if checks == "failed":
        host.check(("openssl", "3.0.1"), ok=False)
    assert host.watch()["owner"] == "bot"
    state = host.watch(after=120)
    assert (state["owner"], state["why"], state["names"]) == ("ubuntu", "blind", [])
    assert not host.conf.exists()


def test_a_clock_that_went_back_does_not_put_it_off_for_ever(host: SecHost) -> None:
    host.now += 400 * DAY  # a wrong clock at the choice
    host.set("bot", int(host.now))
    host.now = NOW
    host.check(("openssl", "3.0.1"))
    assert host.watch()["due_at"] <= NOW + 7 * DAY
    host.now += 6 * DAY
    host.check(("openssl", "3.0.1"))
    host.watch()
    assert host.watch(after=DAY + 60)["owner"] == "ubuntu"


def test_a_check_from_the_future_is_not_believed(host: SecHost) -> None:
    host.set("bot")
    host.check(("openssl", "3.0.1"), at=NOW + 30 * DAY)
    assert host.watch()["checked_at"] == 0
    assert host.watch(after=7 * DAY + 60)["why"] == "blind"


@pytest.mark.parametrize("raw", ["", "{", "[]", '{"owner": 5, "seen": [1], "names": 7}', '{"seen": {"a b": {"at": 1}}}'])
def test_a_file_with_no_choice_behind_it_goes(host: SecHost, raw: str) -> None:
    host.conf.write_text(sec.CONF, encoding="utf-8")
    (host.root / "var/lib/vpn-pkg-update/security.json").write_text(raw, encoding="utf-8")
    state = host.watch()
    assert state["removed"] is True and state["owner"] == "ubuntu" and state["enabled"] is True
    assert not host.conf.exists()


def test_a_damaged_check_is_no_check(host: SecHost) -> None:
    host.set("bot")
    for raw in ("{", "[]", json.dumps({"ok": True, "checked_at": NOW, "packages": 5, "held": 3}),
                json.dumps({"ok": True, "checked_at": NOW + 1, "packages": [{"name": "../x", "security": True}, 7]})):
        (host.root / "var/lib/vpn-pkg-update/check.json").write_text(raw, encoding="utf-8")
        assert host.watch(after=60)["seen"] == {}


# ── the command, and the engine beside it ────────────────────────────────────
def test_the_command_answers_with_the_state(host: SecHost) -> None:
    env = {"PATH": f"{host.bin}:/usr/bin:/bin", "ROOTFS": str(host.root), "VPN_PKG_UPDATE_SELFTEST": "1",
           "VPN_PKG_UPDATE_ROOT": str(host.root)}

    def run(*args: str) -> tuple[int, dict[str, Any]]:
        done = subprocess.run([sys.executable, "-I", str(HELPER), *args], capture_output=True, text=True, env=env, timeout=50, check=False)
        return done.returncode, json.loads(done.stdout) if done.stdout else {}

    rc, said = run("set", "--owner", "bot", "--choice", "5")
    assert rc == 0 and said["ok"] is True and said["state"]["owner"] == "bot"
    rc, said = run("status")
    assert rc == 0 and said["file"] is True and said["state"]["enabled"] is False
    host.touch("beaten")
    rc, said = run("set", "--owner", "bot", "--choice", "6")
    assert rc == 1 and said["ok"] is False and said["msg"] == "security_choice_not_effective"
    assert run("set", "--owner", "somebody", "--choice", "6")[0] == 2


@pytest.mark.parametrize("said", ["UU='1'", "UU='0'", "UU=''", "UU='no'", "UU='7'", "UU='1'\nDAILY='0'", "UU='1'\nDAILY='1'", "", "nonsense"])
def test_it_reads_apt_as_the_engine_does(host: SecHost, said: str) -> None:
    """Two programs, one answer: the engine's ``unattended`` and this one's."""
    (host.bin / "apt-config").write_text(f"#!/bin/bash\ncat <<'EOF'\n{said}\nEOF\n", encoding="utf-8")
    engine = eng.Host(root=str(host.root), resolve=lambda name: str(host.bin / name))
    found = eng.unattended(engine)
    assert sec.automatic(host.host) == (found["installed"], found["enabled"])


# ── the deploy ───────────────────────────────────────────────────────────────
def test_a_deploy_leaves_the_choice_alone() -> None:
    """The file is the admin's choice, not a file of the release: the deploy knows neither it nor its
    folder, and the state's folder is nobody's to clean."""
    deploy = (ROOT / "scripts" / "deploy.sh").read_text(encoding="utf-8")
    code = "\n".join(line for line in deploy.splitlines() if not line.lstrip().startswith("#"))
    assert "99vpn-bot-security" not in code
    assert "/etc/apt/apt.conf.d" not in code
    assert "security.json" not in code
    helpers = re.findall(r'"scripts/vpn-pkg-security\|/usr/local/sbin/vpn-pkg-security\|(\S+)"', deploy)
    assert sorted(helpers) == ["required", "required|relay"], "on both roles"


def test_the_guard_has_a_timer_of_its_own() -> None:
    units = ROOT / "deploy" / "host" / "systemd"
    service = (units / "vpn-pkg-security.service").read_text(encoding="utf-8")
    timer = (units / "vpn-pkg-security.timer").read_text(encoding="utf-8")
    assert "ExecStart=/usr/local/sbin/vpn-pkg-security watch\n" in service
    assert "vpn-bot.service" not in service, "it works without the bot"
    assert "OnCalendar=" in timer and "Persistent=true" in timer
