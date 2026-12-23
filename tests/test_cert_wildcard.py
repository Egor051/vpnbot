"""The wildcard certificate: the names asked for, the trial issue at the staging CA before the
real one, and what the readers serve afterwards (docs/certificate.md).

The helper and the wizard's `cert` mode run as subprocesses on the fake root of
tests/cert_fakes.py; the TLS checks are real handshakes with servers on loopback."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from cert_fakes import DOMAIN, OPENSSL, TOKEN, ZONE, CertHost, TlsServer, b64, make_pair
from test_cert_helper import HY_CERT, RELOAD, TLS_CHAIN, TLS_KEY, adopted_host
from test_wizard_cert_mode import WIZ, WizardCertHost

pytestmark = [
    pytest.mark.timeout(180),
    pytest.mark.skipif(OPENSSL is None, reason="needs the openssl binary"),
]

WILD = f"*.{DOMAIN}"
ACME = "/root/.acme.sh"
Server = Callable[..., TlsServer]


@pytest.fixture
def host(tmp_path: Path) -> WizardCertHost:
    return WizardCertHost(tmp_path)


@pytest.fixture
def server() -> Iterator[Server]:
    running: list[TlsServer] = []

    def start(chain: Path, key: Path, **kw: Any) -> TlsServer:
        running.append(TlsServer(chain, key, **kw))
        return running[-1]

    yield start
    for one in running:
        one.close()


def staged(host: CertHost) -> list[bool]:
    """Every --issue call: is it the trial?"""
    return ["letsencrypt_test" in e["argv"] for e in host.acme_log() if "--issue" in e.get("argv", [])]


def tree(host: CertHost, path: str) -> dict[str, bytes]:
    base = host.file(path)
    return {str(p.relative_to(base)): p.read_bytes() for p in sorted(base.rglob("*")) if p.is_file()}


def checks(report: dict[str, Any]) -> dict[str, str]:
    return {c["who"].split(" ")[0]: c["state"] for c in report["checks"]}


# --------------------------------------------------------------------------- #
# The names
# --------------------------------------------------------------------------- #
def test_a_clean_host_gets_the_domain_and_its_wildcard_without_the_covered_names(host: WizardCertHost) -> None:
    """Let's Encrypt refuses www.<domain> beside *.<domain>: it is left out, a deeper name stays."""
    host.token()
    names = f"{WILD},www.{DOMAIN},{DOMAIN},api.{DOMAIN},a.b.{DOMAIN}"
    chain, _ = host.next_pair([DOMAIN, WILD, f"a.b.{DOMAIN}"])
    assert host.wizard(1, "plan", action="issue", names=names, zone=ZONE).returncode == 0
    text = host.plan_text(1)
    assert f"Left out: www.{DOMAIN}, api.{DOMAIN}" in text and "First a trial at Let's Encrypt's staging CA" in text
    assert "Note: without" not in text
    proc = host.wizard(1, "execute", action="issue", names=names, zone=ZONE)
    assert proc.returncode == 0 and host.outcome(1) == "succeeded", proc.stderr
    issued = next(e["argv"] for e in host.acme_log() if "letsencrypt" in e.get("argv", []))
    assert [issued[i + 1] for i, a in enumerate(issued) if a == "-d"] == [DOMAIN, WILD, f"a.b.{DOMAIN}"]
    assert host.file(HY_CERT).read_bytes() == chain and host.conf()["Le_Domain"] == DOMAIN


def test_the_certificates_own_name_is_not_dropped_under_a_wildcard(host: WizardCertHost) -> None:
    """The certificate is www.<domain>'s: acme.sh would need a new domain directory."""
    chain, key = host.acme_domain(f"www.{DOMAIN}", conf={"Le_RealKeyPath": "", "Le_RealFullChainPath": "", "Le_ReloadCmd": b64(RELOAD)})
    host.lay_out(chain, key)
    host.token()
    proc = host.cert("issue", "--names", f"www.{DOMAIN},{DOMAIN},{WILD}", "--zone", ZONE)
    assert proc.returncode == 3 and "leave that wildcard out" in proc.stderr
    assert host.wizard(2, "plan", action="issue", names=f"www.{DOMAIN},{WILD}", zone=ZONE).returncode != 0
    assert host.acme_log() == []


def test_the_plan_says_what_stays_uncovered(host: WizardCertHost) -> None:
    host.token()
    names = f"{DOMAIN},www.{DOMAIN}"
    assert host.wizard(3, "plan", action="issue", names=names, zone=ZONE, hosts=f"ru.{DOMAIN},www.{DOMAIN}").returncode == 0
    text = host.plan_text(3)
    assert f"without {WILD} the certificate does not cover" in text and f"not covered after this: ru.{DOMAIN} —" in text
    assert host.wizard(4, "plan", action="issue", names=f"{DOMAIN},{WILD}", zone=ZONE,
                       hosts=f"ru.{DOMAIN},a.b.{DOMAIN}").returncode == 0
    assert f"not covered after this: a.b.{DOMAIN} —" in host.plan_text(4), "a wildcard is one label"


