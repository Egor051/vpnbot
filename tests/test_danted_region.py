"""The repo's region of /etc/danted.conf: SOCKS5 clients stay out of the server's own and
private networks (docs/proxy.md). The rest of the file is the operator's.

1. ``render-danted`` (deploy/backend-config-sync.py): where the region goes, what it
   refuses, that not one other byte changes, that a second run changes nothing.
2. scripts/deploy.sh (class danted): put in and restarted; not started when it did not run;
   a WARN and nothing touched when the rules cannot go in; put back by a rollback.
3. scripts/vpn-bot-host-check: the daily run compares with the rendering, never with the
   bare template, and names a file the deploy had to leave alone.

danted is a stub here: what it says is copied from dante-server 1.4.3.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_deploy_host_state import BOTH, PHASE1, PHASE2, Lab, _stub
from tests.test_host_check import HostLab, Result

ROOT = Path(__file__).resolve().parents[1]
SYNC = ROOT / "deploy" / "backend-config-sync.py"
TEMPLATE = ROOT / "deploy" / "danted.conf.example"
START = "# >>> vpn-bot: closed networks (kept by scripts/deploy.sh, docs/proxy.md)\n"
END = "# <<< vpn-bot: closed networks\n"

pytestmark = pytest.mark.timeout(60)


def region() -> str:
    text = TEMPLATE.read_text(encoding="utf-8")
    return text[text.index(START): text.index(END) + len(END)]


HEAD = """# our proxy
logoutput: syslog
internal: 0.0.0.0 port = 31337
external: 172.16.0.2
socksmethod: username
user.privileged: root

client pass {
    from: 0.0.0.0/0 to: 0.0.0.0/0
}

"""
PASS = "socks pass {\n    from: 0.0.0.0/0 to: 0.0.0.0/0\n    socksmethod: username\n}\n"
OWN_BLOCK = "socks block {\n    from: 0.0.0.0/0 to: 192.0.2.0/24\n}\n"
OPERATORS = HEAD + PASS


def _older(text: str) -> str:
    """The region as an earlier version had it: one network of today's is not in it."""
    gone = "socks block {\n    from: 0.0.0.0/0 to: 100.64.0.0/10\n    command: bind connect udpassociate\n    log: connect error\n}\n"
    assert text.count(gone) == 1
    return text.replace(gone, "")


def render(config: Path, template: Path = TEMPLATE) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run([sys.executable, "-I", str(SYNC), "render-danted", "--template", str(template), "--config", str(config)],
                          capture_output=True, timeout=30, check=False)


# --------------------------------------------------------------------------- #
# 1. The rendering
# --------------------------------------------------------------------------- #
FILLED = TEMPLATE.read_text(encoding="utf-8").replace("<SOCKS5_PORT>", "31337").replace("<WAN_INTERFACE>", "ens3")
# id -> (the host's file, what the deploy makes of it)
RENDERED = {
    "no_markers": (OPERATORS, HEAD + region() + PASS),
    "written_by_the_installer_before": (FILLED.replace(region() + "\n", ""), FILLED.replace(region() + "\n", region())),
    "written_by_the_installer_now": (FILLED, FILLED),
    "region_in_place": (HEAD + region() + PASS, HEAD + region() + PASS),
    "an_older_region": (HEAD + _older(region()) + PASS, HEAD + region() + PASS),
    "another_note_on_the_marker": (HEAD + region().replace(START, START.split(" (")[0] + "\n") + PASS, HEAD + region() + PASS),
    "pass_without_socks": (HEAD + PASS.replace("socks pass", "pass"), HEAD + region() + PASS.replace("socks pass", "pass")),
    "indented_pass": (HEAD + "  " + PASS, HEAD + region() + "  " + PASS),
    "two_passes": (HEAD + PASS + PASS, HEAD + region() + PASS + PASS),
    "below_a_rule_of_the_operators": (HEAD + OWN_BLOCK + region() + PASS, HEAD + OWN_BLOCK + region() + PASS),
    "an_older_region_keeps_its_place": (HEAD + OWN_BLOCK + _older(region()) + "\n" + PASS + "# end\n",
                                        HEAD + OWN_BLOCK + region() + "\n" + PASS + "# end\n"),
    "no_newline_at_the_end": (OPERATORS.rstrip("\n"), (HEAD + region() + PASS).rstrip("\n")),
}


