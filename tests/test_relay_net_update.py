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
from test_vpn_relay_agent import DEPLOY_STUB, Host, _deploys, _git, _update_state, agent, make_repo_host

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


# --------------------------------------------------------------------------- #
# deploy.sh: the same retries, the same names (a deploy run by hand, the main server)
# --------------------------------------------------------------------------- #
DEPLOY_SH = Path(__file__).resolve().parents[1] / "scripts" / "deploy.sh"


def _deploy_fetch(tmp_path: Path, body: str, *, fails: int, error: str, netcheck_rc: int | None = None) -> tuple[str, int]:
    """Source deploy.sh (DEPLOY_SELFTEST=1) with a git whose first *fails* fetches fail
    with *error*; returns (stdout + stderr, fetches)."""
    import subprocess

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    counter = tmp_path / "fetches"
    git = bin_dir / "git"
    git.write_text(
        '#!/bin/bash\n[[ "$1" == fetch ]] || exit 0\n'
        f'n=$(( $(cat "{counter}" 2>/dev/null || echo 0) + 1 )); echo "$n" > "{counter}"\n'
        f'if (( n <= {fails} )); then echo {json.dumps(error)} >&2; exit 128; fi\nexit 0\n',
        encoding="utf-8",
    )
    git.chmod(0o755)
    env_lines = "export DEPLOY_SELFTEST=1 DEPLOY_FETCH_PAUSE=0\n"
    if netcheck_rc is not None:
        stub = tmp_path / "netcheck.py"
        stub.write_text(f"import sys\nsys.exit({netcheck_rc})\n", encoding="utf-8")
        env_lines += f"export DEPLOY_NETCHECK={stub}\n"
    driver = tmp_path / "driver.sh"
    driver.write_text(
        f"set -euo pipefail\n{env_lines}export PATH=\"{bin_dir}:$PATH\"\nsource \"{DEPLOY_SH}\"\n"
        "VENV=/nonexistent; VENV_PREV=/nonexistent; WT=\"\"; STAGE=\"\"\n" + body,
        encoding="utf-8",
    )
    proc = subprocess.run(["bash", str(driver)], cwd=str(tmp_path), capture_output=True, text=True, check=False,
                          timeout=60)
    fetches = int(counter.read_text(encoding="utf-8")) if counter.exists() else 0
    return proc.stdout + proc.stderr, fetches


FETCH = 'if deploy_git_fetch origin main; then echo "FETCHED"; else echo "REASON=$DEPLOY_FAIL_REASON"; fi\n'
NO_HOST = "fatal: unable to access 'https://github.com/x/': Could not resolve host: github.com"


def test_deploy_sh_tries_git_fetch_again_on_a_network_error(tmp_path: Path) -> None:
    out, fetches = _deploy_fetch(tmp_path, FETCH, fails=2, error="fatal: unable to access 'x': Connection timed out")
    assert "FETCHED" in out and fetches == 3
    assert out.count("git fetch failed on a network error") == 2


@pytest.mark.parametrize(
    ("error", "netcheck_rc", "reason", "fetches"),
    [
        pytest.param(NO_HOST, None, "dns", 3, id="could_not_resolve_host"),
        pytest.param("fatal: couldn't find remote ref refs/heads/main", None, "fetch", 1, id="not_the_network"),
        pytest.param("fatal: unable to access 'x': Failed to connect to github.com port 443", 4, "egress", 3,
                     id="the_check_says_egress"),
        pytest.param("fatal: unable to access 'x': Failed to connect to github.com port 443", 3, "dns", 3,
                     id="the_check_says_dns"),
        pytest.param(NO_HOST, 0, "dns", 3, id="the_check_passes_git_names_it"),
    ],
)
def test_deploy_sh_names_a_failed_fetch(tmp_path: Path, error: str, netcheck_rc: int | None, reason: str,
                                        fetches: int) -> None:
    out, n = _deploy_fetch(tmp_path, FETCH, fails=9, error=error, netcheck_rc=netcheck_rc)
    assert f"REASON={reason}" in out and n == fetches, out