# --------------------------------------------------------------------------- #
# The trial issue
# --------------------------------------------------------------------------- #
def test_the_trial_goes_first_in_a_home_of_its_own_that_is_deleted(host: WizardCertHost) -> None:
    adopted_host(host)
    host.token()
    host.write(f"{ACME}/account.conf", "ACCOUNT_CONF='kept'\n", 0o600)
    left = host.file("/root/.vpn-bot-cert-staging-killed")
    left.mkdir(parents=True)
    before = tree(host, ACME)
    host.next_pair([DOMAIN, WILD])
    code, report = host.json("rehearse", "--names", f"{DOMAIN},{WILD}", "--zone", ZONE)
    assert code == 0 and report["rehearsed"] == [DOMAIN, WILD] and staged(host) == [True]
    (argv,) = (e["argv"] for e in host.acme_log() if "--issue" in e.get("argv", []))
    home = argv[argv.index("--home") + 1]
    assert argv[argv.index("--config-home") + 1] == home and home.startswith(str(host.file("/root/.vpn-bot-cert-staging-")))
    assert tree(host, ACME) == before, "the account, the CA and the domain's conf are not touched"
    assert not Path(home).exists() and not left.exists(), "it holds the token: also a killed run's goes"
    assert TOKEN not in str(report)


@pytest.mark.parametrize("why", ["refused", "bad pair"])
def test_a_failed_trial_starts_no_real_issue_and_changes_nothing(host: WizardCertHost, why: str) -> None:
    chain, _ = adopted_host(host)
    host.token()
    names = f"{DOMAIN},{WILD}"
    if why == "refused":
        host.flag("acme-fail-staging")
    host.next_pair([DOMAIN])  # "bad pair": without the wildcard
    before = tree(host, ACME)
    assert host.wizard(5, "plan", action="issue", names=names, zone=ZONE).returncode == 0
    host.reset_calls()
    assert host.wizard(5, "execute", action="issue", names=names, zone=ZONE).returncode == 1
    events = host.events(5)
    assert staged(host) == [True], "the weekly limit is not spent"
    assert not [e for e in events if e["event"] == "backup"], "nothing was changed: nothing to back up"
    results = [e["text"] for e in events if e["event"] == "result"]
    assert any("the real one was not started" in r for r in results), results
    assert tree(host, ACME) == before and host.file(HY_CERT).read_bytes() == chain and host.actions() == []


def test_a_failed_real_issue_after_the_trial_goes_back(host: WizardCertHost) -> None:
    chain, _ = adopted_host(host)
    host.token()
    host.next_pair([DOMAIN, WILD])
    host.flag("acme-fail-real")
    before = tree(host, ACME)
    assert host.wizard(6, "plan", action="issue", names=f"{DOMAIN},{WILD}", zone=ZONE).returncode == 0
    assert host.wizard(6, "execute", action="issue", names=f"{DOMAIN},{WILD}", zone=ZONE).returncode == 1
    assert host.outcome(6) == "rolled_back" and staged(host) == [True, False]
    assert tree(host, ACME) == before and host.file(HY_CERT).read_bytes() == chain == host.file(TLS_CHAIN).read_bytes()


def test_a_renewal_keeps_the_names_and_the_reload_command_and_needs_no_trial(host: WizardCertHost) -> None:
    chain, key = host.acme_domain(alt=[WILD], conf={"Le_RealKeyPath": "", "Le_RealFullChainPath": "", "Le_ReloadCmd": b64(RELOAD)})
    host.lay_out(chain, key)
    host.token()
    host.next_pair([DOMAIN, WILD])
    assert host.wizard(7, "plan", action="renew", zone=ZONE).returncode == 0
    assert host.wizard(7, "execute", action="renew", zone=ZONE).returncode == 0
    conf = host.conf()
    assert (conf["Le_Alt"], conf["Le_ReloadCmd"]) == (WILD, b64(RELOAD)) and staged(host) == []


