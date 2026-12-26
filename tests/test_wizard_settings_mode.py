"""The wizard's «settings» mode (scripts/wizard/vpn-bot-wizard-settings) end to end on a fake host.

The launcher's runner drives plan → apply → verify (→ rollback). The candidate .env goes through
the REAL load_settings (config/settings_check.py, a process of its own) and the services'
environment files are cut by the REAL deploy/service-env.py; `systemctl`, `ss` and `systemd-run`
are stubs on a state directory. A restart of the bot in the stub writes aiogram's polling line
to bot.log — or, with a `bot_falls` file, a traceback and a crash restart.

VPN_BOT_WIZARD_SELFTEST=1 (tests/test_wizard_helpers.py's Host): nothing here touches the host
the suite runs on.
"""

from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import json
import stat
import sys
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from dotenv import dotenv_values
from test_wizard_helpers import Host

pytestmark = pytest.mark.timeout(120)

ROOT = Path(__file__).resolve().parents[1]
SECRET = "A" * 35
ENV = (
    f"BOT_TOKEN=123456789:{SECRET}\n"
    "ADMIN_IDS=1\n"
    "# how often\n"
    "ANOMALY_CHECK_INTERVAL=300\n"
    "\n"
    "HYSTERIA2_ENABLED=false\n"
    "SOCKS5_ENABLED=false\n"
    "MTPROTO_ENABLED=false\n"
    "SUBSCRIPTION_ENABLED=false\n"
    "SUBSCRIPTION_RATE_LIMIT_SECONDS=5\n"
    "SUBSCRIPTION_BIND_PORT=8445\n"
    "# the end\n"
)
SYSTEMCTL = r'''
log="$VPN_BOT_WIZARD_ROOT/opt/vpn-service/logs/bot.log"
case "$*" in
  "restart vpn-bot.service")
    n=$(cat "$SD/restarts" 2>/dev/null || echo 0); echo $((n + 1)) > "$SD/restarts"
    grep -o '^ANOMALY_CHECK_INTERVAL=.*' "$VPN_BOT_WIZARD_ROOT/opt/vpn-service/.env" >> "$SD/started-with" || true
    if [ -f "$SD/bot_falls" ]; then rm -f "$SD/bot_falls"; echo "config.settings.SettingsError: boom" > "$SD/journal"; echo failed > "$SD/bot"
    else echo active > "$SD/bot"; echo "Run polling for bot @example_bot id=1" >> "$log"; fi ;;
  "restart vpn-bot-subscription.service")
    [ -f "$SD/sub_falls" ] && { rm -f "$SD/sub_falls"; echo failed > "$SD/sub"; echo "Job for vpn-bot-subscription.service failed"; exit 1; }
    echo active > "$SD/sub"
    cp "$VPN_BOT_WIZARD_ROOT/etc/vpn-bot/env/subscription.env" "$SD/sub-env" ;;
  "show -p ActiveState -p NRestarts vpn-bot.service") echo "ActiveState=$(cat "$SD/bot")"; echo NRestarts=0 ;;
  "show -p ActiveState -p NRestarts vpn-bot-subscription.service") echo "ActiveState=$(cat "$SD/sub")"; echo NRestarts=0 ;;
  *) : ;;
esac
'''


class SettingsHost(Host):
    def __init__(self, tmp: Path) -> None:
        super().__init__(tmp)
        self.sd = self.bin.parent
        self.env_file = self.file("/opt/vpn-service/.env")
        self.env_file.write_text(ENV, encoding="utf-8")
        self.env_file.chmod(0o640)
        self.file("/opt/vpn-service/logs/bot.log").write_text("Run polling for bot @example_bot id=1\n", encoding="utf-8")
        for name, text in (("bot", "active"), ("sub", "active")):
            (self.sd / name).write_text(text, encoding="utf-8")
        self.stub("systemctl", SYSTEMCTL)
        self.stub("journalctl", 'cat "$SD/journal" 2>/dev/null || true\n')
        self.stub("vpn-bot-settings-check", f'exec {sys.executable} -I {ROOT}/config/settings_check.py "$@"\n')
        self.stub("ss", 'echo "LISTEN 0 4096 127.0.0.1:8445 0.0.0.0:*"\n')
        self.sub_env = self.subscription_env()

    @property
    def base(self) -> str:
        return hashlib.sha256(self.env_file.read_bytes()).hexdigest()[:16]

    def phase(self, phase: str, changes: str, base: str = "", run: int = 5) -> dict[str, Any]:
        self.launcher("run", "--mode", "settings", "--run", str(run), "--phase", phase,
                      "--param", f"changes={changes}", "--param", f"base={base}")
        events = self.events(run)
        return [e for e in events if e["event"] == "finished"][-1]

    def go(self, changes: str) -> dict[str, Any]:
        planned = self.phase("plan", changes, self.base)
        assert planned["outcome"] == "planned", self.events(5)
        return self.phase("execute", changes)

    def last(self, kind: str) -> dict[str, Any]:
        return [e for e in self.events(5) if e["event"] == kind][-1]


