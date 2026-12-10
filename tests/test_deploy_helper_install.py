"""Guards + behavioural coverage for the deploy helper-install step and the
`scripts/redeploy.sh` wrapper.

Two kinds of checks live here:

1. Content guards on the shipped shell (`scripts/deploy.sh`, `scripts/redeploy.sh`)
   and the deploy docs, so the documented env knobs, the out-of-repo helper
   refresh, and the redeploy wrapper cannot be silently removed or reworded away.

2. Behavioural tests that drive the real bash functions
   `scan_out_of_repo_helpers` / `install_out_of_repo_helpers` through the
   `DEPLOY_SELFTEST=1` seam (which sources every definition and returns before a
   real deploy), with stubbed `systemctl`/`install`. These assert the actual
   drift-close logic: which helpers get reinstalled, when `warp-routes` is
   restarted, and that a restart failure routes through rollback while a skipped
   data-plane probe (exit 0) does not.
"""

import os
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
DEPLOY_SH = ROOT / "scripts" / "deploy.sh"
REDEPLOY_SH = ROOT / "scripts" / "redeploy.sh"

# Per-test wall-clock ceiling (pytest-timeout). Every test here drives bash through
# stubs and finishes in milliseconds, so anything near this limit is a hang, not
# slow work. Belt-and-braces on top of the real rule — these suites stub every host
# command they can reach — because deploy.sh runs this suite as a Phase 1 gate on
# the production host, where a wedged test blocks the deploy instead of failing it.
pytestmark = pytest.mark.timeout(60)


WARP_HELPERS = (
    "vpn-bot-warp-install",
    "vpn-bot-warp-iface",
    "vpn-bot-warp-routes",
    "vpn-bot-warp-status",
)