@pytest.mark.parametrize("name", list(RENDERED))
def test_the_region_goes_in_and_nothing_else_changes(tmp_path: Path, name: str) -> None:
    before, after = RENDERED[name]
    live = tmp_path / "danted.conf"
    live.write_text(before, encoding="utf-8")
    proc = render(live)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.decode() == after
    assert live.read_text(encoding="utf-8") == before, "it only prints: the deploy writes"
    live.write_bytes(proc.stdout)
    assert render(live).stdout == proc.stdout, "a second rendering changes nothing"


def test_bytes_that_are_not_utf8_and_crlf_lines_survive(tmp_path: Path) -> None:
    live = tmp_path / "danted.conf"
    head = b"# \xcf\xf0\xee\xea\xf1\xe8 (cp1251)\r\ninternal: 0.0.0.0 port = 1\r\n"
    live.write_bytes(head + b"socks pass {\r\n}\r\n")
    assert render(live).stdout == head + region().encode() + b"socks pass {\r\n}\r\n"


REFUSED = {
    "no_pass": (HEAD, "no `socks pass` rule"),
    "only_client_pass": (HEAD + OWN_BLOCK, "no `socks pass` rule"),
    "a_pass_in_a_comment": (HEAD + "#" + PASS.splitlines()[0] + "\n", "no `socks pass` rule"),
    "no_end": (HEAD + region().replace(END, "") + PASS, "markers of the closed networks are damaged"),
    "no_start": (HEAD + region().replace(START, "") + PASS, "markers of the closed networks are damaged"),
    "end_before_start": (HEAD + END + START + PASS, "markers of the closed networks are damaged"),
    "two_regions": (HEAD + region() + region() + PASS, "markers of the closed networks are damaged"),
    "a_marker_spelled_another_way": (HEAD + region().replace("# >>>", "#>>>") + PASS, "markers of the closed networks are damaged"),
}


@pytest.mark.parametrize("name", list(REFUSED))
def test_a_file_it_cannot_judge_is_refused_with_the_reason(tmp_path: Path, name: str) -> None:
    text, why = REFUSED[name]
    live = tmp_path / "danted.conf"
    live.write_text(text, encoding="utf-8")
    proc = render(live)
    assert proc.returncode == 1 and proc.stdout == b""
    assert why in proc.stderr.decode() and len(proc.stderr.decode().splitlines()) == 1, proc.stderr
    assert live.read_text(encoding="utf-8") == text


def test_a_symlink_a_huge_file_and_no_file_are_refused(tmp_path: Path) -> None:
    real = tmp_path / "real.conf"
    real.write_text(OPERATORS, encoding="utf-8")
    link = tmp_path / "link.conf"
    link.symlink_to(real)
    huge = tmp_path / "huge.conf"
    with huge.open("wb") as handle:
        handle.truncate(1024 * 1024 + 1)
    for path, why in ((link, "not a regular file"), (tmp_path / "none.conf", "not a regular file"), (huge, "larger than")):
        proc = render(path)
        assert proc.returncode == 1 and why in proc.stderr.decode(), (path, proc.stderr)


# --------------------------------------------------------------------------- #
# 2. The deploy
# --------------------------------------------------------------------------- #
DANTED = r"""
echo "danted $*" >> "$LOGS/danted.log"
[[ "$1" == -V && "$2" == -f ]] || exit 9
cp "$3" "$SD/danted_read"
[[ -f "$SD/danted_refuses" ]] || exit 0
cat "$SD/danted_refuses" >&2
exit 1
"""
LOG_PREFIX = "Dec 30 12:00:00 (1767096000.123456) danted[4242]: "
NO_TUNNEL = (f"{LOG_PREFIX}warning: checkconfig(): something else\n"
             f"{LOG_PREFIX}error: checkconfig(): cannot bind external address #0: 172.16.0.2/32\n")
ON = {"SOCKS5_ON": "yes"}


def _lab(tmp_path: Path, conf: str = OPERATORS, *, active: str = "active", unit: str = "danted") -> tuple[Lab, Path]:
    lab = Lab(tmp_path)
    _stub(lab.stub / "danted", DANTED)
    for src in (SYNC, TEMPLATE):
        dst = lab.repo / "deploy" / src.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes())
    live = lab.put("etc/danted.conf", conf)
    lab.add("danted", "etc/danted.conf", TEMPLATE.read_text(encoding="utf-8"), src="deploy/danted.conf.example",
            opts=f"gate=SOCKS5;when={live};render=danted;restart=@gate")
    lab.flag(f"{unit}.service.active", active)
    return lab, live