@pytest.fixture
def host(tmp_path: Path) -> SettingsHost:
    return SettingsHost(tmp_path)


def test_plan_changes_nothing_and_shows_what_will(host: SettingsHost) -> None:
    done = host.phase("plan", "ANOMALY_CHECK_INTERVAL:900;KEY_MAX_TRIAL_DAYS:30", host.base)
    assert done["outcome"] == "planned"
    assert host.env_file.read_text(encoding="utf-8") == ENV
    assert host.last("settings")["changes"] == [
        {"key": "ANOMALY_CHECK_INTERVAL", "before": "300", "after": "900", "value": "900"},
        {"key": "KEY_MAX_TRIAL_DAYS", "before": None, "after": "30", "value": "30"},
    ]
    assert host.last("settings")["restart"] == []
    assert not host.calls_of("systemctl")
    # The candidate, with every secret of .env in it, is gone.
    assert not list(host.file("/var/lib/vpn-bot-wizard").glob(".settings-check*"))


def test_apply_changes_exactly_the_asked_lines_and_waits_for_the_bot(host: SettingsHost) -> None:
    done = host.go("ANOMALY_CHECK_INTERVAL:900;KEY_MAX_TRIAL_DAYS:30")
    assert done["outcome"] == "succeeded", host.events(5)
    assert host.env_file.read_text(encoding="utf-8") == ENV.replace("INTERVAL=300", "INTERVAL=900") + "KEY_MAX_TRIAL_DAYS=30\n"
    assert stat.S_IMODE(host.env_file.stat().st_mode) == 0o640
    # The bot started once, with the new file already in place; the subscription does not read
    # these two, so it was left alone.
    assert (host.sd / "started-with").read_text(encoding="utf-8") == "ANOMALY_CHECK_INTERVAL=900\n"
    assert not [c for c in host.calls_of("systemctl") if "vpn-bot-subscription" in c]
    steps = host.last("steps")
    assert set(steps["steps"].values()) == {"ok"}


def test_a_relative_log_dir_counts_from_the_bots_directory(host: SettingsHost) -> None:
    """The unit works in /opt/vpn-service: the helper reads the log the bot writes there."""
    host.env_file.write_text(ENV + "LOG_DIR=logs\n", encoding="utf-8")
    done = host.go("ANOMALY_CHECK_INTERVAL:900")
    assert done["outcome"] == "succeeded", host.events(5)


def test_a_neighbour_gets_the_new_value_before_it_restarts(host: SettingsHost) -> None:
    assert "SUBSCRIPTION_RATE_LIMIT_SECONDS=5" in host.sub_env.read_text(encoding="utf-8").replace("'", "").replace('"', "")
    done = host.go("SUBSCRIPTION_RATE_LIMIT_SECONDS:30")
    assert done["outcome"] == "succeeded", host.events(5)
    seen = (host.sd / "sub-env").read_text(encoding="utf-8").replace("'", "").replace('"', "")
    assert "SUBSCRIPTION_RATE_LIMIT_SECONDS=30" in seen
    assert stat.S_IMODE(host.sub_env.stat().st_mode) == 0o640
    order = [c for c in host.calls_of("systemctl") if " restart " in c]
    assert [c.split()[-1] for c in order] == ["vpn-bot-subscription.service", "vpn-bot.service"]


def test_a_stopped_neighbour_is_not_started(host: SettingsHost) -> None:
    (host.sd / "sub").write_text("inactive", encoding="utf-8")
    assert host.go("SUBSCRIPTION_RATE_LIMIT_SECONDS:30")["outcome"] == "succeeded"
    assert not [c for c in host.calls_of("systemctl") if "restart vpn-bot-subscription" in c]
    # Its file is current all the same: whoever starts it gets the new value.
    assert "30" in host.sub_env.read_text(encoding="utf-8")


