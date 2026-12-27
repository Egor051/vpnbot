"""The wizard's «subscription» mode (scripts/wizard/vpn-bot-wizard-subscription) end to end on a fake host.

Everything the run touches is a state directory: `systemctl` keeps whether the endpoint runs and is
enabled, `ss` shows its ports while it runs, `vpn-bot-ufw-apply` opens and closes by .env,
`vpn-bot-cert` answers from files. The candidate .env goes through the REAL load_settings, the
endpoint's environment file is cut by the REAL deploy/service-env.py (test_wizard_settings_mode).
"""

from __future__ import annotations

import json
import re
import shutil
import stat
from pathlib import Path
from typing import Any

import pytest
from test_wizard_settings_mode import SettingsHost

from i18n import service_en

pytestmark = pytest.mark.timeout(120)

ROOT = Path(__file__).resolve().parents[1]
UNIT = "/etc/systemd/system/vpn-bot-subscription.service"
SUB_ENV = "/etc/vpn-bot/env/subscription.env"
HOST = "vpn.example.net"
ENV = (
    f"BOT_TOKEN=123456789:{'A' * 35}\n"
    "ADMIN_IDS=1\n"
    f"HYSTERIA2_SNI={HOST}\n"
    "HYSTERIA2_ENABLED=false\n"
    "MTPROTO_PORT=8443\n"
    "SUBSCRIPTION_ENABLED=false\n"
    "SUBSCRIPTION_PUBLIC_PORT=0\n"
    "SUBSCRIPTION_TLS_CERT=\n"
    "# the end\n"
)
SYSTEMCTL = r'''
root="$VPN_BOT_WIZARD_ROOT"; unit="$root/etc/systemd/system/vpn-bot-subscription.service"
case "$*" in
  "restart vpn-bot.service")
    grep '^SUBSCRIPTION_ENABLED=' "$root/opt/vpn-service/.env" >> "$SD/started-with"
    if [ -f "$SD/bot_falls" ]; then rm -f "$SD/bot_falls"; echo "SettingsError: boom" > "$SD/journal"; echo failed > "$SD/bot"
    else echo active > "$SD/bot"; echo "Run polling for bot @example_bot id=1" >> "$root/opt/vpn-service/logs/bot.log"; fi ;;
  "restart vpn-bot-subscription.service")
    [ -f "$unit" ] || { echo "Unit not found."; exit 5; }
    echo active > "$SD/sub"; cp "$root/etc/vpn-bot/env/subscription.env" "$SD/sub-env" ;;
  "stop vpn-bot-subscription.service") echo inactive > "$SD/sub" ;;
  "enable vpn-bot-subscription.service") echo enabled > "$SD/enabled" ;;
  "disable vpn-bot-subscription.service") echo disabled > "$SD/enabled" ;;
  "disable --now vpn-bot-subscription.service") echo disabled > "$SD/enabled"; echo inactive > "$SD/sub" ;;
  "is-enabled vpn-bot-subscription.service") cat "$SD/enabled"; grep -q enabled "$SD/enabled" ;;
  "show -p ActiveState -p NRestarts vpn-bot.service") echo "ActiveState=$(cat "$SD/bot")"; echo NRestarts=0 ;;
  "show -p ActiveState -p NRestarts vpn-bot-subscription.service") echo "ActiveState=$(cat "$SD/sub")"; echo NRestarts=0 ;;
  *) : ;;
esac
'''
SS = r'''
cat "$SD/others" 2>/dev/null || true
[ "$(cat "$SD/sub")" = active ] && [ ! -f "$SD/sub_silent" ] || exit 0
echo 'LISTEN 0 4096 127.0.0.1:8445 0.0.0.0:* users:(("python",pid=7,fd=9))'
val() { grep -E "^$1=" "$SD/sub-env" 2>/dev/null | tail -1 | cut -d= -f2 | tr -d "\"'"; }
[ "$(val SUBSCRIPTION_ENABLED)" = true ] && echo "LISTEN 0 4096 *:$(val SUBSCRIPTION_PUBLIC_PORT) *:* users:((\"python\",pid=7,fd=8))"
exit 0
'''
UFW = r'''
env="$VPN_BOT_WIZARD_ROOT/opt/vpn-service/.env"
want=""; grep -q '^SUBSCRIPTION_ENABLED=true' "$env" && want=$(grep '^SUBSCRIPTION_PUBLIC_PORT=' "$env" | cut -d= -f2)
have=$(cat "$SD/ufw-port" 2>/dev/null || true)
case "$1" in
  plan)
    echo active=yes
    cat "$SD/ufw-more" 2>/dev/null || true
    if [ -n "$want" ] && [ "$want" != "$have" ]; then echo "rule=add|subscription|-|allow $want/tcp|the module is on"; fi
    if [ -n "$have" ] && [ "$want" != "$have" ]; then echo "rule=delete|subscription|yes|allow $have/tcp|the module is off"; fi
    [ -f "$SD/ufw-pending" ] && echo "deadman=PENDING" || echo "deadman=none"
    echo "summary=add=0 enable=no" ;;
  apply)
    [ -f "$SD/ufw_fails" ] && { echo "vpn-bot-ufw-apply: FAIL: ufw said no"; exit 4; }
    [ -f "$SD/ufw_no_add" ] && [ -n "$want" ] && [ "$want" != "$have" ] && { echo "vpn-bot-ufw-apply: FAIL: allow $want/tcp"; exit 4; }
    printf %s "$want" > "$SD/ufw-port"
    exit "$(cat "$SD/ufw-rc" 2>/dev/null || echo 0)" ;;
esac
'''
CERT = r'''
case "$1" in
  status) cat "$SD/cert.json" ;;
  deploy)
    [ -f "$SD/cert_deploy_fails" ] && { echo '{"ok": false, "refused": "the pair does not match"}'; exit 3; }
    [ -f "$VPN_BOT_WIZARD_ROOT/etc/systemd/system/vpn-bot-subscription.service" ] || { echo '{"ok": true, "groups": []}'; exit 0; }
    touch "$SD/cert-laid-out"; echo '{"ok": true}' ;;
  served) cat "$SD/served.json"; grep -q '"ok": true' "$SD/served.json" ;;
esac
'''


