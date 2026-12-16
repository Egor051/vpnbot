"""Coverage for the tracked Hysteria2 fwmark helper `scripts/vpnbot-hy2-warp-mark`.

PR-A parametrizes the helper: the fwmark `--sport` exemption port is DERIVED from
HYSTERIA2_PORT (the single source of truth the bot reads too) instead of the old
hardcoded `HYPORT=15650`, so the marking port can never drift from the port
hysteria-server actually listens on. These tests pin:

* (a) structural — the literal `HYPORT=15650` is gone and the file resolves
      HYSTERIA2_PORT instead;
* (b) the resolver returns the .env value (exercised at 15650 — the PR-A no-op
      value — and at 443 to prove it is dynamic, not a literal);
* (c) a missing / empty / non-numeric / out-of-range HYSTERIA2_PORT fails closed
      (non-zero exit) BEFORE any `ip`/`iptables` mutation — never applying a rule
      built on a bad port.

The resolver + range guard sit at top level, so they run at script load, before
apply()/flush() touch the network. We drive the real shipped script under stub
`ip`/`iptables` on PATH that log every invocation.
"""

import os
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts" / "vpnbot-hy2-warp-mark"


def _read() -> str:
    return HELPER.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# (a) structural guards
# --------------------------------------------------------------------------- #
def test_helper_exists_and_is_executable() -> None:
    assert HELPER.exists()
    assert os.access(HELPER, os.X_OK), "the tracked helper must be executable (git mode 0755)"


def test_helper_has_no_hardcoded_hyport_literal() -> None:
    text = _read()
    # No assignment of the magic port literal in any form (the whole point of PR-A).
    for line in text.splitlines():
        stripped = line.strip()
        assert not stripped.startswith("HYPORT=15650"), "HYPORT must not be hardcoded to 15650"
    assert "HYPORT=15650" not in text


def test_helper_derives_hyport_from_hysteria2_port() -> None:
    text = _read()
    # It reads HYSTERIA2_PORT from the bot .env and assigns the resolved value.
    assert "HYSTERIA2_PORT" in text, "the helper must resolve HYSTERIA2_PORT"
    assert "HY2_ENV" in text and "/opt/vpn-service/.env" in text
    assert 'HYPORT="$port"' in text, "HYPORT must come from the resolved port, not a literal"


# --------------------------------------------------------------------------- #
# Test harness: run the real helper under logging ip/iptables stubs
# --------------------------------------------------------------------------- #
def _stub_identity(stub: Path, *, fwmark: str = "", uid: str = "") -> None:
    """`awg show <if> fwmark` and `id -u hysteria` as the host would answer them —
    never the real ones: Phase 1 runs this suite on a host with a live tunnel."""
    (stub / "awg").write_text(f'#!/bin/bash\n[[ -n "{fwmark}" ]] && echo "{fwmark}" && exit 0\nexit 1\n',
                              encoding="utf-8")
    (stub / "id").write_text(f'#!/bin/bash\n[[ -n "{uid}" ]] && echo "{uid}" && exit 0\nexit 1\n', encoding="utf-8")
    for f in (stub / "awg", stub / "id"):
        f.chmod(0o755)