def test_a_file_without_the_rules_gets_them_and_danted_is_restarted(tmp_path: Path) -> None:
    lab, live = _lab(tmp_path)
    proc = lab.run(f'mh_action_text danted drift "{live}"\n' + BOTH, UNINSTALL_MARKER_DIR=str(tmp_path / "markers"), **ON)
    assert proc.returncode == 0 and "PHASE2-OK" in proc.stdout, proc.stdout
    assert live.read_text(encoding="utf-8") == HEAD + region() + PASS
    assert lab.mutating_systemctl() == ["systemctl restart danted.service"]
    # What the operator reads: the diff, what is restarted, that the rest of the file stays.
    assert "+# >>> vpn-bot: closed networks" in proc.stdout and "restarts danted.service if it was active" in proc.stdout
    # danted read the whole result, with its reasons on stderr instead of in the journal.
    read = (lab.sd / "danted_read").read_text(encoding="utf-8")
    assert read == "logoutput: stderr\n" + (HEAD + region() + PASS).replace("logoutput: syslog\n", "")
    assert len(lab.log("danted")) == 1, "one verdict per checkout and run"


def test_the_second_deploy_finds_it_in_sync(tmp_path: Path) -> None:
    lab, live = _lab(tmp_path, HEAD + region() + PASS)
    proc = lab.run(BOTH, UNINSTALL_MARKER_DIR=str(tmp_path / "markers"), **ON)
    assert proc.returncode == 0, proc.stdout
    assert f"{live}: in sync" in proc.stdout and "all in sync, nothing changed" in proc.stdout
    assert lab.mutating_systemctl() == [] and lab.log("danted") == []


def test_a_danted_that_did_not_run_is_not_started(tmp_path: Path) -> None:
    lab, live = _lab(tmp_path, active="inactive")
    proc = lab.run(BOTH, UNINSTALL_MARKER_DIR=str(tmp_path / "markers"), **ON)
    assert proc.returncode == 0, proc.stdout
    assert region() in live.read_text(encoding="utf-8")
    assert lab.mutating_systemctl() == [] and "danted.service was inactive before the deploy — not started" in proc.stdout


def test_the_unit_env_names_is_the_one_restarted(tmp_path: Path) -> None:
    lab, _live = _lab(tmp_path, unit="socks-proxy")
    proc = lab.run(BOTH, UNINSTALL_MARKER_DIR=str(tmp_path / "markers"), SOCKS5_SERVICE_NAME_V="socks-proxy", **ON)
    assert proc.returncode == 0, proc.stdout
    assert lab.mutating_systemctl() == ["systemctl restart socks-proxy.service"]


@pytest.mark.parametrize(("conf", "said", "why"), [
    pytest.param(OPERATORS, f"{LOG_PREFIX}error: danted.conf: problem on line 7 near token \"x|y\"\n",
                 "danted -V refuses the file with the new rules (exit 1): error: danted.conf: problem on line 7", id="danted_refuses"),
    pytest.param(OPERATORS, NO_TUNNEL,
                 "cannot bind external address #0: 172.16.0.2/32 — the address of external: is not on this host now", id="no_external_address"),
    pytest.param(OPERATORS, "\n", "(exit 1): no reason given", id="danted_says_nothing"),
    pytest.param(HEAD, None, "no `socks pass` rule", id="no_pass"),
    pytest.param(HEAD + START + PASS, None, "markers of the closed networks are damaged", id="damaged_markers"),
])
def test_rules_that_cannot_go_in_are_a_warning_and_nothing_is_touched(
        tmp_path: Path, conf: str, said: str | None, why: str) -> None:
    lab, live = _lab(tmp_path, conf)
    if said is not None:
        lab.flag("danted_refuses", said)
    before = live.stat()
    proc = lab.run(BOTH + 'echo "ROWS:"; hc_registry_lines "$APP_DIR"\n', UNINSTALL_MARKER_DIR=str(tmp_path / "markers"), **ON)
    assert proc.returncode == 0 and "PHASE1-OK" in proc.stdout and "PHASE2-OK" in proc.stdout, proc.stdout
    warned = [ln for ln in proc.stdout.splitlines() if "WARN" in ln and str(live) in ln]
    assert len(warned) == 2 and all(why in ln for ln in warned), "each phase says it once: " + proc.stdout
    assert live.read_text(encoding="utf-8") == conf
    assert (live.stat().st_mtime_ns, live.stat().st_ino) == (before.st_mtime_ns, before.st_ino)
    assert lab.mutating_systemctl() == []
    assert len(lab.log("danted")) == (1 if said is not None else 0)
    # The deploy's own host check would stop it or roll it back over a MISMATCH.
    assert proc.stdout.split("ROWS:\n")[1].split("\n--STDERR--")[0].strip() == ""


