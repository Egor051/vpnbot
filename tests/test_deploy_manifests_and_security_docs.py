"""Guards for the shipped deploy manifests (systemd units, sudoers grant, setup and
user-creation scripts).

These assert the content of artifacts that actually ship under deploy/, so an
accidental weakening of the systemd sandbox, an over-broad sudoers grant, or a
destructive setup step fails CI. Documentation-wording guards live separately in
test_documentation_content; privileged-helper behaviour in
test_privileged_helper_scripts.
"""

import os
import re
import subprocess
from pathlib import Path

# The YAML subset the tracked hysteria config is written in; one parser for the
# whole suite (see tests/test_hysteria_config_bandwidth.py).
from tests.test_hysteria_config_bandwidth import parse_block_mapping


ROOT = Path(__file__).resolve().parents[1]


def _read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


def test_production_service_uses_root_api_mode() -> None:
    # The production unit deliberately runs as root ("root+api" mode): the bot
    # applies Xray/AWG/MTProxy config and reloads services directly, so User=root
    # with ProtectSystem=false and no NoNewPrivileges is the intended posture, not
    # an oversight. The hardened, sandboxed alternative is the separately shipped
    # vpn-bot.nonroot.example.service (helper mode). See
    # docs/security/privilege-separation-plan.md. This test pins that intent so a
    # silent switch away from root+api is caught.
    service_path = ROOT / "deploy" / "vpn-bot.service"
    assert service_path.exists()

    text = _read("deploy/vpn-bot.service")
    assert "User=root" in text
    assert "Group=root" in text
    assert "User=vpn-bot" not in text
    assert "Group=vpn-bot" not in text
    assert "future example" not in text.lower()
    assert "NoNewPrivileges=true" not in text
    assert "Environment=BOT_LOCK_PATH=/run/vpn-bot/vpn-bot.lock" in text
    assert "RuntimeDirectory=vpn-bot" in text
    assert "RuntimeDirectoryMode=0700" in text
    assert "PrivateTmp=true" in text
    assert "ProtectHome=true" in text
    assert "ProtectSystem=false" in text
    assert "UMask=0077" in text
    # Root mode needs no ReadWritePaths restrictions
    assert "ReadWritePaths=" not in text


def test_nonroot_example_is_compatibility_reference_not_future_cutover() -> None:
    text = _read("deploy/vpn-bot.nonroot.example.service")

    assert "User=vpn-bot" in text
    assert "Group=vpn-bot" in text
    assert "User=root" not in text
    assert "Group=root" not in text
    assert "future" not in text.lower()
    assert "NoNewPrivileges=true" not in text
    assert "PrivateTmp=true" in text
    assert "ProtectHome=true" in text
    assert "ProtectSystem=strict" in text
    assert "RuntimeDirectory=vpn-bot" in text
    assert "UMask=0077" in text


def test_production_service_root_mode_has_no_readwrite_paths() -> None:
    # Root+api mode runs as root with ProtectSystem=false, so no ReadWritePaths
    # restrictions are needed or present.
    text = _read("deploy/vpn-bot.service")
    read_write_lines = [line for line in text.splitlines() if line.startswith("ReadWritePaths=")]
    assert read_write_lines == [], (
        "deploy/vpn-bot.service should have no ReadWritePaths in root+api mode"
    )

    # The nonroot example still carries the narrow list for reference.
    nonroot_text = _read("deploy/vpn-bot.nonroot.example.service")
    nonroot_rw = "\n".join(
        line for line in nonroot_text.splitlines() if line.startswith("ReadWritePaths=")
    )
    forbidden_paths = {
        "/etc/passwd",
        "/etc/shadow",
        "/etc/group",
        "/etc/gshadow",
        "/etc/.pwd.lock",
        "/etc/systemd/system",
    }
    for path in forbidden_paths:
        assert path not in nonroot_rw


def test_sudoers_example_grants_only_fixed_helpers() -> None:
    text = _read("deploy/sudoers.d/vpn-bot.example")

    assert "NOPASSWD: ALL" not in text
    assert "ALL=(ALL)" not in text
    for forbidden in ("systemctl", "useradd", "chpasswd", "userdel", "passwd -l"):
        assert forbidden not in text
    assert "/usr/local/sbin/vpn-bot-socks5-user" in text
    assert "/usr/local/sbin/vpn-bot-xray-apply" in text
    assert "/usr/local/sbin/vpn-bot-awg-apply" in text
    assert "/usr/local/sbin/vpn-bot-mtproxy-apply" in text
    granted = re.search(r"vpn-bot\s+ALL=\(root\)\s+NOPASSWD: (.+)", text)
    assert granted is not None
    # An alias that is written down but not granted is a button that does nothing.
    assert sorted(re.findall(r"^Cmnd_Alias (\w+) =", text, re.MULTILINE)) == sorted(granted.group(1).split(", "))


