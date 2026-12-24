"""scripts/vpn-bot-cert — the bot's certificate: the registry of its readers, deploy with a
rollback per group, the adoption of the hand-made acme.sh setup, issue / renew with the bot's
ONE Cloudflare token (docs/certificate.md).

Every test runs the helper as a subprocess under VPN_BOT_CERT_SELFTEST=1 on a fake root
(tests/cert_fakes.py): a fake acme.sh with acme.sh's on-disk contract, systemctl / nginx
stubs, and REAL certificates from the real openssl — the helper's key-matches-certificate
and SAN checks run on them. No network, no root.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from cert_fakes import (
    DOMAIN,
    HELPER,
    OPENSSL,
    TOKEN,
    ZONE,
    ZONE2,
    ZONE2_ID,
    ZONE_ID,
    CertHost,
    FakeCloudflare,
    b64,
    fp,
    make_pair,
)

pytestmark = [
    pytest.mark.timeout(180),
    pytest.mark.skipif(OPENSSL is None, reason="needs the openssl binary"),
]

RELOAD = "/usr/local/sbin/vpn-bot-cert deploy"
TLS_CHAIN, TLS_KEY = "/etc/vpn-bot/tls/fullchain.pem", "/etc/vpn-bot/tls/privkey.pem"
HY_CERT, HY_KEY = "/etc/hysteria/cert.pem", "/etc/hysteria/key.pem"


@pytest.fixture
def host(tmp_path: Path) -> CertHost:
    h = CertHost(tmp_path)
    h.install_acme()
    return h


@pytest.fixture
def mod(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    """The helper as a module, loaded UNDER the seam: nothing it runs can reach the host."""
    monkeypatch.setenv("VPN_BOT_CERT_SELFTEST", "1")
    (tmp_path / "no-stubs").mkdir()
    monkeypatch.setenv("VPN_BOT_CERT_SELFTEST_BIN", str(tmp_path / "no-stubs"))
    loader = importlib.machinery.SourceFileLoader("vpn_bot_cert_under_test", str(HELPER))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    try:
        yield module
    finally:
        sys.modules.pop(loader.name, None)


def adopted_host(host: CertHost) -> tuple[bytes, bytes]:
    """A host already adopted: the bot's reloadcmd, no file targets, every copy current."""
    chain, key = host.acme_domain(conf={"Le_RealKeyPath": "", "Le_RealFullChainPath": "", "Le_ReloadCmd": b64(RELOAD)})
    host.lay_out(chain, key)
    return chain, key


# --------------------------------------------------------------------------- #
# The registry
# --------------------------------------------------------------------------- #
def test_the_registry_is_the_hosts_readers_exactly(mod: ModuleType) -> None:
    table = {
        c.name: (c.unit, c.action, c.marker, c.check,
                 [(f.path, f.source, f.owner, f.group, oct(f.mode)) for f in c.files])
        for c in mod.CONSUMERS
    }
    assert table == {
        "hysteria": ("hysteria-server", "restart", "hysteria2", (), [
            (HY_CERT, "fullchain", "hysteria", "hysteria", "0o644"),
            (HY_KEY, "key", "hysteria", "hysteria", "0o600"),
        ]),
        "nginx": ("nginx", "reload", "", ("nginx", "-t", "-q"), [
            (TLS_CHAIN, "fullchain", "root", "vpn-bot", "0o640"),
            (TLS_KEY, "key", "root", "vpn-bot", "0o640"),
        ]),
        "subscription": ("vpn-bot-subscription", "try-restart", "", (), [
            (TLS_CHAIN, "fullchain", "root", "vpn-bot", "0o640"),
            (TLS_KEY, "key", "root", "vpn-bot", "0o640"),
        ]),
    }
    assert (mod.TLS_DIR.path, mod.TLS_DIR.owner, mod.TLS_DIR.group, mod.TLS_DIR.mode) == ("/etc/vpn-bot/tls", "root", "root", 0o755)


def test_every_consumer_reads_one_pair_and_a_shared_path_has_one_spec(mod: ModuleType) -> None:
    specs: dict[str, object] = {}
    for c in mod.CONSUMERS:
        assert sorted(f.source for f in c.files) == ["fullchain", "key"], c.name
        assert c.action in ("restart", "reload", "try-restart")
        for f in c.files:
            assert specs.setdefault(f.path, f) == f, f"{f.path}: two consumers disagree on its owner/mode"
            assert f.path.startswith(c.directory.path + "/")


def test_consumers_sharing_files_are_one_group(mod: ModuleType) -> None:
    groups = mod.groups_of(list(mod.CONSUMERS))
    assert [[c.name for c in g] for g in groups] == [["hysteria"], ["nginx", "subscription"]]


def test_the_registry_matches_the_tracked_hooks_ownership() -> None:
    """deploy/vpn-bot-acme-reload.sh's defaults are the measured host: the registry must not drift from them."""
    hook = (Path(__file__).resolve().parents[1] / "deploy" / "vpn-bot-acme-reload.sh").read_text(encoding="utf-8")
    for line in ('TLS_GROUP="${TLS_GROUP:-vpn-bot}"', 'FULLCHAIN_MODE="${FULLCHAIN_MODE:-0640}"',
                 'PRIVKEY_MODE="${PRIVKEY_MODE:-0640}"', 'HYSTERIA_OWNER="${HYSTERIA_OWNER:-hysteria}"'):
        assert line in hook
    assert "-m 0644" in hook and "-m 0600" in hook


# --------------------------------------------------------------------------- #
# Adoption of the production setup
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("reloadcmd", ["", "systemctl restart hysteria-server", "/usr/local/sbin/acme-reload.sh"])
def test_adoption_of_the_prod_conf_leaves_one_reloadcmd_and_no_file_targets(host: CertHost, reloadcmd: str) -> None:
    """Le_RealFullChainPath=/etc/vpn-bot/tls/…, Le_ReloadCmd empty / partial / the old hook:
    afterwards acme.sh copies nothing itself and calls exactly `vpn-bot-cert deploy`. The
    certificate is NOT reissued."""
    chain, key = host.acme_domain(conf={"Le_ReloadCmd": b64(reloadcmd) if reloadcmd else ""})
    host.lay_out(chain, key)
    host.token()
    host.write("/root/.acme.sh/account.conf", f"SAVED_CF_Token='{TOKEN}'\n", 0o600)
    rc, st = host.json("status")
    assert rc == 0 and st["candidate"] == DOMAIN and not st["adopted"]
    level = {p["key"]: p["level"] for p in st["problems"]}["reloadcmd"]
    assert level == ("yellow" if reloadcmd.endswith("acme-reload.sh") else "red")
    proc = host.cert("adopt")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    conf = host.conf()
    assert conf["Le_ReloadCmd"] == b64(RELOAD)
    assert all(conf[k] == "" for k in ("Le_RealCertPath", "Le_RealCACertPath", "Le_RealKeyPath", "Le_RealFullChainPath"))
    reloads = [k for k in conf if k == "Le_ReloadCmd"]
    assert reloads == ["Le_ReloadCmd"]
    assert [e for e in host.acme_log() if "--issue" in e.get("argv", []) or "--renew" in e.get("argv", [])] == []
    assert host.file("/root/.acme.sh/example.net_ecc/fullchain.cer").read_bytes() == chain
    # Every copy already equalled acme.sh's: nothing restarted, the state records it.
    assert host.actions() == []
    rc, st = host.json("status")
    assert st["adopted"] and st["domain"] == DOMAIN and st["verdict"] == "ok", st["problems"]
    assert all(c["took_current"] for c in st["consumers"] if c["installed"])


def test_adoption_fixes_a_reader_the_old_reloadcmd_left_behind(host: CertHost, tmp_path: Path) -> None:
    """The incident: the reloadcmd reached only a part of the readers — hysteria kept an
    old copy. Adoption lays the current pair out to it and restarts it, and only it."""
    chain, key = host.acme_domain(conf={"Le_ReloadCmd": b64("systemctl reload nginx")})
    old_chain, old_key = make_pair(tmp_path / "old", [DOMAIN], days=20)
    host.lay_out(chain, key, hysteria=(old_chain.read_bytes(), old_key.read_bytes()))
    rc, st = host.json("status")
    problems = {p["key"]: p["level"] for p in st["problems"]}
    assert problems["copy:hysteria"] == "yellow"
    rc, plan = host.json("adopt", "--dry-run")
    assert rc == 0
    assert {g["consumers"][0]: g["act"] for g in plan["groups"]} == {"hysteria": ["hysteria"], "nginx": []}
    assert any("Le_ReloadCmd" in d and RELOAD in d for d in plan["conf_diff"])
    assert host.conf()["Le_ReloadCmd"] == b64("systemctl reload nginx"), "a dry run changes nothing"
    assert host.cert("adopt").returncode == 0
    assert host.file(HY_CERT).read_bytes() == chain and host.file(HY_KEY).read_bytes() == key
    assert host.owner(HY_KEY) == ("hysteria", "hysteria") and host.mode(HY_KEY) == 0o600
    assert host.actions() == ["systemctl restart -- hysteria-server"]


def test_adopt_refuses_an_already_adopted_or_an_ambiguous_host(host: CertHost) -> None:
    adopted_host(host)
    proc = host.cert("adopt")
    assert proc.returncode == 3 and "already" in proc.stderr


def test_adopt_refuses_two_candidates(host: CertHost) -> None:
    host.acme_domain()
    host.acme_domain("other.example.net", conf={"Le_ReloadCmd": b64("/usr/local/sbin/acme-reload.sh"),
                                                "Le_RealFullChainPath": "", "Le_RealKeyPath": ""})
    proc = host.cert("adopt")
    assert proc.returncode == 3 and "more than one" in proc.stderr
    assert host.cert("adopt", "--domain", DOMAIN).returncode == 0
    assert host.conf()["Le_ReloadCmd"] == b64(RELOAD)