@pytest.mark.parametrize("changes", [
    pytest.param("ANOMALY_CHECK_INTERVAL:999999", id="out_of_range"),
    pytest.param("ANOMALY_CHECK_INTERVAL:5m", id="not_a_number"),
    pytest.param("IP_DRIFT_CHECK_INTERVAL:30", id="below_the_floor"),
    pytest.param("XRAY_FINGERPRINT:netscape", id="not_a_choice"),
    pytest.param("BOT_TOKEN:1", id="a_secret"),
    pytest.param("ADMIN_IDS:2", id="not_offered"),
    pytest.param("SOCKS5_ENABLED:false", id="a_protocol_off"),
    pytest.param("SOCKS5_ENABLED:-", id="a_protocol_reset"),
    pytest.param("SERVER_FLAG_EMOJI:x23", id="a_comment_sign"),
    pytest.param("SERVER_FLAG_EMOJI:xa", id="a_line_end"),
    pytest.param("KEY_MAX_TRIAL_DAYS:1;KEY_MAX_TRIAL_DAYS:2", id="twice"),
])
def test_a_wrong_value_never_reaches_a_run(host: SettingsHost, changes: str) -> None:
    done = host.launcher("launch", "--mode", "settings", "--run", "5", "--phase", "plan", "--param", f"changes={changes}")
    assert done.returncode != 0
    assert host.env_file.read_text(encoding="utf-8") == ENV


def test_values_the_bot_would_refuse_together_stop_at_the_plan(host: SettingsHost) -> None:
    """In range by itself, but the count of Hysteria2 connections needs the statistics secret."""
    done = host.phase("plan", "ANOMALY_HYSTERIA2_MAX_CONN:5", host.base)
    assert done["outcome"] == "failed"
    assert host.last("result")["msg"] == "settings_env_refused"
    assert host.env_file.read_text(encoding="utf-8") == ENV
    assert SECRET not in json.dumps(host.events(5))
    # …and an execute without a plan of its own changes nothing either.
    assert host.phase("execute", "ANOMALY_HYSTERIA2_MAX_CONN:5")["outcome"] in ("failed", "rolled_back")
    assert host.env_file.read_text(encoding="utf-8") == ENV


def test_a_bot_that_does_not_come_up_gets_the_previous_file_back(host: SettingsHost) -> None:
    (host.sd / "bot_falls").touch()
    done = host.go("ANOMALY_CHECK_INTERVAL:900;SUBSCRIPTION_RATE_LIMIT_SECONDS:30")
    assert done["outcome"] == "rolled_back", host.events(5)
    assert host.env_file.read_text(encoding="utf-8") == ENV
    assert stat.S_IMODE(host.env_file.stat().st_mode) == 0o640
    assert (host.sd / "started-with").read_text(encoding="utf-8").split() == ["ANOMALY_CHECK_INTERVAL=900", "ANOMALY_CHECK_INTERVAL=300"]
    # The neighbour is back on the old value too.
    seen = (host.sd / "sub-env").read_text(encoding="utf-8").replace("'", "").replace('"', "")
    assert "SUBSCRIPTION_RATE_LIMIT_SECONDS=5" in seen
    fell = [e for e in host.events(5) if e["event"] == "result" and e.get("msg") == "settings_bot_fell"]
    assert fell and "SettingsError: boom" in fell[0]["text"]


def test_a_neighbour_that_does_not_restart_rolls_back(host: SettingsHost) -> None:
    (host.sd / "sub_falls").touch()
    assert host.go("SUBSCRIPTION_RATE_LIMIT_SECONDS:30")["outcome"] == "rolled_back"
    assert host.env_file.read_text(encoding="utf-8") == ENV
    # It worked before the run, so the rollback starts it again although it is `failed` now.
    assert (host.sd / "sub").read_text(encoding="utf-8").strip() == "active"
    assert any("reset-failed vpn-bot-subscription.service" in c for c in host.calls_of("systemctl"))


@pytest.mark.parametrize(("flag", "outcome"), [
    pytest.param("false", "succeeded", id="off_only_the_loopback_port"),
    pytest.param("true", "rolled_back", id="on_the_public_port_too"),
])
def test_the_public_port_counts_only_while_the_endpoint_is_on(host: SettingsHost, flag: str, outcome: str) -> None:
    """Switched off, subscription_server listens on its loopback port alone (the stub's `ss`)."""
    host.env_file.write_text(ENV.replace("SUBSCRIPTION_ENABLED=false", f"SUBSCRIPTION_ENABLED={flag}\nSUBSCRIPTION_PUBLIC_PORT=2096"), encoding="utf-8")
    host.stub("vpn-bot-settings-check", """echo '{"ok": true, "values": {}}'\n""")
    host.stub("ss", '''echo "LISTEN 0 4096 127.0.0.1:8445 0.0.0.0:*"
grep -q "SECONDS=30" "$SD/root/opt/vpn-service/.env" || echo "LISTEN 0 4096 *:2096 *:*"
''')
    assert host.go("SUBSCRIPTION_RATE_LIMIT_SECONDS:30")["outcome"] == outcome