# --------------------------------------------------------------------------- #
# What the readers serve
# --------------------------------------------------------------------------- #
def test_served_asks_nginx_and_the_subscription_port_by_tls(host: WizardCertHost, server: Server) -> None:
    chain, _ = adopted_host(host)
    host.trust(chain)
    web = server(host.file(TLS_CHAIN), host.file(TLS_KEY), proxy_protocol=True)
    sub = server(host.file(TLS_CHAIN), host.file(TLS_KEY))
    host.nginx_vhost(web.port, listen="ssl http2 proxy_protocol default_server")
    env = host.file("/opt/vpn-service/.env")
    env.write_text(env.read_text(encoding="utf-8") + f"SUBSCRIPTION_ENABLED=true\nSUBSCRIPTION_PUBLIC_PORT={sub.port}\n", encoding="utf-8")
    code, report = host.json("served")
    assert checks(report) == {"hysteria": "warn", "nginx": "ok", "subscription": "ok"} and code == 0, report
    assert report["serial"] and all(report["serial"] in c["text"] for c in report["checks"][1:])


def test_a_reader_that_still_serves_the_old_certificate_fails(host: WizardCertHost, server: Server) -> None:
    old, _ = adopted_host(host)
    web = server(host.file(TLS_CHAIN), host.file(TLS_KEY), frozen=True)
    host.nginx_vhost(web.port)
    chain, key = host.acme_domain(conf={"Le_RealKeyPath": "", "Le_RealFullChainPath": "", "Le_ReloadCmd": b64(RELOAD)}, days=80)
    host.lay_out(chain, key)
    host.trust(old, chain)
    code, report = host.json("served")
    assert code == 1 and checks(report)["nginx"] == "fail"
    assert "still serves another certificate" in str(report)
    host.trust(chain)  # not valid any more: a strict check
    assert "does not pass the check" in str(host.json("served")[1])
    web.close()
    assert "no TLS answer" in str(host.json("served")[1]) and host.json("served")[0] == 1, "its own port is silent"


def test_hysteria_has_to_be_started_after_the_pair_was_laid_out(host: WizardCertHost) -> None:
    adopted_host(host)
    started = host.sd / "started-hysteria-server"
    now = time.clock_gettime(time.CLOCK_MONOTONIC)
    started.write_text(f"{int((now - 3) * 1e6)}\n", encoding="utf-8")
    for path in (HY_CERT, "/etc/hysteria/key.pem"):
        os.utime(host.file(path), (time.time() - 60, time.time() - 60))
    assert checks(host.json("served")[1])["hysteria"] == "ok"
    os.utime(host.file(HY_CERT))
    code, report = host.json("served")
    assert code == 1 and checks(report)["hysteria"] == "fail"


def test_the_other_names_of_the_subscription(host: WizardCertHost, server: Server) -> None:
    """A name that does not answer or is not covered is a warning; a certificate refused is not."""
    chain, key = host.acme_domain(alt=[WILD], conf={"Le_RealKeyPath": "", "Le_RealFullChainPath": "", "Le_ReloadCmd": b64(RELOAD)})
    host.lay_out(chain, key)
    host.trust(chain)
    good = server(host.file(TLS_CHAIN), host.file(TLS_KEY))
    other = server(*make_pair(host.tmp / "other", [f"he.{DOMAIN}"]))
    silent = server(host.file(TLS_CHAIN), host.file(TLS_KEY))
    silent.close()
    host.extra["VPN_BOT_CERT_SELFTEST_RESOLVE"] = (
        f'{{"ru.{DOMAIN}": "127.0.0.1:{good.port}", "he.{DOMAIN}": "127.0.0.1:{other.port}", "x.{DOMAIN}": "127.0.0.1:{silent.port}"}}')
    code, report = host.json("served", "--probe", f"ru.{DOMAIN}:2096", "--probe", f"x.{DOMAIN}:2096", "--probe", f"a.b.{DOMAIN}:2096")
    states = checks(report)
    assert code == 0 and (states[f"ru.{DOMAIN}:2096"], states[f"x.{DOMAIN}:2096"], states[f"a.b.{DOMAIN}:2096"]) == ("ok", "warn", "warn")
    code, report = host.json("served", "--probe", f"he.{DOMAIN}:2096")
    assert code == 1 and checks(report)[f"he.{DOMAIN}:2096"] == "fail"


def test_a_reader_that_does_not_serve_the_new_certificate_rolls_the_issue_back(host: WizardCertHost, server: Server) -> None:
    old, _ = adopted_host(host)
    host.token()
    new, _ = host.next_pair([DOMAIN, WILD])
    host.trust(old, new)
    web = server(host.file(TLS_CHAIN), host.file(TLS_KEY), frozen=True)
    host.nginx_vhost(web.port)
    names = f"{DOMAIN},{WILD}"
    assert host.wizard(8, "plan", action="issue", names=names, zone=ZONE).returncode == 0
    assert host.wizard(8, "execute", action="issue", names=names, zone=ZONE).returncode == 1
    assert host.outcome(8) == "rolled_back"
    items = {e["text"]: e["level"] for e in host.events(8) if e["event"] == "item"}
    assert [v for k, v in items.items() if k.startswith(f"nginx 127.0.0.1:{web.port} ({DOMAIN}): still serves")] == ["red"], items
    assert host.file(HY_CERT).read_bytes() == old == host.file(TLS_CHAIN).read_bytes()
    assert any(ln.startswith("vpn-bot-cert act") for ln in host.calls_of("vpn-bot-cert")), "the readers take it again"


