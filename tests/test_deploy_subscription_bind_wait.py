"""Phase 1 subscription port check: never fatal, and tolerant of a slow bind.

`vpn-bot-subscription.service` needs seconds (~20 up to v3.11.2) between `systemctl start` and
holding its sockets: before binding it imports `services.xray` +
`bot.formatters` (the single source of truth for the vless:// and hy2:// link
formats, reused so subscription links stay byte-identical to the per-key ones),
and that import pulls in most of the bot's service layer.

Two properties therefore have to hold for `subscription_endpoint_status()` in
`scripts/deploy.sh`, and both are asserted here by driving the real bash through
the documented `DEPLOY_SELFTEST=1` seam with stubbed `systemctl` / `ss` / `sleep`:

1. **Never fatal.** A non-zero return is a `warn` line and nothing else — under
   the script's own `set -euo pipefail` it must not abort the deploy. Locked in
   by running the actual call-site idiom and asserting execution continues.
2. **Tolerant of a not-yet-bound port.** While the unit is ACTIVE the check
   re-tests for up to `SUBSCRIPTION_BIND_WAIT` seconds instead of immediately
   reporting "NOT listening", so a deploy that lands inside the start-to-bind
   window does not flag a healthy service. A unit that is NOT active is not
   waited on (it is never going to bind), and a port that never appears is still
   reported — the tolerance must not turn into blindness.

No systemctl, no network, no host paths, no production .env: every external
command is a stub on PATH and the .env is a fixture under tmp_path.
"""

import re
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
DEPLOY_SH = ROOT / "scripts" / "deploy.sh"

# Per-test wall-clock ceiling (pytest-timeout). The bind wait is a retry count
# against a stubbed `sleep`, so even the tests that let it run out finish at once;
# anything near this limit is a hang, not slow work. Belt-and-braces on top of the
# real rule — these suites stub every host command they can reach — because
# deploy.sh runs this suite as a Phase 1 gate on the production host, where a
# wedged test blocks the deploy it should guard.
pytestmark = pytest.mark.timeout(60)


ENV_FIXTURE = """\
SUBSCRIPTION_ENABLED=true
SUBSCRIPTION_BIND_HOST=127.0.0.1
SUBSCRIPTION_BIND_PORT=8445
SUBSCRIPTION_PUBLIC_PORT=2096
"""

# `ss -tln` output with both configured ports bound.
SS_BOTH_BOUND = (
    "State  Recv-Q Send-Q Local Address:Port  Peer Address:Port\n"
    "LISTEN 0      128        127.0.0.1:8445       0.0.0.0:*\n"
    "LISTEN 0      128                *:2096             *:*\n"
)
SS_NOTHING_BOUND = "State  Recv-Q Send-Q Local Address:Port  Peer Address:Port\n"