def test_setup_removes_stale_legacy_tg_warp_files() -> None:
    """The WARP interface/files were renamed tg-warp → out-warp; servers upgraded
    across the rename keep orphaned tg-warp.conf (with a stale key) and
    tg-warp-routes.list. The setup script removes both idempotently and must never
    touch the active out-warp files."""
    text = _read("deploy/setup-nonroot-helper-mode.sh")

    # Both legacy files are removed, each guarded by an -f existence check so the
    # cleanup is idempotent (no error when the file is already gone).
    assert "if [[ -f /etc/amnezia/tg-warp.conf ]]; then" in text
    assert "rm -f /etc/amnezia/tg-warp.conf" in text
    assert "if [[ -f /etc/amnezia/tg-warp-routes.list ]]; then" in text
    assert "rm -f /etc/amnezia/tg-warp-routes.list" in text

    # Invariant: no rm command may target the active out-warp path. Scan only the
    # executable lines — comments legitimately mention out-warp.conf for context.
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if stripped.startswith("rm "):
            assert "out-warp" not in stripped, f"setup must not rm active out-warp file: {line!r}"


def test_create_user_script_is_non_destructive_scaffold() -> None:
    text = _read("deploy/create-vpn-bot-user.sh")

    assert "set -euo pipefail" in text
    assert "vpn-bot.service" in text
    assert "groupadd --system" in text
    assert "useradd" in text
    assert "chown -R /opt/vpn-service" not in text
    assert "systemctl" not in text
    # The helper-mode unit is the non-root one; deploy/vpn-bot.service is root+api (audit Z08-018).
    assert "install deploy/vpn-bot.nonroot.example.service as the active unit" in text
    assert "- install deploy/vpn-bot.service" not in text


# NOTE: behavioral validation of the privilege helpers (validate_login rejecting
# reserved/malformed names, path-traversal rejection, secret redaction) lives in
# test_privileged_helper_scripts.py, which loads the helper modules via the
# load_helper fixture and runs unconditionally. Earlier PRIVILEGE_HELPERS_ENABLED-
# gated copies here were skipped in CI and duplicated that coverage, so they were
# removed. This module only guards the shipped deploy manifests and security docs.


def test_hysteria_config_yaml_has_no_obfs_and_listens_on_udp_443() -> None:
    # Salamander obfuscation was dropped and Hysteria2 moved from UDP/15650 to
    # plain QUIC on UDP/443 — this pins the two structural facts a regression
    # could silently break, without asserting cert/key paths, TLS details or
    # secrets (those are host-specific / operator-filled).
    text = _read("deploy/hysteria/config.yaml")

    assert re.search(r"^listen:\s*:443\s*$", text, re.MULTILINE), "listen must be :443"
    # No `obfs:` config key — comments are allowed to explain the absence.
    assert not re.search(r"^\s*obfs\s*:", text, re.MULTILINE), "salamander obfuscation must not be configured"
    assert re.search(r"^\s*cert:\s*/etc/hysteria/cert\.pem\s*$", text, re.MULTILINE)
    assert re.search(r"^\s*key:\s*/etc/hysteria/key\.pem\s*$", text, re.MULTILINE)
    # Cert is a valid Let's Encrypt cert managed by acme.sh outside this repo —
    # no lingering "self-signed" language from before the domain/ACME switch.
    assert "self-signed" not in text.lower()


# Upstream's accepted values for congestion.bbrProfile; anything else is a parse
# error and hysteria-server refuses to start.
_HY2_BBR_PROFILES = {"standard", "conservative", "aggressive"}


def test_hysteria_config_yaml_pins_bbr_conservative_congestion() -> None:
    # Parsed, not regexed: `type:` also appears under auth and masquerade, so a
    # bare `^\s*type:\s*bbr` could not say which block it matched.
    config = parse_block_mapping(_read("deploy/hysteria/config.yaml"))

    congestion = config.get("congestion")
    assert isinstance(congestion, dict), "congestion must be a top-level mapping"
    assert congestion.get("type") == "bbr"
    profile = congestion.get("bbrProfile")
    assert profile in _HY2_BBR_PROFILES, f"bbrProfile {profile!r} would stop hysteria-server from starting"
    assert profile == "conservative"
    # ignoreClientBandwidth would push every client onto the non-Brutal
    # controller — that is a separate decision, not part of enabling the profile.
    assert "ignoreClientBandwidth" not in config