def test_a_backup_address_that_does_not_answer_is_only_a_warning(host: WizardCertHost, server: Server) -> None:
    old, _ = adopted_host(host)
    host.token()
    new, _ = host.next_pair([DOMAIN, WILD])
    host.trust(old, new)
    web = server(host.file(TLS_CHAIN), host.file(TLS_KEY))
    host.nginx_vhost(web.port)
    closed = server(host.file(TLS_CHAIN), host.file(TLS_KEY))
    closed.close()
    env = host.file("/opt/vpn-service/.env")
    env.write_text(env.read_text(encoding="utf-8") + "SUBSCRIPTION_PUBLIC_PORT=2096\n", encoding="utf-8")
    host.extra["VPN_BOT_CERT_SELFTEST_RESOLVE"] = f'{{"ru.{DOMAIN}": "127.0.0.1:{closed.port}"}}'
    run: dict[str, str] = {"action": "issue", "names": f"{DOMAIN},{WILD}", "zone": ZONE, "hosts": f"ru.{DOMAIN}"}
    assert host.wizard(9, "plan", **run).returncode == 0
    proc = host.wizard(9, "execute", **run)
    assert proc.returncode == 0 and host.outcome(9) == "succeeded", proc.stderr
    items = {e["text"].split(": ")[0]: e["level"] for e in host.events(9) if e["event"] == "item"}
    assert items[f"ru.{DOMAIN}:2096"] == "yellow" and items[f"nginx 127.0.0.1:{web.port} ({DOMAIN})"] == "green"


# --------------------------------------------------------------------------- #
# The self-check
# --------------------------------------------------------------------------- #
def test_the_self_check_wants_every_name_clients_get_covered(host: WizardCertHost) -> None:
    chain, key = host.acme_domain(alt=[WILD], conf={"Le_RealKeyPath": "", "Le_RealFullChainPath": "", "Le_ReloadCmd": b64(RELOAD)})
    host.lay_out(chain, key)
    db_path = host.file("/opt/vpn-service/data/vpn.db")
    db_path.parent.mkdir(parents=True)
    env = host.file("/opt/vpn-service/.env")
    env.write_text(env.read_text(encoding="utf-8") + "XRAY_SNI=www.example.com\n", encoding="utf-8")
    runs = iter(range(21, 30))

    def names(**meta: str) -> tuple[str, str]:
        db_path.unlink(missing_ok=True)
        with contextlib.closing(sqlite3.connect(db_path)) as db, db:
            db.execute("CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            db.execute("CREATE TABLE relays (host TEXT, role TEXT, enabled INTEGER)")
            db.execute("INSERT INTO relays VALUES ('he.example.org', 'hub', 1)")
            db.executemany("INSERT INTO schema_meta VALUES (?, ?)", meta.items())
        run = next(runs)
        subprocess.run([sys.executable, "-I", str(WIZ / "vpn-bot-wizard-selfcheck"), "apply", "--run", str(run)],
                       capture_output=True, text=True, timeout=120, check=False,
                       env=host.env(VPN_BOT_WIZARD_SELFTEST="1", VPN_BOT_WIZARD_ROOT=str(host.root),
                                    VPN_BOT_WIZARD_SELFTEST_BIN=str(host.bin)))
        found = [e for e in host.events(run) if e["event"] == "item" and e["key"] == "cert:names"]
        assert len(found) == 1, host.events(run)
        return found[0]["level"], found[0]["text"]

    level, text = names(sub_backup_host=f"ru.{DOMAIN}")
    assert level == "green" and text.endswith(f": {DOMAIN}, ru.{DOMAIN}"), "another site's SNI is not this certificate's"
    level, text = names(sub_backup_host=f"a.b.{DOMAIN}")
    assert level == "red" and f"a.b.{DOMAIN}" in text and WILD in text
    # The hub's address: the endpoint leaves it out itself once it knows the certificate.
    assert names(failover_sub_fallback_url="1")[0] == "red"
    assert names(failover_sub_fallback_url="1", sub_cert_names=f'["{DOMAIN}"]')[0] == "green"
    assert names(failover_sub_fallback_url="0")[0] == "green"