def test_without_a_danted_to_ask_nothing_is_touched(tmp_path: Path) -> None:
    lab, live = _lab(tmp_path)
    # Not by an empty PATH: the host that runs this suite may have a danted of its own.
    no_danted = 'command() { [[ "$*" == "-v danted" ]] && return 1; builtin command "$@"; }\n'
    proc = lab.run(no_danted + BOTH, UNINSTALL_MARKER_DIR=str(tmp_path / "markers"), **ON)
    assert proc.returncode == 0 and "PHASE2-OK" in proc.stdout, proc.stdout
    assert "there is no danted on this host" in proc.stdout
    assert live.read_text(encoding="utf-8") == OPERATORS and lab.mutating_systemctl() == []


@pytest.mark.parametrize("off", ["disabled", "uninstalled"])
def test_a_protocol_that_is_off_or_removed_is_left_alone(tmp_path: Path, off: str) -> None:
    lab, live = _lab(tmp_path)
    markers = tmp_path / "markers"
    markers.mkdir()
    if off == "uninstalled":
        (markers / "socks5").write_text("", encoding="utf-8")
    proc = lab.run(BOTH, UNINSTALL_MARKER_DIR=str(markers), SOCKS5_ON="no" if off == "disabled" else "yes")
    assert proc.returncode == 0, proc.stdout
    assert live.read_text(encoding="utf-8") == OPERATORS
    assert lab.log("danted") == [] and lab.mutating_systemctl() == []


def test_a_later_failure_puts_the_file_back_and_restarts_danted_on_it(tmp_path: Path) -> None:
    lab, live = _lab(tmp_path)
    proc = lab.run(BOTH + 'rollback_now "a later step failed"\n', UNINSTALL_MARKER_DIR=str(tmp_path / "markers"), **ON)
    assert proc.returncode == 42 and "PHASE2-OK" in proc.stdout, proc.stdout
    assert live.read_text(encoding="utf-8") == OPERATORS
    assert lab.mutating_systemctl() == ["systemctl restart danted.service"] * 2
    # Its unit file is the package's, in /usr/lib: that is not a unit file that is gone.
    assert "danted.service: no unit file of the deploy after the restore (none, or the package's own)" in proc.stdout


def test_a_danted_that_does_not_come_back_rolls_the_deploy_back(tmp_path: Path) -> None:
    lab, live = _lab(tmp_path)
    _stub(lab.stub / "systemctl", (lab.stub / "systemctl").read_text(encoding="utf-8").replace(
        "case \"$verb\" in\n  enable)",
        # The first restart leaves the unit failed, as a config danted cannot run with would.
        'if [[ "$verb $unit" == "restart danted.service" && ! -f "$SD/once" ]]; then touch "$SD/once"; echo failed > "$SD/$unit.active"; exit 1; fi\n'
        "case \"$verb\" in\n  enable)", 1).split("\n", 1)[1])
    proc = lab.run(BOTH, UNINSTALL_MARKER_DIR=str(tmp_path / "markers"), SIDECAR_ACTIVE_WAIT="1", **ON)
    assert proc.returncode == 42 and "danted.service did not come back" in proc.stdout, proc.stdout
    assert live.read_text(encoding="utf-8") == OPERATORS
    assert lab.mutating_systemctl() == ["systemctl restart danted.service", "systemctl start danted.service"]


def test_phase_1_alone_writes_nothing(tmp_path: Path) -> None:
    lab, live = _lab(tmp_path)
    proc = lab.run(PHASE1, UNINSTALL_MARKER_DIR=str(tmp_path / "markers"), PHASE1_ONLY="1", **ON)
    assert proc.returncode == 0 and "PHASE1-OK" in proc.stdout, proc.stdout
    assert live.read_text(encoding="utf-8") == OPERATORS and lab.mutating_systemctl() == []


