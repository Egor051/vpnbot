"""The wizard's «domain» mode (scripts/wizard/vpn-bot-wizard-domain) end to end on a fake host.

The launcher's runner drives the contract plan → apply → verify → rollback of both stages:
`add` (the grace: the certificate, REALITY serverNames, nginx and .env carry the new names
next to the old ones) and `finish` (only the old names go). vpn-bot-cert is a fake that keeps
its acme.sh domains as JSON files under the fake root (so a backup's restore is seen), `xray`,
`nginx`, `systemctl`, `systemd-run` and `openssl` are stubs, and a thread plays the bot,
answering each `ask` (tests/test_wizard_ipchange_mode.py's FakeBot).

VPN_BOT_WIZARD_SELFTEST=1 (tests/test_wizard_helpers.py's Host): nothing here touches the host
the suite runs on — no network, no loopback listener.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from test_wizard_helpers import WIZ, Host, finished
from test_wizard_ipchange_mode import FakeBot

pytestmark = pytest.mark.timeout(120)

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "scripts" / "vpn-bot-site"
OLD = "vpn.example.org"
NEW = "edge.example.org"
ZONE = "example.org"
CERT_NAMES = [OLD, f"www.{OLD}"]
ENV = (
    "BOT_TOKEN=123456789:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n"
    "# the domain\n"
    f"XRAY_SNI={OLD}\n"
    f'HYSTERIA2_SNI="{OLD}"\n'
    "XRAY_PUBLIC_HOST=198.51.100.1\n"
    "HYSTERIA2_HOST=198.51.100.1\n"
    "MTPROTO_HOST=proxy.example.net\n"
)
XRAY_CONFIG = {
    "log": {"loglevel": "info"},
    "inbounds": [
        {"tag": "vless-in", "port": 443, "protocol": "vless", "settings": {"clients": [{"id": "u1", "email": "k1"}]},
         "streamSettings": {"network": "raw", "security": "reality",
                            "realitySettings": {"target": "127.0.0.1:8443", "serverNames": [OLD],
                                                "privateKey": "PRIV", "shortIds": ["ab"]}}},
        {"tag": "vless-xhttp-reality", "port": 8080, "protocol": "vless", "settings": {"clients": []},
         "streamSettings": {"network": "xhttp", "security": "none"}},
    ],
}
VHOST = (
    "# a vhost for the decoy\n"
    "server {\n    listen 80;\n    server_name example.org;\n    return 301 https://$host$request_uri;\n}\n"
    "server {\n    listen 127.0.0.1:8443 ssl http2;\n"
    f"    server_name {OLD} www.{OLD};   # the self-steal names\n"
    "    ssl_certificate /etc/vpn-bot/tls/fullchain.pem;\n    root /var/www/selfsteal;\n"
    "    location / { try_files $uri $uri/ =404; }\n}\n"
)

FAKE_CERT = r'''
import hashlib, json, os, sys
from pathlib import Path
root = Path(os.environ["VPN_BOT_WIZARD_ROOT"])
sd = Path(os.environ["SD"])
acme = root / "root/.acme.sh"
argv = [a for a in sys.argv[1:] if a != "--json"]

def domains():
    out = []
    for conf in sorted(acme.glob("*/*.conf")):
        data = json.loads(conf.read_text())
        data["dir"] = "/root/.acme.sh/" + conf.parent.name
        out.append(data)
    return out

def write(d):
    conf = root / d["dir"].lstrip("/") / (d["name"] + ".conf")
    conf.write_text(json.dumps({k: v for k, v in d.items() if k != "dir"}))

def status():
    ds = domains()
    ours = [d for d in ds if d["reload"] == "ours"]
    dom = ours[0] if ours else None
    stale = (sd / "cert-stale").exists()
    return {"adopted": bool(dom), "domain": dom["name"] if dom else None, "target_dir": dom["dir"] if dom else None,
            "token": {"fp": "1a2b3c4d"},
            "domains": [{"name": d["name"], "names": d["names"], "san": d["names"], "dir": d["dir"],
                         "pair_sha": d["pair"], "keylength": "ec-256", "reloadcmd_kind": d["reload"], "real_paths": {},
                         "days_left": 89, "not_after": "2027-03-01"} for d in ds],
            "consumers": [{"name": "nginx", "installed": True, "in_sync": not stale,
                           "files": [{"path": "/etc/vpn-bot/tls/fullchain.pem"}]},
                          {"name": "hysteria", "installed": True, "in_sync": not stale,
                           "files": [{"path": "/etc/hysteria/cert.pem"}]}]}

def opt(flag):
    return argv[argv.index(flag) + 1] if flag in argv else None

verb = argv[0]
if verb == "served":
    old = (sd / "cert-old-served").exists()
    print(json.dumps({"ok": not old, "checks": [{"who": "nginx", "state": "fail" if old else "ok", "text": "nginx: serves a certificate"}]}))
    sys.exit(1 if old else 0)
if verb == "status":
    print(json.dumps(status())); sys.exit(0)
if verb == "act":
    with open(sd / "cert.log", "a") as fh:
        fh.write(json.dumps(argv) + "\n")
    print(json.dumps({"ok": True, "actions": []})); sys.exit(0)
if verb == "issue":
    with open(sd / "cert.log", "a") as fh:
        fh.write(json.dumps(argv) + "\n")
    if (sd / "cert-fail").exists():
        print(json.dumps({"ok": False, "refused": "acme.sh said no"})); sys.exit(3)
    names = opt("--names").split(",")
    rename = opt("--rename-from")
    cur = next(d for d in domains() if d["reload"] == "ours")
    if opt("--expect-pair") and opt("--expect-pair") != cur["pair"]:
        print(json.dumps({"ok": False, "refused": "another pair"})); sys.exit(3)
    pair = hashlib.sha256(",".join(names).encode()).hexdigest()[:16]
    report = {"ok": True, "domain": names[0] if rename else cur["name"], "issued": names, "groups": [],
              "source": {"pair_sha": pair, "not_after": "2027-03-01"}}
    if rename:
        assert cur["name"] == rename, (cur, rename)
        cur["reload"] = ""
        write(cur)
        d = acme / (names[0] + "_ecc")
        d.mkdir(parents=True)
        (d / (names[0] + ".conf")).write_text(json.dumps({"name": names[0], "names": names, "pair": pair, "reload": "ours"}))
        report["renamed_from"] = {"name": cur["name"], "dir": cur["dir"]}
    else:
        cur["names"] = [cur["name"]] + [n for n in names if n != cur["name"]]
        cur["pair"] = pair
        write(cur)
    for path in ("etc/vpn-bot/tls/fullchain.pem", "etc/hysteria/cert.pem"):
        (root / path).write_text(" ".join(names) + "\n")
    print(json.dumps(report)); sys.exit(0)
print("fake vpn-bot-cert: unsupported", argv); sys.exit(2)
'''
OPENSSL_STUB = r'''
name=""
args=("$@")
for ((i=0; i<${#args[@]}; i++)); do [[ "${args[$i]}" == -servername ]] && name="${args[$((i+1))]}"; done
if tr ' ' '\n' < "$VPN_BOT_WIZARD_ROOT/etc/vpn-bot/tls/fullchain.pem" | grep -qx -- "$name"; then
  echo "Verification: OK"; exit 0
fi
echo "Verification error: hostname mismatch"; exit 1
'''
SYSTEMCTL_STUB = r'''
case "$*" in
  "list-units"*) : ;;
  "is-active xray") echo active ;;
  "restart xray") exit "$(cat "$SD/xray-restart-rc" 2>/dev/null || echo 0)" ;;
  *) : ;;
esac
'''

BOT_PLAN = {"ok": True, "changes": 1, "dns": 2, "digest": "00000000000000cd",
            "lines": [f"A record (the bot's, host): {NEW} → 198.51.100.1 (created, proxied=false, TTL 60)",
                      f"relay he1: RELAY_CHECK_SNI {OLD} → {NEW}"],
            "warnings": [], "blocking": []}
BOT_FINISH_PLAN = {"ok": True, "changes": 1, "dns": 0, "digest": "00000000000000ef",
                   "lines": [f"A record (the bot's, host): {OLD} — deleted at Cloudflare"], "warnings": [], "blocking": []}
BOT_OK = {"ok": True, "text": "2 change(s)", "items": [{"level": "green", "key": "dns", "text": f"{NEW} → 198.51.100.1"}]}
BOT_VERIFY_OK = {"ok": True, "text": f"1 relay(s) verify {NEW} from outside",
                 "items": [{"level": "green", "key": "outside", "text": f"relay he1: its check with SNI {NEW} passes"}]}
BOT_VERIFY_FAIL = {"ok": False, "text": f"no relay's check passes with SNI {NEW}",
                   "items": [{"level": "red", "key": "outside", "text": "relay he1: check exit 14"}]}
ADD_ANSWERS = {"plan": BOT_PLAN, "dns": BOT_OK, "apply": BOT_OK, "verify": BOT_VERIFY_OK}


class DomainHost(Host):
    def __init__(self, tmp: Path) -> None:
        super().__init__(tmp)
        self.env_path = self.file("/opt/vpn-service/.env")
        self.env_path.write_text(ENV, encoding="utf-8")
        self.env_path.chmod(0o640)
        self.xray_path = self.file("/usr/local/etc/xray/config.json")
        self.xray_path.parent.mkdir(parents=True)
        self.xray_path.write_text(json.dumps(XRAY_CONFIG, indent=2) + "\n", encoding="utf-8")
        self.xray_path.chmod(0o644)
        self.vhost = self.file("/etc/nginx/conf.d/selfsteal.conf")
        self.vhost.parent.mkdir(parents=True)
        self.vhost.write_text(VHOST, encoding="utf-8")
        conf = self.file(f"/root/.acme.sh/{OLD}_ecc/{OLD}.conf")
        conf.parent.mkdir(parents=True)
        conf.write_text(json.dumps({"name": OLD, "names": CERT_NAMES, "pair": "00000000000000aa", "reload": "ours"}),
                        encoding="utf-8")
        for path in ("/etc/vpn-bot/tls/fullchain.pem", "/etc/hysteria/cert.pem"):
            f = self.file(path)
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(" ".join(CERT_NAMES) + "\n", encoding="utf-8")
        (self.bin.parent / "fake_cert.py").write_text(FAKE_CERT, encoding="utf-8")
        self.stub("vpn-bot-cert", 'exec python3 -I "$SD/fake_cert.py" "$@"\n')
        # The real one, on the same root: which vhost is the site is its rule.
        self.stub("vpn-bot-site", 'VPN_BOT_SITE_SELFTEST=1 VPN_BOT_SITE_ROOT="$VPN_BOT_WIZARD_ROOT" '
                  f'VPN_BOT_SITE_SELFTEST_BIN="$VPN_BOT_WIZARD_SELFTEST_BIN" exec python3 -I {SITE} "$@"\n')
        self.stub("xray", 'exit "$(cat "$SD/xray-test-rc" 2>/dev/null || echo 0)"\n')
        self.stub("nginx", 'exit "$(cat "$SD/nginx-t-rc" 2>/dev/null || echo 0)"\n')
        self.stub("openssl", OPENSSL_STUB)
        self.stub("systemctl", SYSTEMCTL_STUB)

    def phase(self, run_id: int, phase: str, stage: str = "add", old: str = OLD, new: str = NEW, zone: str = ZONE,
              old_zone: str = "") -> Any:
        extra = ["--param", f"old_zone={old_zone}"] if old_zone else []
        return self.run([str(WIZ / "vpn-bot-wizard"), "run", "--mode", "domain", "--run", str(run_id), "--phase", phase,
                         "--param", f"stage={stage}", "--param", f"old={old}", "--param", f"new={new}",
                         "--param", f"zone={zone}", *extra])

    def flag(self, name: str, value: str = "1") -> None:
        (self.bin.parent / name).write_text(value, encoding="utf-8")

    def server_names(self) -> list[str]:
        config = json.loads(self.xray_path.read_text(encoding="utf-8"))
        names: list[str] = config["inbounds"][0]["streamSettings"]["realitySettings"]["serverNames"]
        return names

    def nginx_names(self) -> str:
        line = next(ln for ln in self.vhost.read_text(encoding="utf-8").splitlines() if "8443" not in ln
                    and "server_name" in ln and "example.org;" not in ln)
        return line.strip()

    def acme(self) -> dict[str, dict[str, Any]]:
        out = {}
        for conf in sorted(self.file("/root/.acme.sh").glob("*/*.conf")):
            out[conf.parent.name] = json.loads(conf.read_text(encoding="utf-8"))
        return out

    def env_text(self) -> str:
        return self.env_path.read_text(encoding="utf-8")


@pytest.fixture
def host(tmp_path: Path) -> DomainHost:
    return DomainHost(tmp_path)


def _plan(host: DomainHost, run_id: int) -> dict[str, Any]:
    return next(e for e in host.events(run_id) if e["event"] == "plan")


def _steps(host: DomainHost, run_id: int) -> dict[str, str]:
    """The last `steps` event, in its `order` — as the bot shows it."""
    event = [e for e in host.events(run_id) if e["event"] == "steps"][-1]
    return {k: event["steps"][k] for k in event["order"]}


def _grace(host: DomainHost, run_id: int = 1) -> None:
    """The add stage, planned and executed: the grace in place."""
    with FakeBot(host, run_id, ADD_ANSWERS):
        assert host.phase(run_id, "plan").returncode == 0
        proc = host.phase(run_id, "execute")
    assert proc.returncode == 0, proc.stderr
    assert host.events(run_id)[-1]["outcome"] == "succeeded", host.events(run_id)[-3:]


# --------------------------------------------------------------------------- #
# stage=add — the grace
# --------------------------------------------------------------------------- #
def test_the_add_plan_shows_every_change_and_changes_nothing(host: DomainHost) -> None:
    with FakeBot(host, 1, {"plan": BOT_PLAN}) as bot:
        proc = host.phase(1, "plan")
    assert proc.returncode == 0, proc.stderr
    assert finished(host.events(1))["outcome"] == "planned"
    assert [a["what"] for a in bot.asked] == ["plan"]
    assert (bot.asked[0]["stage"], bot.asked[0]["old"], bot.asked[0]["new"]) == ("add", OLD, NEW)
    text = _plan(host, 1)["text"]
    for line in (
        f"Add the new domain (grace: both work): {OLD} → {NEW} (zone {ZONE})",
        f"certificate: {OLD}, www.{OLD}",
        f"→ {OLD}, www.{OLD}, {NEW}, *.{NEW}",
        f"Xray vless-in serverNames: {OLD}",
        f"→ {OLD}, {NEW} (xray run -test, restart xray)",
        f"nginx /etc/nginx/conf.d/selfsteal.conf server_name: {OLD} www.{OLD}",
        f"→ {NEW} www.{NEW} {OLD} www.{OLD} (nginx -t, reload)",
        ".env (backed up first): 2 key(s)",
        f"XRAY_SNI: {OLD} → {NEW}",
        f"HYSTERIA2_SNI: {OLD} → {NEW}",
        "the subscription's host follows HYSTERIA2_SNI",
        "a dead-man rolls Xray, nginx and .env back",
        f"relay he1: RELAY_CHECK_SNI {OLD} → {NEW}",
        f"a TLS handshake on 127.0.0.1:8443 with {NEW} and with {OLD} verifies",
    ):
        assert line in text, line
    assert "XRAY_PUBLIC_HOST" not in text, "an address is not a name of the domain"
    assert host.env_text() == ENV and host.server_names() == [OLD] and host.vhost.read_text(encoding="utf-8") == VHOST
    assert list(host.acme()) == [f"{OLD}_ecc"] and not (host.bin.parent / "cert.log").exists()
    assert set(_steps(host, 1)) == {"dom_dns", "dom_cert", "dom_xray", "dom_nginx", "dom_env", "dom_bot", "dom_check",
                                    "dom_external", "dom_restart"}


API = f"server {{\n    listen 127.0.0.1:8443 ssl http2;\n    server_name api.{OLD};\n    return 404;\n}}\n"


def test_an_api_vhost_next_to_the_site_is_left_alone_and_named(host: DomainHost) -> None:
    api = host.vhost.with_name("api.conf")
    api.write_text(API, encoding="utf-8")
    with FakeBot(host, 2, ADD_ANSWERS):
        assert host.phase(2, "plan").returncode == 0
        text = _plan(host, 2)["text"]
        assert "⛔" not in text and f"⚠ /etc/nginx/conf.d/api.conf: another vhost on 127.0.0.1:8443 is named api.{OLD}" in text
        proc = host.phase(2, "execute")
    assert proc.returncode == 0, proc.stderr
    assert api.read_text(encoding="utf-8") == API
    assert f"    server_name {NEW} www.{NEW} {OLD} www.{OLD};   # the self-steal names\n" in host.vhost.read_text(encoding="utf-8")


def test_the_site_block_of_a_shared_file_is_the_one_that_changes(host: DomainHost) -> None:
    host.vhost.write_text(API + VHOST, encoding="utf-8")
    with FakeBot(host, 2, ADD_ANSWERS):
        assert host.phase(2, "plan").returncode == 0
        assert host.phase(2, "execute").returncode == 0
    text = host.vhost.read_text(encoding="utf-8")
    assert text == API + VHOST.replace(f"server_name {OLD} www.{OLD};", f"server_name {NEW} www.{NEW} {OLD} www.{OLD};")


def test_names_in_several_directives_are_one_list(host: DomainHost) -> None:
    """nginx reads several server_name lines of a server as one; the change writes them as one."""
    split = VHOST.replace(f"server_name {OLD} www.{OLD};", f"server_name {OLD};\n    server_name www.{OLD} {OLD};")
    host.vhost.write_text(split, encoding="utf-8")
    with FakeBot(host, 2, ADD_ANSWERS):
        assert host.phase(2, "plan").returncode == 0
        assert host.vhost.read_text(encoding="utf-8") == split
        assert host.phase(2, "execute").returncode == 0
    text = host.vhost.read_text(encoding="utf-8")
    assert text == VHOST.replace(f"server_name {OLD} www.{OLD};", f"server_name {NEW} www.{NEW} {OLD} www.{OLD};\n    ")
    host.vhost.write_text(VHOST.replace(f"    server_name {OLD} www.{OLD};   # the self-steal names\n", ""), encoding="utf-8")
    with FakeBot(host, 3, ADD_ANSWERS):
        assert host.phase(3, "plan").returncode == 0, "a site without a name takes every one: nothing to change"
        assert host.phase(3, "execute").returncode == 0
    assert "server_name" not in host.vhost.read_text(encoding="utf-8").partition("8443")[2]


def test_an_unclear_site_vhost_blocks_the_change(host: DomainHost) -> None:
    host.vhost.with_name("twin.conf").write_text(VHOST, encoding="utf-8")
    with FakeBot(host, 2, ADD_ANSWERS):
        host.phase(2, "plan")
    text = _plan(host, 2)["text"]
    assert "⛔ 2 nginx vhosts on 127.0.0.1:8443 may be the site" in text
    assert "⛔ candidate: /etc/nginx/conf.d/twin.conf" in text


def test_a_linked_vhost_is_changed_in_its_own_file(host: DomainHost) -> None:
    """sites-enabled/ holds a link to sites-available/: the link stays one."""
    real, link = host.file("/etc/nginx/sites-available/site"), host.file("/etc/nginx/sites-enabled/site")
    real.parent.mkdir()
    link.parent.mkdir()
    host.vhost.rename(real)
    real.chmod(0o640)
    link.symlink_to("../sites-available/site")
    with FakeBot(host, 2, ADD_ANSWERS):
        assert host.phase(2, "plan").returncode == 0
        assert "nginx /etc/nginx/sites-available/site server_name" in _plan(host, 2)["text"]
        assert host.phase(2, "execute").returncode == 0
    assert link.is_symlink() and real.stat().st_mode & 0o777 == 0o640
    assert f"server_name {NEW} www.{NEW}" in real.read_text(encoding="utf-8")


def test_a_vhost_linked_from_elsewhere_blocks_the_change(host: DomainHost) -> None:
    real = host.file("/srv/site.conf")
    real.parent.mkdir()
    host.vhost.rename(real)
    host.vhost.symlink_to(real)
    with FakeBot(host, 2, ADD_ANSWERS):
        host.phase(2, "plan")
    assert "⛔ /etc/nginx/conf.d/selfsteal.conf is a link to a file outside /etc/nginx" in _plan(host, 2)["text"]
    assert real.read_text(encoding="utf-8") == VHOST


def test_add_makes_both_names_work_and_points_everything_at_the_new_one(host: DomainHost) -> None:
    """The grace configurations: xray, nginx, hy2 (.env + the certificate) and the bot's relays."""
    with FakeBot(host, 2, ADD_ANSWERS) as bot:
        assert host.phase(2, "plan").returncode == 0
        proc = host.phase(2, "execute")
    assert proc.returncode == 0, proc.stderr
    assert host.events(2)[-1]["outcome"] == "succeeded"
    assert [a["what"] for a in bot.asked] == ["plan", "dns", "apply", "verify"]
    assert bot.asked[1]["digest"] == BOT_PLAN["digest"]
    # Xray: both names, everything else of the file as it was (clients, keys).
    assert host.server_names() == [OLD, NEW]
    config = json.loads(host.xray_path.read_text(encoding="utf-8"))
    assert config["inbounds"][0]["settings"]["clients"] == [{"id": "u1", "email": "k1"}]
    assert config["inbounds"][0]["streamSettings"]["realitySettings"]["privateKey"] == "PRIV"
    assert (host.xray_path.stat().st_mode & 0o777) == 0o644
    assert any(c.startswith("xray run -test -config /usr/local/etc/xray/") for c in host.calls_of("xray"))
    assert "systemctl restart xray" in host.calls_of("systemctl")
    # nginx: the new names first; the other server block and the comment untouched.
    text = host.vhost.read_text(encoding="utf-8")
    assert f"    server_name {NEW} www.{NEW} {OLD} www.{OLD};   # the self-steal names\n" in text
    assert "    server_name example.org;\n" in text and text.startswith("# a vhost for the decoy\n")
    assert "systemctl reload nginx" in host.calls_of("systemctl")
    # .env: the SNI keys (the subscription's host is HYSTERIA2_SNI); addresses and comments kept.
    env = host.env_text()
    assert f"XRAY_SNI={NEW}\n" in env and f'HYSTERIA2_SNI="{NEW}"\n' in env
    assert "XRAY_PUBLIC_HOST=198.51.100.1\n" in env and "# the domain\n" in env
    assert (host.env_path.stat().st_mode & 0o777) == 0o640
    # The certificate (hysteria reads it): every old name AND its new twin, its own name kept.
    acme = host.acme()
    assert list(acme) == [f"{OLD}_ecc"] and acme[f"{OLD}_ecc"]["names"] == [OLD, f"www.{OLD}", NEW, f"*.{NEW}"]
    issued = [json.loads(ln) for ln in (host.bin.parent / "cert.log").read_text(encoding="utf-8").splitlines()]
    assert issued[0][:5] == ["issue", "--names", f"{OLD},www.{OLD},{NEW},*.{NEW}", "--zone", ZONE]
    assert "--rename-from" not in issued[0] and issued[0][issued[0].index("--expect-pair") + 1] == "00000000000000aa"
    assert host.file("/etc/hysteria/cert.pem").read_text(encoding="utf-8").split() == [OLD, f"www.{OLD}", NEW, f"*.{NEW}"]
    # verify: a TLS handshake with each domain's names, then the outside check; then the restarts.
    items = [e for e in host.events(2) if e["event"] == "item" and e["key"] == "tls"]
    assert {i["text"].split("SNI ")[1].split(":")[0] for i in items} == {NEW, OLD, f"www.{OLD}"}
    assert all(i["level"] == "green" for i in items)
    assert [e["state"] for e in host.events(2) if e["event"] == "deadman"] == ["armed", "disarmed"]
    assert any("--on-active=2400" in c for c in host.calls_of("systemd-run"))
    assert "systemctl try-restart vpn-bot-subscription.service" in host.calls_of("systemctl")
    assert "systemctl try-restart --no-block vpn-bot.service" in host.calls_of("systemctl")
    assert set(_steps(host, 2).values()) == {"ok"}
    result = [e for e in host.events(2) if e["event"] == "result"][-1]
    assert result["verdict"] == "ok" and f"{OLD} + {NEW}: both names work" in result["text"]