class SubscriptionHost(SettingsHost):
    def __init__(self, tmp: Path) -> None:
        super().__init__(tmp)
        self.env_file.write_text(ENV, encoding="utf-8")
        self.sub_env.unlink()
        shutil.copy(ROOT / "deploy" / "vpn-bot-subscription.service", self.file("/opt/vpn-service/deploy/vpn-bot-subscription.service"))
        self.unit = self.file(UNIT)
        for path in (self.unit, self.file("/proc/meminfo")):
            path.parent.mkdir(parents=True, exist_ok=True)
        self.file("/proc/meminfo").write_text("MemTotal: 984000 kB\nMemAvailable:  256000 kB\n", encoding="utf-8")
        self.say("sub", "inactive")
        self.say("enabled", "disabled")
        self.cert(names=[HOST])
        self.served("ok")
        self.stub("systemctl", SYSTEMCTL)
        self.stub("ss", SS)
        self.stub("vpn-bot-ufw-apply", UFW)
        self.stub("vpn-bot-cert", CERT)

    def say(self, name: str, text: str) -> None:
        (self.sd / name).write_text(text, encoding="utf-8")

    def read(self, name: str) -> str:
        return (self.sd / name).read_text(encoding="utf-8").strip()

    def cert(self, names: list[str], **fields: Any) -> None:
        domain = {"name": names[0], "dir": "/root/.acme.sh/x_ecc", "san": names, "key_ok": True, "error": None, "days_left": 50.0, **fields}
        self.say("cert.json", json.dumps({"domain": names[0], "target_dir": domain["dir"], "domains": [domain]}))

    def served(self, state: str) -> None:
        self.say("served.json", json.dumps({"ok": state == "ok", "checks": [
            {"who": "nginx 127.0.0.1:443 (x)", "state": "warn", "text": "no matter here"},
            {"who": f"subscription 127.0.0.1:2096 ({HOST})", "state": state, "text": f"subscription: {state}"}]}))

    def step(self, phase: str, action: str = "on", run: int = 5) -> dict[str, Any]:
        self.launcher("run", "--mode", "subscription", "--run", str(run), "--phase", phase, "--param", f"action={action}")
        return [e for e in self.events(run) if e["event"] == "finished"][-1]

    def switch(self, action: str = "on", run: int = 5) -> str:
        planned = self.step("plan", action, run)
        assert planned["outcome"] == "planned", self.events(run)
        return str(self.step("execute", action, run)["outcome"])

    def last_of(self, kind: str, run: int = 5) -> dict[str, Any]:
        return [e for e in self.events(run) if e["event"] == kind][-1]

    @property
    def env_text(self) -> str:
        return self.env_file.read_text(encoding="utf-8")