def test_hysteria_config_yaml_masquerade_is_pinned_elsewhere() -> None:
    # The masquerade layout used to be pinned here with a bare
    # `re.search(r"^\s*type:\s*file\s*$")`, which cannot tell WHICH block it
    # matched — `auth.type` and `masquerade.type` are both `type:` at the same
    # indent — and so said nothing about the key it claimed to guard.
    #
    # That contract now lives in tests/test_decoy_freshen_layout.py, which parses
    # the block structurally and then drives deploy/vpn-bot-decoy-freshen.sh to
    # prove the mirror step follows the declared layout. Deliberately NOT also
    # asserted here: two pins on one key are two places to update, and the loose
    # one is the one that goes stale silently.
    assert (ROOT / "tests" / "test_decoy_freshen_layout.py").exists(), (
        "the masquerade/listenHTTP pins moved to this suite — restore it, do not re-add a regex here"
    )


def test_hysteria_preflight_script_is_present_and_fail_closed() -> None:
    # Static guard only — the script's own `--selftest` mode (canned ss(8)
    # input, no real socket) is the source of truth for its runtime behaviour
    # and is exercised by hand / in CI shell steps, not reimplemented here.
    script_path = ROOT / "deploy" / "hysteria" / "preflight-udp443.sh"
    assert script_path.exists()
    assert os.access(script_path, os.X_OK), "preflight-udp443.sh must be executable"

    text = _read("deploy/hysteria/preflight-udp443.sh")
    assert text.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in text
    assert "--selftest" in text
    # TCP/443 (Xray) must be irrelevant to the UDP/443 verdict.
    assert "netid" in text.lower()


def test_hysteria_docs_reference_install_config_not_bare_cp() -> None:
    # A bare `cp deploy/hysteria/config.yaml /etc/hysteria/config.yaml` clobbers
    # the live trafficStats secret with the tracked placeholder, so
    # hysteria-server starts returning 401 on the bot's stats/online/kick calls.
    # Every doc/manifest that tells the operator how to install the file must
    # point at install-config.sh instead — full behavioural coverage of the
    # script itself lives in test_hysteria_install_config.py.
    bare_cp = re.compile(r"cp\s+deploy/hysteria/config\.yaml\s+/etc/hysteria/config\.yaml")
    for relative_path in (
        "docs/deployment.md",
        "docs/deployment.ru.md",
        "docs/hysteria.md",
        "docs/hysteria.ru.md",
        "deploy/hysteria/config.yaml",
    ):
        text = _read(relative_path)
        assert "install-config.sh" in text, f"{relative_path} must reference install-config.sh"
        assert not bare_cp.search(text), (
            f"{relative_path} must not instruct a bare cp of the hysteria config"
        )


# --------------------------------------------------------------------------- #
# WARP reassert units + systemd-networkd foreign-rule drop-in (2026-07-24 fix)
# --------------------------------------------------------------------------- #
def test_warp_reassert_service_is_oneshot_and_never_tears_down() -> None:
    """The reassert service runs the ADD-ONLY `reassert` verb and has NO ExecStop.
    A `del`/ExecStop would drop live clients' routing on every stop — the exact
    reason this is a separate verb from restarting warp-routes.service."""
    text = _read("deploy/warp-routes-reassert.service")
    assert "Type=oneshot" in text
    assert "ExecStart=/usr/local/sbin/vpn-bot-warp-routes reassert out-warp" in text
    # No ExecStop directive on any DIRECTIVE line (a comment may explain why a restart
    # of warp-routes.service would be destructive — matched on real directives only).
    directives = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    assert not any(ln.startswith("ExecStop") for ln in directives)
    for ln in directives:
        if ln.startswith("ExecStart="):
            assert ln.endswith("reassert out-warp"), f"unexpected ExecStart: {ln!r}"
            assert " del " not in ln and not ln.endswith(" del")
    # Ordered AFTER the boot-time warp-routes.service (rides on the same table).
    assert "After=" in text
    after_line = next(ln for ln in text.splitlines() if ln.startswith("After="))
    assert "warp-routes.service" in after_line


