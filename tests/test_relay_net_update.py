"""A relay update on a host whose network is broken (docs/relay.md «When the relay's network is broken»).

An `update` on a relay whose DNS or outbound network is broken used to end as a bare
«fetch» failure after one try: the cause unnamed, the admin left to guess whether GitHub,
the relay or its hoster was at fault. Pinned here, by running the shipped agent (its
commands are stubs, tests/test_vpn_relay_agent.py):

* **before any change** the agent asks the ONE network check (scripts/vpn-relay-netcheck);
  a host that cannot resolve names, or that reaches too few of the independent networks,
  is refused with the reason ``dns`` / ``egress`` — no fetch, no deploy;
* **git fetch is tried up to 3 times** on a network error (and once on any other); its
  last «Could not resolve host» is ``dns``, not ``fetch``;
* **an old agent's text** «… Could not resolve host …» is read as ``dns`` by the bot.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_vpn_relay_agent import DEPLOY_STUB, Host, _deploys, _git, _update_state, make_repo_host

from services.deploy_result import deploy_failure_from

pytestmark = pytest.mark.timeout(60)

NETCHECK = "vpn-relay-netcheck"


@pytest.fixture
def host(tmp_path: Path) -> Host:
    h = Host(tmp_path)
    h.pair(paired=True)
    return h


@pytest.fixture
def repo_host(host: Host) -> tuple[Host, Path]:
    return make_repo_host(host)


def _net(result: str, **extra: Any) -> dict[str, Any]:
    tcp = [{"target": t, "ok": result != "egress" or t == "9.9.9.9:443", "ms": 12}
           for t in ("1.1.1.1:443", "8.8.8.8:443", "9.9.9.9:443")]
    return {"v": 1, "result": result, "name": "github.com",
            "dns": {"ok": result == "ok", "error": "" if result == "ok" else "Temporary failure in name resolution"},
            "tcp": tcp, "unreachable": [t["target"] for t in tcp if not t["ok"]], "since": 1765000000, "fails": 1,
            "checked_at": 1765000300, **extra}


def _with(host: Host, *, net: dict[str, Any] | None, fetch_fails: int = 0,
          fetch_error: str = "fatal: unable to access 'https://github.com/x/y/': Could not resolve host: github.com",
          mode: str = "ok") -> None:
    """The stubs of an update: the network check answering *net* (None: no check
    installed), git whose first *fetch_fails* fetches fail with *fetch_error*."""
    original = host.stubs
    app = host.root / "opt/vpn-service"
    counter = host.tmp / "fetches"

    def stubs() -> None:
        original()
        if net is not None:
            code = {"ok": 0, "dns": 3, "egress": 4}.get(str(net.get("result")), 0)
            host.stub(NETCHECK, f"cat <<'EOF'\n{json.dumps(net)}\nEOF\nexit {code}\n")
        host.stub("git", (
            'if [[ " $* " == *" fetch "* ]]; then\n'
            f'  n=$(( $(cat "{counter}" 2>/dev/null || echo 0) + 1 )); echo "$n" > "{counter}"\n'
            f'  if (( n <= {fetch_fails} )); then echo {json.dumps(fetch_error)} >&2; exit 128; fi\n'
            'fi\n'
            'exec /usr/bin/git -c safe.directory="*" "$@"\n'
        ))
        host.stub("bash", DEPLOY_STUB.replace("@LOG@", str(host.log)).replace("@APP@", str(app)).replace("@MODE@", mode))

    host.stubs = stubs  # type: ignore[method-assign]
    host.seam["VPN_RELAY_AGENT_SELFTEST_FETCH_PAUSE"] = "0"


def _fetches(host: Host) -> int:
    path = host.tmp / "fetches"
    return int(path.read_text(encoding="utf-8")) if path.exists() else 0


@pytest.mark.parametrize("result", ["dns", "egress"])
def test_a_relay_without_dns_or_egress_is_refused_before_any_change(repo_host: tuple[Host, Path], result: str) -> None:
    host, _ = repo_host
    app = host.root / "opt/vpn-service"
    before = _git(app, "rev-parse", "HEAD")
    _with(host, net=_net(result))
    rc, payload = host.run("update")
    state = _update_state(host)
    assert rc == 4, payload
    assert state["state"] == "failed" and state["reason"] == result and state["step"] == "fetch"
    assert _fetches(host) == 0, "refused before the fetch"
    assert _deploys(host) == [], "refused before the deploy"
    assert _git(app, "rev-parse", "HEAD") == before
    assert state["net"]["result"] == result
    failure = deploy_failure_from(state)
    assert (failure.reason, failure.step) == (result, "fetch")


def test_a_healthy_network_lets_the_update_go_on(repo_host: tuple[Host, Path]) -> None:
    host, _ = repo_host
    _with(host, net=_net("ok"))
    rc, payload = host.run("update")
    assert rc == 0, payload
    assert _update_state(host)["state"] == "succeeded"
    assert _fetches(host) == 1


def test_git_fetch_is_tried_again_on_a_network_error(repo_host: tuple[Host, Path]) -> None:
    host, origin = repo_host
    _with(host, net=_net("ok"), fetch_fails=2,
          fetch_error="fatal: unable to access 'https://github.com/x/y/': Failed to connect to github.com port 443")
    rc, payload = host.run("update")
    assert rc == 0, payload
    assert _fetches(host) == 3
    assert _git(host.root / "opt/vpn-service", "rev-parse", "HEAD") == _git(origin, "rev-parse", "v1.1.0")


def test_a_fetch_that_never_resolves_github_is_dns_after_three_tries(repo_host: tuple[Host, Path]) -> None:
    host, _ = repo_host
    _with(host, net=_net("ok"), fetch_fails=5)
    rc, payload = host.run("update")
    state = _update_state(host)
    assert rc == 4, payload
    assert _fetches(host) == 3
    assert state["reason"] == "dns" and "Could not resolve host" in state["message"]
    assert _deploys(host) == []


def test_a_fetch_error_that_is_not_the_network_is_not_tried_again(repo_host: tuple[Host, Path]) -> None:
    host, _ = repo_host
    _with(host, net=_net("ok"), fetch_fails=5, fetch_error="fatal: couldn't find remote ref refs/heads/main")
    rc, _ = host.run("update")
    assert rc == 4
    assert _fetches(host) == 1
    assert _update_state(host)["reason"] == "fetch"


def test_an_agent_without_the_check_installed_still_updates(repo_host: tuple[Host, Path]) -> None:
    """The helper comes with the deploy: an agent next to none (a relay mid-upgrade) is not
    blocked by its absence."""
    host, _ = repo_host
    _with(host, net=None)
    rc, payload = host.run("update")
    assert rc == 0, payload
    assert _update_state(host)["state"] == "succeeded"


@pytest.mark.parametrize(
    "message",
    [
        "git fetch failed: fatal: unable to access 'https://github.com/Egor051/vpnbot/': Could not resolve host: github.com",
        "the deploy of v3.6.0 stopped before any change (exit 1): fatal: unable to access "
        "'https://github.com/x/': Could not resolve host: github.com",
    ],
)
def test_an_old_agents_could_not_resolve_host_is_dns(message: str) -> None:
    for data in ({"reason": "fetch", "message": message}, {"message": message}, None):
        failure = deploy_failure_from(data, message=message)
        assert (failure.reason, failure.step) == ("dns", "fetch"), data
