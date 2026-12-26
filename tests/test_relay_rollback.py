"""A relay's way back to its previous release (docs/relay.md «Откат релиза»).

* The agent's ``rollback`` (scripts/vpn-relay-agent): the previous release is the newest
  release tag STRICTLY behind the checkout; it runs redeploy.sh with DEPLOY_REF=<tag> and
  DEPLOY_ROLLBACK=1 — the update's engine — and writes update.json (kind ``rollback``).
  No release behind: a no-op. A deploy.sh that did not move the checkout: failed (never a
  silent «nothing to deploy»).
* deploy.sh (DEPLOY_ROLLBACK=1, relay): the target must be a release tag behind the
  checkout — at it nothing to do, ahead of it or sideways refused; no hand-over to the
  older deploy.sh; the relay's host files are not touched; the main server refuses it.
* The bot: an agent older than 7 is not offered the button; the request is on the bot's
  whitelist too.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from test_relay_release_tag import DEPLOY_SH, RESOLVE, Relay
from test_vpn_relay_agent import DEPLOY_STUB, Host, _deploys, _git, _update_state, make_repo_host

from bot.keyboards.admin_relays import relay_card_keyboard
from services.relay_ssh import _REQUEST

pytestmark = pytest.mark.timeout(120)


@pytest.fixture
def host(tmp_path: Path) -> Host:
    return Host(tmp_path)


@pytest.fixture
def repo_host(host: Host) -> tuple[Host, Path]:
    return make_repo_host(host)


def _run_rollback(host: Host, mode: str = "ok") -> tuple[int, dict[str, Any]]:
    original = host.stubs
    app = host.root / "opt/vpn-service"
    stub = DEPLOY_STUB.replace(
        'echo "env DEPLOY_REF=${DEPLOY_REF:-} REDEPLOY_ATTACH=${REDEPLOY_ATTACH:-} FORCE=${FORCE:-}" >> "@LOG@"',
        'echo "env DEPLOY_REF=${DEPLOY_REF:-} DEPLOY_ROLLBACK=${DEPLOY_ROLLBACK:-} REDEPLOY_ATTACH=${REDEPLOY_ATTACH:-}" >> "@LOG@"',
    )

    def stubs() -> None:
        original()
        host.stub("git", 'exec /usr/bin/git -c safe.directory="*" "$@"\n')
        host.stub("bash", stub.replace("@LOG@", str(host.log)).replace("@APP@", str(app)).replace("@MODE@", mode))

    host.stubs = stubs  # type: ignore[method-assign]
    return host.run("rollback")


# --------------------------------------------------------------------------- #
# The agent
# --------------------------------------------------------------------------- #
def test_rollback_goes_to_the_newest_release_behind_the_checkout(repo_host: tuple[Host, Path]) -> None:
    host, origin = repo_host
    app = host.root / "opt/vpn-service"
    _git(app, "checkout", "-q", "--detach", "v1.1.0")
    rc, payload = _run_rollback(host)
    assert rc == 0, payload
    state = payload["update"]
    assert state["state"] == "succeeded" and state["kind"] == "rollback" and state["release"] == "v1.0.0"
    assert state["message"] == "rolled back to v1.0.0"
    assert state["from_commit"] == _git(origin, "rev-parse", "v1.1.0")
    assert state["to_commit"] == _git(origin, "rev-parse", "v1.0.0") == _git(app, "rev-parse", "HEAD")
    assert "env DEPLOY_REF=v1.0.0 DEPLOY_ROLLBACK=1 REDEPLOY_ATTACH=pipe" in host.calls()
    assert _deploys(host) == [f"bash {app}/scripts/redeploy.sh"], "redeploy.sh, the update's one engine"
    assert _update_state(host) == state


def test_between_releases_the_previous_one_is_the_newest_behind(repo_host: tuple[Host, Path]) -> None:
    """On an unreleased commit after v1.1.0 the way back is v1.1.0, not v1.0.0."""
    host, origin = repo_host
    app = host.root / "opt/vpn-service"
    (origin / "f").write_text("newer", encoding="utf-8")
    _git(origin, "commit", "-qam", "unreleased")
    _git(app, "fetch", "-q", "origin")
    _git(app, "checkout", "-q", "--detach", "origin/main")
    rc, payload = _run_rollback(host)
    assert rc == 0 and payload["update"]["release"] == "v1.1.0"


def test_no_release_behind_is_a_noop(repo_host: tuple[Host, Path]) -> None:
    host, _ = repo_host  # the checkout is AT v1.0.0, the oldest release
    rc, payload = _run_rollback(host)
    assert rc == 0 and payload["update"]["state"] == "noop" and payload["update"]["kind"] == "rollback"
    assert "nothing to roll back to" in payload["update"]["message"]
    assert _deploys(host) == []


def test_a_deploy_that_did_not_move_back_is_a_failure(repo_host: tuple[Host, Path]) -> None:
    """An older wrapper drops DEPLOY_ROLLBACK: deploy.sh says «ahead of … nothing to deploy»."""
    host, _ = repo_host
    _git(host.root / "opt/vpn-service", "checkout", "-q", "--detach", "v1.1.0")
    rc, _ = _run_rollback(host, "noop")
    assert rc == 4
    state = _update_state(host)
    assert state["state"] == "failed" and "did not move the checkout" in state["message"]


def test_a_failed_rollback_is_undone_by_deploy_sh(repo_host: tuple[Host, Path]) -> None:
    host, origin = repo_host
    app = host.root / "opt/vpn-service"
    _git(app, "checkout", "-q", "--detach", "v1.1.0")
    rc, payload = _run_rollback(host, "rollback")
    assert rc == 4 and "the rollback to v1.0.0 failed and rolled back" in payload["error"]
    assert _git(app, "rev-parse", "HEAD") == _git(origin, "rev-parse", "v1.1.0")


def test_the_rollback_needs_the_pairing(host: Host) -> None:
    rc, payload = host.run("rollback")
    assert rc == 3 and payload["ok"] is False


@pytest.mark.parametrize(("request_", "ok"), [("rollback", True), ("rollback v1.0.0", False), ("rollback;id", False)])
def test_the_bots_whitelist_knows_the_request(request_: str, ok: bool) -> None:
    assert (_REQUEST.fullmatch(request_) is not None) is ok


# --------------------------------------------------------------------------- #
# deploy.sh, DEPLOY_ROLLBACK=1
# --------------------------------------------------------------------------- #
@pytest.fixture
def relay(tmp_path: Path) -> Relay:
    return Relay(tmp_path)


def _at(relay: Relay, ref: str) -> None:
    relay.git(relay.live, "fetch", "-q", "--tags", "origin")
    relay.git(relay.live, "checkout", "-q", "--detach", ref)


def test_back_to_an_older_release_is_resolved_without_a_handover(relay: Relay) -> None:
    _at(relay, "origin/main")  # C, after v1.1.0
    proc = relay.run(RESOLVE + "relay_handover\necho NO-HANDOVER\n", DEPLOY_REF="v1.0.0", DEPLOY_ROLLBACK="1")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert f"TARGET={relay.a} KIND=tag NAME=v1.0.0" in proc.stdout
    assert "NO-HANDOVER" in proc.stdout and "HANDED-OVER-TO" not in proc.stdout
    assert "DEPLOY_ROLLBACK=1: going BACK" in proc.stderr
    assert relay.head() == relay.c, "Phase 1 moves nothing"


def test_at_the_release_there_is_nothing_to_roll_back(relay: Relay) -> None:
    _at(relay, "v1.0.0")
    proc = relay.run(RESOLVE + "echo NOT-REACHED\n", DEPLOY_REF="v1.0.0", DEPLOY_ROLLBACK="1")
    assert proc.returncode == 0 and "NOT-REACHED" not in proc.stdout
    assert "nothing to roll back" in proc.stdout and "[deploy:result noop]" in proc.stdout


def test_forward_or_sideways_is_refused(relay: Relay) -> None:
    proc = relay.run(RESOLVE, DEPLOY_REF="v1.1.0", DEPLOY_ROLLBACK="1")  # the checkout is at A, behind v1.1.0
    assert proc.returncode == 1 and "is not behind the checkout" in proc.stderr and "nothing was changed" in proc.stderr
    relay.side("v2.0.0")
    _at(relay, "v1.1.0")
    proc = relay.run(RESOLVE, DEPLOY_REF="v2.0.0", DEPLOY_ROLLBACK="1")
    assert proc.returncode == 1 and "is not behind the checkout" in proc.stderr


@pytest.mark.parametrize("ref", ["", "main", "v1.2.0-rc1"])
def test_the_way_back_is_to_a_release_only(relay: Relay, ref: str) -> None:
    _at(relay, "origin/main")
    knobs = {"DEPLOY_ROLLBACK": "1", **({"DEPLOY_REF": ref} if ref else {})}
    proc = relay.run(RESOLVE, **knobs)
    assert proc.returncode == 1 and "DEPLOY_REF must be a release tag" in proc.stderr


def test_the_relay_host_files_stay_as_they_are_when_going_back() -> None:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    phase1 = text[text.index("relay_phase1() {"):]
    phase1 = phase1[:phase1.index("\n}\n")]
    assert 'if [[ "$DEPLOY_ROLLBACK" == "1" ]]; then' in phase1
    guarded = phase1[phase1.index('if [[ "$DEPLOY_ROLLBACK" == "1" ]]; then'):]
    assert guarded.index("ssh_port_phase1") > guarded.index("else")
    phase2 = text[text.index("relay_phase2() {"):]
    phase2 = phase2[:phase2.index("\n}\n")]
    assert 'if [[ "$DEPLOY_ROLLBACK" != "1" ]]; then\n    ssh_port_phase2_pre\n    install_managed_host_files' in phase2
    assert '[[ "$DEPLOY_ROLLBACK" == "1" ]] || host_invariants_phase2 "$APP_DIR"' in phase2


def test_the_main_server_refuses_deploy_rollback() -> None:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    assert '[[ "$DEPLOY_ROLLBACK" != "1" ]] \\\n  || STOP="deploy_args" die "DEPLOY_ROLLBACK=1 applies to a relay only' in text


def test_a_helper_the_older_tree_lacks_stays_installed(tmp_path: Path) -> None:
    """scan_out_of_repo_helpers: a registry source missing from the checkout is `nosource`
    — never drift (install would fail) — and the install leaves the installed copy."""
    import subprocess

    app = tmp_path / "app"
    (app / "scripts").mkdir(parents=True)
    sbin = tmp_path / "sbin"
    sbin.mkdir()
    (sbin / "vpn-relay-agent").write_text("#!/bin/sh\n", encoding="utf-8")
    driver = (
        "set -euo pipefail\nexport DEPLOY_SELFTEST=1\n"
        f'source "{DEPLOY_SH}"\nNODE_ROLE=relay\n'
        f'OUT_OF_REPO_HELPERS=("scripts/vpn-relay-agent|{sbin}/vpn-relay-agent|absent-ok|relay|x")\n'
        f'scan_out_of_repo_helpers "{app}"\n'
    )
    out = subprocess.run(["bash", "-c", driver], capture_output=True, text=True, check=True).stdout
    assert out.strip() == f"vpn-relay-agent|{app}/scripts/vpn-relay-agent|{sbin}/vpn-relay-agent|nosource|absent-ok"


# --------------------------------------------------------------------------- #
# The bot
# --------------------------------------------------------------------------- #
def _card_data(version: str) -> list[str]:
    from test_admin_panel_structure import _relay  # the panel tests' relay with an agent

    relay = _relay(agent=True)
    assert relay.agent is not None
    relay = replace(relay, agent=replace(relay.agent, agent_version=version))
    markup = relay_card_keyboard(relay)
    return [b.callback_data or "" for row in markup.inline_keyboard for b in row]


@pytest.mark.parametrize(("version", "offered"), [("7", True), ("6", False)])
def test_the_card_offers_the_rollback_from_agent_7(version: str, offered: bool) -> None:
    assert any(d.endswith(":ag:rb") for d in _card_data(version)) is offered