def test_adoption_refuses_a_pair_that_does_not_match(host: CertHost, tmp_path: Path) -> None:
    host.acme_domain()
    _, other_key = make_pair(tmp_path / "other", [DOMAIN])
    host.file("/root/.acme.sh/example.net_ecc/example.net.key").write_bytes(other_key.read_bytes())
    proc = host.cert("adopt")
    assert proc.returncode == 3 and "does not match" in proc.stderr
    assert host.conf()["Le_ReloadCmd"] == ""


# --------------------------------------------------------------------------- #
# deploy
# --------------------------------------------------------------------------- #
def test_deploy_lays_out_every_reader_with_its_owner_and_mode(host: CertHost) -> None:
    host.acme_domain(conf={"Le_RealKeyPath": "", "Le_RealFullChainPath": "", "Le_ReloadCmd": b64(RELOAD)})
    proc = host.cert("deploy")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    chain = host.file("/root/.acme.sh/example.net_ecc/fullchain.cer").read_bytes()
    for path, owner, mode in ((TLS_CHAIN, ("root", "vpn-bot"), 0o640), (TLS_KEY, ("root", "vpn-bot"), 0o640),
                              (HY_CERT, ("hysteria", "hysteria"), 0o644), (HY_KEY, ("hysteria", "hysteria"), 0o600)):
        assert host.file(path).is_file(), path
        assert host.owner(path) == owner and host.mode(path) == mode, path
    assert host.file(TLS_CHAIN).read_bytes() == chain == host.file(HY_CERT).read_bytes()
    assert host.mode("/etc/vpn-bot/tls") == 0o755
    assert host.actions() == ["systemctl restart -- hysteria-server", "systemctl reload -- nginx",
                              "systemctl try-restart -- vpn-bot-subscription"]
    assert host.calls_of("nginx") == ["nginx -t -q"]
    leftovers = [p.name for p in host.file("/etc/vpn-bot/tls").iterdir() if "vpn-bot-cert" in p.name]
    assert leftovers == []
    # Again: nothing changed, nothing is restarted.
    host.reset_calls()
    assert host.cert("deploy").returncode == 0
    assert host.actions() == []


def test_a_renewal_reaches_every_reader(host: CertHost) -> None:
    """What acme.sh does on a renewal: new files in its own directory, then the reloadcmd
    from inside it with Le_Domain set — every installed reader gets the new pair."""
    adopted_host(host)
    host.json("deploy")
    new_chain, new_key = host.next_pair([DOMAIN])
    host.reset_calls()
    proc = host.cert("renew", "--force")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    for path in (TLS_CHAIN, HY_CERT):
        assert host.file(path).read_bytes() == new_chain
    assert host.file(HY_KEY).read_bytes() == new_key
    assert sorted(host.actions()) == ["systemctl reload -- nginx", "systemctl restart -- hysteria-server",
                                      "systemctl try-restart -- vpn-bot-subscription"]


def test_a_failing_reader_gets_its_old_files_back_and_the_others_keep_the_new(host: CertHost) -> None:
    old_chain, old_key = adopted_host(host)
    host.json("deploy")  # the state: every reader took the current pair
    new_chain, new_key = host.next_pair([DOMAIN])
    host.flag("fail-restart-hysteria-server")
    host.reset_calls()
    proc = host.cert("renew", "--force")
    assert proc.returncode == 1, proc.stdout + proc.stderr
    # hysteria: rolled back to the old pair, restarted again on it.
    assert host.file(HY_CERT).read_bytes() == old_chain and host.file(HY_KEY).read_bytes() == old_key
    assert host.owner(HY_KEY) == ("hysteria", "hysteria") and host.mode(HY_KEY) == 0o600
    assert host.actions().count("systemctl restart -- hysteria-server") == 2
    # nginx + subscription: the new pair, reloaded / try-restarted once.
    assert host.file(TLS_CHAIN).read_bytes() == new_chain and host.file(TLS_KEY).read_bytes() == new_key
    assert host.actions().count("systemctl reload -- nginx") == 1
    leftovers = [p.name for p in host.file("/etc/hysteria").iterdir() if "vpn-bot-cert" in p.name]
    assert leftovers == []
    _, st = host.json("status")
    hy = next(c for c in st["consumers"] if c["name"] == "hysteria")
    assert hy["in_sync"] is False and hy["took_current"] is False
    assert {p["key"] for p in st["problems"]} >= {"copy:hysteria"}
    # The next deploy (the fix, or the next renewal) tries it again.
    (host.sd / "fail-restart-hysteria-server").unlink()
    host.reset_calls()
    assert host.cert("deploy").returncode == 0
    assert host.file(HY_CERT).read_bytes() == new_chain
    assert host.actions() == ["systemctl restart -- hysteria-server"]


def test_a_reader_that_dies_after_its_restart_is_rolled_back(host: CertHost) -> None:
    old_chain, _ = adopted_host(host)
    host.next_pair([DOMAIN])
    host.flag("dies-hysteria-server")
    rc, report = host.json("renew", "--force")
    assert rc == 1
    group = next(g for g in report["groups"] if g["consumers"] == ["hysteria"])
    assert group["result"] == "rolled_back" and "not active" in group["error"]
    assert host.file(HY_CERT).read_bytes() == old_chain


def test_nginx_t_failing_rolls_back_its_group_and_never_reloads(host: CertHost) -> None:
    old_chain, _ = adopted_host(host)
    new_chain, _ = host.next_pair([DOMAIN])
    host.flag("nginx-t-fails")
    host.reset_calls()
    rc, report = host.json("renew", "--force")
    assert rc == 1
    tls = next(g for g in report["groups"] if g["consumers"] == ["nginx", "subscription"])
    assert tls["result"] == "rolled_back" and "nginx -t" in tls["error"]
    assert host.file(TLS_CHAIN).read_bytes() == old_chain
    assert "systemctl reload -- nginx" not in host.actions()
    assert host.file(HY_CERT).read_bytes() == new_chain  # the other group keeps the new pair


def test_deploy_checks_acme_shs_pair_before_touching_anything(host: CertHost, tmp_path: Path) -> None:
    adopted_host(host)
    _, other_key = make_pair(tmp_path / "x", [DOMAIN])
    before = host.file(HY_CERT).read_bytes()
    host.file("/root/.acme.sh/example.net_ecc/example.net.key").write_bytes(other_key.read_bytes())
    host.reset_calls()
    proc = host.cert("deploy")
    assert proc.returncode == 3 and "does not match" in proc.stderr
    assert host.file(HY_CERT).read_bytes() == before and host.actions() == []


def test_deploy_refuses_a_certificate_that_does_not_cover_the_domains_names(host: CertHost) -> None:
    host.acme_domain(alt=["www.example.net"], conf={"Le_RealKeyPath": "", "Le_RealFullChainPath": "",
                                                    "Le_ReloadCmd": b64(RELOAD)})
    host.file("/root/.acme.sh/example.net_ecc/example.net.conf").write_text(
        host.file("/root/.acme.sh/example.net_ecc/example.net.conf").read_text(encoding="utf-8")
        .replace("Le_Alt='www.example.net'", "Le_Alt='www.example.net,api.example.net'"), encoding="utf-8")
    proc = host.cert("deploy")
    assert proc.returncode == 3 and "api.example.net" in proc.stderr


def test_a_reader_whose_module_is_not_installed_is_left_alone(host: CertHost) -> None:
    host.acme_domain(conf={"Le_RealKeyPath": "", "Le_RealFullChainPath": "", "Le_ReloadCmd": b64(RELOAD)})
    host.write("/etc/vpn-bot/uninstalled/hysteria2", "")
    host.units("nginx")  # no vpn-bot-subscription unit on this host
    rc, report = host.json("deploy")
    assert rc == 0
    assert {s["consumer"]: s["why"] for s in report["skipped"]} == {
        "hysteria": "removed from this host (marker /etc/vpn-bot/uninstalled/hysteria2)",
        "subscription": "vpn-bot-subscription is not installed",
    }
    assert not host.file(HY_CERT).exists()
    assert host.actions() == ["systemctl reload -- nginx"]


def test_a_stopped_nginx_gets_the_pair_and_no_reload(host: CertHost) -> None:
    """nginx installed but not running (an image that ships it disabled, a host before its
    first protocol): systemd refuses to reload it, and there is nothing to reload — it
    reads the checked pair when it starts. The deploy succeeds and never starts it."""
    host.acme_domain(conf={"Le_RealKeyPath": "", "Le_RealFullChainPath": "", "Le_ReloadCmd": b64(RELOAD)})
    (host.sd / "active" / "nginx").unlink()
    rc, report = host.json("deploy")
    assert rc == 0, report
    nginx = next(a for g in report["groups"] for a in g["actions"] if a["consumer"] == "nginx")
    assert nginx["ok"] and "not running" in nginx["text"]
    assert host.file(TLS_CHAIN).is_file() and host.calls_of("nginx") == ["nginx -t -q"]
    assert not any("nginx" in a for a in host.actions())
    assert not (host.sd / "active" / "nginx").exists()


def test_a_stopped_subscription_endpoint_is_never_started(host: CertHost) -> None:
    adopted_host(host)
    (host.sd / "active" / "vpn-bot-subscription").unlink()
    host.next_pair([DOMAIN])
    assert host.cert("renew", "--force").returncode == 0
    assert "systemctl try-restart -- vpn-bot-subscription" in host.actions()
    assert "systemctl restart -- vpn-bot-subscription" not in host.actions()


def test_deploy_all_acts_on_every_reader_and_dry_run_changes_nothing(host: CertHost) -> None:
    adopted_host(host)
    host.json("deploy")
    host.reset_calls()
    rc, plan = host.json("deploy", "--all", "--dry-run")
    assert rc == 0 and [g["act"] for g in plan["groups"]] == [["hysteria"], ["nginx", "subscription"]]
    assert host.actions() == []
    assert host.cert("deploy", "--all").returncode == 0
    assert len(host.actions()) == 3