def test_warp_reassert_timer_fires_every_five_minutes_spread_out() -> None:
    """5-minute cadence, jittered so it never lines up with the other periodic jobs,
    and Persistent=false (a missed reassert is worthless; re-assert live state next tick)."""
    text = _read("deploy/warp-routes-reassert.timer")
    assert "OnUnitActiveSec=5min" in text
    assert re.search(r"^AccuracySec=", text, re.MULTILINE), "timer must set AccuracySec"
    assert re.search(r"^RandomizedDelaySec=", text, re.MULTILINE), "timer must set RandomizedDelaySec"
    assert "Persistent=false" in text
    assert "Unit=warp-routes-reassert.service" in text
    assert "WantedBy=timers.target" in text


def test_warp_reassert_units_registered_in_managed_units_list() -> None:
    """Phase 1 must see both units — they are listed in managed-units.list so the
    UNIT_SET assembly and the report pick them up (the 15 July gap was units deploy.sh
    could not see)."""
    text = _read("deploy/managed-units.list")
    assert "warp-routes-reassert.service" in text
    assert "warp-routes-reassert.timer" in text


def test_networkd_keep_foreign_rules_dropin_content_is_exact() -> None:
    """The drop-in must set BOTH foreign-management flags to no; anything else would
    let systemd-networkd flush WARP's ip rules again (the 2026-07-24 incident)."""
    text = _read("deploy/networkd/10-keep-foreign-rules.conf")
    assert "[Network]" in text
    assert re.search(r"^ManageForeignRoutingPolicyRules=no\s*$", text, re.MULTILINE)
    assert re.search(r"^ManageForeignRoutes=no\s*$", text, re.MULTILINE)
    # The dangerous `=yes` value must never appear as an active setting.
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or "=" not in stripped:
            continue
        assert not stripped.endswith("=yes"), f"drop-in must not enable foreign management: {line!r}"


def test_deploy_sh_checks_networkd_dropin_informationally() -> None:
    """deploy.sh Phase 1 verifies the drop-in is present AND active via
    `systemd-analyze cat-config systemd/networkd.conf`, and the check is never fatal."""
    text = _read("scripts/deploy.sh")
    assert "networkd_foreign_rules_ok" in text
    assert "systemd-analyze cat-config systemd/networkd.conf" in text
    assert "ManageForeignRoutingPolicyRules" in text
    # It is wired as an informational warn (never a die) in the live Phase 1 path.
    idx = text.index("networkd_foreign_rules_ok")
    # A `die` must not be the handler for a failed networkd check.
    window = text[idx : idx + 1200]
    assert "die " not in window or "warn " in window


# --------------------------------------------------------------------------- #
# setup-nonroot-helper-mode.sh: the sudoers install never leaves a broken live file
# (audit Z08-015). Driven through its SETUP_NONROOT_SELFTEST seam with `install` and
# `visudo` stubbed on PATH: nothing outside tmp_path is touched.
# --------------------------------------------------------------------------- #
SETUP_NONROOT = ROOT / "deploy" / "setup-nonroot-helper-mode.sh"

INSTALL_STUB = r"""#!/usr/bin/env bash
# install -o U -g G -m MODE SRC DST, without the chown (non-root CI).
mode=0644
while [[ $# -gt 2 ]]; do
  case "$1" in -m) mode="$2"; shift 2 ;; -o|-g) shift 2 ;; *) shift ;; esac
done
cp -- "$1" "$2" && chmod "$mode" "$2"
"""

VISUDO_STUB = r"""#!/usr/bin/env bash
# visudo -cf FILE: logs FILE and what the live target held at that moment.
file="$2"
printf '%s|%s\n' "$file" "$(cat "$SUDOERS_TARGET" 2>/dev/null)" >> "$VISUDO_LOG"
if grep -q BROKEN "$file"; then exit 1; fi
if [[ "${VISUDO_REJECT_COPY:-0}" == "1" && "$file" != "$SUDOERS_SOURCE" ]]; then exit 1; fi
exit 0
"""