@pytest.fixture
def host(tmp_path: Path) -> SubscriptionHost:
    return SubscriptionHost(tmp_path)


def as_before(host: SubscriptionHost) -> None:
    """Nothing of a run is left."""
    assert host.env_text == ENV
    assert not host.unit.exists() and not host.file(SUB_ENV).exists()
    assert host.read("sub") == "inactive" and host.read("enabled") == "disabled"
    assert host.read("bot") == "active"
    assert not (host.sd / "ufw-port").exists() or host.read("ufw-port") == ""


def test_the_plan_says_what_will_be_done_and_changes_nothing(host: SubscriptionHost) -> None:
    host.say("ufw-more", "rule=add|xray|-|allow 443/tcp|x\n")
    assert host.step("plan")["outcome"] == "planned"
    text = host.last_of("plan")["text"]
    assert f"https://{HOST}:2096" in text and "2096/tcp" in text and "250 MB" in text
    assert "allow 443/tcp" in text and "allow 2096" not in text
    as_before(host)
    assert not [c for c in host.calls_of("systemctl") if "show" not in c and "is-enabled" not in c]


def test_on_brings_the_service_the_port_and_the_bot(host: SubscriptionHost) -> None:
    assert host.switch() == "succeeded", host.events(5)
    assert host.env_text == ENV.replace("ENABLED=false\nSUBSCRIPTION_PUBLIC_PORT=0\nSUBSCRIPTION_TLS_CERT=",
                                        "ENABLED=true\nSUBSCRIPTION_PUBLIC_PORT=2096\nSUBSCRIPTION_TLS_CERT=/etc/vpn-bot/tls/fullchain.pem"
                                        ) + "SUBSCRIPTION_TLS_KEY=/etc/vpn-bot/tls/privkey.pem\n"
    assert host.unit.read_bytes() == (ROOT / "deploy" / "vpn-bot-subscription.service").read_bytes()
    assert stat.S_IMODE(host.unit.stat().st_mode) == 0o644
    assert stat.S_IMODE(host.file(SUB_ENV).stat().st_mode) == 0o640
    assert "2096" in host.read("sub-env")
    assert host.read("sub") == "active" and host.read("enabled") == "enabled" and host.read("ufw-port") == "2096"
    # The certificate's files are laid out once the unit is there, before it starts.
    assert (host.sd / "cert-laid-out").exists()
    assert host.read("started-with") == "SUBSCRIPTION_ENABLED=true"
    assert set(host.last_of("steps")["steps"].values()) == {"ok"}
    assert any("deadman" in call for call in host.calls_of("systemd-run"))


def test_off_stops_it_and_keeps_the_address(host: SubscriptionHost) -> None:
    host.switch()
    on = host.env_text
    assert host.switch("off", run=6) == "succeeded", host.events(6)
    assert host.env_text == on.replace("SUBSCRIPTION_ENABLED=true", "SUBSCRIPTION_ENABLED=false")
    assert host.read("sub") == "inactive" and host.read("enabled") == "disabled" and host.read("ufw-port") == ""
    # …and on again, at the same address.
    assert host.switch("on", run=7) == "succeeded", host.events(7)
    assert host.env_text == on and host.read("sub") == "active"