def test_a_failed_outside_check_rolls_the_add_back(host: DomainHost) -> None:
    with FakeBot(host, 3, {**ADD_ANSWERS, "verify": BOT_VERIFY_FAIL}):
        assert host.phase(3, "plan").returncode == 0
        host.phase(3, "execute")
    assert host.events(3)[-1]["outcome"] == "rolled_back"
    assert host.env_text() == ENV
    assert host.server_names() == [OLD]
    assert host.vhost.read_text(encoding="utf-8") == VHOST
    assert host.acme()[f"{OLD}_ecc"]["names"] == CERT_NAMES, "the certificate's backup restored"
    assert host.file("/etc/hysteria/cert.pem").read_text(encoding="utf-8").split() == CERT_NAMES
    assert '["act"]' in (host.bin.parent / "cert.log").read_text(encoding="utf-8"), "the readers act on it again"
    assert host.calls_of("systemctl").count("systemctl restart xray") == 2, "applied, then back"
    assert not any("try-restart" in c for c in host.calls_of("systemctl")), "nothing restarts after a rollback"
    result = [e for e in host.events(3) if e["event"] == "result"][-1]
    assert "rolled back" in result["text"] and "the bot puts its own changes back itself" in result["text"]


def test_xray_refusing_the_config_rolls_the_certificate_back_and_leaves_xray(host: DomainHost) -> None:
    host.flag("xray-test-rc", "23")
    with FakeBot(host, 4, ADD_ANSWERS):
        assert host.phase(4, "plan").returncode == 0
        host.phase(4, "execute")
    assert host.events(4)[-1]["outcome"] == "rolled_back"
    assert _steps(host, 4)["dom_xray"] == "fail"
    assert host.server_names() == [OLD]
    assert "systemctl restart xray" not in host.calls_of("systemctl"), "a refused config is never restarted onto"
    assert host.acme()[f"{OLD}_ecc"]["names"] == CERT_NAMES and host.env_text() == ENV
    assert host.vhost.read_text(encoding="utf-8") == VHOST
    assert not list(host.file("/usr/local/etc/xray").glob(".config.json.domain.*")), "no temporary file left"