def _setup_nonroot(
    tmp_path: Path, source_text: str, **env: str
) -> tuple[subprocess.CompletedProcess[str], Path, Path, list[list[str]]]:
    text = SETUP_NONROOT.read_text(encoding="utf-8")
    # Never source a version without the seam: it would run the real setup (as root in Phase 1).
    assert 'if [[ "${SETUP_NONROOT_SELFTEST:-0}" == "1" ]]; then return 0' in text
    stub = tmp_path / "stub"
    stub.mkdir()
    for name, body in (("install", INSTALL_STUB), ("visudo", VISUDO_STUB)):
        (stub / name).write_text(body, encoding="utf-8")
        (stub / name).chmod(0o755)
    sudoers_dir = tmp_path / "sudoers.d"
    sudoers_dir.mkdir()
    target = sudoers_dir / "vpn-bot"
    target.write_text("old grant\n", encoding="utf-8")
    source = tmp_path / "vpn-bot.example"
    source.write_text(source_text, encoding="utf-8")
    log = tmp_path / "visudo.log"
    run_env = dict(os.environ, PATH=f"{stub}:{os.environ['PATH']}", SETUP_NONROOT_SELFTEST="1",
                   SUDOERS_SOURCE=str(source), SUDOERS_TARGET=str(target), VISUDO_LOG=str(log), **env)
    proc = subprocess.run(
        ["bash", "-c", f'set -euo pipefail; source "{SETUP_NONROOT}"; '
                       'if install_sudoers; then echo "RC=0"; else echo "RC=$?"; fi'],
        cwd=tmp_path, env=run_env, capture_output=True, text=True, timeout=60,
    )
    checks = [line.split("|", 1) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    return proc, target, source, checks


def test_setup_checks_the_sudoers_copy_under_an_inert_name_then_renames_it(tmp_path: Path) -> None:
    proc, target, source, checks = _setup_nonroot(tmp_path, "new grant\n")
    assert "RC=0" in proc.stdout, proc.stderr
    assert target.read_text(encoding="utf-8") == "new grant\n"
    assert oct(target.stat().st_mode & 0o777) == "0o440"
    assert sorted(p.name for p in target.parent.iterdir()) == ["vpn-bot"], "left a temp copy behind"
    assert [c[0] for c in checks][0] == str(source)
    copy, live_then = checks[1]
    assert Path(copy).parent == target.parent and Path(copy) != target
    assert "." in Path(copy).name, "sudo would read a dot-less file in sudoers.d as a live grant"
    assert live_then == "old grant", "the live file changed before its replacement passed visudo"


def test_setup_leaves_the_live_sudoers_alone_when_the_copy_fails_visudo(tmp_path: Path) -> None:
    proc, target, _source, _checks = _setup_nonroot(tmp_path, "new grant\n", VISUDO_REJECT_COPY="1")
    assert "RC=1" in proc.stdout
    assert target.read_text(encoding="utf-8") == "old grant\n"
    assert sorted(p.name for p in target.parent.iterdir()) == ["vpn-bot"], "left a temp copy behind"


def test_setup_refuses_an_invalid_sudoers_source(tmp_path: Path) -> None:
    proc, target, _source, checks = _setup_nonroot(tmp_path, "BROKEN\n")
    assert "RC=1" in proc.stdout
    assert target.read_text(encoding="utf-8") == "old grant\n"
    assert len(checks) == 1, "copied an invalid source"
    assert sorted(p.name for p in target.parent.iterdir()) == ["vpn-bot"]


def test_setup_finds_its_repo_files_from_any_cwd(tmp_path: Path) -> None:
    # Never source a version without the seam: it would run the real setup (as root in Phase 1).
    assert 'if [[ "${SETUP_NONROOT_SELFTEST:-0}" == "1" ]]; then return 0' in SETUP_NONROOT.read_text(encoding="utf-8")
    proc = subprocess.run(
        ["bash", "-c", f'source "{SETUP_NONROOT}"; '
                       'printf "%s\\n" "$HELPER_SOURCE_DIR" "$WARP_HELPER_SOURCE_DIR" "$SUDOERS_SOURCE"'],
        cwd=tmp_path, env={k: v for k, v in os.environ.items()
                           if k not in ("HELPER_SOURCE_DIR", "WARP_HELPER_SOURCE_DIR", "SUDOERS_SOURCE")}
        | {"SETUP_NONROOT_SELFTEST": "1"},
        capture_output=True, text=True, timeout=60,
    )
    assert proc.stdout.split() == [str(ROOT / "deploy" / "helpers"), str(ROOT / "scripts"),
                                   str(ROOT / "deploy" / "sudoers.d" / "vpn-bot.example")]
    # Every repo file an `install` line copies is found from REPO_ROOT, never the cwd.
    for line in SETUP_NONROOT.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("install ") and " deploy/" in line:
            raise AssertionError(f"cwd-relative repo path: {line!r}")