def test_off_asks_when_the_firewall_would_change_more_than_its_port(host: SubscriptionHost) -> None:
    """Switching off is confirmed before its plan; what that screen did not name needs a yes of its own."""
    host.switch()
    assert host.step("plan", "off", run=6)["outcome"] == "planned"
    plan = host.last_of("plan", 6)
    assert plan["ask"] is False and "sub_plan_ufw" not in json.dumps(plan)
    host.say("ufw-more", "rule=delete|mtproto|yes|allow 8443/tcp|the module is off\npolicy=incoming|allow|deny\n")
    assert host.step("plan", "off", run=7)["outcome"] == "planned"
    plan = host.last_of("plan", 7)
    assert plan["ask"] is True and plan["noop"] is False
    assert "allow 8443/tcp" in plan["text"] and "incoming: allow" in plan["text"] and "SSH" in plan["text"]
    assert "allow 2096" not in plan["text"], "its own port has its own line"


def test_a_repeated_switch_changes_nothing(host: SubscriptionHost) -> None:
    host.step("plan", "off", run=6)
    assert host.last_of("plan", 6)["noop"] is True
    host.switch()
    host.step("plan", "on", run=7)
    assert host.last_of("plan", 7)["noop"] is True


@pytest.mark.parametrize(("break_it", "said"), [
    pytest.param(lambda h: h.env_file.write_text(ENV.replace(f"HYSTERIA2_SNI={HOST}\n", ""), encoding="utf-8"), "sub_no_host", id="no_name"),
    pytest.param(lambda h: h.env_file.write_text(ENV.replace(HOST, "192.0.2.7"), encoding="utf-8"), "sub_host_not_name", id="an_address"),
    pytest.param(lambda h: h.say("cert.json", '{"domain": null, "domains": []}'), "sub_no_cert", id="no_certificate"),
    pytest.param(lambda h: h.cert(["other.example.net"]), "sub_cert_other_name", id="another_name"),
    pytest.param(lambda h: h.cert([HOST], days_left=-1.0), "sub_cert_expired", id="expired"),
    pytest.param(lambda h: h.cert([HOST], key_ok=False, error="the key is not of this certificate"), "sub_cert_broken", id="a_broken_pair"),
    pytest.param(lambda h: h.say("others", 'LISTEN 0 1 127.0.0.1:8445 0.0.0.0:* users:(("squid",pid=1,fd=1))\n'), "sub_bind_taken", id="inner_port"),
    pytest.param(lambda h: h.say("ufw-pending", ""), "repair_ufw_pending", id="the_firewall_waits"),
])
def test_what_is_missing_stops_at_the_plan(host: SubscriptionHost, break_it: Any, said: str) -> None:
    break_it(host)
    before = host.env_text
    assert host.step("plan")["outcome"] == "failed"
    result = host.last_of("result")
    # The list is joined text: the phrase of *said*, whatever it names.
    known = max(re.split(r"\{\w+\}", service_en.STRINGS[f"svc_{said}"]), key=len)
    assert result["verdict"] == "refused" and known in result["text"]
    assert host.env_text == before and not host.unit.exists()
    # An execute without a plan of its own does nothing either.
    assert host.step("execute")["outcome"] in ("failed", "rolled_back")
    assert host.env_text == before and not host.unit.exists()


def test_all_that_is_missing_comes_in_one_list(host: SubscriptionHost) -> None:
    host.cert(["other.example.net"])
    host.say("others", 'LISTEN 0 1 127.0.0.1:8445 0.0.0.0:* users:(("squid",pid=1,fd=1))\n')
    host.step("plan")
    text = host.last_of("result")["text"]
    assert text.count("• ") == 2 and "squid" in text and "other.example.net" in text