def test_a_failed_certificate_changes_nothing_else(host: DomainHost) -> None:
    host.flag("cert-fail")
    with FakeBot(host, 5, ADD_ANSWERS):
        assert host.phase(5, "plan").returncode == 0
        host.phase(5, "execute")
    assert host.events(5)[-1]["outcome"] == "rolled_back"
    assert _steps(host, 5)["dom_cert"] == "fail"
    assert host.server_names() == [OLD] and host.env_text() == ENV and host.vhost.read_text(encoding="utf-8") == VHOST
    assert not host.calls_of("systemd-run"), "the dead-man is armed only after the certificate"


def test_the_bots_xray_lock_is_taken_only_when_it_exists(host: DomainHost) -> None:
    bot_lock = host.file("/run/vpn-bot/xray/.config.json.lock")
    _grace(host)
    assert not bot_lock.exists(), "a root-owned lock file in the bot's directory would lock the bot out"
    assert host.file("/usr/local/etc/xray/.config.json.lock").exists()


# --------------------------------------------------------------------------- #
# The plan's refusals
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("old", "new", "zone", "old_zone", "why"),
    [
        (OLD, OLD, ZONE, "", "the same"),
        (OLD, f"x.{OLD}", ZONE, "", "one is under the other"),
        # Another zone must be named: the bot passes the old domain's zone (old_zone).
        (OLD, "edge.example.net", ZONE, "", f"edge.example.net is not in the zone {ZONE}"),
        (OLD, "edge.example.net", "example.net", "", "names the old domain's zone (old_zone)"),
        (OLD, "edge.example.net", "example.net", "example.com", f"{OLD} is not in the zone example.com"),
    ],
)
def test_the_plan_refuses_names_it_cannot_move(host: DomainHost, old: str, new: str, zone: str, old_zone: str,
                                               why: str) -> None:
    with FakeBot(host, 6, {"plan": BOT_PLAN}) as bot:
        proc = host.phase(6, "plan", old=old, new=new, zone=zone, old_zone=old_zone)
    assert proc.returncode != 0
    assert why in _plan(host, 6)["text"]
    assert not bot.asked, "nothing is asked of the bot for a plan that cannot be"