def _run(tmp_path: Path, env_content: str | None, arg: str = "apply", *, fwmark: str = "",
         uid: str = "") -> tuple[int, list[str], list[str]]:
    """Run the shipped helper with a temp HY2_ENV and stubbed network tools.

    env_content=None => point HY2_ENV at a path that does not exist.
    Returns (returncode, iptables_calls, ip_calls).
    """
    stub = tmp_path / "bin"
    stub.mkdir(parents=True, exist_ok=True)
    ipt_log = tmp_path / "iptables.log"
    ip_log = tmp_path / "ip.log"
    (stub / "iptables").write_text(
        f'#!/bin/bash\necho "$*" >> "{ipt_log}"\nexit 0\n', encoding="utf-8"
    )
    # `ip rule show` must print nothing (no pre-existing rule) so apply() proceeds;
    # every invocation is still logged so we can assert "no network touch" on the
    # fail-closed paths.
    (stub / "ip").write_text(
        f'#!/bin/bash\necho "$*" >> "{ip_log}"\nexit 0\n', encoding="utf-8"
    )
    for f in (stub / "iptables", stub / "ip"):
        f.chmod(0o755)
    _stub_identity(stub, fwmark=fwmark, uid=uid)

    if env_content is None:
        env_path = tmp_path / "does-not-exist.env"
    else:
        env_path = tmp_path / "test.env"
        env_path.write_text(env_content, encoding="utf-8")

    env = dict(os.environ)
    env["PATH"] = f"{stub}:{env['PATH']}"
    env["HY2_ENV"] = str(env_path)
    proc = subprocess.run(
        ["bash", str(HELPER), arg], env=env, capture_output=True, text=True
    )
    ipt = ipt_log.read_text().splitlines() if ipt_log.exists() else []
    ips = ip_log.read_text().splitlines() if ip_log.exists() else []
    return proc.returncode, ipt, ips


# --------------------------------------------------------------------------- #
# (b) the resolver returns the .env value and drives it into the --sport rule
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "env_content, port",
    [
        ("HYSTERIA2_PORT=15650\n", "15650"),          # the PR-A no-op value
        ("HYSTERIA2_PORT=443\n", "443"),              # proves it is dynamic, not literal
        ("  export HYSTERIA2_PORT = 8080  # inline\n", "8080"),  # export/space/comment tolerated
        ('HYSTERIA2_PORT="9000"\n', "9000"),          # quotes stripped
        ("HYSTERIA2_PORT=1\nHYSTERIA2_PORT=2\n", "2"),  # last assignment wins
    ],
)
def test_helper_resolves_port_into_sport_exemption(tmp_path: Path, env_content: str, port: str) -> None:
    _, ipt, _ = _run(tmp_path, env_content)
    # The resolver succeeded and reached the iptables logic (rc is 1 only because
    # the stubbed `ip rule show` reports no rule, tripping the verify step — the
    # port resolution itself is what we assert here).
    joined = "\n".join(ipt)
    assert f"--sport {port} -j RETURN" in joined, f"expected --sport {port}, got:\n{joined}"
    # No OTHER port leaked into the exemption.
    for other in ("15650", "443", "8080", "9000"):
        if other != port:
            assert f"--sport {other} " not in joined


# --------------------------------------------------------------------------- #
# (c) fail-closed: bad port -> non-zero exit, ZERO network mutation
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "env_content",
    [
        None,                       # HY2_ENV file missing entirely
        "OTHER=1\n",               # HYSTERIA2_PORT absent
        "HYSTERIA2_PORT=\n",       # empty
        "HYSTERIA2_PORT=abc\n",    # non-numeric
        "HYSTERIA2_PORT=70000\n",  # out of range (>65535)
        "HYSTERIA2_PORT=0\n",      # out of range (<1)
    ],
)
def test_helper_fails_closed_before_touching_network(tmp_path: Path, env_content: str | None) -> None:
    rc, ipt, ips = _run(tmp_path, env_content)
    assert rc != 0, "a bad HYSTERIA2_PORT must fail loudly"
    assert rc == 3, f"expected fail-closed exit 3, got {rc}"
    assert ipt == [], f"no iptables mutation may precede the guard, got: {ipt}"
    assert ips == [], f"no ip-rule mutation may precede the guard, got: {ips}"


def test_helper_clear_also_fails_closed_on_bad_port(tmp_path: Path) -> None:
    """The guard sits at script load, so even the `clear` path refuses to run on a
    bad port (it would otherwise try to delete a --sport rule for a bogus port)."""
    rc, ipt, ips = _run(tmp_path, "HYSTERIA2_PORT=notaport\n", arg="clear")
    assert rc == 3
    assert ipt == [] and ips == []