def test_deploy_repairs_permissions_without_restarting(host: CertHost) -> None:
    adopted_host(host)
    host.json("deploy")
    host.file(TLS_KEY).chmod(0o644)
    host.set_owner(TLS_KEY, "root", "root")
    _, st = host.json("status")
    assert any(p["key"] == "perms:nginx" for p in st["problems"])
    host.reset_calls()
    assert host.cert("deploy").returncode == 0
    assert host.mode(TLS_KEY) == 0o640 and host.owner(TLS_KEY) == ("root", "vpn-bot")
    assert host.actions() == []


def test_deploy_without_an_adopted_domain_refuses(host: CertHost) -> None:
    host.acme_domain()
    proc = host.cert("deploy")
    assert proc.returncode == 3 and "adopt it first" in proc.stderr


# --------------------------------------------------------------------------- #
# issue / renew with the bot's token
# --------------------------------------------------------------------------- #
def real_issue(log: list[dict[str, Any]]) -> dict[str, Any]:
    """The call that issued the real certificate (the trial at the staging CA goes before it)."""
    (issued,) = (e for e in log if "--issue" in e.get("argv", []) and "letsencrypt_test" not in e["argv"])
    return issued


def test_issue_uses_the_bots_token_only_in_the_environment(host: CertHost) -> None:
    host.token()
    new_chain, _ = host.next_pair([DOMAIN, "www.example.net"])
    proc = host.cert("issue", "--names", "example.net,www.example.net", "--zone", ZONE)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    log = host.acme_log()
    issued = real_issue(log)
    assert issued["cf_token_fp"] == fp(TOKEN) and issued["cf_zone"] == ZONE_ID
    assert all(TOKEN not in " ".join(e.get("argv", [])) for e in log)
    argv = issued["argv"]
    assert argv[argv.index("--dns") + 1] == "dns_cf" and argv[argv.index("--server") + 1] == "letsencrypt"
    assert "--force" in argv and argv[argv.index("--keylength") + 1] == "ec-256"
    install = next(e for e in log if "--install-cert" in e.get("argv", []))
    assert install["argv"][install["argv"].index("--reloadcmd") + 1] == RELOAD and install["nested"]
    assert not any(flag in install["argv"] for flag in ("--key-file", "--fullchain-file", "--cert-file"))
    assert host.conf()["Le_ReloadCmd"] == b64(RELOAD)
    assert host.file(HY_CERT).read_bytes() == new_chain == host.file(TLS_CHAIN).read_bytes()
    assert TOKEN not in proc.stdout + proc.stderr


def test_issue_reissues_the_adopted_domain_and_refuses_a_name_change(host: CertHost) -> None:
    adopted_host(host)
    host.token()
    host.next_pair([DOMAIN])
    proc = host.cert("issue", "--names", "other.example.net", "--zone", ZONE)
    assert proc.returncode == 3 and "domain change" in proc.stderr
    new_chain, _ = host.next_pair([DOMAIN, f"www.{DOMAIN}"])
    proc = host.cert("issue", "--names", f"www.{DOMAIN},{DOMAIN}", "--zone", ZONE)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    issued = next(e for e in host.acme_log() if "--issue" in e.get("argv", []) and e["argv"].count("-d") == 2)
    assert issued["argv"][issued["argv"].index("-d") + 1] == DOMAIN  # the certificate's name stays first
    assert host.conf()["Le_Alt"] == f"www.{DOMAIN}" and host.file(HY_CERT).read_bytes() == new_chain


def test_issue_renames_the_domain_only_with_rename_from(host: CertHost) -> None:
    """«🌐 Смена домена»'s finish (docs/domain-change.md): --rename-from names the
    certificate's current name — the first of --names becomes a NEW acme.sh domain, the old
    one is released; any other --rename-from is refused before acme.sh runs."""
    adopted_host(host)
    host.token()
    new = f"edge.{DOMAIN}"
    proc = host.cert("issue", "--names", new, "--zone", ZONE, "--rename-from", f"other.{DOMAIN}")
    assert proc.returncode == 3 and "--rename-from" in proc.stderr
    proc = host.cert("issue", "--names", new, "--zone", ZONE, "--rename-from", new)
    assert proc.returncode == 3 and "--rename-from" in proc.stderr
    assert not any("--issue" in e.get("argv", []) for e in host.acme_log()), "refused before acme.sh"
    new_chain, _ = host.next_pair([new, f"www.{new}"])
    proc = host.cert("issue", "--names", f"{new},www.{new}", "--zone", ZONE, "--rename-from", DOMAIN, "--json")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    issued = real_issue(host.acme_log())
    assert issued["argv"][issued["argv"].index("-d") + 1] == new, "the new name is the certificate's name"
    assert host.conf(new)["Le_ReloadCmd"] == b64(RELOAD)
    assert host.conf()["Le_ReloadCmd"] == "", "the old domain is released"
    report = json.loads(proc.stdout.strip().splitlines()[-1])
    assert report["renamed_from"]["name"] == DOMAIN and report["issued"] == [new, f"www.{new}"]
    assert host.file(HY_CERT).read_bytes() == new_chain


@pytest.mark.parametrize(("mode", "owner"), [(0o644, ("vpn-bot", "vpn-bot")), (0o600, ("nobody", "nogroup"))])
def test_issue_refuses_a_token_file_that_is_not_private(host: CertHost, mode: int, owner: tuple[str, str]) -> None:
    host.token(mode=mode, owner=owner)
    host.next_pair([DOMAIN])
    proc = host.cert("issue", "--names", DOMAIN, "--zone", ZONE)
    assert proc.returncode == 3 and "not private" in proc.stderr
    assert host.acme_log() == []


def test_issue_without_a_token_or_with_bad_arguments_refuses(host: CertHost) -> None:
    proc = host.cert("issue", "--names", DOMAIN, "--zone", ZONE)
    assert proc.returncode == 3 and "no Cloudflare token" in proc.stderr
    host.token()
    for names, zone in (("bad name!", ZONE), (DOMAIN, "not a zone"), (",".join(f"n{i}.example.net" for i in range(11)), ZONE),
                        ("other.example.org", ZONE), (DOMAIN, "unknown.example")):
        assert host.cert("issue", "--names", names, "--zone", zone).returncode == 3
    assert host.acme_log() == []


def test_renew_switches_acme_to_the_bots_token_first(host: CertHost) -> None:
    host.acme_domain(conf={"Le_RealKeyPath": "", "Le_RealFullChainPath": "", "Le_ReloadCmd": b64(RELOAD)})
    host.write("/root/.acme.sh/account.conf", "SAVED_CF_Token='old_token_0123456789abcdef'\n", 0o600)
    host.token()
    _, st = host.json("status")
    dom = st["domains"][0]
    assert dom["token"] == {"source": "account", "fp": fp("old_token_0123456789abcdef"), "zone": None}
    assert any(p["key"] == "token" for p in st["problems"])
    host.next_pair([DOMAIN])
    assert host.cert("renew", "--force", "--zone", ZONE).returncode == 0
    renewed = next(e for e in host.acme_log() if "renew_with_conf_token_fp" in e)
    assert renewed == {"renew_with_conf_token_fp": fp(TOKEN), "renew_zone": ZONE_ID}
    _, st = host.json("status")
    assert st["domains"][0]["token"]["fp"] == st["token"]["fp"] == fp(TOKEN)
    assert not any(p["key"] == "token" for p in st["problems"])


def test_a_failed_acme_run_changes_no_reader(host: CertHost) -> None:
    adopted_host(host)
    host.json("deploy")
    before = host.file(HY_CERT).read_bytes()
    host.token()
    host.flag("acme-fail")
    host.reset_calls()
    proc = host.cert("renew", "--force")
    assert proc.returncode == 5 and "acme.sh --renew failed" in proc.stderr
    assert host.file(HY_CERT).read_bytes() == before and host.actions() == []


def test_acme_is_installed_from_the_pinned_release_only(host: CertHost, tmp_path: Path) -> None:
    host.file("/root/.acme.sh/acme.sh").unlink()
    src = tmp_path / "acme-src"
    (src / "dnsapi").mkdir(parents=True)
    installer = (
        "#!/bin/sh\n"
        'home=""; while [ $# -gt 0 ]; do [ "$1" = "--home" ] && home="$2"; shift; done\n'
        'mkdir -p "$home" && cp "$SD/fake-acme-wrapper" "$home/acme.sh" && chmod 755 "$home/acme.sh"\n'
    )
    (src / "acme.sh").write_text(installer, encoding="utf-8")
    (src / "dnsapi" / "dns_cf.sh").write_text("dns_cf_add() { :; }\n", encoding="utf-8")
    wrapper = host.sd / "fake-acme-wrapper"
    wrapper.write_text(f'#!/bin/bash\nVER=3.1.1\nACME_SCRIPT_HOME="$(dirname "$0")" exec {sys.executable} {host.sd / "fake_acme.py"} "$@"\n', encoding="utf-8")
    host.token()
    host.next_pair([DOMAIN])
    # The pins are the real release's: a copy that is not it is refused.
    proc = host.cert("issue", "--names", DOMAIN, "--zone", ZONE, VPN_BOT_CERT_SELFTEST_ACME_SRC=str(src))
    assert proc.returncode == 3 and "is not the pinned" in proc.stderr
    assert not host.file("/root/.acme.sh/acme.sh").exists()
    import hashlib

    pins = {rel: hashlib.sha256((src / rel).read_bytes()).hexdigest() for rel in ("acme.sh", "dnsapi/dns_cf.sh")}
    proc = host.cert("issue", "--names", DOMAIN, "--zone", ZONE, VPN_BOT_CERT_SELFTEST_ACME_SRC=str(src),
                     VPN_BOT_CERT_SELFTEST_ACME_PINS=json.dumps(pins))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert any("--set-default-ca" in e.get("argv", []) for e in host.acme_log())
    assert [ln for ln in host.calls_of("sh") if "--install" in ln]