def test_the_plan_takes_the_bots_blocking(host: DomainHost) -> None:
    blocked = {**BOT_PLAN, "blocking": ["switched names: vpn.example.net points at the spare server — return the names to main first"]}
    with FakeBot(host, 7, {"plan": blocked}):
        proc = host.phase(7, "plan")
    assert proc.returncode != 0 and "return the names to main first" in _plan(host, 7)["text"]


def test_a_second_add_is_a_noop_once_the_grace_is_in_place(host: DomainHost) -> None:
    _grace(host, 1)
    with FakeBot(host, 8, {"plan": {**BOT_PLAN, "changes": 0, "dns": 0, "lines": []}}):
        proc = host.phase(8, "plan")
    assert proc.returncode == 0
    assert _plan(host, 8)["noop"] is True


# --------------------------------------------------------------------------- #
# stage=finish — only the old names go
# --------------------------------------------------------------------------- #
FINISH_ANSWERS = {"plan": BOT_FINISH_PLAN, "apply": BOT_OK, "verify": BOT_VERIFY_OK}


def test_finish_is_refused_before_the_grace(host: DomainHost) -> None:
    with FakeBot(host, 9, FINISH_ANSWERS):
        proc = host.phase(9, "plan", stage="finish")
    assert proc.returncode != 0
    text = _plan(host, 9)["text"]
    assert f".env still names {OLD}" in text and "«Добавить новый домен» first" in text