# The WARP selective-split layer: installed from scripts/ to /usr/local/sbin like the
# four above, but deliberately NEVER re-applied by the deploy (the on/off state is the
# operator's, carried by the root-owned marker file). Registration completeness for
# ALL scripts/ helpers is enforced by tests/test_deploy_helper_registry_guard.py.
SPLIT_HELPERS = (
    "vpn-bot-warp-split",
    "vpn-bot-warp-split-state",
    "vpn-bot-warp-split-apply",
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# Content guards: deploy.sh env-knob documentation (Task 3a)
# --------------------------------------------------------------------------- #
def test_deploy_sh_documents_every_behaviour_env_knob() -> None:
    text = _read(DEPLOY_SH)
    # The header carries a dedicated ENVIRONMENT KNOBS block documenting each one.
    assert "ENVIRONMENT KNOBS" in text
    for knob in ("PHASE1_ONLY", "FORCE", "ALLOW_MODEL_SWITCH", "ALLOW_UNIT_DRIFT",
                 "ALLOW_SCHEMA_DOWNGRADE", "DEPLOY_SELFTEST"):
        assert knob in text, f"env knob {knob} must be documented in the header"


def test_allow_unit_drift_doc_flags_it_as_a_real_gate_bypass() -> None:
    """ALLOW_UNIT_DRIFT must be documented as bypassing the real drift gate, to be
    applied only consciously when the drift is known and safe (Task 3a)."""
    text = _read(DEPLOY_SH)
    # Locate the ALLOW_UNIT_DRIFT knob paragraph in the header block.
    idx = text.index("ALLOW_UNIT_DRIFT=1")
    window = text[idx : idx + 900].lower()
    assert "gate" in window and ("bypass" in window or "bypasses" in window)
    assert "known" in window and "safe" in window


def test_allow_schema_downgrade_doc_flags_it_as_a_real_gate_bypass() -> None:
    """ALLOW_SCHEMA_DOWNGRADE must be documented in the same 'real gate-bypass'
    style as ALLOW_UNIT_DRIFT: it lets a newer-than-target (downgrade) schema past
    the rollback, only for a conscious rollback to a forward-compatible release."""
    text = _read(DEPLOY_SH)
    idx = text.index("ALLOW_SCHEMA_DOWNGRADE=1")
    window = text[idx : idx + 900].lower()
    assert "gate" in window and ("bypass" in window or "bypasses" in window)
    assert "downgrade" in window


# --------------------------------------------------------------------------- #
# Content guards: deploy.sh out-of-repo helper refresh (Task 1)
# --------------------------------------------------------------------------- #
def test_deploy_sh_defines_and_calls_helper_install_step() -> None:
    text = _read(DEPLOY_SH)
    # The function exists and is actually invoked in Phase 2.
    assert "install_out_of_repo_helpers()" in text
    assert "\ninstall_out_of_repo_helpers\n" in text, "Phase 2 must call the helper-install step"
    # The exact install command the task requires.
    assert "install -o root -g root -m 0755" in text
    # daemon-reload + restart warp-routes on a changed routes helper.
    assert "systemctl daemon-reload" in text
    assert 'systemctl restart "$WARP_ROUTES_UNIT"' in text


def test_deploy_sh_lists_all_four_warp_helpers() -> None:
    text = _read(DEPLOY_SH)
    for helper in WARP_HELPERS:
        assert f"/usr/local/sbin/{helper}" in text, f"{helper} must be in OUT_OF_REPO_HELPERS"


def test_deploy_sh_manages_hy2_warp_mark_helper() -> None:
    """The Hysteria2 fwmark helper is now a tracked, self-installed out-of-repo
    helper (PR-A) — its OUT_OF_REPO_HELPERS entry must be present so deploy closes
    its drift from the checkout like the WARP helpers."""
    text = _read(DEPLOY_SH)
    assert (
        "scripts/vpnbot-hy2-warp-mark|/usr/local/sbin/vpnbot-hy2-warp-mark" in text
    ), "vpnbot-hy2-warp-mark must be in OUT_OF_REPO_HELPERS"


def test_deploy_sh_manages_the_warp_split_layer_and_failsafe() -> None:
    """PR #274 changed scripts/vpn-bot-warp-split, the deploy reported "no drift to
    close", and /usr/local/sbin/vpn-bot-warp-split stayed stale — these helpers were
    simply absent from OUT_OF_REPO_HELPERS (2026-08-01). warp-failsafe is installed
    from scripts/ by the same setup script and was missing for the same reason."""
    text = _read(DEPLOY_SH)
    for helper in (*SPLIT_HELPERS, "warp-failsafe"):
        assert f"scripts/{helper}|/usr/local/sbin/{helper}|absent-ok" in text, (
            f"{helper} is installed to /usr/local/sbin and must be in OUT_OF_REPO_HELPERS"
        )


def test_deploy_sh_never_reapplies_the_split_layer_or_the_failsafe() -> None:
    """Registering the split helpers must not pull a restart along "for symmetry"
    with warp-routes / vpnbot-hy2-warp-mark. The split ON/OFF state lives in the
    root-owned marker /etc/vpn-bot/warp-split.disabled and the saved list — operator
    state, not git state — so the deploy refreshes the files and touches nothing
    else. warp-failsafe is a boot watchdog that sleeps ~75s before acting, so
    re-running it mid-deploy would both stall the deploy and risk reverting live
    WARP routing. The rationale comment must survive so this is not "completed"."""
    text = _read(DEPLOY_SH)
    assert "systemctl restart vpn-bot-warp-split" not in text
    assert "systemctl restart warp-failsafe" not in text
    # No unit variable is defined or expanded for either (the naming comment that
    # explains their deliberate absence mentions the names, so match the code forms).
    for var in ("SPLIT_UNIT", "FAILSAFE_UNIT"):
        assert f"{var}=" not in text and f"${var}" not in text and f"${{{var}}}" not in text
    lowered = text.lower()
    assert "explicit exception" in lowered
    assert "warp-split.disabled" in lowered
    assert "symmetry" in lowered and "operator" in lowered


def test_deploy_sh_reapplies_hy2_mark_on_was_active_not_on_file_change() -> None:
    """The fwmark oneshot must be re-applied whenever it was active pre-deploy —
    NOT only when the helper file changed — so a HYSTERIA2_PORT flip (PR-B), which
    leaves the helper text byte-identical, still re-derives the --sport exemption.
    The rationale comment must pin that intent so it is not "simplified" into a
    file-change gate."""
    text = _read(DEPLOY_SH)
    assert 'HY2_MARK_UNIT="vpnbot-hy2-warp-mark.service"' in text
    assert 'systemctl restart "$HY2_MARK_UNIT"' in text
    # The was-active guard reads pre-state, mirroring warp-routes' operator-intent policy.
    assert 'U_PRE_ACTIVE[$HY2_MARK_UNIT]' in text
    lowered = text.lower()
    assert "not gated on a file change" in lowered or "not gated on a file-change" in lowered
    assert "hysteria2_port" in lowered and "exemption" in lowered


def test_deploy_sh_helper_step_runs_after_tree_advance_and_before_unit_install() -> None:
    """The refresh must happen after the tree advance (`pin_tree_to_main "$DEPLOY_SHA"`,
    i.e. `git checkout -f -B main <origin/main as fetched>` — fresh source) and before
    the unit install (so units execute the current helper)."""
    # The main Phase 2 runs after the DEPLOY_SELFTEST seam; the relay role's own
    # reset/install sequence lives in relay_phase2() above it and is pinned in
    # tests/test_relay_deploy.py, so search the main path only.
    full = _read(DEPLOY_SH)
    text = full[full.index('if [[ "${DEPLOY_SELFTEST:-0}" == "1" ]]') :]
    tree_advance = text.index('\npin_tree_to_main "$DEPLOY_SHA"\n')
    helper_call = text.index("\ninstall_out_of_repo_helpers\n")
    unit_install = text.index('install -m0644 "deploy/vpn-bot.service"')
    assert tree_advance < helper_call < unit_install


def test_deploy_sh_helper_restart_tolerates_skipped_dataplane_probe() -> None:
    """A skipped data-plane self-check (idle client, #242) exits 0 and must not
    fail the deploy; only a real routing failure does. The code comments must pin
    that intent so it is not "cleaned up" into a hard fail on skip."""
    text = _read(DEPLOY_SH).lower()
    assert "skip" in text and "self-check" in text
    # The restart handler explicitly frames a non-zero exit as a REAL failure.
    assert "real routing failure" in text


def test_deploy_sh_phase1_reports_helper_drift_without_a_gate() -> None:
    text = _read(DEPLOY_SH)
    # Phase 1 scans helper drift read-only against the origin/main worktree ($WT).
    assert 'scan_out_of_repo_helpers "$WT"' in text
    # The report has a dedicated helper-drift section.
    assert "Out-of-repo helper drift" in text


# --------------------------------------------------------------------------- #
# Content guards: redeploy.sh wrapper (Task 2)
# --------------------------------------------------------------------------- #
def test_redeploy_sh_exists_and_is_executable() -> None:
    assert REDEPLOY_SH.exists()
    assert os.access(REDEPLOY_SH, os.X_OK)


def test_redeploy_sh_structure() -> None:
    text = _read(REDEPLOY_SH)
    assert "set -euo pipefail" in text
    # root guard
    assert 'EUID' in text and 'run as root' in text
    # operates from the checkout
    assert "cd \"$APP_DIR\"" in text
    # fetch origin/main only
    assert "git fetch origin main" in text
    # shows host HEAD vs origin/main
    assert "rev-parse --short HEAD" in text and "rev-parse --short origin/main" in text
    # takes deploy.sh from tip-of-main, not the working tree
    assert "write_deploy_sh origin/main" in text and 'git show "${rev}:scripts/deploy.sh"' in text
    # clears stale failed state, then launches detached under systemd
    assert "systemctl reset-failed" in text
    assert "systemd-run --unit=\"$DEPLOY_UNIT\"" in text
    assert "--collect --pty" in text
    assert "| tee" in text


def test_redeploy_sh_maps_check_and_force_to_deploy_env() -> None:
    text = _read(REDEPLOY_SH)
    # CHECK=1 -> PHASE1_ONLY=1; FORCE passed through.
    assert 'PHASE1_ONLY=1' in text
    assert '[[ "$CHECK" == "1" ]] && deploy_env+=("PHASE1_ONLY=1")' in text
    assert '[[ "$FORCE" == "1" ]] && deploy_env+=("FORCE=1")' in text


def test_redeploy_sh_does_not_install_helpers_itself() -> None:
    """The wrapper must delegate the helper refresh to deploy.sh, not duplicate it.
    (It may *mention* install_out_of_repo_helpers in a comment, but must never run
    an install command or invoke the function itself.)"""
    text = _read(REDEPLOY_SH)
    assert "install -o root -g root" not in text
    assert "install -m0" not in text
    # No line invokes the function as a command (a comment reference is fine).
    assert "\ninstall_out_of_repo_helpers" not in text


def test_redeploy_sh_parses() -> None:
    subprocess.run(["bash", "-n", str(REDEPLOY_SH)], check=True)


# --------------------------------------------------------------------------- #
# Content guards: docs (Task 3b / 3c)
# --------------------------------------------------------------------------- #
def test_operations_runbook_documents_rollback_data_window() -> None:
    text = _read(ROOT / "docs" / "operations.md")
    # The specific rule: rollback discards writes made in the ~60s health-poll
    # window, so mutating deploys go in a low-traffic window.
    assert "health-poll" in text or "health poll" in text
    assert "HEALTH_TIMEOUT" in text and "60" in text
    assert "low-traffic" in text
    assert "vanish" in text.lower() or "lost" in text.lower()


def test_docs_reference_redeploy_wrapper() -> None:
    readme = _read(ROOT / "README.md")
    ops = _read(ROOT / "docs" / "operations.md")
    assert "scripts/redeploy.sh" in readme
    assert "sudo CHECK=1 bash scripts/redeploy.sh" in readme
    assert "scripts/redeploy.sh" in ops


# --------------------------------------------------------------------------- #
# Behavioural tests: drive the real bash functions via the DEPLOY_SELFTEST seam
# --------------------------------------------------------------------------- #
def _make_stub(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(0o755)


def _driver(tmp_path: Path, *, installed: dict[str, str], sources: dict[str, str],
            mode: str, warp_pre: str = "active", fail_restart: bool = False,
            stub_rollback: bool = False, hy2_pre: str | None = None,
            helpers: tuple[str, ...] = WARP_HELPERS) -> subprocess.CompletedProcess[str]:
    """Source deploy.sh (selftest seam) and call one helper function under stubs.

    installed: helper basename -> file contents to place in the fake /usr/local/sbin
               (omit a name to leave it absent).
    sources:   helper basename -> file contents for the fake checkout scripts/ dir.
    mode:      'scan' or 'install'.
    helpers:   basenames to write into the test's OUT_OF_REPO_HELPERS override.
    """
    stub_dir = tmp_path / "stub"
    app_dir = tmp_path / "repo"
    sbin = tmp_path / "sbin"
    for d in (stub_dir, app_dir / "scripts", sbin):
        d.mkdir(parents=True, exist_ok=True)

    for name, content in sources.items():
        (app_dir / "scripts" / name).write_text(content, encoding="utf-8")
    for name, content in installed.items():
        (sbin / name).write_text(content, encoding="utf-8")

    sc_log = tmp_path / "systemctl.log"
    _make_stub(stub_dir / "systemctl", (
        f'echo "systemctl $*" >> "{sc_log}"\n'
        'if [[ "${SYSTEMCTL_FAIL_RESTART:-0}" == "1" && "$1" == "restart" ]]; then exit 1; fi\n'
        'exit 0\n'
    ))
    # Minimal `install` stub: ignore -o/-g/-m, copy the last two args (src dst).
    _make_stub(stub_dir / "install", (
        'args=()\n'
        'while [[ $# -gt 0 ]]; do case "$1" in\n'
        '  -o|-g|-m) shift 2 ;;\n'
        '  -d) shift ;;\n'
        '  *) args+=("$1"); shift ;;\n'
        'esac; done\n'
        'cp "${args[0]}" "${args[1]}"\n'
    ))

    helper_lines = "\n".join(
        f'  "scripts/{name}|{sbin}/{name}"' for name in helpers
    )
    rollback_override = (
        'rollback() { echo "ROLLBACK_CALLED"; exit 42; }\n' if stub_rollback else ""
    )
    # HY2_MARK_UNIT is defined by sourcing deploy.sh; only its pre-state varies per
    # test. Leaving hy2_pre=None keeps U_PRE_ACTIVE[$HY2_MARK_UNIT] unset (defaults
    # to "not active" -> no re-apply), so existing WARP tests are unaffected.
    hy2_pre_line = (
        f'U_PRE_ACTIVE["$HY2_MARK_UNIT"]="{hy2_pre}"\n' if hy2_pre is not None else ""
    )
    driver = tmp_path / "driver.sh"
    driver.write_text(
        "set -uo pipefail\n"
        "export DEPLOY_SELFTEST=1\n"
        f'export PATH="{stub_dir}:$PATH"\n'
        f'source "{DEPLOY_SH}"\n'
        # Neutralise the EXIT trap's venv/worktree logic for the test environment.
        'VENV=/nonexistent; VENV_PREV=/nonexistent; WT=""; STAGE=""\n'
        f'APP_DIR="{app_dir}"\n'
        f"OUT_OF_REPO_HELPERS=(\n{helper_lines}\n)\n"
        f'WARP_ROUTES_HELPER="{sbin}/vpn-bot-warp-routes"\n'
        'WARP_ROUTES_UNIT="warp-routes.service"\n'
        f'U_PRE_ACTIVE["warp-routes.service"]="{warp_pre}"\n'
        f"{hy2_pre_line}"
        f"{rollback_override}"
        f'if [[ "{mode}" == "scan" ]]; then scan_out_of_repo_helpers "$APP_DIR"; '
        f'else install_out_of_repo_helpers; fi\n',
        encoding="utf-8",
    )

    env = dict(os.environ)
    env["SYSTEMCTL_FAIL_RESTART"] = "1" if fail_restart else "0"
    proc = subprocess.run(
        ["bash", str(driver)], cwd=str(tmp_path), env=env,
        capture_output=True, text=True,
    )
    # Fold stderr (where `warn`/`die` write) and the recorded systemctl calls into
    # the searchable stdout so assertions can see log AND warn lines uniformly.
    proc.stdout += (
        "\n---STDERR---\n" + proc.stderr
        + "\n---SYSTEMCTL---\n" + (sc_log.read_text() if sc_log.exists() else "")
    )
    # Stash resolved paths for assertions.
    proc.args = {"sbin": sbin, "app_dir": app_dir}
    return proc


def test_scan_classifies_absent_synced_and_drift(tmp_path: Path) -> None:
    proc = _driver(
        tmp_path,
        sources={n: "SRC\n" for n in WARP_HELPERS},
        installed={
            "vpn-bot-warp-routes": "OLD\n",     # drift
            "vpn-bot-warp-status": "SRC\n",     # synced
            # install + iface absent
        },
        mode="scan",
    )
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "vpn-bot-warp-routes|" in out and "|drift" in out
    assert "vpn-bot-warp-status|" in out and "|synced" in out
    assert "vpn-bot-warp-install|" in out and "|absent" in out
    assert "vpn-bot-warp-iface|" in out and "|absent" in out


def test_install_reinstalls_drifted_routes_and_restarts_when_active(tmp_path: Path) -> None:
    proc = _driver(
        tmp_path,
        sources={n: "NEW\n" for n in WARP_HELPERS},
        installed={
            "vpn-bot-warp-routes": "OLD\n",   # drift -> reinstall + restart
            "vpn-bot-warp-status": "NEW\n",   # synced
        },
        mode="install",
        warp_pre="active",
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    sbin = proc.args["sbin"]
    # The drifted routes helper now matches the fresh source.
    assert (sbin / "vpn-bot-warp-routes").read_text() == "NEW\n"
    # A changed routes helper on an active unit triggers reload + restart.
    assert "systemctl daemon-reload" in proc.stdout
    assert "systemctl restart warp-routes.service" in proc.stdout
    # Absent helpers were left absent (WARP partly deployed here).
    assert not (sbin / "vpn-bot-warp-install").exists()
    assert "drift closed" in proc.stdout


def test_install_does_not_restart_when_only_a_nonroutes_helper_drifts(tmp_path: Path) -> None:
    proc = _driver(
        tmp_path,
        sources={n: "NEW\n" for n in WARP_HELPERS},
        installed={
            "vpn-bot-warp-routes": "NEW\n",    # synced -> no restart
            "vpn-bot-warp-status": "OLD\n",    # drift, but not the routes helper
        },
        mode="install",
        warp_pre="active",
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    sbin = proc.args["sbin"]
    assert (sbin / "vpn-bot-warp-status").read_text() == "NEW\n"
    assert "systemctl restart warp-routes.service" not in proc.stdout


def test_install_reinstalls_routes_but_skips_restart_when_inactive(tmp_path: Path) -> None:
    """A drifted routes helper is still refreshed, but warp-routes is NOT restarted
    when it was not active pre-deploy (respect operator intent)."""
    proc = _driver(
        tmp_path,
        sources={n: "NEW\n" for n in WARP_HELPERS},
        installed={"vpn-bot-warp-routes": "OLD\n"},
        mode="install",
        warp_pre="inactive",
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    sbin = proc.args["sbin"]
    assert (sbin / "vpn-bot-warp-routes").read_text() == "NEW\n"  # still refreshed
    assert "systemctl restart warp-routes.service" not in proc.stdout
    assert "not restarted" in proc.stdout.lower()


def test_install_routes_a_real_restart_failure_through_rollback(tmp_path: Path) -> None:
    """A non-zero warp-routes restart (a REAL routing failure, not a skip) must
    route through rollback — proving the deploy is not left half-applied."""
    proc = _driver(
        tmp_path,
        sources={n: "NEW\n" for n in WARP_HELPERS},
        installed={"vpn-bot-warp-routes": "OLD\n"},
        mode="install",
        warp_pre="active",
        fail_restart=True,
        stub_rollback=True,
    )
    assert proc.returncode == 42, proc.stdout + proc.stderr
    assert "ROLLBACK_CALLED" in proc.stdout


def test_install_is_noop_when_everything_is_in_sync(tmp_path: Path) -> None:
    proc = _driver(
        tmp_path,
        sources={n: "SAME\n" for n in WARP_HELPERS},
        installed={n: "SAME\n" for n in WARP_HELPERS},
        mode="install",
        warp_pre="active",
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "systemctl restart warp-routes.service" not in proc.stdout
    assert "no drift to close" in proc.stdout


# --------------------------------------------------------------------------- #
# Behavioural: hy2-mark fwmark oneshot re-apply (PR-A) — driven via the same seam
# --------------------------------------------------------------------------- #
def test_install_reapplies_hy2_mark_when_active_even_without_file_change(tmp_path: Path) -> None:
    """Everything in sync (no helper file changed), but the fwmark oneshot was
    active pre-deploy: it must STILL be restarted so the --sport exemption is
    re-derived from the current HYSTERIA2_PORT. This is the PR-B safety net proven
    on the PR-A no-op path."""
    proc = _driver(
        tmp_path,
        sources={n: "SAME\n" for n in WARP_HELPERS},
        installed={n: "SAME\n" for n in WARP_HELPERS},
        mode="install",
        warp_pre="active",
        hy2_pre="active",
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    # No helper drifted, so warp-routes is NOT restarted...
    assert "systemctl restart warp-routes.service" not in proc.stdout
    # ...but the fwmark oneshot IS re-applied purely on its was-active pre-state.
    assert "systemctl restart vpnbot-hy2-warp-mark.service" in proc.stdout
    assert "no drift to close" in proc.stdout


def test_install_skips_hy2_mark_reapply_when_inactive(tmp_path: Path) -> None:
    """When the fwmark oneshot was NOT active pre-deploy, it must not be
    re-activated (respect operator intent, mirroring warp-routes)."""
    proc = _driver(
        tmp_path,
        sources={n: "SAME\n" for n in WARP_HELPERS},
        installed={n: "SAME\n" for n in WARP_HELPERS},
        mode="install",
        warp_pre="inactive",
        hy2_pre="inactive",
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "systemctl restart vpnbot-hy2-warp-mark.service" not in proc.stdout
    assert "not re-applied" in proc.stdout.lower()


def test_install_hy2_mark_reapply_failure_routes_through_rollback(tmp_path: Path) -> None:
    """A non-zero fwmark re-apply must route through rollback — a stale --sport
    exemption for the current HYSTERIA2_PORT is a real routing fault, not tolerated
    like an idle-client skip."""
    proc = _driver(
        tmp_path,
        sources={n: "SAME\n" for n in WARP_HELPERS},
        installed={n: "SAME\n" for n in WARP_HELPERS},
        mode="install",
        warp_pre="inactive",   # isolate: only the hy2 restart runs (and fails)
        hy2_pre="active",
        fail_restart=True,
        stub_rollback=True,
    )
    assert proc.returncode == 42, proc.stdout + proc.stderr
    assert "ROLLBACK_CALLED" in proc.stdout


# --------------------------------------------------------------------------- #
# Behavioural: the WARP split layer — refreshed on disk, never re-applied
# --------------------------------------------------------------------------- #
def test_install_refreshes_a_drifted_split_helper(tmp_path: Path) -> None:
    """THE 2026-08-01 regression, end to end: a split helper whose installed copy
    lags the checkout must actually be reinstalled, and the run must NOT report
    "no drift to close" (which is exactly what the blind gate printed)."""
    proc = _driver(
        tmp_path,
        sources={n: "NEW\n" for n in SPLIT_HELPERS},
        installed={
            "vpn-bot-warp-split": "OLD\n",          # drift -> reinstall
            "vpn-bot-warp-split-state": "NEW\n",    # synced
            # -split-apply absent: the split layer is not deployed everywhere
        },
        mode="install",
        warp_pre="active",
        helpers=SPLIT_HELPERS,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    sbin = proc.args["sbin"]
    assert (sbin / "vpn-bot-warp-split").read_text() == "NEW\n"
    assert not (sbin / "vpn-bot-warp-split-apply").exists()  # absent-ok stays absent
    assert "drift closed" in proc.stdout
    assert "no drift to close" not in proc.stdout


def test_install_does_not_restart_anything_for_a_drifted_split_helper(tmp_path: Path) -> None:
    """The split ON/OFF state belongs to the operator (root-owned marker file), so a
    refreshed helper must NOT be re-applied: no vpn-bot-warp-split restart, and no
    warp-routes restart either (the drifted file is not the routes helper)."""
    proc = _driver(
        tmp_path,
        sources={n: "NEW\n" for n in SPLIT_HELPERS},
        installed={n: "OLD\n" for n in SPLIT_HELPERS},
        mode="install",
        warp_pre="active",
        hy2_pre="inactive",
        helpers=SPLIT_HELPERS,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "systemctl restart vpn-bot-warp-split.service" not in proc.stdout
    assert "systemctl restart warp-routes.service" not in proc.stdout
    # Every split helper was still refreshed on disk.
    sbin = proc.args["sbin"]
    for name in SPLIT_HELPERS:
        assert (sbin / name).read_text() == "NEW\n"


# --------------------------------------------------------------------------- #
# Behavioural: networkd_foreign_rules_ok (informational Phase 1 guard)
# --------------------------------------------------------------------------- #
def _run_networkd_check(tmp_path: Path, *, dropin_present: bool, analyze_value: str) -> subprocess.CompletedProcess[str]:
    """Source deploy.sh (selftest seam) and call networkd_foreign_rules_ok under a
    stubbed `systemd-analyze` that prints a merged networkd.conf carrying the given
    ManageForeignRoutingPolicyRules value."""
    stub_dir = tmp_path / "stub"
    stub_dir.mkdir()
    _make_stub(stub_dir / "systemd-analyze", (
        'if [[ "$1" == "cat-config" ]]; then\n'
        '  printf "[Network]\\nManageForeignRoutingPolicyRules=%s\\n" '
        f'"{analyze_value}"\n'
        'fi\n'
        'exit 0\n'
    ))
    dst = tmp_path / "10-keep-foreign-rules.conf"
    if dropin_present:
        dst.write_text("[Network]\nManageForeignRoutingPolicyRules=no\n", encoding="utf-8")
    driver = tmp_path / "driver.sh"
    driver.write_text(
        "set -uo pipefail\n"
        "export DEPLOY_SELFTEST=1\n"
        f'export PATH="{stub_dir}:$PATH"\n'
        f'source "{DEPLOY_SH}"\n'
        'VENV=/nonexistent; VENV_PREV=/nonexistent; WT=""; STAGE=""\n'
        f'NETWORKD_DROPIN_DST="{dst}"\n'
        # Sourcing deploy.sh re-enables `set -e`, so capture rc in a set -e-safe form.
        'networkd_foreign_rules_ok && rc=0 || rc=$?; echo "RC=$rc"\n',
        encoding="utf-8",
    )
    return subprocess.run(["bash", str(driver)], cwd=str(tmp_path), capture_output=True, text=True)


def test_networkd_check_ok_when_present_and_active(tmp_path: Path) -> None:
    proc = _run_networkd_check(tmp_path, dropin_present=True, analyze_value="no")
    assert "RC=0" in proc.stdout
    assert "present and ACTIVE" in proc.stdout


def test_networkd_check_flags_active_yes_as_not_ok(tmp_path: Path) -> None:
    """The drop-in file exists but the effective config still says =yes (shadowed /
    mis-ordered): the merged `systemd-analyze cat-config` view catches it."""
    proc = _run_networkd_check(tmp_path, dropin_present=True, analyze_value="yes")
    assert "RC=1" in proc.stdout


def test_networkd_check_flags_absent_dropin(tmp_path: Path) -> None:
    proc = _run_networkd_check(tmp_path, dropin_present=False, analyze_value="yes")
    assert "RC=1" in proc.stdout
    assert "absent" in proc.stdout


# --------------------------------------------------------------------------- #
# Test-venv freshness stamp (constraints_stamp)
#
# The stamp decides whether Phase 1 reuses the cached test venv or wipes and
# rebuilds it. It is computed over the constraints files in $WT — a detached
# worktree living under a FRESH `mktemp -d` on every run — so it must depend on
# the file CONTENT and on nothing else. It once hashed the output of
# `sha256sum FILE1 FILE2`, which embeds those per-run paths in the digest input:
# the stamp changed on every deploy, never matched the recorded one, and the venv
# was rebuilt from scratch each time (the "reusing test venv" branch was dead
# code). These tests pin the path-independence directly.
# --------------------------------------------------------------------------- #
def _make_worktree(where: Path, *, prod: str = "prod-pins\n", dev: str = "dev-pins\n") -> Path:
    """Materialise a fake $WT carrying both constraints files."""
    where.mkdir(parents=True, exist_ok=True)
    (where / "constraints-hashed.txt").write_text(prod, encoding="utf-8")
    (where / "constraints-dev-hashed.txt").write_text(dev, encoding="utf-8")
    return where


def _run_constraints_stamp(tmp_path: Path, wt: Path) -> subprocess.CompletedProcess[str]:
    """Source deploy.sh (selftest seam) and call constraints_stamp for `wt`."""
    driver = tmp_path / "stamp-driver.sh"
    driver.write_text(
        "set -uo pipefail\n"
        "export DEPLOY_SELFTEST=1\n"
        f'source "{DEPLOY_SH}"\n'
        # Neutralise the EXIT trap's venv/worktree logic for the test environment.
        'VENV=/nonexistent; VENV_PREV=/nonexistent; WT=""; STAGE=""\n'
        # Sourcing deploy.sh re-enables `set -e`, so capture rc in a set -e-safe form.
        f'if out="$(constraints_stamp "{wt}")"; then printf "STAMP=%s\\n" "$out"; '
        'else printf "RC=%s\\n" "$?"; fi\n',
        encoding="utf-8",
    )
    return subprocess.run(["bash", str(driver)], cwd=str(tmp_path), capture_output=True, text=True)


def _stamp_of(tmp_path: Path, wt: Path) -> str:
    proc = _run_constraints_stamp(tmp_path, wt)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    stamps = [ln[len("STAMP="):] for ln in proc.stdout.splitlines() if ln.startswith("STAMP=")]
    assert len(stamps) == 1, proc.stdout + proc.stderr
    assert stamps[0], "constraints_stamp printed an empty stamp"
    return stamps[0]


def test_constraints_stamp_is_identical_across_different_directories(tmp_path: Path) -> None:
    """THE regression: two worktrees at different paths with byte-identical
    constraints must stamp the same, or every deploy rebuilds the test venv."""
    first = _make_worktree(tmp_path / "wt-one")
    second = _make_worktree(tmp_path / "some" / "deeper" / "wt-two")
    assert _stamp_of(tmp_path, first) == _stamp_of(tmp_path, second)


def test_constraints_stamp_changes_when_prod_constraints_change(tmp_path: Path) -> None:
    base = _make_worktree(tmp_path / "wt")
    before = _stamp_of(tmp_path, base)
    (base / "constraints-hashed.txt").write_text("prod-pins-bumped\n", encoding="utf-8")
    assert _stamp_of(tmp_path, base) != before


def test_constraints_stamp_changes_when_dev_constraints_change(tmp_path: Path) -> None:
    base = _make_worktree(tmp_path / "wt")
    before = _stamp_of(tmp_path, base)
    (base / "constraints-dev-hashed.txt").write_text("dev-pins-bumped\n", encoding="utf-8")
    assert _stamp_of(tmp_path, base) != before


def test_constraints_stamp_does_not_confuse_a_swap_of_the_two_files(tmp_path: Path) -> None:
    """Concatenation order is part of the digest: swapping the two files' contents
    is a different dependency set and must not stamp the same."""
    straight = _make_worktree(tmp_path / "wt-straight", prod="A\n", dev="B\n")
    swapped = _make_worktree(tmp_path / "wt-swapped", prod="B\n", dev="A\n")
    assert _stamp_of(tmp_path, straight) != _stamp_of(tmp_path, swapped)


@pytest.mark.parametrize("missing", ["constraints-hashed.txt", "constraints-dev-hashed.txt"])
def test_constraints_stamp_fails_loudly_on_a_missing_constraints_file(
    tmp_path: Path, missing: str
) -> None:
    """A missing file would otherwise contribute nothing to `cat` and still yield a
    well-formed stamp — one that silently ignores half the pins."""
    wt = _make_worktree(tmp_path / "wt")
    (wt / missing).unlink()
    proc = _run_constraints_stamp(tmp_path, wt)
    assert "STAMP=" not in proc.stdout, proc.stdout
    assert "RC=" in proc.stdout and "RC=0" not in proc.stdout, proc.stdout
    assert missing in proc.stderr and "not readable" in proc.stderr, proc.stderr


def test_deploy_sh_stamps_constraints_by_content_not_by_sha256sum_output() -> None:
    """Content guard: the call site must go through constraints_stamp, the
    path-embedding `sha256sum FILE1 FILE2 | sha256sum` form must stay gone, and the
    rationale comment must survive so this is not "fixed" back."""
    text = _read(DEPLOY_SH)
    assert "constraints_stamp() {" in text
    assert 'want_stamp="$(constraints_stamp "$WT")"' in text
    assert 'sha256sum "$WT/constraints-hashed.txt"' not in text, (
        "hashing `sha256sum FILE...` output re-introduces the per-run worktree path "
        "into the stamp — the test venv would be rebuilt on every deploy"
    )
    window = text[text.index("# Test-venv freshness stamp"):][:2000].lower()
    assert "content" in window and "path" in window
    assert "mktemp" in window and "worktree" in window
    assert "dead code" in window


# --------------------------------------------------------------------------- #
# Prod dependencies: hash-checked like install.sh and the test venv (audit Z08-009)
# --------------------------------------------------------------------------- #
def _run_install_prod_deps(tmp_path: Path, *, hashed: bool) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    tree = tmp_path / "tree"
    venv_bin = tmp_path / "venv" / "bin"
    tree.mkdir()
    venv_bin.mkdir(parents=True)
    argv_log = tmp_path / "pip.argv"
    pip = venv_bin / "pip"
    pip.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "{argv_log}"\n', encoding="utf-8")
    pip.chmod(0o755)
    (tree / "requirements.txt").write_text("aiogram==1\n", encoding="utf-8")
    (tree / "constraints.txt").write_text("aiogram==1\n", encoding="utf-8")
    if hashed:
        (tree / "constraints-hashed.txt").write_text("aiogram==1 --hash=sha256:00\n", encoding="utf-8")
    driver = tmp_path / "driver.sh"
    driver.write_text(
        "set -uo pipefail\nexport DEPLOY_SELFTEST=1\n"
        f'source "{DEPLOY_SH}"\nVENV="{tmp_path / "venv"}"\ninstall_prod_deps\n',
        encoding="utf-8",
    )
    proc = subprocess.run(["bash", str(driver)], cwd=str(tree), capture_output=True, text=True, timeout=60)
    calls = argv_log.read_text(encoding="utf-8").splitlines() if argv_log.exists() else []
    return proc, calls


def test_prod_dependencies_are_installed_hash_checked(tmp_path: Path) -> None:
    proc, calls = _run_install_prod_deps(tmp_path, hashed=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert calls == ["install --require-hashes -r constraints-hashed.txt"]
    assert "WARN" not in proc.stderr


def test_a_tree_without_hashed_constraints_falls_back_with_a_warning(tmp_path: Path) -> None:
    """An old version-rollback target has no constraints-hashed.txt: the install still
    runs (pinned versions), and the run says it was not hash-checked."""
    proc, calls = _run_install_prod_deps(tmp_path, hashed=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert calls == ["install -r requirements.txt -c constraints.txt"]
    assert "WITHOUT hash checks" in proc.stderr


def test_both_prod_installs_go_through_install_prod_deps() -> None:
    code = "\n".join(ln for ln in _read(DEPLOY_SH).splitlines() if not ln.lstrip().startswith("#"))
    assert code.count("\ninstall_prod_deps\n") + code.count("\n  install_prod_deps\n") == 2
    assert code.count('"${VENV}/bin/pip" install -r requirements.txt -c constraints.txt') == 1, "the fallback only"