def test_the_pins_are_a_real_release(mod: ModuleType) -> None:
    assert mod.ACME_VERSION == "3.1.1"
    for rel, (url, digest) in mod.ACME_FILES.items():
        assert url == f"https://raw.githubusercontent.com/acmesh-official/acme.sh/3.1.1/{rel}"
        assert len(digest) == 64 and digest == digest.lower()


# --------------------------------------------------------------------------- #
# status and its judgments
# --------------------------------------------------------------------------- #
def test_status_judges_the_expiry_and_the_missing_cron(host: CertHost) -> None:
    host.acme_domain(days=5, conf={"Le_RealKeyPath": "", "Le_RealFullChainPath": "", "Le_ReloadCmd": b64(RELOAD)})
    host.file("/var/spool/cron/crontabs/root").unlink()
    _, st = host.json("status")
    problems = {p["key"]: p["level"] for p in st["problems"]}
    assert problems["expiry"] == "red" and problems["cron"] == "red" and st["verdict"] == "fail"


def test_status_flags_another_domain_writing_the_registrys_files(host: CertHost) -> None:
    adopted_host(host)
    host.acme_domain("old.example.net", conf={"Le_ReloadCmd": ""})
    _, st = host.json("status")
    assert any(p["key"] == "writer" and p["level"] == "red" for p in st["problems"])


def test_status_says_what_a_reader_actually_reads(host: CertHost) -> None:
    adopted_host(host)
    host.write("/etc/hysteria/config.yaml", "tls:\n  cert: /etc/letsencrypt/live/x/fullchain.pem\n  key: /etc/hysteria/key.pem\n")
    # sites-enabled holds a symlink to sites-available, as nginx's packaging lays it out.
    host.write("/etc/nginx/sites-available/decoy", "ssl_certificate /etc/vpn-bot/tls/fullchain.pem;\n"
                                                   "ssl_certificate_key /etc/nginx/other.key;\n")
    host.file("/etc/nginx/sites-enabled").mkdir(parents=True)
    host.file("/etc/nginx/sites-enabled/decoy").symlink_to("../sites-available/decoy")
    # A link out of /etc/nginx is never followed.
    outside = host.write("/srv/other.conf", "ssl_certificate /srv/elsewhere.pem;\n")
    host.file("/etc/nginx/sites-enabled/outside").symlink_to(outside)
    _, st = host.json("status")
    keys = {p["key"] for p in st["problems"]}
    assert {"reads:hysteria", "reads:nginx"} <= keys
    nginx = next(c for c in st["consumers"] if c["name"] == "nginx")
    assert "/etc/nginx/other.key" in nginx["reads"] and "/srv/elsewhere.pem" not in nginx["reads"]


def test_nginx_reading_only_the_registrys_files_is_fine(host: CertHost) -> None:
    adopted_host(host)
    host.write("/etc/nginx/sites-available/decoy", "  ssl_certificate /etc/vpn-bot/tls/fullchain.pem;\n"
                                                   "  ssl_certificate_key /etc/vpn-bot/tls/privkey.pem;\n")
    host.file("/etc/nginx/sites-enabled").mkdir(parents=True)
    host.file("/etc/nginx/sites-enabled/decoy").symlink_to("../sites-available/decoy")
    _, st = host.json("status")
    nginx = next(c for c in st["consumers"] if c["name"] == "nginx")
    assert nginx["reads_ok"] is True


def test_selftest_refuses_commands_that_are_not_stubs_and_needs_root(host: CertHost, mod: ModuleType) -> None:
    ctx = mod.Ctx(root=str(host.root))
    rc, out = mod.run(ctx, ["true"])
    assert rc == 127 and "refused" in out
    with pytest.raises(mod.Cannot):
        mod.fence(ctx, Path("/etc/passwd"))
    import subprocess

    proc = subprocess.run([sys.executable, "-I", str(HELPER), "status"], capture_output=True, text=True,
                          env={"VPN_BOT_CERT_SELFTEST": "1", "PATH": "/usr/bin:/bin"}, check=False)
    assert proc.returncode == 2 and "needs --root" in proc.stderr


def test_conf_parsing_decodes_acmes_base64_values(mod: ModuleType) -> None:
    conf = mod.parse_conf(f"Le_Domain='a.example'\nLe_ReloadCmd='{b64('x y')}'\nexport X=\"q\"\n")
    assert conf == {"Le_Domain": "a.example", "Le_ReloadCmd": "x y", "X": "q"}
    assert mod.reload_kind(RELOAD) == "ours" and mod.reload_kind("vpn-bot-cert   deploy") == "ours"
    assert mod.reload_kind("/usr/local/sbin/acme-reload.sh") == "legacy"
    assert mod.reload_kind("systemctl restart hysteria-server") == "other" and mod.reload_kind("") == "empty"
    assert mod.covers(["*.example.net"], "a.example.net") and not mod.covers(["*.example.net"], "a.b.example.net")


def test_issue_renew_and_adopt_wait_for_an_acme_cron_run(host: CertHost) -> None:
    """acme.sh takes no lock and its cron does not take vpn-bot-cert's: while another
    acme.sh process runs, the helper does not start one of its own (waits, then refuses)."""
    adopted_host(host)
    host.token()
    host.write("/proc/4242/cmdline", b"sh\0/root/.acme.sh/acme.sh\0--cron\0--home\0/root/.acme.sh\0")
    host.write("/proc/4243/cmdline", b"/usr/bin/python3\0-m\0something.else\0")
    for args in (("renew", "--force"), ("issue", "--names", DOMAIN, "--zone", ZONE)):
        proc = host.cert(*args)
        assert proc.returncode == 3 and "acme.sh is running already" in proc.stderr and "4242" in proc.stderr
    assert host.acme_log() == []
    host.file("/proc/4242/cmdline").unlink()
    host.next_pair([DOMAIN])
    assert host.cert("renew", "--force").returncode == 0


def test_acme_cron_holds_off_the_domain_while_the_helper_works_on_it(host: CertHost) -> None:
    """acme.sh --cron renews only a domain whose Le_NextRenewTime has passed: while the
    helper's own acme.sh runs, the domain's is an hour ahead — a cron run that starts then
    skips it —, and afterwards it is acme.sh's new value, or the old one put back."""
    import time

    old_due = str(int(time.time()) - 100)  # due NOW: exactly when cron would race
    chain, key = host.acme_domain(conf={"Le_RealKeyPath": "", "Le_RealFullChainPath": "",
                                        "Le_ReloadCmd": b64(RELOAD), "Le_NextRenewTime": old_due})
    host.lay_out(chain, key)
    host.token()
    host.next_pair([DOMAIN])
    assert host.cert("renew", "--force", "--zone", ZONE).returncode == 0
    during = next(e for e in host.acme_log() if e.get("renew"))
    assert int(during["next_renew_at_call"]) >= int(time.time()) + 3000
    after = int(host.conf()["Le_NextRenewTime"])
    assert after > int(time.time()) + 50 * 86400, "acme.sh's own new value is kept"
    # A renewal that fails puts the old value back (cron renews it as before).
    conf = host.file("/root/.acme.sh/example.net_ecc/example.net.conf")
    conf.write_text(conf.read_text(encoding="utf-8").replace(f"Le_NextRenewTime='{after}'",
                                                             f"Le_NextRenewTime='{old_due}'"), encoding="utf-8")
    host.flag("acme-fail")
    assert host.cert("renew", "--force").returncode == 5
    assert host.conf()["Le_NextRenewTime"] == old_due


def test_adoption_holds_cron_off_and_puts_the_time_back(host: CertHost) -> None:
    import time

    old_due = str(int(time.time()) - 5)
    chain, key = host.acme_domain(conf={"Le_NextRenewTime": old_due})
    host.lay_out(chain, key)
    assert host.cert("adopt").returncode == 0
    during = next(e for e in host.acme_log() if e.get("install_cert"))
    assert int(during["next_renew_at_call"]) >= int(time.time()) + 3000
    assert host.conf()["Le_NextRenewTime"] == old_due


def test_nginx_with_another_vhost_still_reads_the_registry(host: CertHost) -> None:
    """Another vhost with a certificate of its own is a finding (reads_ok false), not a
    reader that misses the registry's pair (reads_registry stays true)."""
    adopted_host(host)
    host.write("/etc/nginx/conf.d/decoy.conf", "ssl_certificate /etc/vpn-bot/tls/fullchain.pem;\n"
                                               "ssl_certificate_key /etc/vpn-bot/tls/privkey.pem;\n")
    host.write("/etc/nginx/conf.d/other.conf", "ssl_certificate /srv/other/fullchain.pem;\n"
                                               "ssl_certificate_key /srv/other/privkey.pem;\n")
    _, st = host.json("status")
    nginx = next(c for c in st["consumers"] if c["name"] == "nginx")
    assert nginx["reads_ok"] is False and nginx["reads_registry"] is True
    host.write("/etc/nginx/conf.d/decoy.conf", "ssl_certificate /srv/other/fullchain.pem;\n")
    _, st = host.json("status")
    nginx = next(c for c in st["consumers"] if c["name"] == "nginx")
    assert nginx["reads_registry"] is False


def test_a_token_replaced_while_acme_renews_is_the_one_cron_keeps(host: CertHost) -> None:
    """The superadmin sets a new token while acme.sh renews (with the old one): afterwards
    the domain's conf holds the NEW one — cron must not keep renewing with a revoked token."""
    adopted_host(host)
    host.token()
    new = "cfNEW_TOKEN_0123456789abcdefghijklmnop"
    (host.sd / "swap-token").write_text(new + "\n", encoding="utf-8")
    host.next_pair([DOMAIN])
    assert host.cert("renew", "--force", "--zone", ZONE).returncode == 0
    assert host.conf()["CF_Token"] == new and host.conf()["CF_Zone_ID"] == ZONE_ID