def test_finish_removes_only_the_old_names_and_never_a_new_one(host: DomainHost) -> None:
    _grace(host, 1)
    env_grace = host.env_text()
    with FakeBot(host, 10, FINISH_ANSWERS) as bot:
        assert host.phase(10, "plan", stage="finish").returncode == 0
        text = _plan(host, 10)["text"]
        assert f"its name {OLD} → {NEW}: a new acme.sh domain" in text
        proc = host.phase(10, "execute", stage="finish")
    assert proc.returncode == 0, proc.stderr
    assert host.events(10)[-1]["outcome"] == "succeeded"
    assert [a["what"] for a in bot.asked] == ["plan", "apply", "verify"]
    assert host.server_names() == [NEW]
    assert f"    server_name {NEW} www.{NEW};   # the self-steal names\n" in host.vhost.read_text(encoding="utf-8")
    assert host.env_text() == env_grace, ".env already says the new domain"
    acme = host.acme()
    assert list(acme) == [f"{NEW}_ecc"], "the old acme.sh domain is moved aside"
    assert acme[f"{NEW}_ecc"]["names"] == [NEW, f"*.{NEW}"] and acme[f"{NEW}_ecc"]["reload"] == "ours"
    issued = [json.loads(ln) for ln in (host.bin.parent / "cert.log").read_text(encoding="utf-8").splitlines()][-1]
    assert issued[issued.index("--names") + 1] == f"{NEW},*.{NEW}"
    assert issued[issued.index("--rename-from") + 1] == OLD
    aside = list(host.file("/var/lib/vpn-bot-wizard/backups/10").glob("acme-aside-*"))
    assert [p.name for p in aside] == [f"acme-aside-{OLD}_ecc"]
    tls = {e["text"].split("SNI ")[1].split(":")[0] for e in host.events(10) if e["event"] == "item" and e["key"] == "tls"}
    assert tls == {NEW}, "the old names are not probed after the finish"
    assert not any("try-restart" in c for c in host.calls_of("systemctl")[-6:]), ".env did not change: no restart"
    assert list(_steps(host, 10)) == ["dom_cert", "dom_xray", "dom_nginx", "dom_bot", "dom_check", "dom_external"]