def test_an_address_that_is_back_by_phase_2_or_the_next_deploy_is_enough(tmp_path: Path) -> None:
    """Nothing to press after the tunnel is up again: the next run puts the rules in."""
    lab, live = _lab(tmp_path)
    lab.flag("danted_refuses", NO_TUNNEL)
    assert "PHASE2-OK" in lab.run(BOTH, UNINSTALL_MARKER_DIR=str(tmp_path / "markers"), **ON).stdout
    assert live.read_text(encoding="utf-8") == OPERATORS
    (lab.sd / "danted_refuses").unlink()
    assert "PHASE2-OK" in lab.run(BOTH, UNINSTALL_MARKER_DIR=str(tmp_path / "markers"), **ON).stdout
    assert live.read_text(encoding="utf-8") == HEAD + region() + PASS


def test_the_deploys_host_check_gets_the_rendering(tmp_path: Path) -> None:
    lab, live = _lab(tmp_path)
    proc = lab.run(PHASE1 + PHASE2 + 'echo "ROWS:"; hc_registry_lines "$APP_DIR"\n',
                   UNINSTALL_MARKER_DIR=str(tmp_path / "markers"), **ON)
    row = proc.stdout.split("ROWS:\n")[1].splitlines()[0].split("|")
    assert row[1:3] == [str(live), "0644"] and row[0].endswith("/danted.conf") and row[4] == "danted", proc.stdout
    assert row[0].startswith("/") and "deploy/danted.conf.example" not in row[0]


# --------------------------------------------------------------------------- #
# 3. The daily host check
# --------------------------------------------------------------------------- #
def _checked(tmp_path: Path, conf: str | None, *extra: str, env: str = "SOCKS5_ENABLED=true\n") -> Result:
    lab = HostLab(tmp_path)
    lab.env.write_text(env, encoding="utf-8")
    if conf is not None:
        lab.host("etc/danted.conf", conf)
    # The real checkout, no --registry: what the timer runs.
    return lab.run(*extra, registry=False, repo=ROOT)


def _danted_rows(res: Result) -> list[tuple[str, str, str]]:
    return [(v, key, path) for v, fam, key, path, _text in res.rows if fam == "danted"]


ROW = ("closed-networks", "/etc/danted.conf")


@pytest.mark.parametrize("conf", [
    pytest.param(HEAD + region() + PASS, id="an_operators_file"),
    pytest.param(FILLED, id="the_installers_file"),
    pytest.param(HEAD + OWN_BLOCK + region() + PASS, id="below_a_rule_of_the_operators"),
])
def test_the_daily_check_is_quiet_about_a_file_with_the_rules(tmp_path: Path, conf: str) -> None:
    assert _danted_rows(_checked(tmp_path, conf)) == [("OK", *ROW)]
    assert not list((tmp_path / "tmpdir").iterdir()), "the rendering is removed on exit"


@pytest.mark.parametrize(("conf", "text"), [
    pytest.param(OPERATORS, "the next deploy puts them in", id="no_rules"),
    pytest.param(HEAD + _older(region()) + PASS, "the next deploy puts them in", id="an_older_region"),
    pytest.param(HEAD, "cannot go into /etc/danted.conf", id="no_pass"),
    pytest.param(HEAD + START + PASS, "markers of the closed networks are damaged", id="damaged_markers"),
])
def test_the_daily_check_names_a_file_without_the_rules(tmp_path: Path, conf: str, text: str) -> None:
    res = _checked(tmp_path, conf)
    assert _danted_rows(res) == [("MISMATCH", *ROW)], res.out
    assert text in res.find("MISMATCH", "danted", ROW[0])[0][4]


def test_before_the_install_it_is_never_fatal(tmp_path: Path) -> None:
    """The setup wizard asks the checker of the version it installs, with no registry: a
    MISMATCH there would be a stop."""
    assert _danted_rows(_checked(tmp_path / "a", OPERATORS, "--pre-install")) == [("PENDING", *ROW)]
    assert _danted_rows(_checked(tmp_path / "b", HEAD, "--pre-install")) == [("WARN", *ROW)]
    assert _danted_rows(_checked(tmp_path / "c", HEAD + region() + PASS, "--pre-install")) == [("OK", *ROW)]


def test_the_daily_check_skips_a_host_without_socks5(tmp_path: Path) -> None:
    assert _danted_rows(_checked(tmp_path / "off", OPERATORS, env="SOCKS5_ENABLED=false\n")) == []
    assert _danted_rows(_checked(tmp_path / "none", None)) == []