def test_adoption_keeps_cron_off_the_domain_through_its_deploy(host: CertHost, tmp_path: Path) -> None:
    """A due domain: the readers act (the stale hysteria copy is restarted) while the
    domain's next renewal time is still held ahead — cron cannot renew under deploy."""
    import time

    old_due = str(int(time.time()) - 5)
    chain, key = host.acme_domain(conf={"Le_NextRenewTime": old_due})
    stale_chain, stale_key = make_pair(tmp_path / "stale", [DOMAIN], days=20)
    host.lay_out(chain, key, hysteria=(stale_chain.read_bytes(), stale_key.read_bytes()))
    assert host.cert("adopt").returncode == 0
    seen = (host.sd / "next-during-action").read_text(encoding="utf-8").split()
    held = [int(v.split("=", 1)[1].strip("'")) for v in seen]
    assert held and all(v >= int(time.time()) + 3000 for v in held), seen
    assert host.conf()["Le_NextRenewTime"] == old_due


# --------------------------------------------------------------------------- #
# Fourth review round
# --------------------------------------------------------------------------- #
SECRET_RELOAD = (
    "curl -fsS -H 'Authorization: Bearer hcABCDEFGHIJKLMNOPQRSTUV0123' https://hc.example/ping/x;"
    " API_KEY=sk_live_value_9876543210 /usr/local/bin/notify --api-token tok_value_5555 && "
    "curl -u bob:hunter2pass https://ops.example/?apikey=qwertyuiop123 && systemctl restart hysteria-server"
)
SECRETS = ("hcABCDEFGHIJKLMNOPQRSTUV0123", "sk_live_value_9876543210", "tok_value_5555", "hunter2pass",
           "qwertyuiop123")


def test_a_credential_in_a_hand_made_reloadcmd_is_never_shown(host: CertHost) -> None:
    """status (JSON and text), a problem's text and the adoption's conf diff show a
    hand-made reloadcmd redacted — the bot puts them in Telegram. What the helper decides
    on still reads the raw command."""
    chain, key = host.acme_domain(conf={"Le_ReloadCmd": b64(SECRET_RELOAD)})
    host.lay_out(chain, key)
    _, st = host.json("status")
    text = host.cert("status").stdout
    _, plan = host.json("adopt", "--dry-run")
    for out in (json.dumps(st), text, json.dumps(plan)):
        assert not [s for s in SECRETS if s in out], out
    dom = st["domains"][0]
    assert dom["reloadcmd_kind"] == "other" and "systemctl restart hysteria-server" in dom["reloadcmd"]
    assert st["candidate"] == DOMAIN, "a reader named in the raw command still makes it the candidate"
    assert host.cert("adopt").returncode == 0
    assert host.conf()["Le_ReloadCmd"] == b64(RELOAD)


def test_the_redaction_patterns_match_utils_redact(mod: ModuleType) -> None:
    from utils import redact as bot_redact

    names = [n for n in dir(bot_redact) if n.endswith("_RE") and isinstance(getattr(bot_redact, n), type(mod._NAME_RE))]
    assert names
    for name in names:
        ours, theirs = getattr(mod, name), getattr(bot_redact, name)
        assert (ours.pattern, ours.flags) == (theirs.pattern, theirs.flags), name
    ctx = mod.Ctx(root="")
    sample = "token=abc secret=x https://u:p@h/ Bearer abcdefghijklmnopqrstu " + "f" * 40
    assert mod.shown(ctx, sample) == bot_redact.redact_value(sample)


def test_several_domains_naming_the_helper_are_offered_and_adopt_releases_the_others(host: CertHost) -> None:
    """Two domains name vpn-bot-cert deploy (by hand, or a domain moved): status offers
    both, adopt --domain keeps the one picked and empties the other's reloadcmd."""
    adopted_host(host)
    other = f"old.{DOMAIN}"
    host.acme_domain(other, conf={"Le_RealKeyPath": "", "Le_RealFullChainPath": "", "Le_ReloadCmd": b64(RELOAD)})
    _, st = host.json("status")
    assert st["adopted"] is False and st["candidate"] is None
    assert st["candidates"] == sorted([DOMAIN, other]) and st["ambiguous"]
    assert any(p["key"] == "domain" and p["level"] == "red" for p in st["problems"])
    assert host.cert("adopt").returncode == 3, "no pick: refused"
    _, plan = host.json("adopt", "--domain", DOMAIN, "--dry-run")
    assert plan["conf_diff"] == [] and [r["domain"] for r in plan["release"]] == [other]
    assert plan["release"][0]["conf_diff"] == [f"- Le_ReloadCmd='{RELOAD}'\n+ Le_ReloadCmd=''"]
    assert host.conf(other)["Le_ReloadCmd"] == b64(RELOAD), "a dry run changes nothing"
    proc = host.cert("adopt", "--domain", DOMAIN)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert host.conf()["Le_ReloadCmd"] == b64(RELOAD) and host.conf(other)["Le_ReloadCmd"] == ""
    assert not [e for e in host.acme_log() if "install-cert" in json.dumps(e)], "the kept domain needed no install-cert"
    _, st = host.json("status")
    assert st["adopted"] is True and st["domain"] == DOMAIN and not st["ambiguous"]


def test_a_renewal_of_a_released_domain_lays_nothing_out(host: CertHost) -> None:
    """acme.sh read the reloadcmd before adopt released its domain: the deploy it runs
    finds the domain no longer names the helper and copies nothing over the bot's pair."""
    chain, _ = adopted_host(host)
    other = f"old.{DOMAIN}"
    host.acme_domain(other, conf={"Le_RealKeyPath": "", "Le_RealFullChainPath": "", "Le_ReloadCmd": ""})
    host.reset_calls()
    proc = host.cert("deploy", Le_Domain=other)
    assert proc.returncode == 0 and "no longer names" in proc.stdout, proc.stdout + proc.stderr
    assert host.actions() == [] and host.file(HY_CERT).read_bytes() == chain


def test_a_run_planned_on_another_pair_is_refused(host: CertHost) -> None:
    """--expect-pair: acme.sh renewed between the plan and the confirmation — the run
    is refused before anything changes (deploy, adopt, renew)."""
    adopted_host(host)
    _, st = host.json("status")
    planned = st["domains"][0]["pair_sha"]
    assert host.json("deploy", "--expect-pair", planned)[0] == 0
    host.acme_domain(conf={"Le_RealKeyPath": "", "Le_RealFullChainPath": "", "Le_ReloadCmd": b64(RELOAD)}, days=61)
    before = host.file(HY_CERT).read_bytes()
    host.reset_calls()
    host.token()
    for args in (("deploy",), ("renew", "--force", "--zone", ZONE)):
        proc = host.cert(*args, "--expect-pair", planned)
        assert proc.returncode == 3 and "changed since the plan" in proc.stderr, proc.stderr
    assert host.actions() == [] and host.file(HY_CERT).read_bytes() == before and host.acme_log() == []
    assert host.cert("deploy", "--expect-pair", "not-a-sha").returncode == 2


def test_adopt_refuses_a_pair_renewed_since_the_plan(host: CertHost) -> None:
    chain, key = host.acme_domain(conf={"Le_ReloadCmd": b64("systemctl restart hysteria-server")})
    host.lay_out(chain, key)
    _, plan = host.json("adopt", "--dry-run")
    host.acme_domain(conf={"Le_ReloadCmd": b64("systemctl restart hysteria-server")}, days=61)
    proc = host.cert("adopt", "--expect-pair", plan["source"]["pair_sha"])
    assert proc.returncode == 3 and "changed since the plan" in proc.stderr
    assert host.conf()["Le_ReloadCmd"] == b64("systemctl restart hysteria-server"), "nothing rewritten"


