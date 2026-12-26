"""Repo units, drop-ins and generated files as MANAGED_HOST_FILES entries (PR-2).

Driven through the DEPLOY_SELFTEST seam with the fake host of
tests/test_deploy_host_state.py (Lab: stubs for systemctl, install, sysctl, ...):
  * a changed unit is shown in Phase 1 ("would install/update"), installed atomically,
    and restarted when it was active — and the rollback brings the old file back and
    restarts the unit again (the mandatory scenario of the PR);
  * an inactive unit is never started; a template is never restarted;
  * enable=new starts a first install, and a start that fails is disabled again
    without failing the deploy;
  * render=service-env cuts the file from .env and Phase 1 names keys, never values;
  * the report-only unit drift gate skips registry sources.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from test_deploy_host_state import BOTH, PHASE1, PHASE2, Lab
from test_deploy_uninstall_markers import _run as run_deploy_functions

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_SH = ROOT / "scripts" / "deploy.sh"

pytestmark = pytest.mark.timeout(60)

OLD_UNIT = "[Unit]\nDescription=x old\n\n[Service]\nExecStart=/bin/true\n"
NEW_UNIT = "[Unit]\nDescription=x new\n\n[Service]\nExecStart=/bin/true\n"


def _unit_lab(tmp_path: Path, *, active: bool, opts: str = "") -> tuple[Lab, Path]:
    lab = Lab(tmp_path)
    dst = lab.add("unit", "etc/systemd/system/x.service", NEW_UNIT, opts=opts, src="deploy/x.service")
    lab.put("etc/systemd/system/x.service", OLD_UNIT)
    if active:
        lab.flag("x.service.active", "active")
    return lab, dst


def test_a_changed_active_unit_is_installed_and_restarted(tmp_path: Path) -> None:
    lab, dst = _unit_lab(tmp_path, active=True)
    proc = lab.run(BOTH, SIDECAR_ACTIVE_WAIT="2")
    out = proc.stdout
    assert proc.returncode == 0 and "PHASE2-OK" in out, out
    assert f"would install/update: {dst} (+1 -1 lines)" in out
    assert dst.read_text(encoding="utf-8") == NEW_UNIT
    sc = lab.mutating_systemctl()
    assert sc.index("systemctl daemon-reload") < sc.index("systemctl restart x.service"), sc
    assert "x.service: restarted — active" in out
    # Atomic: the install went to a hidden temporary next to the file, then one rename.
    installs = [ln for ln in lab.log("install") if "x.service" in ln]
    assert installs and all("/.x.service.vpnbot-new." in ln for ln in installs), installs
    assert not list(dst.parent.glob(".x.service.vpnbot-new.*"))


def test_the_rollback_brings_the_old_unit_back_and_restarts_it_again(tmp_path: Path) -> None:
    lab, dst = _unit_lab(tmp_path, active=True)
    # Something after the unit restart fails: a sysctl file whose apply is refused.
    lab.add("sysctl", "etc/sysctl.d/99-x.conf", "net.core.somaxconn = 4096\n")
    lab.flag("fail_sysctl_p")
    proc = lab.run(BOTH, SIDECAR_ACTIVE_WAIT="2")
    out = proc.stdout
    assert proc.returncode == 42 and "ROLLBACK_CALLED" in out, out
    assert dst.read_text(encoding="utf-8") == OLD_UNIT
    restarts = [ln for ln in lab.mutating_systemctl() if ln == "systemctl restart x.service"]
    assert len(restarts) == 2, lab.mutating_systemctl()
    sc = lab.mutating_systemctl()
    # The second restart runs the restored file: after the rollback's daemon-reload.
    assert max(i for i, ln in enumerate(sc) if ln == "systemctl daemon-reload") < len(sc) - 1 - sc[::-1].index(
        "systemctl restart x.service")


def test_an_inactive_unit_is_installed_but_never_started(tmp_path: Path) -> None:
    lab, dst = _unit_lab(tmp_path, active=False)
    proc = lab.run(BOTH, SIDECAR_ACTIVE_WAIT="2")
    assert proc.returncode == 0 and "PHASE2-OK" in proc.stdout, proc.stdout
    assert dst.read_text(encoding="utf-8") == NEW_UNIT
    assert not [ln for ln in lab.mutating_systemctl() if "x.service" in ln]
    assert "not started" in proc.stdout


def test_a_unit_that_does_not_come_back_rolls_the_deploy_back(tmp_path: Path) -> None:
    lab, dst = _unit_lab(tmp_path, active=True)
    lab.flag("fail_restart_x.service")
    # The stub leaves it active on a failed restart; make it read failed instead.
    proc = lab.run(
        'systemctl() { if [[ "$1" == restart && "${!#}" == x.service ]]; then echo failed > "$SD/x.service.active"; '
        'command systemctl "$@"; return 1; fi; command systemctl "$@"; }\n' + BOTH,
        SIDECAR_ACTIVE_WAIT="2",
    )
    assert proc.returncode == 42 and "did not come back" in proc.stdout, proc.stdout
    assert dst.read_text(encoding="utf-8") == OLD_UNIT


def test_restart_names_more_units_and_never_a_template(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    proc = lab.run(
        'mh_restart_units unit "$SYSTEMD_UNIT_DIR/a.service" ""; echo --\n'
        'mh_restart_units unit "$SYSTEMD_UNIT_DIR/a@.service" ""; echo --\n'
        'mh_restart_units unit "$SYSTEMD_UNIT_DIR/a.timer" ""; echo --\n'
        'mh_restart_units plain /etc/vpn-bot/env/x.env "restart=b.service,c.service"; echo --\n'
        'mh_restart_units unit "$SYSTEMD_UNIT_DIR/a.service.d/x.conf" ""; echo END\n'
    )
    blocks = proc.stdout.split("\n--STDERR--")[0].split("--\n")
    assert [b.split() for b in blocks] == [["a.service"], [], [], ["b.service", "c.service"], ["END"]], proc.stdout


# --- enable=new ----------------------------------------------------------------------
ENABLE_NEW = PHASE2 + "mh_enable_new_services; echo ENABLE-DONE\n"


def test_enable_new_starts_a_first_install(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    dst = lab.add("unit", "etc/systemd/system/x.service", NEW_UNIT, opts="enable=new", src="deploy/x.service")
    proc = lab.run(PHASE1 + ENABLE_NEW, SIDECAR_ACTIVE_WAIT="2")
    out = proc.stdout
    assert proc.returncode == 0 and "ENABLE-DONE" in out, out
    assert dst.read_text(encoding="utf-8") == NEW_UNIT
    assert "systemctl enable --now --quiet x.service" in lab.mutating_systemctl()
    assert "x.service: new — enabled + started (a first install" in out
    # The restart pass leaves a first install to mh_enable_new_services.
    assert "systemctl restart x.service" not in lab.mutating_systemctl()


def test_phase1_says_what_enable_new_will_do(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    dst = lab.add("unit", "etc/systemd/system/x.service", NEW_UNIT, opts="enable=new", src="deploy/x.service")
    proc = lab.run(f'mh_action_text unit absent "{dst}"\nmh_action_text unit drift "{dst}"\n')
    first, second = proc.stdout.split("\n--STDERR--")[0].splitlines()[:2]
    assert "enable --now (enable=new; a failed start is disabled again with a WARNING)" in first
    assert "enable=new" not in second and "restart x.service if it was active" in second


def test_enable_new_that_does_not_start_is_disabled_again_and_the_deploy_goes_on(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    lab.add("unit", "etc/systemd/system/x.service", NEW_UNIT, opts="enable=new", src="deploy/x.service")
    lab.flag("fail_enable_x.service")
    proc = lab.run(ENABLE_NEW, SIDECAR_ACTIVE_WAIT="2")
    out = proc.stdout
    assert proc.returncode == 0 and "ENABLE-DONE" in out, out
    assert "installed but did not start" in out and "the deploy goes on" in out
    assert "systemctl disable --now --quiet x.service" in lab.mutating_systemctl()


def test_enable_new_leaves_an_existing_unit_alone(tmp_path: Path) -> None:
    lab, _dst = _unit_lab(tmp_path, active=False, opts="enable=new")
    proc = lab.run(ENABLE_NEW, SIDECAR_ACTIVE_WAIT="2")
    assert proc.returncode == 0, proc.stdout
    assert not [ln for ln in lab.mutating_systemctl() if "enable" in ln]


def test_enable_new_runs_after_the_sidecar_restart_in_the_main_flow() -> None:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    main_flow = text[text.rindex("\nrestart_sidecar_units\n"):]
    assert main_flow.index("restart_sidecar_units") < main_flow.index("mh_enable_new_services")


# --- render=service-env ---------------------------------------------------------------
def _env_lab(tmp_path: Path) -> tuple[Lab, Path]:
    lab = Lab(tmp_path)
    (lab.repo / "deploy").mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "deploy" / "service-env.py", lab.repo / "deploy" / "service-env.py")
    dst = lab.add("plain", "etc/vpn-bot/env/svc.env", "A\nB\n", src="deploy/service-env/svc.keys",
                  opts="render=service-env", mode="0640")
    lab.env_file.write_text("BOT_TOKEN=123:token-value\nA=new-secret\nB=kept\nOTHER=x\n", encoding="utf-8")
    return lab, dst


def test_service_env_is_cut_from_dotenv_and_phase1_names_keys_only(tmp_path: Path) -> None:
    lab, dst = _env_lab(tmp_path)
    lab.put("etc/vpn-bot/env/svc.env", "VPNBOT_SERVICE_ENV=svc\nA=old-secret\nB=kept\n", mode=0o640)
    proc = lab.run(BOTH)
    out = proc.stdout
    assert proc.returncode == 0 and "PHASE2-OK" in out, out
    assert "key A changed" in out
    for value in ("old-secret", "new-secret", "token-value"):
        assert value not in out, value
    text = dst.read_text(encoding="utf-8")
    assert "VPNBOT_SERVICE_ENV=svc\nA=new-secret\nB=kept\n" in text
    assert "BOT_TOKEN" not in text and "OTHER" not in text
    assert oct(dst.stat().st_mode & 0o777) == "0o640"


def test_a_refused_allowlist_stops_phase1(tmp_path: Path) -> None:
    lab, _dst = _env_lab(tmp_path)
    (lab.repo / "deploy" / "service-env" / "svc.keys").write_text("BOT_TOKEN\n", encoding="utf-8")
    proc = lab.run(PHASE1)
    assert proc.returncode != 0 and "PHASE1-OK" not in proc.stdout, proc.stdout
    assert "never goes into a service environment file" in proc.stdout
    assert "nothing was changed" in proc.stdout


# --- the unit drift gate --------------------------------------------------------------
def test_the_unit_drift_gate_skips_registry_sources() -> None:
    driver = (
        "set -uo pipefail\nexport DEPLOY_SELFTEST=1\n"
        f'source "{DEPLOY_SH}"\nset +e\nNODE_ROLE=main\n'
        'for s in deploy/warp-routes.service deploy/vpn-bot-subscription.service '
        'deploy/vpn-bot-ip2asn.service deploy/vpn-bot.service deploy/vpnbot-hy2-auth.service; do\n'
        '  if mh_registry_src "$s"; then echo "$s registry"; else echo "$s other"; fi\n'
        "done\n"
    )
    proc = subprocess.run(["bash", "-c", driver], capture_output=True, text=True, timeout=50, check=False)
    assert proc.stdout.splitlines() == [
        "deploy/warp-routes.service registry",
        "deploy/vpn-bot-subscription.service registry",
        "deploy/vpn-bot-ip2asn.service registry",
        "deploy/vpn-bot.service other",
        "deploy/vpnbot-hy2-auth.service other",
    ], proc.stderr
    text = DEPLOY_SH.read_text(encoding="utf-8")
    loop = text[text.index("# Unit drift check (R3)"):]
    loop = loop[loop.index('for f in "$WT"/deploy/*.service; do'):]
    loop = loop[: loop.index("done")]
    assert 'mh_registry_src "deploy/${base}" && continue' in loop


def test_every_repo_unit_on_the_host_is_managed() -> None:
    """Each deploy/*.service|*.timer and drop-in is a registry source, or installed by its
    own path (vpn-bot.service, the hy2-auth unit), or an example."""
    text = DEPLOY_SH.read_text(encoding="utf-8")
    block = text[text.index("MANAGED_HOST_FILES=(\n"):]
    block = block[: block.index("\n)\n")]
    srcs = {ln.strip().strip('"').split("|")[0] for ln in block.splitlines() if ln.strip().startswith('"')}
    own_path = {"deploy/vpn-bot.service", "deploy/vpnbot-hy2-auth.service"}
    for f in sorted((ROOT / "deploy").glob("*.service")) + sorted((ROOT / "deploy").glob("*.timer")):
        rel = f"deploy/{f.name}"
        if ".example." in f.name or rel in own_path:
            continue
        assert rel in srcs, f"{rel} is not a MANAGED_HOST_FILES source"
    for rel in ("deploy/mtproxy-warp.conf", "deploy/danted-warp.conf", "deploy/mtproxy-vpn-bot-managed.conf",
                "deploy/hysteria/10-vpnbot-restart.conf"):
        assert rel in srcs, rel


# --- the MTProxy wrapper (OUT_OF_REPO_HELPERS) ------------------------------------------
WRAPPER_OLD = "#!/usr/bin/python3 -I\n# old\n"
WRAPPER_NEW = "#!/usr/bin/python3 -I\n# new\n"


def _wrapper_lab(tmp_path: Path, *, active: bool) -> tuple[Lab, Path]:
    lab = Lab(tmp_path)
    src = lab.repo / "deploy" / "run-mtproxy-managed"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text(WRAPPER_NEW, encoding="utf-8")
    dst = lab.put("opt/vpn-service/scripts/run-mtproxy-managed", WRAPPER_OLD, mode=0o700)
    lab.helpers.append(f"deploy/run-mtproxy-managed|{dst}|absent-ok|main|MTProxy managed mode is not set up|0700")
    if active:
        lab.flag("mtproxy.service.active", "active")
    return lab, dst


def _wrapper_body(dst: Path, tail: str) -> str:
    return (f'MTPROXY_WRAPPER_DST="{dst}"; MTPROTO_SERVICE_NAME_V=mtproxy\n'
            f'stage_host_paths "{dst}"\ninstall_out_of_repo_helpers; echo HELPERS-DONE\n' + tail)


def test_a_new_wrapper_restarts_an_active_mtproxy_and_keeps_0700(tmp_path: Path) -> None:
    lab, dst = _wrapper_lab(tmp_path, active=True)
    proc = lab.run(_wrapper_body(dst, ""), SIDECAR_ACTIVE_WAIT="2")
    assert proc.returncode == 0 and "HELPERS-DONE" in proc.stdout, proc.stdout
    assert dst.read_text(encoding="utf-8") == WRAPPER_NEW
    assert oct(dst.stat().st_mode & 0o777) == "0o700"
    assert "systemctl restart mtproxy.service" in lab.mutating_systemctl()


def test_a_new_wrapper_does_not_start_a_stopped_mtproxy(tmp_path: Path) -> None:
    lab, dst = _wrapper_lab(tmp_path, active=False)
    proc = lab.run(_wrapper_body(dst, ""), SIDECAR_ACTIVE_WAIT="2")
    assert proc.returncode == 0 and "HELPERS-DONE" in proc.stdout, proc.stdout
    assert dst.read_text(encoding="utf-8") == WRAPPER_NEW
    assert not [ln for ln in lab.mutating_systemctl() if "mtproxy" in ln]


def test_the_rollback_restores_the_wrapper_and_restarts_mtproxy_again(tmp_path: Path) -> None:
    lab, dst = _wrapper_lab(tmp_path, active=True)
    proc = lab.run(_wrapper_body(dst, 'rollback_now "a later step failed"\n'), SIDECAR_ACTIVE_WAIT="2")
    assert proc.returncode == 42 and "ROLLBACK_CALLED" in proc.stdout, proc.stdout
    assert dst.read_text(encoding="utf-8") == WRAPPER_OLD
    assert [ln for ln in lab.mutating_systemctl() if ln == "systemctl restart mtproxy.service"] == [
        "systemctl restart mtproxy.service"] * 2


@pytest.mark.parametrize(("unit", "stays"), [
    pytest.param("vpn-bot-rescue.service", True, id="the_rescue_bot"),
    pytest.param("xray.service", False, id="any_other"),
])
def test_only_the_rescue_bot_may_stay_down_after_a_deploy(tmp_path: Path, unit: str, stays: bool) -> None:
    """It is there for when the main bot is down: no reason to take a good update back."""
    state = tmp_path / "state"
    state.mkdir()
    for name, text in ((f"{unit}.load", "loaded"), (f"{unit}.state", "active")):
        (state / name).write_text(text, encoding="utf-8")
    done = run_deploy_functions(tmp_path, f'echo failed > "$STATE_DIR/{unit}.state"\nunit_set_regression_check\necho CHECKED\n')
    assert unit in done.stdout.splitlines()[0]
    assert ("CHECKED" in done.stdout) is stays and ("ROLLBACK_NOW" in done.stdout) is not stays, done.stdout
    assert f"{unit}: was active before" in done.stdout or not stays