def test_a_taken_port_is_replaced_by_a_free_one(host: SubscriptionHost) -> None:
    host.env_file.write_text(ENV.replace("PUBLIC_PORT=0", "PUBLIC_PORT=2096") + "SOCKS5_PORT=2083\n", encoding="utf-8")
    host.say("others", 'LISTEN 0 1 0.0.0.0:2096 0.0.0.0:* users:(("nginx",pid=1,fd=1))\n')
    host.step("plan")
    text = host.last_of("plan")["text"]
    # 2083 is another service's in .env, running or not.
    assert f"https://{HOST}:2087" in text and "nginx" in text and "given out again" in text


@pytest.mark.parametrize("break_it", [
    pytest.param(lambda h: h.say("cert_deploy_fails", ""), id="the_certificate_is_not_laid_out"),
    pytest.param(lambda h: h.say("sub_silent", ""), id="the_service_does_not_listen"),
    pytest.param(lambda h: h.say("ufw_fails", ""), id="the_firewall_does_not_open"),
    pytest.param(lambda h: h.say("bot_falls", ""), id="the_bot_does_not_come_up"),
    pytest.param(lambda h: h.served("fail"), id="another_certificate_is_served"),
])
def test_a_failure_puts_everything_back(host: SubscriptionHost, break_it: Any) -> None:
    assert host.step("plan")["outcome"] == "planned"
    break_it(host)
    outcome = host.step("execute")["outcome"]
    assert outcome == "rolled_back", host.events(5)
    as_before(host)
    assert "fail" in host.last_of("steps")["steps"].values()


def test_the_service_says_why_it_does_not_start(host: SubscriptionHost) -> None:
    host.step("plan")
    host.say("sub_silent", "")
    host.say("journal", "INFO starting\nPermissionError: /etc/vpn-bot/tls/privkey.pem\n")
    host.step("execute")
    why = [e["text"] for e in host.events(5) if e["event"] == "result" and e.get("verdict") == "failed"]
    assert why and "PermissionError" in why[0] and "8445" in why[0]


def test_an_unknown_listener_is_no_fault_of_the_switch(host: SubscriptionHost) -> None:
    """vpn-bot-ufw-apply exits 4 also for a program it does not know: the port is open all the same."""
    host.say("ufw-rc", "4")
    assert host.switch() == "succeeded", host.events(5)


def test_a_failed_off_leaves_the_subscription_working(host: SubscriptionHost) -> None:
    host.switch()
    on = host.env_text
    host.step("plan", "off", run=6)
    host.say("bot_falls", "")
    assert host.step("execute", "off", run=6)["outcome"] == "rolled_back"
    assert host.env_text == on
    assert host.read("sub") == "active" and host.read("enabled") == "enabled" and host.read("ufw-port") == "2096"


def test_a_port_that_stays_closed_is_no_successful_way_back(host: SubscriptionHost) -> None:
    """Exit 4 of the firewall's helper is also "a rule was not added": the subscription answers on
    the server itself and nobody outside reaches it."""
    host.switch()
    host.step("plan", "off", run=6)
    host.say("bot_falls", "")
    host.say("ufw_no_add", "")
    assert host.step("execute", "off", run=6)["outcome"] != "rolled_back"
    said = [e["text"] for e in host.events(6) if e["event"] == "result" and e.get("verdict") == "failed"][-1]
    assert "allow 2096/tcp" in said and host.read("ufw-port") == ""


def test_an_env_changed_after_the_plan_is_left_alone(host: SubscriptionHost) -> None:
    host.step("plan")
    host.env_file.write_text(ENV + "XRAY_STATS_INTERVAL=120\n", encoding="utf-8")
    assert host.step("execute")["outcome"] in ("failed", "rolled_back")
    assert host.env_text == ENV + "XRAY_STATS_INTERVAL=120\n" and not host.unit.exists()


def test_an_older_unit_is_replaced_and_kept_in_the_backup(host: SubscriptionHost) -> None:
    host.unit.write_text("[Service]\nExecStart=/bin/false\n", encoding="utf-8")
    host.step("plan")
    assert "previous ones are kept in the backup" in host.last_of("plan")["text"]
    host.served("fail")
    assert host.step("execute")["outcome"] == "rolled_back"
    assert host.unit.read_text(encoding="utf-8") == "[Service]\nExecStart=/bin/false\n"