def test_a_token_saved_while_the_zone_is_looked_up_is_the_one_written(
    host: CertHost, mod: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sync_token reads the token, asks Cloudflare for the zone's id, then writes: a token
    the superadmin saves during that request must not be overwritten by the old one."""
    adopted_host(host)
    host.token()
    new = "cfNEW_TOKEN_0123456789abcdefghijklmnop"
    seen: list[str] = []

    def zone_id(_ctx: object, token: str, _zone: str) -> str:
        seen.append(token)
        if len(seen) == 1:
            host.token(new)  # saved in the bot while the request is in flight
        return ZONE_ID

    monkeypatch.setattr(mod, "zone_id", zone_id)
    ctx = mod.Ctx(root=str(host.root))
    domain = next(d for d in mod.load_domains(ctx) if d.name == DOMAIN)
    log: list[str] = []
    assert mod.sync_token(ctx, domain, ZONE, log) == new
    assert seen == [TOKEN, new]
    assert host.conf()["CF_Token"] == new and host.conf()["CF_Zone_ID"] == ZONE_ID
    assert TOKEN not in "\n".join(log) and new not in "\n".join(log)


def test_a_token_that_keeps_changing_is_not_written_half_way(
    host: CertHost, mod: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    adopted_host(host)
    host.token()
    count = [0]

    def zone_id(_ctx: object, _token: str, _zone: str) -> str:
        count[0] += 1
        host.token(f"cfTOKEN_{count[0]:02d}_0123456789abcdefghijklmnop")
        return ZONE_ID

    monkeypatch.setattr(mod, "zone_id", zone_id)
    ctx = mod.Ctx(root=str(host.root))
    domain = next(d for d in mod.load_domains(ctx) if d.name == DOMAIN)
    with pytest.raises(mod.Cannot, match="kept changing"):
        mod.sync_token(ctx, domain, ZONE, [])
    assert "CF_Token" not in host.conf()


# --------------------------------------------------------------------------- #
# Fifth review round
# --------------------------------------------------------------------------- #
def test_a_host_without_the_vpn_bot_group_gets_the_root_fallback(host: CertHost) -> None:
    """The legacy host the group fallback is for: the TLS files are laid out root:root —
    the staged group checked is the effective one."""
    host.acme_domain(conf={"Le_RealKeyPath": "", "Le_RealFullChainPath": "", "Le_ReloadCmd": b64(RELOAD)})
    proc = host.cert("deploy", VPN_BOT_CERT_SELFTEST_USERS="root,hysteria")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert host.owner(TLS_KEY) == ("root", "root") and host.mode(TLS_KEY) == 0o640
    assert host.owner(HY_KEY) == ("hysteria", "hysteria")


def test_of_an_rsa_and_an_ecc_directory_the_candidate_one_is_adopted(host: CertHost, tmp_path: Path) -> None:
    """The hand-made setup serves the readers from the RSA directory; an ECC one of the same
    name is a leftover with a pair that does not match. The pick by name adopts the RSA one."""
    chain, key = host.acme_domain(ecc=False, conf={"Le_ReloadCmd": b64("systemctl restart hysteria-server")})
    host.lay_out(chain, key)
    host.acme_domain(conf={"Le_RealKeyPath": "", "Le_RealFullChainPath": "", "Le_ReloadCmd": ""}, days=61)
    _, other_key = make_pair(tmp_path / "stale", [DOMAIN])
    host.file(f"/root/.acme.sh/{DOMAIN}_ecc/{DOMAIN}.key").write_bytes(other_key.read_bytes())
    _, st = host.json("status")
    assert st["candidate"] == DOMAIN and st["target_dir"] == f"/root/.acme.sh/{DOMAIN}"
    _, plan = host.json("adopt", "--domain", DOMAIN, "--dry-run")
    assert plan["conf"] == f"/root/.acme.sh/{DOMAIN}/{DOMAIN}.conf"
    assert host.cert("adopt", "--domain", DOMAIN).returncode == 0
    assert host.conf(ecc=False)["Le_ReloadCmd"] == b64(RELOAD) and host.conf()["Le_ReloadCmd"] == ""


def test_a_timed_out_command_takes_its_children_with_it(mod: ModuleType, tmp_path: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """acme.sh runs curl / openssl: a timeout kills the whole process group, so nothing of
    it keeps writing after the helper gave up."""
    import os
    import time

    stubs = tmp_path / "no-stubs"
    pidfile = tmp_path / "child.pid"
    stub = stubs / "slowtool"
    stub.write_text(f"#!/bin/sh\nsleep 60 &\necho $! > {pidfile}\nwait\n", encoding="utf-8")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{stubs}:{os.environ['PATH']}")
    ctx = mod.Ctx(root=str(tmp_path / "root"))
    started = time.monotonic()
    rc, out = mod.run(ctx, ["slowtool"], timeout=1)
    assert rc == 124 and "timed out" in out and time.monotonic() - started < 20
    child = int(pidfile.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and os.path.exists(f"/proc/{child}"):
        time.sleep(0.05)
    assert not os.path.exists(f"/proc/{child}"), "the grandchild survived the timeout"


# --------------------------------------------------------------------------- #
# Sixth review round
# --------------------------------------------------------------------------- #
WRITER = f"old.{DOMAIN}"


def _writer(host: CertHost, reloadcmd: str = "systemctl reload nginx") -> None:
    """Another domain whose own install-cert copies into the registry (and elsewhere)."""
    host.acme_domain(WRITER, conf={"Le_RealFullChainPath": TLS_CHAIN, "Le_RealKeyPath": TLS_KEY,
                                   "Le_RealCertPath": "/srv/other/cert.pem", "Le_ReloadCmd": b64(reloadcmd)})


def test_adoption_releases_another_domain_copying_into_the_registry(host: CertHost) -> None:
    """acme.sh copies to Le_Real* itself after a renewal, without calling the helper: the
    other domain's registry paths are emptied — its other targets and its own reloadcmd
    are not the bot's to drop."""
    chain, key = host.acme_domain(conf={"Le_ReloadCmd": b64("/usr/local/sbin/acme-reload.sh")})
    host.lay_out(chain, key)
    _writer(host)
    _, plan = host.json("adopt", "--domain", DOMAIN, "--dry-run")
    rel = plan["release"]
    assert [r["domain"] for r in rel] == [WRITER]
    assert rel[0]["conf_diff"] == [f"- Le_RealKeyPath='{TLS_KEY}'\n+ Le_RealKeyPath=''",
                                   f"- Le_RealFullChainPath='{TLS_CHAIN}'\n+ Le_RealFullChainPath=''"]
    assert host.cert("adopt", "--domain", DOMAIN).returncode == 0
    conf = host.conf(WRITER)
    assert conf["Le_RealFullChainPath"] == "" and conf["Le_RealKeyPath"] == ""
    assert conf["Le_RealCertPath"] == "/srv/other/cert.pem" and conf["Le_ReloadCmd"] == b64("systemctl reload nginx")
    _, st = host.json("status")
    assert st["adopted"] and not any(p["key"] == "writer" for p in st["problems"])


def test_an_issue_releases_another_domain_copying_into_the_registry(host: CertHost) -> None:
    adopted_host(host)
    _writer(host)
    host.token()
    host.next_pair([DOMAIN])
    proc = host.cert("issue", "--names", DOMAIN, "--zone", ZONE)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert host.conf(WRITER)["Le_RealFullChainPath"] == "" and host.conf(WRITER)["Le_RealKeyPath"] == ""


def test_an_adopted_host_with_a_writer_can_be_adopted_again_to_release_it(host: CertHost) -> None:
    """A writer set up by hand after the adoption: «adopt» again releases it (nothing else
    changes for the bot's domain)."""
    adopted_host(host)
    _writer(host)
    _, plan = host.json("adopt", "--dry-run")
    assert plan["conf_diff"] == [] and [r["domain"] for r in plan["release"]] == [WRITER]
    assert host.cert("adopt").returncode == 0
    assert host.conf(WRITER)["Le_RealKeyPath"] == "" and host.conf()["Le_ReloadCmd"] == b64(RELOAD)


def test_status_judges_the_directory_it_means_not_the_first_of_the_name(host: CertHost) -> None:
    """The ECC directory is the bot's, an RSA one of the same name still copies into the
    registry: the problems are about the ECC one (no bogus reloadcmd finding) and the RSA
    one is the writer."""
    adopted_host(host)
    host.acme_domain(ecc=False, days=61, conf={"Le_ReloadCmd": b64("systemctl reload nginx")})
    _, st = host.json("status")
    assert st["target_dir"] == f"/root/.acme.sh/{DOMAIN}_ecc"
    keys = {p["key"] for p in st["problems"]}
    assert "reloadcmd" not in keys, st["problems"]
    writer = [p for p in st["problems"] if p["key"] == "writer"]
    assert writer and f"/root/.acme.sh/{DOMAIN}:" in writer[0]["text"]


def test_nginx_vhosts_included_from_elsewhere_in_etc_nginx_are_read(host: CertHost) -> None:
    """nginx.conf includes vhosts from a directory of its own choosing: they are read."""
    adopted_host(host)
    host.write("/etc/nginx/nginx.conf", "http {\n  include /etc/nginx/mime.types;\n  include vhosts/*.conf;\n}\n")
    host.write("/etc/nginx/vhosts/tls.conf", "ssl_certificate /srv/other/fullchain.pem;\n"
                                             "ssl_certificate_key /srv/other/privkey.pem;\n")
    _, st = host.json("status")
    nginx = next(c for c in st["consumers"] if c["name"] == "nginx")
    assert nginx["reads_registry"] is False and "/srv/other/fullchain.pem" in nginx["reads"]
    assert nginx["reads_unverifiable"] is False


def test_an_nginx_include_out_of_its_trees_makes_the_reader_unverifiable(host: CertHost) -> None:
    adopted_host(host)
    host.write("/etc/nginx/nginx.conf", "http {\n  include /srv/nginx/*.conf;\n}\n")
    host.write("/srv/nginx/tls.conf", "ssl_certificate /srv/other/fullchain.pem;\n")
    _, st = host.json("status")
    nginx = next(c for c in st["consumers"] if c["name"] == "nginx")
    assert nginx["reads_registry"] is None and nginx["reads_unverifiable"] is True
    assert "/srv/nginx/tls.conf" in nginx["reads"] and "/srv/other/fullchain.pem" not in nginx["reads"]
    assert any(p["key"] == "reads:nginx" for p in st["problems"])


def test_stock_module_snippets_out_of_etc_nginx_do_not_make_it_unverifiable(host: CertHost) -> None:
    """Debian / Ubuntu link modules-enabled/* to /usr/share/nginx: that tree is nginx's own."""
    adopted_host(host)
    host.write("/usr/share/nginx/modules-available/mod-stream.conf", "load_module modules/ngx_stream_module.so;\n")
    host.file("/etc/nginx/modules-enabled").mkdir(parents=True)
    host.file("/etc/nginx/modules-enabled/50-mod-stream.conf").symlink_to(
        host.file("/usr/share/nginx/modules-available/mod-stream.conf"))
    host.write("/etc/nginx/nginx.conf", "include /etc/nginx/modules-enabled/*.conf;\nhttp {\n  include conf.d/*.conf;\n}\n")
    host.write("/etc/nginx/conf.d/steal.conf", f"ssl_certificate {TLS_CHAIN};\nssl_certificate_key {TLS_KEY};\n")
    _, st = host.json("status")
    nginx = next(c for c in st["consumers"] if c["name"] == "nginx")
    assert nginx["reads_ok"] is True and nginx["reads_registry"] is True and nginx["reads_unverifiable"] is False


# --------------------------------------------------------------------------- #
# Eighth review round
# --------------------------------------------------------------------------- #
def test_a_release_set_other_than_the_planned_one_is_refused(host: CertHost) -> None:
    """--expect-release: a domain that started reaching the readers after the plan (and so
    is not in the wizard's backup) refuses adopt / issue before anything changes."""
    chain, key = host.acme_domain(conf={"Le_ReloadCmd": b64("/usr/local/sbin/acme-reload.sh")})
    host.lay_out(chain, key)
    _writer(host)
    writer_dir = f"/root/.acme.sh/{WRITER}_ecc"
    proc = host.cert("adopt", "--domain", DOMAIN, "--expect-release", "")
    assert proc.returncode == 3 and "changed since the plan" in proc.stderr, proc.stderr
    assert host.conf(WRITER)["Le_RealKeyPath"] == TLS_KEY and host.conf()["Le_ReloadCmd"] == b64("/usr/local/sbin/acme-reload.sh")
    assert host.cert("adopt", "--domain", DOMAIN, "--expect-release", writer_dir).returncode == 0
    assert host.conf(WRITER)["Le_RealKeyPath"] == ""
    _writer(host)  # by hand again, after the adoption
    host.token()
    host.next_pair([DOMAIN])
    before = host.acme_log()
    proc = host.cert("issue", "--names", DOMAIN, "--zone", ZONE, "--expect-release", "")
    assert proc.returncode == 3 and "changed since the plan" in proc.stderr
    assert host.acme_log() == before, "acme.sh never ran"
    assert host.cert("adopt", "--expect-release", "../etc").returncode == 2


# --------------------------------------------------------------------------- #
# Tenth review round
# --------------------------------------------------------------------------- #
def test_an_issue_planned_on_another_key_type_is_refused(host: CertHost) -> None:
    """--expect-keylength: the plan showed one key type; acme.sh's conf names another by
    the time the run starts (a hand edit) — refused before acme.sh runs."""
    adopted_host(host)
    host.token()
    host.next_pair([DOMAIN])
    before = host.acme_log()
    proc = host.cert("issue", "--names", DOMAIN, "--zone", ZONE, "--expect-keylength", "2048")
    assert proc.returncode == 3 and "key type changed since the plan (2048 → ec-256)" in proc.stderr, proc.stderr
    assert host.acme_log() == before, "acme.sh never ran"
    assert host.cert("issue", "--names", DOMAIN, "--zone", ZONE, "--expect-keylength", "ec-999").returncode == 2
    proc = host.cert("issue", "--names", DOMAIN, "--zone", ZONE, "--expect-keylength", "ec-256")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    issued = real_issue(host.acme_log())
    assert issued["argv"][issued["argv"].index("--keylength") + 1] == "ec-256"


# --------------------------------------------------------------------------- #
# Names in several zones of the bot's token: the helper's own DNS hook
# (a domain change between zones, docs/domain-change.md)
# --------------------------------------------------------------------------- #
HOOK = "/root/.acme.sh/dnsapi/dns_vpnbot_cf.sh"
TWO_ZONES = [DOMAIN, f"www.{DOMAIN}", f"vpn.{ZONE2}"]
PINNED = f"{ZONE}:{ZONE_ID},{ZONE2}:{ZONE2_ID}"
STALE_ACCOUNT = "SAVED_CF_Token='other_token_0123456789abcdef'\nSAVED_CF_Zone_ID='99999999999999999999999999999999'\n"


@pytest.fixture
def cf() -> Iterator[FakeCloudflare]:
    fake = FakeCloudflare({ZONE: ZONE_ID, ZONE2: ZONE2_ID})
    try:
        yield fake
    finally:
        fake.close()


def two_zone_host(host: CertHost, cf: FakeCloudflare) -> tuple[subprocess.CompletedProcess[str], bytes]:
    """The adopted example.net (issued before with dns_cf: CF_Token / CF_Zone_ID in its conf),
    then issued for names in example.net AND example.org — a stale zone in account.conf."""
    host.token()
    host.cloudflare(cf)
    chain, key = host.acme_domain(conf={"Le_RealKeyPath": "", "Le_RealFullChainPath": "", "Le_ReloadCmd": b64(RELOAD),
                                        "Le_Webroot": "dns_cf", "CF_Token": TOKEN, "CF_Zone_ID": ZONE_ID})
    host.lay_out(chain, key)
    host.write("/root/.acme.sh/account.conf", STALE_ACCOUNT, 0o600)
    new_chain, _ = host.next_pair(TWO_ZONES)
    proc = host.cert("issue", "--names", ",".join(TWO_ZONES), "--zone", f"{ZONE},{ZONE2}", "--json")
    return proc, new_chain


def test_names_in_two_zones_go_through_the_helpers_hook_with_every_zone_pinned(host: CertHost, cf: FakeCloudflare,
                                                                               mod: ModuleType) -> None:
    proc, new_chain = two_zone_host(host, cf)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    log = host.acme_log()
    issued = real_issue(log)
    argv = issued["argv"]
    assert argv[argv.index("--dns") + 1] == "dns_vpnbot_cf" and argv[argv.index("-d") + 1] == DOMAIN
    # Nothing for dns_cf: no token, no zone id — the account.conf fallback has nothing to fill.
    assert issued["cf_token_fp"] is None and issued["cf_zone"] is None
    hooks = [e for e in log if "hook" in e]
    one_order = [*[("add", f"_acme-challenge.{n}") for n in TWO_ZONES], *[("rm", f"_acme-challenge.{n}") for n in TWO_ZONES]]
    assert [(e["hook"], e["name"]) for e in hooks] == one_order * 2, "the trial, then the real one"
    assert all(e["rc"] == 0 and e["zones"] == PINNED and not e["cf_token_env"] for e in hooks)
    # Each record in ITS zone (the pinned id), with the bot's token; none left behind.
    assert sorted({(c["zone"], c["name"]) for c in cf.created}) == [
        (ZONE, f"_acme-challenge.{DOMAIN}"), (ZONE, f"_acme-challenge.www.{DOMAIN}"), (ZONE2, f"_acme-challenge.vpn.{ZONE2}")]
    assert cf.records == {} and {c["token_fp"] for c in cf.calls} == {fp(TOKEN)}
    assert host.file(HOOK).read_text(encoding="utf-8") == mod.DNS_HOOK_TEXT and host.mode(HOOK) == 0o600
    assert not mod.DNS_HOOK_TEXT.startswith("#!"), "acme.sh's upgrade rewrites a dnsapi file's shebang"
    conf = host.conf()
    assert conf["Le_Webroot"] == "dns_vpnbot_cf" and conf["VPN_BOT_CF_ZONES"] == PINNED
    assert conf["CF_Token"] == "" and conf["CF_Zone_ID"] == "", "no token, no single zone id left in the conf"
    assert host.file("/root/.acme.sh/account.conf").read_text(encoding="utf-8") == STALE_ACCOUNT
    assert host.file(HY_CERT).read_bytes() == new_chain == host.file(TLS_CHAIN).read_bytes()
    report = json.loads(proc.stdout.strip().splitlines()[-1])
    assert report["dns"] == {"hook": "dns_vpnbot_cf", "zones": [ZONE, ZONE2]} and report["issued"] == TWO_ZONES
    assert TOKEN not in proc.stdout + proc.stderr
    _, st = host.json("status")
    dom = st["domains"][0]
    assert dom["dns"] == "dns_vpnbot_cf" and dom["dns_unpinned"] == []
    assert dom["token"] == {"source": "bot", "fp": fp(TOKEN), "zone": None, "zones": [ZONE, ZONE2]}
    assert not {p["key"] for p in st["problems"]} & {"token", "dns_hook"}, st["problems"]


def test_a_cron_renewal_of_a_two_zone_certificate_reads_the_pins_and_the_bots_token(host: CertHost,
                                                                                   cf: FakeCloudflare) -> None:
    assert two_zone_host(host, cf)[0].returncode == 0
    # The superadmin replaced the token since: the hook reads the bot's file at the renewal.
    new = "cfTOKEN_replaced_0123456789abcdefghij"
    host.token(new)
    cf.token = new
    cf.created.clear()
    cf.calls.clear()
    renewed_chain, _ = host.next_pair(TWO_ZONES)
    proc = host.acme("--renew", "-d", DOMAIN, "--force", "--ecc")  # as `acme.sh --cron` runs it
    assert proc.returncode == 0, proc.stdout + proc.stderr
    hooks = [e for e in host.acme_log() if e.get("hook") == "add"][-3:]
    assert all(e["zones"] == PINNED and e["rc"] == 0 for e in hooks), "the conf's pins, sourced by acme.sh"
    assert sorted(c["zone"] for c in cf.created) == [ZONE, ZONE, ZONE2] and cf.records == {}
    assert {c["token_fp"] for c in cf.calls} == {fp(new)}
    assert host.file(HY_CERT).read_bytes() == renewed_chain  # its reloadcmd deployed it


def test_renew_of_a_two_zone_domain_writes_the_hook_again_and_pins_anew(host: CertHost, cf: FakeCloudflare) -> None:
    assert two_zone_host(host, cf)[0].returncode == 0
    host.file(HOOK).unlink()
    conf_file = host.file(f"/root/.acme.sh/{DOMAIN}_ecc/{DOMAIN}.conf")
    conf_file.write_text(conf_file.read_text(encoding="utf-8").replace(f"VPN_BOT_CF_ZONES='{PINNED}'",
                                                                        f"VPN_BOT_CF_ZONES='{ZONE}:{ZONE_ID}'"))
    _, st = host.json("status")
    texts = [p["text"] for p in st["problems"] if p["key"] == "dns_hook" and p["level"] == "red"]
    assert any("missing" in t for t in texts) and any(f"vpn.{ZONE2}" in t for t in texts), st["problems"]
    # Without --zone the conf's pins are used as they are: the name of example.org has none.
    host.next_pair(TWO_ZONES)
    proc = host.cert("renew", "--force")
    assert proc.returncode == 5 and "acme.sh --renew failed" in proc.stderr
    assert "none of the pinned zones" in proc.stderr
    # One zone does not hold every name: refused before acme.sh.
    proc = host.cert("renew", "--force", "--zone", ZONE)
    assert proc.returncode == 3 and f"vpn.{ZONE2}" in proc.stderr
    renewed_chain, _ = host.next_pair(TWO_ZONES)
    proc = host.cert("renew", "--force", "--zone", f"{ZONE2},{ZONE}")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert host.conf()["VPN_BOT_CF_ZONES"] == PINNED and host.file(HOOK).is_file()
    assert host.file(HY_CERT).read_bytes() == renewed_chain and cf.records == {}
    _, st = host.json("status")
    assert not any(p["key"] == "dns_hook" for p in st["problems"]), st["problems"]


def test_a_name_outside_the_zones_or_a_zone_the_token_cannot_see_is_refused_before_acme(
    host: CertHost, cf: FakeCloudflare
) -> None:
    adopted_host(host)
    host.token()
    host.cloudflare(cf, zones={ZONE: ZONE_ID})  # the token sees example.net only
    host.next_pair([*TWO_ZONES, "x.example.com"])
    proc = host.cert("issue", "--names", ",".join([*TWO_ZONES, "x.example.com"]), "--zone", f"{ZONE},{ZONE2}")
    assert proc.returncode == 3 and "not in the zone(s)" in proc.stderr and "x.example.com" in proc.stderr
    proc = host.cert("issue", "--names", ",".join(TWO_ZONES), "--zone", f"{ZONE},{ZONE2}")
    assert proc.returncode == 3 and f"does not see the zone {ZONE2}" in proc.stderr
    for bad in (f"{ZONE},not a zone", ",", ",".join(f"z{i}.example" for i in range(11))):
        assert host.cert("issue", "--names", DOMAIN, "--zone", bad).returncode == 3
    assert host.acme_log() == [] and cf.calls == [] and not host.file(HOOK).exists()


def test_names_of_one_zone_keep_dns_cf_and_drop_the_hooks_pins(host: CertHost, cf: FakeCloudflare) -> None:
    """The finish of a move between zones without a rename: the names are in one zone again —
    dns_cf with that zone's id, the pins of the grace gone from the conf."""
    assert two_zone_host(host, cf)[0].returncode == 0
    names = [DOMAIN, f"www.{DOMAIN}"]
    new_chain, _ = host.next_pair(names)
    proc = host.cert("issue", "--names", ",".join(names), "--zone", f"{ZONE},{ZONE2}")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    issued = [e for e in host.acme_log() if "--issue" in e.get("argv", [])][-1]
    assert issued["argv"][issued["argv"].index("--dns") + 1] == "dns_cf" and issued["cf_zone"] == ZONE_ID
    conf = host.conf()
    assert conf["Le_Webroot"] == "dns_cf" and conf["VPN_BOT_CF_ZONES"] == ""
    assert conf["CF_Token"] == TOKEN and conf["CF_Zone_ID"] == ZONE_ID
    assert host.file(HY_CERT).read_bytes() == new_chain


def test_a_txt_record_cloudflare_refuses_fails_the_issue_and_changes_no_reader(host: CertHost,
                                                                              cf: FakeCloudflare) -> None:
    cf.refuse.add(f"_acme-challenge.vpn.{ZONE2}")
    host.reset_calls()
    proc, _ = two_zone_host(host, cf)
    assert proc.returncode == 5 and "the real one was not started" in proc.stderr
    assert "refused by the test" in proc.stderr and TOKEN not in proc.stdout + proc.stderr
    assert host.file(HY_CERT).read_bytes() == host.file(f"/root/.acme.sh/{DOMAIN}_ecc/fullchain.cer").read_bytes()
    assert host.actions() == [] and cf.records == {}, "what was added is removed again"


def test_a_failing_reader_of_a_two_zone_issue_rolls_back_its_group_only(host: CertHost, cf: FakeCloudflare) -> None:
    host.flag("nginx-t-fails")
    proc, new_chain = two_zone_host(host, cf)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    report = json.loads(proc.stdout.strip().splitlines()[-1])
    tls = next(g for g in report["groups"] if g["consumers"] == ["nginx", "subscription"])
    assert tls["result"] == "rolled_back" and host.file(TLS_CHAIN).read_bytes() != new_chain
    assert host.file(HY_CERT).read_bytes() == new_chain


def test_the_dns_hook_verb_touches_only_its_challenge_in_its_pinned_zone(host: CertHost, cf: FakeCloudflare) -> None:
    host.token()
    host.cloudflare(cf)
    sub_id = "abcdef0123456789abcdef0123456789"
    cf.zones[f"sub.{ZONE}"] = sub_id
    pinned = f"{ZONE}:{ZONE_ID},sub.{ZONE}:{sub_id}"
    txt = "A" * 43
    for zones, fqdn, value in ((pinned, f"_acme-challenge.vpn.{ZONE2}", txt), ("", f"_acme-challenge.{DOMAIN}", txt),
                               (f"{ZONE}:nothex", f"_acme-challenge.{DOMAIN}", txt), (pinned, DOMAIN, txt),
                               (pinned, f"_acme-challenge.{DOMAIN}", "not a value!")):
        proc = host.cert("dns-hook", "add", "--zones", zones, "--", fqdn, value)
        assert proc.returncode == 3, (zones, fqdn, proc.stdout + proc.stderr)
    assert cf.calls == [], "nothing is sent for a refused call"
    cf.quoted = True  # Cloudflare may answer a TXT content in quotes
    # A delegated zone below another: the longer one holds its names.
    for fqdn in (f"_acme-challenge.{DOMAIN}", f"_acme-challenge.vpn.sub.{ZONE}"):
        proc = host.cert("dns-hook", "add", "--zones", pinned, "--", fqdn, txt)
        assert proc.returncode == 0, proc.stdout + proc.stderr
    assert sorted((c["zone"], c["name"]) for c in cf.created) == [
        (ZONE, f"_acme-challenge.{DOMAIN}"), (f"sub.{ZONE}", f"_acme-challenge.vpn.sub.{ZONE}")]
    again = host.cert("dns-hook", "add", "--zones", pinned, "--", f"_acme-challenge.{DOMAIN}", txt)
    assert again.returncode == 0 and "already" in again.stdout
    # A value starting with "-" (base64url) and a second value of the same name (a wildcard
    # and its base): rm deletes only the record holding ITS value.
    other = "-" + "b" * 42
    assert host.cert("dns-hook", "add", "--zones", pinned, "--", f"_acme-challenge.{DOMAIN}", other).returncode == 0
    proc = host.cert("dns-hook", "rm", "--zones", pinned, "--", f"_acme-challenge.{DOMAIN}", txt)
    assert proc.returncode == 0 and "deleted" in proc.stdout
    left = sorted((r["name"], r["content"]) for r in cf.records.values())
    assert left == [(f"_acme-challenge.{DOMAIN}", other), (f"_acme-challenge.vpn.sub.{ZONE}", txt)]
    proc = host.cert("dns-hook", "rm", "--zones", pinned, "--", f"_acme-challenge.{DOMAIN}", txt)
    assert proc.returncode == 0 and "nothing to delete" in proc.stdout
    assert {c["token_fp"] for c in cf.calls} == {fp(TOKEN)}


def test_an_idn_top_level_domain_in_punycode_is_a_name_and_a_zone(mod: ModuleType) -> None:
    """Z06-009: the bot accepts vpn.example.xn--p1ai (.рф); the helper refused it as «not a
    DNS name» only once the run was planned."""
    assert mod._names("vpn.example.xn--p1ai,*.example.xn--p1ai") == ["vpn.example.xn--p1ai", "*.example.xn--p1ai"]
    assert mod._zones("example.xn--p1ai") == ["example.xn--p1ai"]
    for bad in ("vpn.example.xn--", "vpn.example.xn--p1ai-", "vpn.example.123", "vpn.example.x"):
        with pytest.raises(mod.Refused):
            mod._names(bad)


def test_a_permission_repair_never_follows_a_symlink(mod: ModuleType, tmp_path: Path) -> None:
    """Z06-010: the permissions-only repair chmod'ed by path (as root) — a reader's file swapped
    for a symlink after staging had the mode set on whatever it pointed at."""
    victim = tmp_path / "victim"
    victim.write_text("secret")
    victim.chmod(0o600)
    link = tmp_path / "key.pem"
    link.symlink_to(victim)
    with pytest.raises(OSError):
        mod.chmod_regular(link, 0o644)
    assert victim.stat().st_mode & 0o777 == 0o600
    with pytest.raises(OSError):
        mod.chmod_regular(tmp_path, 0o644)
    regular = tmp_path / "cert.pem"
    regular.write_text("pem")
    regular.chmod(0o600)
    mod.chmod_regular(regular, 0o644)
    assert regular.stat().st_mode & 0o777 == 0o644


def test_an_unexpected_os_error_is_the_cannot_exit_with_json(
    mod: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Z06-015: an OSError no step turned into Cannot left a traceback and exit 1 — not a
    documented exit, and with --json the wizard got no JSON to read."""

    def broken(ctx: object) -> dict[str, object]:
        raise PermissionError(13, "Permission denied", "/var/lib/vpn-bot-cert/state.json")

    monkeypatch.setattr(mod, "status", broken)
    assert mod.main(["--root", str(tmp_path), "status", "--json"]) == mod.EXIT_CANNOT
    out = capsys.readouterr().out.strip().splitlines()
    assert json.loads(out[-1]) == {"ok": False, "error": "[Errno 13] Permission denied: '/var/lib/vpn-bot-cert/state.json'"}