def test_deploy_sh_streams_a_fetchs_output_and_keeps_only_its_tail(tmp_path: Path) -> None:
    """git fetch's output goes to the log as git prints it; deploy.sh itself keeps only a
    bounded tail (on disk) to name the failure — never the whole output in a variable,
    on a host with 200-330 MiB free (CLAUDE.md, «Правила для рантайма»)."""
    import subprocess

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    git = bin_dir / "git"
    # 8 MiB of progress, then the network error, as a long fetch that dies would print.
    git.write_text(
        '#!/bin/bash\n[[ "$1" == fetch ]] || exit 0\n'
        "yes 'remote: Counting objects: 100% (1/1), done.' | head -c 8388608 >&2\n"
        f"echo {json.dumps(NO_HOST)} >&2\nexit 128\n",
        encoding="utf-8",
    )
    git.chmod(0o755)
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    driver = tmp_path / "driver.sh"
    driver.write_text(
        "set -euo pipefail\nexport DEPLOY_SELFTEST=1 DEPLOY_FETCH_PAUSE=0 DEPLOY_FETCH_TRIES=1\n"
        f'export PATH="{bin_dir}:$PATH" TMPDIR="{scratch}"\nsource "{DEPLOY_SH}"\n'
        "hwm() { awk '/^VmHWM:/ {print $2}' /proc/$$/status; }\n"
        "before=$(hwm)\n" + FETCH + 'echo "GREW_KB=$(( $(hwm) - before ))"\n',
        encoding="utf-8",
    )
    log = tmp_path / "stderr.log"
    with log.open("wb") as err:
        proc = subprocess.run(["bash", str(driver)], cwd=str(tmp_path), stdout=subprocess.PIPE, stderr=err,
                              check=False, timeout=120)
    out = proc.stdout.decode()
    assert "REASON=dns" in out, out
    grew = int(out.split("GREW_KB=", 1)[1].split()[0])
    assert grew < 2048, f"deploy.sh grew by {grew} KiB while git printed 8 MiB"
    assert log.stat().st_size > 8 * 1024 * 1024  # the whole output reached the log
    assert list(scratch.iterdir()) == []  # the tail's file is gone


def test_deploy_sh_s_result_line_carries_the_reason(tmp_path: Path) -> None:
    out, _ = _deploy_fetch(tmp_path, "step fetch\nfetch_origin_main\n", fails=9, error=NO_HOST)
    assert "[deploy:result failed step=fetch reason=dns]" in out, out
    failure = deploy_failure_from(None, message=out)
    assert (failure.reason, failure.step) == ("dns", "fetch")


# --------------------------------------------------------------------------- #
# The agent's status carries the check (the bot's alerts and the relay's card)
# --------------------------------------------------------------------------- #
def _status_with(host: Host, stub: str | None) -> dict[str, Any]:
    original = host.stubs

    def stubs() -> None:
        original()
        if stub is not None:
            host.stub(NETCHECK, stub)

    host.stubs = stubs  # type: ignore[method-assign]
    rc, payload = host.run("status")
    assert rc == 0, payload
    return payload


def test_status_carries_the_network_check(host: Host) -> None:
    net = _net("egress", tcp_extra="x" * 5000)
    payload = _status_with(host, f"cat <<'EOF'\n{json.dumps(net)}\nEOF\nexit 4\n")
    assert payload["agent"] == agent.AGENT_VERSION
    got = payload["net"]
    assert got["result"] == "egress" and got["unreachable"] == ["1.1.1.1:443", "8.8.8.8:443"]
    assert got["since"] == 1765000000 and got["fails"] == 1 and got["name"] == "github.com"
    assert "tcp_extra" not in got, "only the known fields are passed on"


@pytest.mark.parametrize(
    "stub",
    [
        pytest.param(None, id="no_helper"),
        pytest.param("echo 'not json'\nexit 0\n", id="junk"),
        pytest.param('echo \'{"result": "maybe"}\'\nexit 0\n', id="unknown_result"),
        pytest.param("exit 2\n", id="refused"),
    ],
)
def test_a_check_that_says_nothing_usable_is_unknown(host: Host, stub: str | None) -> None:
    payload = _status_with(host, stub)
    assert payload["net"]["result"] == "unknown"