# --------------------------------------------------------------------------- #
# (d) verify covers the listener exemption too (audit Z11-017)
# --------------------------------------------------------------------------- #
def test_apply_fails_when_the_sport_exemption_did_not_land(tmp_path: Path) -> None:
    """The helper runs without `set -e`: a failed RETURN insert used to pass verify,
    leaving hysteria's own replies marked into WARP."""
    stub = tmp_path / "bin"
    stub.mkdir()
    # The policy rule and the MARK are reported present; anything about the RETURN
    # exemption (its -C check and its -I insert) fails.
    (stub / "ip").write_text(
        '#!/bin/bash\n[[ "$*" == "rule show" ]] && echo "998: from all fwmark 0x3d22 lookup 51820"\nexit 0\n',
        encoding="utf-8",
    )
    (stub / "iptables").write_text('#!/bin/bash\n[[ "$*" == *RETURN* ]] && exit 1\nexit 0\n', encoding="utf-8")
    for f in (stub / "ip", stub / "iptables"):
        f.chmod(0o755)
    _stub_identity(stub)
    env_path = tmp_path / "test.env"
    env_path.write_text("HYSTERIA2_PORT=443\n", encoding="utf-8")
    env = dict(os.environ)
    env["PATH"] = f"{stub}:{env['PATH']}"
    env["HY2_ENV"] = str(env_path)
    proc = subprocess.run(["bash", str(HELPER), "apply"], env=env, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 1
    assert "sport exemption missing" in proc.stderr


def test_helper_keeps_the_hyuid_line_the_uninstaller_parses() -> None:
    """deploy/helpers/vpn-bot-protocol-uninstall reads MARK/HYUID from this line."""
    assert "MARK=0x3d22; TABLE=51820; HYUID=992" in _read()


# --------------------------------------------------------------------------- #
# (e) the table and the uid are read at run time (audit Z11-032)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("fwmark", "uid", "table", "owner"),
    [
        pytest.param("", "", "51820", "992", id="fallbacks"),
        pytest.param("0xca6d", "", "51821", "992", id="awg-table"),
        pytest.param("off", "", "51820", "992", id="awg-off"),
        pytest.param("", "987", "51820", "987", id="hysteria-uid"),
        pytest.param("0xca6e", "990", "51822", "990", id="both"),
    ],
)
def test_the_table_and_the_uid_come_from_the_host(tmp_path: Path, fwmark: str, uid: str, table: str,
                                                  owner: str) -> None:
    _, ipt, ips = _run(tmp_path, "HYSTERIA2_PORT=443\n", fwmark=fwmark, uid=uid)
    assert f"rule add fwmark 0x3d22 lookup {table} priority 998" in ips
    assert all(f"--uid-owner {owner} " in call for call in ipt if "--uid-owner" in call), ipt
    assert any(f"--uid-owner {owner} " in call for call in ipt)


def test_clear_removes_the_rule_for_whatever_table_it_was_added_for(tmp_path: Path) -> None:
    """T may change with the tunnel between an apply and a clear: clear deletes every
    `fwmark MARK lookup <n>` rule, not only the one for the current T."""
    stub = tmp_path / "bin"
    stub.mkdir()
    state = tmp_path / "rules"
    state.write_text("998:\tfrom all fwmark 0x3d22 lookup 51999\n", encoding="utf-8")
    (stub / "ip").write_text(
        f'#!/bin/bash\nif [[ "$*" == "rule show" ]]; then cat "{state}"; exit 0; fi\n'
        f'if [[ "$1 $2" == "rule del" ]]; then echo "$*" >> "{tmp_path}/del.log"; : > "{state}"; fi\nexit 0\n',
        encoding="utf-8")
    (stub / "iptables").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    for f in (stub / "ip", stub / "iptables"):
        f.chmod(0o755)
    _stub_identity(stub, fwmark="0xca6c")
    env_path = tmp_path / "test.env"
    env_path.write_text("HYSTERIA2_PORT=443\n", encoding="utf-8")
    env = dict(os.environ)
    env["PATH"] = f"{stub}:{env['PATH']}"
    env["HY2_ENV"] = str(env_path)
    proc = subprocess.run(["bash", str(HELPER), "clear"], env=env, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "del.log").read_text().splitlines() == ["rule del fwmark 0x3d22 lookup 51999"]