def test_a_failed_finish_puts_the_old_names_back(host: DomainHost) -> None:
    _grace(host, 1)
    names_grace = host.server_names()
    vhost_grace = host.vhost.read_text(encoding="utf-8")
    with FakeBot(host, 11, {**FINISH_ANSWERS, "verify": BOT_VERIFY_FAIL}):
        assert host.phase(11, "plan", stage="finish").returncode == 0
        host.phase(11, "execute", stage="finish")
    assert host.events(11)[-1]["outcome"] == "rolled_back"
    assert host.server_names() == names_grace == [OLD, NEW]
    assert host.vhost.read_text(encoding="utf-8") == vhost_grace
    acme = host.acme()
    assert list(acme) == [f"{OLD}_ecc"], "the new acme.sh domain moved aside, the old one put back"
    assert acme[f"{OLD}_ecc"]["reload"] == "ours" and acme[f"{OLD}_ecc"]["names"] == [OLD, f"www.{OLD}", NEW, f"*.{NEW}"]
    assert host.file("/etc/hysteria/cert.pem").read_text(encoding="utf-8").split() == [OLD, f"www.{OLD}", NEW, f"*.{NEW}"]


def test_the_helper_is_executable_and_registered() -> None:
    path = WIZ / "vpn-bot-wizard-domain"
    assert os.access(path, os.X_OK)
    deploy = (ROOT / "scripts/deploy.sh").read_text(encoding="utf-8")
    assert '"scripts/wizard/vpn-bot-wizard-domain|/usr/local/sbin/vpn-bot-wizard-domain|required"' in deploy
    assert '"scripts/vpn-bot-domain-stats|/usr/local/sbin/vpn-bot-domain-stats|required"' in deploy


