"""scripts/vpn-relay-apply — the failover's part (docs/failover.md «How it switches»).

`failover-set <id> <ipv4>` / `failover-clear` move EVERY forwarded port at once and then drop
the tracked flows to the old address. Pinned here, at the level of the commands run (the
sandbox of tests/test_vpn_relay_apply.py plus a `conntrack` stub):

* one atomic `nft -f` with table ip vpnrelay only — the input filter is never touched, so a
  failover needs no SSH port discovery and cannot cost SSH access;
* the choice is on disk before the table changes, survives into `apply` / `check` / `resolve`,
  and goes back to what it was when nft refuses;
* `conntrack -D` for tcp and udp by the OLD address, after the table; none of it is a failure;
* RELAY_OPTIONAL_TCP_PORTS: forwarded like the others, a failed probe is a warning.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from test_vpn_relay_apply import UPSTREAM, _stub
from test_vpn_relay_apply_resolve import HOST, NEW, NamedRelay

HUB = "192.0.2.77"
PORTS = "RELAY_FORWARD_TCP_PORTS=443,2096,31337\nRELAY_FORWARD_UDP_PORTS=443\n"

pytestmark = pytest.mark.timeout(60)


class FailoverRelay(NamedRelay):
    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path)
        self.target = self.state_dir / "failover.target"
        self.conntrack: str | None = "7"  # flows deleted per call; None — the tool is absent
        self.dead_ports: set[int] = set()

    def _install_stubs(self) -> None:
        super()._install_stubs()
        tool = self.bin / "conntrack"
        if self.conntrack is None:
            tool.unlink(missing_ok=True)
        else:
            # As conntrack-tools: every deleted entry on stdout, the count on stderr, exit 1 for none.
            _stub(tool, f'echo "conntrack $*" >> "{self.log}"\necho "tcp 6 86400 ESTABLISHED src=1.2.3.4"\n'
                        f'echo "conntrack v1.4.8 (conntrack-tools): {self.conntrack} flow entries have been deleted." >&2\n'
                        f'[[ "{self.conntrack}" != "0" ]]\n')
        if self.dead_ports:
            dead = "|".join(str(p) for p in sorted(self.dead_ports))
            _stub(self.bin / "python3",
                  f'echo "probe $4 $5 $6${{8:+ $8}}" >> "{self.log}"\n'
                  f'case "$4:$6" in tcp:{dead.replace("|", "|tcp:")}) echo "refused" >&2; exit 1 ;; esac\nexit 0\n')

    def live_at(self, address: str) -> None:
        assert self.live_listing is not None
        self.live_listing = self.live_listing.replace(UPSTREAM, address)

    def deleted(self) -> list[str]:
        return [c for c in self.calls() if c.startswith("conntrack ")]


def path_without(tool: str, shadow: Path) -> str:
    """This host's PATH with everything on it but *tool*. Removing the stub is not enough: a relay
    has the real `conntrack` (its deploy installs it), and Phase 1 runs this suite there as root."""
    dirs: list[str] = []
    for n, name in enumerate(os.environ["PATH"].split(":")):
        if (Path(name) / tool).exists():
            copy = shadow / str(n)
            copy.mkdir(parents=True)
            for entry in Path(name).iterdir():
                if entry.name != tool:
                    (copy / entry.name).symlink_to(entry)
            name = str(copy)
        dirs.append(name)
    return ":".join(dirs)


@pytest.fixture
def relay(tmp_path: Path) -> FailoverRelay:
    r = FailoverRelay(tmp_path)
    r.write_env(f"NODE_ROLE=relay\nRELAY_UPSTREAM_HOST={HOST}\n{PORTS}")
    return r


# --------------------------------------------------------------------------- #
# The switch
# --------------------------------------------------------------------------- #
def test_every_port_moves_in_one_transaction_and_the_old_flows_are_dropped(relay: FailoverRelay) -> None:
    result = relay.run("failover-set", "he2", HUB)
    assert result.returncode == 0, result.stderr
    (table,) = relay.applied_files()
    for line in (f"tcp dport 443 counter dnat to {HUB}:443", f"tcp dport 2096 counter dnat to {HUB}:2096",
                 f"tcp dport 31337 counter dnat to {HUB}:31337", f"udp dport 443 counter dnat to {HUB}:443",
                 f"ip daddr {HUB} ct status dnat counter masquerade", f"ct status dnat ip daddr {HUB} accept"):
        assert line in table
    assert UPSTREAM not in table
    assert table.startswith("table ip vpnrelay\ndelete table ip vpnrelay\ntable ip vpnrelay {\n")
    assert relay.deleted() == [f"conntrack -D -p tcp -r {UPSTREAM}", f"conntrack -D -p udp -r {UPSTREAM}"]
    calls = relay.calls()
    assert calls.index(relay.nft_files()[0]) < calls.index(relay.deleted()[0]), "the table first, then the flows"
    assert relay.kv(relay.target)["id"] == "he2" and relay.kv(relay.target)["ipv4"] == HUB
    assert "14 tracked flows" in result.stdout


def test_a_failover_never_touches_the_input_filter(relay: FailoverRelay) -> None:
    """No sshd listener is visible: `apply` refuses (exit 8), a failover must not care."""
    relay.ss_text = ""
    relay.socket_listen = ""
    before = relay.input_live()
    assert relay.run("apply").returncode == 8
    relay.clear_calls()
    result = relay.run("failover-set", "he2", HUB)
    assert result.returncode == 0, result.stderr
    assert "vpnrelay_input" not in relay.applied_files()[-1]
    assert relay.input_live() == before and not relay.deadman_armed()
    assert not [c for c in relay.calls() if c.startswith(("ss ", "systemd-run", "systemctl stop"))]


def test_the_filter_is_not_confirmed_by_main_through_another_relay(relay: FailoverRelay) -> None:
    """On a backup main sees the EXTERNAL relay's address and would connect back to ITS ssh
    ports: an «ok» would confirm a filter nobody tested."""
    relay.write_env(f"NODE_ROLE=relay\nRELAY_UPSTREAM_HOST={HOST}\n{PORTS}RELAY_INPUT_FILTER=on\nRELAY_CHECK_SNI=vpn.example.com\n")
    assert relay.run("failover-set", "he2", HUB).returncode == 0
    relay.clear_calls()
    result = relay.run("apply")
    assert result.returncode == 0, result.stderr
    assert not [c for c in relay.calls() if c.startswith("curl ")]
    assert "PENDING" in relay.run("input-status").stdout
    assert "a failover is active (upstream he2)" in relay.kv(relay.probe_note)["reason"]


def test_going_back_uses_the_configured_upstream(relay: FailoverRelay) -> None:
    assert relay.run("failover-set", "he2", HUB).returncode == 0
    relay.live_at(HUB)
    relay.clear_calls()
    result = relay.run("failover-clear")
    assert result.returncode == 0, result.stderr
    assert f"dnat to {UPSTREAM}:443" in relay.applied_files()[-1] and HUB not in relay.applied_files()[-1]
    assert not relay.target.exists()
    assert relay.deleted() == [f"conntrack -D -p tcp -r {HUB}", f"conntrack -D -p udp -r {HUB}"]


def test_clear_without_a_choice_changes_nothing(relay: FailoverRelay) -> None:
    result = relay.run("failover-clear")
    assert result.returncode == 0, result.stderr
    assert not relay.nft_files() and not relay.deleted()


def test_the_same_address_again_drops_no_flow(relay: FailoverRelay) -> None:
    relay.live_at(HUB)
    result = relay.run("failover-set", "he2", HUB)
    assert result.returncode == 0, result.stderr
    assert relay.deleted() == [], "the clients on it are fine"


# --------------------------------------------------------------------------- #
# Failures
# --------------------------------------------------------------------------- #
def test_nft_refusing_keeps_the_previous_choice_and_the_flows(relay: FailoverRelay) -> None:
    assert relay.run("failover-set", "nl1", "192.0.2.10").returncode == 0
    kept = relay.target.read_text(encoding="utf-8")
    relay.clear_calls()
    relay.nft_rc = 1
    result = relay.run("failover-set", "he2", HUB)
    assert result.returncode == 6
    assert relay.target.read_text(encoding="utf-8") == kept
    assert relay.deleted() == []
    assert relay.run("failover-clear").returncode == 6
    assert relay.target.read_text(encoding="utf-8") == kept


def test_a_first_choice_nft_refuses_leaves_none(relay: FailoverRelay) -> None:
    relay.nft_rc = 1
    assert relay.run("failover-set", "he2", HUB).returncode == 6
    assert not relay.target.exists()


def test_clear_with_an_unresolvable_name_keeps_the_choice(relay: FailoverRelay) -> None:
    assert relay.run("failover-set", "he2", HUB).returncode == 0
    relay.dns = {}
    relay.upstream_state.unlink(missing_ok=True)
    relay.clear_calls()
    assert relay.run("failover-clear").returncode == 20
    assert relay.target.exists() and not relay.nft_files()


def test_without_the_conntrack_tool_the_switch_still_happens(
    relay: FailoverRelay, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The host has the tool, as every relay does: it must be neither found nor run.
    host_sbin, ran = tmp_path / "host-sbin", tmp_path / "host-conntrack-ran"
    host_sbin.mkdir()
    _stub(host_sbin / "conntrack", f'touch "{ran}"\n')
    monkeypatch.setenv("PATH", f"{os.environ['PATH']}:{host_sbin}")
    monkeypatch.setenv("PATH", path_without("conntrack", tmp_path / "shadow"))
    relay.conntrack = None
    result = relay.run("failover-set", "he2", HUB)
    assert not ran.exists()
    assert result.returncode == 0, result.stderr
    assert "conntrack" in result.stderr and "WARNING" in result.stderr
    assert relay.target.exists()


def test_no_tracked_flow_is_not_a_failure(relay: FailoverRelay) -> None:
    relay.conntrack = "0"  # the tool exits 1
    result = relay.run("failover-set", "he2", HUB)
    assert result.returncode == 0, result.stderr
    assert "0 tracked flows" in result.stdout


@pytest.mark.parametrize(
    "args",
    [(), ("he2",), ("he2", HUB, "x"), ("HE2", HUB), ("../x", HUB), ("he2", "127.0.0.1"), ("he2", "vpn.example.com"),
     ("he2", "169.254.169.254"), ("he2", "1.2.3.4;id"), ("main", HUB)],
)
def test_bad_arguments_change_nothing(relay: FailoverRelay, args: tuple[str, ...]) -> None:
    assert relay.run("failover-set", *args).returncode == 2
    assert not relay.nft_files() and not relay.target.exists()


def test_only_root_and_only_one_at_a_time(relay: FailoverRelay) -> None:
    relay.uid = "1000"
    assert relay.run("failover-set", "he2", HUB).returncode == 5
    assert not relay.nft_files()


# --------------------------------------------------------------------------- #
# What the choice means for the other commands
# --------------------------------------------------------------------------- #
def test_apply_check_and_a_reboot_keep_the_choice(relay: FailoverRelay) -> None:
    relay.write_env(f"NODE_ROLE=relay\nRELAY_UPSTREAM_HOST={HOST}\nRELAY_INPUT_FILTER=off\n{PORTS}")
    assert relay.run("failover-set", "he2", HUB).returncode == 0
    relay.dns = {}  # main's name does not even resolve at boot
    shown = relay.run("show")
    assert shown.returncode == 0, shown.stderr
    assert f"dnat to {HUB}:443" in shown.stdout
    applied = relay.run("apply")
    assert applied.returncode == 0, applied.stderr
    assert "failover: he2" in applied.stdout
    checked = relay.run("check")
    assert f"ok: TCP connect {HUB}:443" in checked.stdout


def test_resolve_leaves_the_choice_alone(relay: FailoverRelay) -> None:
    assert relay.run("failover-set", "he2", HUB).returncode == 0
    relay.live_at(HUB)
    relay.dns[HOST] = [NEW]
    relay.clear_calls()
    result = relay.run("resolve")
    assert result.returncode == 0, result.stderr
    assert not relay.nft_files() and "he2" in result.stdout


@pytest.mark.parametrize("text", ["", "id=he2\n", "id=he2\nipv4=127.0.0.1\n", "id=../x\nipv4=192.0.2.77\n"],
                         ids=["empty", "no_address", "loopback", "bad_id"])
def test_a_damaged_choice_is_ignored_with_a_warning(relay: FailoverRelay, text: str) -> None:
    relay.state_dir.mkdir(exist_ok=True)
    relay.target.write_text(text, encoding="utf-8")
    result = relay.run("show")
    assert result.returncode == 0, result.stderr
    assert f"dnat to {UPSTREAM}:443" in result.stdout
    assert "failover.target" in result.stderr


# --------------------------------------------------------------------------- #
# Optional ports
# --------------------------------------------------------------------------- #
def _green(relay: FailoverRelay, extra: str = "") -> None:
    """A relay whose live table is what .env renders (so `check` is about the probes)."""
    relay.write_env(f"NODE_ROLE=relay\nRELAY_UPSTREAM_IPV4={UPSTREAM}\nRELAY_INPUT_FILTER=off\n{PORTS}{extra}")
    relay.set_input_live(None)
    text = relay.run("show").stdout
    relay.live_listing = text[text.index("table ip vpnrelay {"):].split("table inet", 1)[0]


def test_a_dead_optional_port_is_a_warning(relay: FailoverRelay) -> None:
    _green(relay, "RELAY_OPTIONAL_TCP_PORTS=31337\n")
    relay.dead_ports = {31337}
    result = relay.run("check")
    assert result.returncode == 0, result.stderr
    assert "FAIL" not in result.stderr
    assert f"WARNING: TCP connect {UPSTREAM}:31337 failed" in result.stderr
    assert "tcp dport 31337" in relay.run("show").stdout, "it is forwarded all the same"


def test_any_other_dead_port_still_fails_the_check(relay: FailoverRelay) -> None:
    _green(relay, "RELAY_OPTIONAL_TCP_PORTS=31337\n")
    relay.dead_ports = {2096}
    assert relay.run("check").returncode == 13
    _green(relay)
    relay.dead_ports = {31337}
    assert relay.run("check").returncode == 13, "without the key nothing changes"


@pytest.mark.parametrize("ports", ["443", "9999", "x"])
def test_only_a_forwarded_port_other_than_443_may_be_optional(relay: FailoverRelay, ports: str) -> None:
    relay.write_env(f"RELAY_UPSTREAM_IPV4={UPSTREAM}\nRELAY_INPUT_FILTER=off\n{PORTS}RELAY_OPTIONAL_TCP_PORTS={ports}\n")
    result = relay.run("show")
    assert result.returncode == 3 and "RELAY_OPTIONAL_TCP_PORTS" in result.stderr