def _make_stub(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(0o755)


def _run(
    tmp_path: Path,
    body: str,
    *,
    active_state: str = "active",
    load_state: str = "loaded",
    ss_script: str,
    bind_wait: int = 30,
) -> subprocess.CompletedProcess[str]:
    """Source deploy.sh (selftest seam) and run `body` with the externals stubbed.

    ss_script:    body of the fake `ss`; it may consult/advance the call counter
                  file at $SS_CALLS to simulate a port that shows up late.
    active_state: what `systemctl show -p ActiveState --value` reports.
    """
    stub_dir = tmp_path / "stub"
    stub_dir.mkdir(parents=True, exist_ok=True)
    # Instant sleep, and a tally of its arguments so a test can assert whether
    # waiting happened at all (a non-active unit must not be waited on), how many
    # re-tests ran and at which interval.
    _make_stub(stub_dir / "sleep", f'printf "%s\\n" "$*" >> "{tmp_path}/sleeps"\nexit 0\n')
    _make_stub(
        stub_dir / "systemctl",
        "case \"$*\" in\n"
        f'  *LoadState*)   printf "%s" "{load_state}" ;;\n'
        f'  *ActiveState*) printf "%s" "{active_state}" ;;\n'
        "  *) printf '' ;;\n"
        "esac\n",
    )
    _make_stub(stub_dir / "ss", ss_script)

    env_file = tmp_path / ".env"
    env_file.write_text(ENV_FIXTURE, encoding="utf-8")

    driver = tmp_path / "driver.sh"
    driver.write_text(
        "set -uo pipefail\n"
        "export DEPLOY_SELFTEST=1\n"
        f'export PATH="{stub_dir}:$PATH"\n'
        f'export ENV_FILE="{env_file}"\n'
        f'export SUBSCRIPTION_BIND_WAIT={bind_wait}\n'
        f'export SS_CALLS="{tmp_path}/ss_calls"\n'
        f'source "{DEPLOY_SH}"\n'
        # Neutralise the EXIT trap's venv/worktree logic for the test environment.
        'VENV=/nonexistent; VENV_PREV=/nonexistent; WT=""; STAGE=""\n'
        f"{body}\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        ["bash", str(driver)], cwd=str(tmp_path), capture_output=True, text=True
    )
    proc.stdout += "\n---STDERR---\n" + proc.stderr
    return proc


def _ss_bound_after(n_calls: int) -> str:
    """Fake `ss` that reports nothing bound for the first `n_calls` invocations.

    Models the real start-to-bind window: the unit is up, the sockets are not
    there yet, and they appear a few seconds later.
    """
    return (
        'c=0\n'
        '[[ -f "$SS_CALLS" ]] && c="$(cat "$SS_CALLS")"\n'
        'c=$((c + 1)); printf "%s" "$c" > "$SS_CALLS"\n'
        f'if (( c > {n_calls} )); then\n'
        f'  cat <<\'EOF\'\n{SS_BOTH_BOUND}EOF\n'
        'else\n'
        f'  cat <<\'EOF\'\n{SS_NOTHING_BOUND}EOF\n'
        'fi\n'
    )


def _sleeps(tmp_path: Path) -> list[str]:
    """Arguments of every (stubbed) `sleep`, in order."""
    log = tmp_path / "sleeps"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def _sleep_count(tmp_path: Path) -> int:
    return len(_sleeps(tmp_path))


# --------------------------------------------------------------------------- #
# Never fatal
# --------------------------------------------------------------------------- #
def test_status_failure_never_aborts_the_deploy(tmp_path: Path) -> None:
    """The real call-site idiom, run under the script's own `set -e`.

    A port that never binds must produce a warning and let the deploy carry on;
    the sentinel after the call proves errexit/ERR-trap never fired.
    """
    proc = _run(
        tmp_path,
        'MSG="$(subscription_endpoint_status)" && RC=0 || RC=$?\n'
        'echo "RC=[$RC]"\n'
        'echo "MSG=[$MSG]"\n'
        'echo "CONTINUED"\n',
        ss_script=f"cat <<'EOF'\n{SS_NOTHING_BOUND}EOF\n",
        bind_wait=4,
    )
    assert proc.returncode == 0, proc.stdout
    assert "RC=[1]" in proc.stdout
    assert "NOT listening on" in proc.stdout
    # The one assertion that matters: execution reached the next statement.
    assert "CONTINUED" in proc.stdout


def test_missing_unit_is_reported_but_not_fatal(tmp_path: Path) -> None:
    proc = _run(
        tmp_path,
        'MSG="$(subscription_endpoint_status)" && RC=0 || RC=$?\n'
        'echo "RC=[$RC]"; echo "MSG=[$MSG]"; echo "CONTINUED"\n',
        load_state="not-found",
        active_state="inactive",
        ss_script=f"cat <<'EOF'\n{SS_BOTH_BOUND}EOF\n",
    )
    assert proc.returncode == 0, proc.stdout
    assert "RC=[1]" in proc.stdout
    assert "is not installed" in proc.stdout
    assert "CONTINUED" in proc.stdout


# --------------------------------------------------------------------------- #
# Start-to-bind tolerance
# --------------------------------------------------------------------------- #
def test_slow_bind_is_waited_out_and_reported_healthy(tmp_path: Path) -> None:
    """A slow start-to-bind must not be reported as a broken endpoint."""
    proc = _run(
        tmp_path,
        'MSG="$(subscription_endpoint_status)" && RC=0 || RC=$?\n'
        'echo "RC=[$RC]"; echo "MSG=[$MSG]"\n',
        ss_script=_ss_bound_after(3),
    )
    assert proc.returncode == 0, proc.stdout
    assert "RC=[0]" in proc.stdout
    assert "listening on 127.0.0.1:8445 and :2096" in proc.stdout
    assert "NOT listening" not in proc.stdout
    # The measured wait is reported, next to the reason for it.
    assert re.search(r"\(bound after \d+s, start-to-bind delay\)", proc.stdout), proc.stdout
    # Bound on the 4th probe: three re-tests, at the 2s poll interval.
    assert _sleeps(tmp_path) == ["2", "2", "2"]


def test_already_bound_endpoint_does_not_wait(tmp_path: Path) -> None:
    """The happy path stays instant — the retry only exists for the warn path."""
    proc = _run(
        tmp_path,
        'MSG="$(subscription_endpoint_status)" && RC=0 || RC=$?\n'
        'echo "RC=[$RC]"; echo "MSG=[$MSG]"\n',
        ss_script=f"cat <<'EOF'\n{SS_BOTH_BOUND}EOF\n",
    )
    assert proc.returncode == 0, proc.stdout
    assert "RC=[0]" in proc.stdout
    assert "listening on 127.0.0.1:8445 and :2096" in proc.stdout
    assert "start-to-bind" not in proc.stdout
    assert _sleep_count(tmp_path) == 0


def test_port_that_never_binds_is_still_reported(tmp_path: Path) -> None:
    """Tolerance is bounded: past the window a dead port is named, both ports."""
    proc = _run(
        tmp_path,
        'MSG="$(subscription_endpoint_status)" && RC=0 || RC=$?\n'
        'echo "RC=[$RC]"; echo "MSG=[$MSG]"\n',
        ss_script=f"cat <<'EOF'\n{SS_NOTHING_BOUND}EOF\n",
        bind_wait=4,
    )
    assert proc.returncode == 0, proc.stdout
    assert "RC=[1]" in proc.stdout
    assert "127.0.0.1:8445 (loopback)" in proc.stdout
    assert ":2096 (public HTTPS)" in proc.stdout
    assert "start-to-bind window has passed" in proc.stdout
    # A 4s wait at a 2s interval is two re-tests — a count, not a wall-clock
    # deadline, so this test spins through no real seconds.
    assert _sleeps(tmp_path) == ["2", "2"]


@pytest.mark.parametrize(("bind_wait", "retries"), [(1, 1), (2, 1), (5, 3), (30, 15)])
def test_retry_count_covers_the_whole_wait(tmp_path: Path, bind_wait: int, retries: int) -> None:
    """ceil(SUBSCRIPTION_BIND_WAIT / 2) re-tests: the old deadline's worth, no less."""
    proc = _run(
        tmp_path,
        'MSG="$(subscription_endpoint_status)" && RC=0 || RC=$?\n'
        'echo "RC=[$RC]"; echo "MSG=[$MSG]"\n',
        ss_script=f"cat <<'EOF'\n{SS_NOTHING_BOUND}EOF\n",
        bind_wait=bind_wait,
    )
    assert proc.returncode == 0, proc.stdout
    assert "RC=[1]" in proc.stdout
    assert _sleeps(tmp_path) == ["2"] * retries


def test_inactive_unit_is_not_waited_on(tmp_path: Path) -> None:
    """A failed/inactive unit will never bind — waiting only slows the report."""
    proc = _run(
        tmp_path,
        'MSG="$(subscription_endpoint_status)" && RC=0 || RC=$?\n'
        'echo "RC=[$RC]"; echo "MSG=[$MSG]"\n',
        active_state="failed",
        ss_script=f"cat <<'EOF'\n{SS_NOTHING_BOUND}EOF\n",
    )
    assert proc.returncode == 0, proc.stdout
    assert "RC=[1]" in proc.stdout
    assert "NOT listening on" in proc.stdout
    assert _sleep_count(tmp_path) == 0


def test_bind_wait_zero_disables_the_retry(tmp_path: Path) -> None:
    """SUBSCRIPTION_BIND_WAIT=0 restores the previous single-shot behaviour."""
    proc = _run(
        tmp_path,
        'MSG="$(subscription_endpoint_status)" && RC=0 || RC=$?\n'
        'echo "RC=[$RC]"; echo "MSG=[$MSG]"\n',
        ss_script=_ss_bound_after(3),
        bind_wait=0,
    )
    assert proc.returncode == 0, proc.stdout
    assert "RC=[1]" in proc.stdout
    assert _sleep_count(tmp_path) == 0


def test_feature_off_is_informational_and_instant(tmp_path: Path) -> None:
    proc = _run(
        tmp_path,
        # env_val reads ENV_FILE, so blank the flag there rather than in the shell.
        f'printf "SUBSCRIPTION_ENABLED=false\\n" > "{tmp_path}/.env"\n'
        'MSG="$(subscription_endpoint_status)" && RC=0 || RC=$?\n'
        'echo "RC=[$RC]"; echo "MSG=[$MSG]"\n',
        ss_script=f"cat <<'EOF'\n{SS_NOTHING_BOUND}EOF\n",
    )
    assert proc.returncode == 0, proc.stdout
    assert "RC=[0]" in proc.stdout
    assert "intentionally inert" in proc.stdout
    assert _sleep_count(tmp_path) == 0


# --------------------------------------------------------------------------- #
# A port is matched in the Local Address column only (audit Z08-012)
# --------------------------------------------------------------------------- #
# Send-Q of a LISTEN socket is its backlog (128, 511, 4096...): a port number equal
# to it used to read as "bound" when nothing listened on it at all.
SS_OTHER_PORTS_BACKLOG_EQUALS = (
    "State  Recv-Q Send-Q Local Address:Port  Peer Address:Port\n"
    "LISTEN 0      8445       127.0.0.1:22         0.0.0.0:*\n"
    "LISTEN 0      2096               *:443              *:*\n"
)


def test_a_backlog_equal_to_the_port_is_not_a_bound_port(tmp_path: Path) -> None:
    proc = _run(
        tmp_path,
        'echo "== sub"; subscription_missing_ports 127.0.0.1 8445 2096\n'
        'echo "== hy2"; hy2_auth_missing_port 127.0.0.1 8445\n'
        'echo "== ssh"; ssh_missing_ports 2096\n'
        'echo "== end"\n',
        ss_script=f"cat <<'EOF'\n{SS_OTHER_PORTS_BACKLOG_EQUALS}EOF\n",
    )
    sections = dict(
        part.split("\n", 1) for part in proc.stdout.split("== ")[1:]
    )
    assert sections["sub"].splitlines() == ["127.0.0.1:8445 (loopback)", ":2096 (public HTTPS)"]
    assert sections["hy2"].splitlines() == ["127.0.0.1:8445"]
    assert sections["ssh"].splitlines() == [":2096"]


def test_a_bound_port_is_still_found_with_any_address_form(tmp_path: Path) -> None:
    proc = _run(
        tmp_path,
        'subscription_missing_ports 127.0.0.1 8445 2096; echo "DONE"\n',
        ss_script=(
            "cat <<'EOF'\n"
            "State  Recv-Q Send-Q Local Address:Port  Peer Address:Port\n"
            "LISTEN 0      4096   127.0.0.1%lo:8445          0.0.0.0:*\n"
            "LISTEN 0      511            [::]:2096             [::]:*\n"
            "EOF\n"
        ),
    )
    assert proc.stdout.split("DONE", 1)[0].strip() == ""