# --------------------------------------------------------------------------- #
# A move between two zones of the bot's token (vpn-bot-cert's DNS hook validates
# each name in its own zone): planned, applied, verified, rolled back, finished
# exactly like a move inside one zone — the helper passes both zones.
# --------------------------------------------------------------------------- #
NEW_ZONE = "example.net"
FAR = f"vpn.{NEW_ZONE}"
FAR_NAMES = [OLD, f"www.{OLD}", FAR, f"*.{FAR}"]


def _cert_calls(host: DomainHost) -> list[list[str]]:
    return [json.loads(ln) for ln in (host.bin.parent / "cert.log").read_text(encoding="utf-8").splitlines()]


def test_a_move_between_two_zones_plans_applies_verifies_and_finishes(host: DomainHost) -> None:
    far = {"new": FAR, "zone": NEW_ZONE, "old_zone": ZONE}
    with FakeBot(host, 20, ADD_ANSWERS):
        assert host.phase(20, "plan", **far).returncode == 0
        text = _plan(host, 20)["text"]
        assert f"{OLD} → {FAR} (zones {ZONE} → {NEW_ZONE})" in text
        assert f"in both zones (each name in its own: {NEW_ZONE}, {ZONE})" in text
        proc = host.phase(20, "execute", **far)
    assert proc.returncode == 0, proc.stderr
    assert host.events(20)[-1]["outcome"] == "succeeded", host.events(20)[-3:]
    issued = _cert_calls(host)[0]
    assert issued[:5] == ["issue", "--names", ",".join(FAR_NAMES), "--zone", f"{NEW_ZONE},{ZONE}"]
    assert host.acme()[f"{OLD}_ecc"]["names"] == FAR_NAMES
    tls = {e["text"].split("SNI ")[1].split(":")[0]: e["level"] for e in host.events(20)
           if e["event"] == "item" and e["key"] == "tls"}
    assert tls == dict.fromkeys(FAR_NAMES[:3], "green"), "both domains' names verified"
    assert host.server_names() == [OLD, FAR] and f"XRAY_SNI={FAR}\n" in host.env_text()
    # The finish names both zones too: the certificate is renamed to the far domain.
    with FakeBot(host, 21, FINISH_ANSWERS):
        assert host.phase(21, "plan", stage="finish", **far).returncode == 0
        proc = host.phase(21, "execute", stage="finish", **far)
    assert proc.returncode == 0, proc.stderr
    assert host.events(21)[-1]["outcome"] == "succeeded"
    issued = _cert_calls(host)[-1]
    assert issued[issued.index("--names") + 1] == f"{FAR},*.{FAR}"
    assert issued[issued.index("--zone") + 1] == f"{NEW_ZONE},{ZONE}" and issued[issued.index("--rename-from") + 1] == OLD
    assert list(host.acme()) == [f"{FAR}_ecc"] and host.server_names() == [FAR]