def test_an_env_larger_than_any_env_is_refused_unread(host: SettingsHost) -> None:
    with host.env_file.open("r+b") as fh:
        fh.truncate(1024 * 1024 + 1)
    done = host.phase("plan", "ANOMALY_CHECK_INTERVAL:900")
    assert done["outcome"] == "failed" and "larger than 1048576 bytes" in json.dumps(host.events(5))


def load_lib(monkeypatch: pytest.MonkeyPatch) -> Any:
    loader = importlib.machinery.SourceFileLoader("wizard_lib_edit_env", str(ROOT / "scripts" / "wizard" / "vpn-bot-wizard-lib"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    lib = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, loader.name, lib)  # dataclasses look their module up there
    loader.exec_module(lib)
    return lib


@pytest.mark.parametrize(("line", "gone"), [
    pytest.param("SERVER_FLAG_EMOJI=Bob's", "SERVER_FLAG_EMOJI=Bob's\n", id="an_apostrophe_inside"),
    pytest.param("SERVER_FLAG_EMOJI=x # it's a note", "SERVER_FLAG_EMOJI=x # it's a note\n", id="an_apostrophe_in_a_comment"),
    pytest.param("SERVER_FLAG_EMOJI='open", "SERVER_FLAG_EMOJI='open\n", id="a_quote_nothing_closes"),
    pytest.param("SERVER_FLAG_EMOJI='a\nMTPROTO_ENABLED=true' # note", "SERVER_FLAG_EMOJI='a\nMTPROTO_ENABLED=true' # note\n", id="two_lines_in_quotes"),
    pytest.param('SERVER_FLAG_EMOJI="a\\"\nb"', 'SERVER_FLAG_EMOJI="a\\"\nb"\n', id="an_escaped_quote"),
])
def test_only_the_parameters_own_lines_change(monkeypatch: pytest.MonkeyPatch, line: str, gone: str) -> None:
    """The lines of a value are those python-dotenv reads as the value: no neighbour goes with it."""
    lib = load_lib(monkeypatch)
    text = ENV.replace("# how often\n", f"# how often\n{line}\n")
    assert dotenv_values(stream=StringIO(text)).keys() >= dotenv_values(stream=StringIO(ENV)).keys()
    assert lib.edit_env(text, {"SERVER_FLAG_EMOJI": None}) == text.replace(gone, "")
    assert lib.edit_env(text, {"SERVER_FLAG_EMOJI": "z"}) == text.replace(gone, "SERVER_FLAG_EMOJI=z\n")


def test_a_value_on_several_lines_is_kept_whole_for_the_way_back(host: SettingsHost) -> None:
    host.env_file.write_text(ENV + 'KEY_EXPIRY_NOTIFY_DAYS="7,\n3,\n1" # days\n', encoding="utf-8")
    assert host.go("KEY_EXPIRY_NOTIFY_DAYS:5")["outcome"] == "succeeded"
    assert host.last("settings")["changes"] == [
        {"key": "KEY_EXPIRY_NOTIFY_DAYS", "before": "7,\n3,\n1", "after": "5", "value": "5"}]
    assert host.env_file.read_text(encoding="utf-8") == ENV + "KEY_EXPIRY_NOTIFY_DAYS=5\n"


@pytest.mark.parametrize("line", [
    pytest.param("A=1 # note", id="plain"),
    pytest.param("export A='x # y' # note", id="single"),
    pytest.param('A="a\\"b\\n"', id="escapes"),
    pytest.param("A='it\\'s \\n'", id="single_escape"),
    pytest.param('A="one\ntwo"', id="two_lines"),
    pytest.param("A=Bob's", id="an_apostrophe_inside"),
    pytest.param("A=", id="empty"),
    pytest.param("A=1\r", id="crlf"),
])
def test_the_values_are_those_the_bot_reads(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, line: str) -> None:
    lib = load_lib(monkeypatch)
    path = tmp_path / ".env"
    path.write_bytes(f"Z=0\n{line}\nB=2\n".encode())
    assert lib.env_file_values(path) == dict(dotenv_values(path))


def test_a_neighbour_that_does_not_listen_rolls_back(host: SettingsHost) -> None:
    host.stub("ss", 'grep -q "SECONDS=30" "$SD/root/opt/vpn-service/.env" || echo "LISTEN 0 4096 127.0.0.1:8445 0.0.0.0:*"\n')
    assert host.go("SUBSCRIPTION_RATE_LIMIT_SECONDS:30")["outcome"] == "rolled_back"
    assert host.env_file.read_text(encoding="utf-8") == ENV


def test_an_env_changed_after_the_plan_is_left_alone(host: SettingsHost) -> None:
    assert host.phase("plan", "ANOMALY_CHECK_INTERVAL:900", host.base)["outcome"] == "planned"
    edited = ENV + "XRAY_STATS_INTERVAL=120\n"
    host.env_file.write_text(edited, encoding="utf-8")
    assert host.phase("execute", "ANOMALY_CHECK_INTERVAL:900")["outcome"] in ("failed", "rolled_back")
    assert host.env_file.read_text(encoding="utf-8") == edited
    assert not [c for c in host.calls_of("systemctl") if " restart " in c]


def test_an_env_changed_since_the_screen_is_not_planned(host: SettingsHost) -> None:
    base = host.base
    host.env_file.write_text(ENV + "XRAY_STATS_INTERVAL=120\n", encoding="utf-8")
    assert host.phase("plan", "ANOMALY_CHECK_INTERVAL:900", base)["outcome"] == "failed"
    assert host.last("result")["msg"] == "settings_env_changed"


def test_a_repeated_key_the_last_one_counts(host: SettingsHost) -> None:
    text = 'ANOMALY_CHECK_INTERVAL=60\n' + ENV.replace("ANOMALY_CHECK_INTERVAL=300", 'export ANOMALY_CHECK_INTERVAL="300"')
    host.env_file.write_text(text, encoding="utf-8")
    assert host.go("ANOMALY_CHECK_INTERVAL:900")["outcome"] == "succeeded"
    assert host.env_file.read_text(encoding="utf-8") == text.replace('export ANOMALY_CHECK_INTERVAL="300"', "export ANOMALY_CHECK_INTERVAL=900")


def test_back_to_the_factory_value_removes_every_line_of_the_key(host: SettingsHost) -> None:
    host.env_file.write_text("ANOMALY_CHECK_INTERVAL=60\n" + ENV, encoding="utf-8")
    assert host.go("ANOMALY_CHECK_INTERVAL:-")["outcome"] == "succeeded"
    assert host.env_file.read_text(encoding="utf-8") == ENV.replace("ANOMALY_CHECK_INTERVAL=300\n", "")
    assert host.last("settings")["changes"] == [
        {"key": "ANOMALY_CHECK_INTERVAL", "before": "300", "after": None, "value": "300"}]


def test_nothing_to_change_is_a_noop(host: SettingsHost) -> None:
    done = host.phase("plan", "ANOMALY_CHECK_INTERVAL:300;KEY_MAX_TRIAL_DAYS:-", host.base)
    assert done["outcome"] == "planned" and host.last("plan")["noop"] is True


def test_the_flag_is_written_as_text(host: SettingsHost) -> None:
    assert host.go("SERVER_FLAG_EMOJI:x1f1f3-1f1f1")["outcome"] == "succeeded"
    assert host.env_file.read_text(encoding="utf-8").endswith("SERVER_FLAG_EMOJI=\U0001f1f3\U0001f1f1\n")


def test_a_protocol_without_its_address_asks_for_the_install(host: SettingsHost) -> None:
    assert host.phase("plan", "HYSTERIA2_ENABLED:true", host.base)["outcome"] == "failed"
    assert host.last("settings")["protocol"] == "hysteria2"
    assert host.env_file.read_text(encoding="utf-8") == ENV


def test_the_dead_man_is_armed_before_the_file_changes_and_disarmed_at_the_end(host: SettingsHost) -> None:
    assert host.go("ANOMALY_CHECK_INTERVAL:900")["outcome"] == "succeeded"
    assert any("rollback" in call for call in host.calls_of("systemd-run"))
    assert any("stop" in call and "deadman" in call for call in host.calls_of("systemctl"))


def test_no_secret_in_the_log(host: SettingsHost) -> None:
    host.go("SUBSCRIPTION_RATE_LIMIT_SECONDS:30")
    for path in host.file("/var/log/vpn-bot-wizard").glob("*"):
        assert SECRET not in path.read_text(encoding="utf-8")