def test_a_failed_move_between_two_zones_is_rolled_back(host: DomainHost) -> None:
    far = {"new": FAR, "zone": NEW_ZONE, "old_zone": ZONE}
    with FakeBot(host, 22, {**ADD_ANSWERS, "verify": BOT_VERIFY_FAIL}):
        assert host.phase(22, "plan", **far).returncode == 0
        host.phase(22, "execute", **far)
    assert host.events(22)[-1]["outcome"] == "rolled_back"
    assert host.acme()[f"{OLD}_ecc"]["names"] == CERT_NAMES, "the certificate's backup restored"
    assert host.file("/etc/hysteria/cert.pem").read_text(encoding="utf-8").split() == CERT_NAMES
    assert host.env_text() == ENV and host.server_names() == [OLD] and host.vhost.read_text(encoding="utf-8") == VHOST
    assert ["act"] in _cert_calls(host), "the readers act on the restored pair"


def test_a_certificate_name_in_neither_zone_blocks_the_plan(host: DomainHost) -> None:
    conf = host.file(f"/root/.acme.sh/{OLD}_ecc/{OLD}.conf")
    data = json.loads(conf.read_text(encoding="utf-8"))
    data["names"] = [*CERT_NAMES, "cdn.example.com"]
    conf.write_text(json.dumps(data), encoding="utf-8")
    with FakeBot(host, 23, ADD_ANSWERS) as bot:
        proc = host.phase(23, "plan", new=FAR, zone=NEW_ZONE, old_zone=ZONE)
    assert proc.returncode != 0
    assert f"not in the zone(s) {NEW_ZONE}, {ZONE}: cdn.example.com" in _plan(host, 23)["text"]
    assert not bot.asked
