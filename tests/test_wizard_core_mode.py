"""«⬆️ Xray / Hysteria2» — scripts/wizard/vpn-bot-wizard-core (docs/core-update.md) end to end on a fake
host (tests/reality_fakes.py), and the self-check's update item.

No network: GitHub's API answers and the release assets are FIXTURE FILES the lib reads every URL
from under the test seam (VPN_BOT_WIZARD_SELFTEST_RELEASES, lib.fixture_name); a missing fixture is
"offline". The fake binaries are text files (``version=… test=… broken=…``) the stubs read.

* The plan downloads and checks the asset (the release's .dgst / hashes.txt AND the API's digest).
* apply tests the NEW binary with the live config BEFORE the swap — refused: nothing changes.
* After the swap a failure (the unit, the handshake that passed before) puts the old binary back.
* The self-check: an update available, a binary that is not the pinned one — yellow, never red.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from reality_fakes import CoreHost, items, outcome, run_phase

pytestmark = pytest.mark.timeout(120)

XRAY_TAG = "v26.1.0"
HY2_TAG = "app/v2.9.0"


def _name(url: str) -> str:
    from urllib.parse import urlparse
    import re
    return re.sub(r"[^A-Za-z0-9._-]", "_", urlparse(url).path.strip("/"))


def _xray_zip(*, version: str = "26.1.0", test: str = "0", broken: bool = False) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("xray", f"version={version}\ntest={test}\n" + ("broken=1\n" if broken else ""))
        zf.writestr("geoip.dat", "geoip-new")
        zf.writestr("geosite.dat", "geosite-new")
        zf.writestr("README.md", "x")
    return buf.getvalue()


def publish_xray(host: CoreHost, *, tag: str = XRAY_TAG, data: bytes | None = None, dgst_sha: str | None = None,
                 api_sha: str | None = "same") -> bytes:
    data = data if data is not None else _xray_zip(version=tag.lstrip("v"))
    sha = hashlib.sha256(data).hexdigest()
    base = f"https://github.com/XTLS/Xray-core/releases/download/{tag}"
    asset = {"name": "Xray-linux-64.zip", "browser_download_url": f"{base}/Xray-linux-64.zip",
             "digest": None if api_sha is None else f"sha256:{sha if api_sha == 'same' else api_sha}"}
    dgst = {"name": "Xray-linux-64.zip.dgst", "browser_download_url": f"{base}/Xray-linux-64.zip.dgst"}
    release = {"tag_name": tag, "html_url": f"https://github.com/XTLS/Xray-core/releases/tag/{tag}", "draft": False,
               "prerelease": False, "assets": [asset, dgst]}
    (host.releases / _name("https://api.github.com/repos/XTLS/Xray-core/releases/latest")).write_text(json.dumps(release))
    (host.releases / _name(asset["browser_download_url"])).write_bytes(data)
    (host.releases / _name(dgst["browser_download_url"])).write_text(f"MD5= 00\nSHA2-256= {dgst_sha or sha}\n")
    return data


def publish_hy2(host: CoreHost, *, tag: str = HY2_TAG, test: str = "0", broken: bool = False) -> bytes:
    data = f"version={tag.rsplit('v', 1)[-1]}\ntest={test}\n{'broken=1' if broken else ''}\n".encode()
    sha = hashlib.sha256(data).hexdigest()
    base = f"https://github.com/apernet/hysteria/releases/download/{quote(tag, safe='')}"
    asset = {"name": "hysteria-linux-amd64", "browser_download_url": f"{base}/hysteria-linux-amd64", "digest": f"sha256:{sha}"}
    sums = {"name": "hashes.txt", "browser_download_url": f"{base}/hashes.txt"}
    release = {"tag_name": tag, "html_url": f"https://github.com/apernet/hysteria/releases/tag/{tag}", "draft": False,
               "prerelease": False, "assets": [asset, sums]}
    (host.releases / _name("https://api.github.com/repos/apernet/hysteria/releases/latest")).write_text(json.dumps(release))
    (host.releases / _name(asset["browser_download_url"])).write_bytes(data)
    (host.releases / _name(sums["browser_download_url"])).write_text(
        f"{'0' * 64}  build/hysteria-linux-arm64\n{sha}  build/hysteria-linux-amd64\n")
    return data


@pytest.fixture
def host(tmp_path: Path) -> CoreHost:
    return CoreHost(tmp_path)


def _update(host: CoreHost, run_id: int, component: str = "xray") -> list[dict[str, Any]]:
    events = run_phase(host, run_id, "core", "plan", f"component={component}")
    assert outcome(events) == "planned", events
    return run_phase(host, run_id, "core", "execute", f"component={component}")


def _plan_text(events: list[dict[str, Any]]) -> str:
    return str(next(e for e in events if e["event"] == "plan")["text"])


# --------------------------------------------------------------------------- #
# Xray
# --------------------------------------------------------------------------- #
def test_the_plan_names_the_release_its_changelog_and_the_checked_sha(host: CoreHost) -> None:
    data = publish_xray(host)
    events = run_phase(host, 50, "core", "plan", "component=xray")
    assert outcome(events) == "planned", events
    text = _plan_text(events)
    sha = hashlib.sha256(data).hexdigest()
    assert "installed: v25.10.15" in text and f"latest:    {XRAY_TAG}" in text
    assert f"https://github.com/XTLS/Xray-core/releases/tag/{XRAY_TAG}" in text
    assert f"{sha[:16]}… = the release's Xray-linux-64.zip.dgst = the digest GitHub's API reports" in text
    assert host.file("/var/lib/vpn-bot-wizard/core/50/Xray-linux-64.zip").read_bytes() == data, "staged for apply"


def test_an_update_tests_the_new_binary_before_the_swap_then_swaps_and_verifies(host: CoreHost) -> None:
    publish_xray(host)
    events = _update(host, 51)
    assert outcome(events) == "succeeded", events
    assert host.file("/usr/local/bin/xray").read_text() == "version=26.1.0\ntest=0\n"
    assert host.file("/usr/local/share/xray/geoip.dat").read_text() == "geoip-new"
    calls = host.calls.read_text()
    assert calls.index("xray run -test -config /usr/local/etc/xray/config.json") < calls.index("systemctl restart xray")
    core = [e for e in events if e["event"] == "core"]
    assert core and core[-1]["version"] == XRAY_TAG and core[-1]["previous"] == "v25.10.15"
    levels = {(lvl, key) for lvl, key, _t in items(events)}
    assert {("green", "version"), ("green", "listen"), ("green", "s_client"), ("green", "handshake")} <= levels
    assert not host.file("/var/lib/vpn-bot-wizard/core/51").exists(), "the staging directory is gone"
    # The old binary and geo files are in the run's backup; no temporary file is left next to the binary.
    assert list(host.file("/var/lib/vpn-bot-wizard/backups/51").glob("backup-*.tar.gz"))
    assert not [p for p in host.file("/usr/local/bin").iterdir() if ".wizard-" in p.name]


def test_the_new_binary_refusing_the_live_config_changes_nothing(host: CoreHost) -> None:
    publish_xray(host, data=_xray_zip(test="1"))
    events = _update(host, 52)
    assert outcome(events) in ("rolled_back", "failed"), events
    assert host.file("/usr/local/bin/xray").read_text() == "version=25.10.15\ntest=0\n"
    assert host.file("/usr/local/share/xray/geoip.dat").read_text() == "geoip-old"
    assert "systemctl restart xray" not in host.calls.read_text()
    result = [e for e in events if e["event"] == "result" and e.get("verdict") == "failed"][0]
    assert "refused BEFORE the swap" in result["text"]


def test_a_unit_that_does_not_come_back_gets_the_old_binary_back(host: CoreHost) -> None:
    publish_xray(host)
    # Through the launcher's real runner (`vpn-bot-wizard run`): the contract end to end.
    run_phase(host, 53, "core", "plan", "component=xray", launcher=True)
    host.set("unit-state", "failed")
    events = run_phase(host, 53, "core", "execute", "component=xray", launcher=True)
    assert outcome(events) == "failed", events  # the rollback's own restart finds the unit dead too
    assert host.file("/usr/local/bin/xray").read_text() == "version=25.10.15\ntest=0\n", "the backup was put back"
    assert host.file("/usr/local/share/xray/geosite.dat").read_text() == "geosite-old"


def test_a_handshake_that_passed_before_and_fails_after_rolls_back(host: CoreHost) -> None:
    publish_xray(host, data=_xray_zip(broken=True))
    events = _update(host, 54)
    assert outcome(events) == "rolled_back", events
    assert ("red", "handshake") in {(lvl, key) for lvl, key, _t in items(events)}
    assert host.file("/usr/local/bin/xray").read_text() == "version=25.10.15\ntest=0\n"


@pytest.mark.parametrize(("dgst_sha", "api_sha", "why"), [
    ("f" * 64, "same", "the release's Xray-linux-64.zip.dgst says"),
    (None, "e" * 64, "GitHub's API reports the digest"),
])
def test_a_download_whose_sha_does_not_match_is_refused(host: CoreHost, dgst_sha: str | None, api_sha: str, why: str) -> None:
    publish_xray(host, dgst_sha=dgst_sha, api_sha=api_sha)
    events = run_phase(host, 55, "core", "plan", "component=xray")
    assert outcome(events) == "failed"
    assert why in _plan_text(events)
    assert not host.file("/var/lib/vpn-bot-wizard/core/55/Xray-linux-64.zip").exists()


def test_no_api_digest_is_a_warning_not_a_refusal(host: CoreHost) -> None:
    publish_xray(host, api_sha=None)
    events = run_phase(host, 56, "core", "plan", "component=xray")
    assert outcome(events) == "planned"
    assert "reports no digest" in _plan_text(events)


def test_offline_is_a_refused_plan(host: CoreHost) -> None:
    events = run_phase(host, 57, "core", "plan", "component=xray")
    assert outcome(events) == "failed"
    assert "cannot be read: offline" in _plan_text(events)


@pytest.mark.parametrize("tag", ["v25.10.15", "v25.9.1"])
def test_the_latest_or_older_is_nothing_to_do(host: CoreHost, tag: str) -> None:
    publish_xray(host, tag=tag)
    events = run_phase(host, 58, "core", "plan", "component=xray")
    plan = next(e for e in events if e["event"] == "plan")
    assert plan["noop"] is True and "Nothing to do" in plan["text"]


def test_assets_outside_the_release_are_refused(host: CoreHost) -> None:
    publish_xray(host)
    name = _name("https://api.github.com/repos/XTLS/Xray-core/releases/latest")
    release = json.loads((host.releases / name).read_text())
    release["assets"][0]["browser_download_url"] = "https://evil.example/Xray-linux-64.zip"
    (host.releases / name).write_text(json.dumps(release))
    events = run_phase(host, 59, "core", "plan", "component=xray")
    assert outcome(events) == "failed" and "outside github.com/XTLS/Xray-core" in _plan_text(events)


# --------------------------------------------------------------------------- #
# Hysteria2
# --------------------------------------------------------------------------- #
# The live config's listeners (tests/reality_fakes.py: ``listen: :443``, trafficStats on 9999).
LIVE_HY2_PORTS = frozenset({443, 9999})


def _listen_ports(config: str) -> set[int]:
    """The ports of every ``listen:`` line of a hysteria config, as numbers."""
    return {int(ln.rsplit(":", 1)[1]) for ln in config.splitlines() if ln.strip().startswith("listen:")}


@pytest.mark.parametrize(
    ("config", "taken"),
    [
        # The check config CI got (run 46877822865): a free port that merely STARTS with 443.
        ("listen: 127.0.0.1:44339\ntrafficStats:\n  listen: 127.0.0.1:48211\n", set()),
        ("listen: 127.0.0.1:59999\ntrafficStats:\n  listen: 127.0.0.1:4430\n", set()),
        ("listen: :443\ntrafficStats:\n  listen: 127.0.0.1:48211\n", {443}),
        ("listen: 127.0.0.1:44339\ntrafficStats:\n  listen: 127.0.0.1:9999\n", {9999}),
    ],
)
def test_a_live_listener_is_told_by_its_port_not_by_a_substring(config: str, taken: set[int]) -> None:
    assert _listen_ports(config) & LIVE_HY2_PORTS == taken


def test_hysteria_checks_its_config_on_loopback_then_swaps(host: CoreHost) -> None:
    publish_hy2(host)
    events = _update(host, 60, "hysteria2")
    assert outcome(events) == "succeeded", events
    assert host.file("/usr/local/bin/hysteria").read_text().startswith("version=2.9.0")
    checked = (host.bin.parent / "hy2-check.yaml").read_text()
    listens = [ln.strip() for ln in checked.splitlines() if "listen:" in ln]
    assert len(listens) == 2 and all(ln.split(": ", 1)[1].startswith("127.0.0.1:") for ln in listens), checked
    # Compared as port numbers: the free loopback port is random and may well be 443xx or
    # x9999 — a substring check failed on 127.0.0.1:44339.
    assert not _listen_ports(checked) & LIVE_HY2_PORTS, f"a listener of the running server is taken: {checked}"
    assert ("green", "handshake") in {(lvl, key) for lvl, key, _t in items(events)}
    assert "systemctl restart hysteria-server.service" in host.calls.read_text()


def test_hysteria_refusing_the_config_changes_nothing(host: CoreHost) -> None:
    publish_hy2(host, test="1")
    events = _update(host, 61, "hysteria2")
    assert outcome(events) in ("rolled_back", "failed"), events
    assert host.file("/usr/local/bin/hysteria").read_text().startswith("version=2.8.2")
    assert "systemctl restart hysteria-server.service" not in host.calls.read_text()


def test_hysteria_that_stops_answering_after_the_swap_rolls_back(host: CoreHost) -> None:
    publish_hy2(host, broken=True)
    events = _update(host, 62, "hysteria2")
    assert outcome(events) == "rolled_back", events
    assert host.file("/usr/local/bin/hysteria").read_text().startswith("version=2.8.2")


# --------------------------------------------------------------------------- #
# The self-check's update item: yellow, never red
# --------------------------------------------------------------------------- #
def _selfcheck(host: CoreHost, run_id: int) -> dict[str, tuple[str, str]]:
    events = run_phase(host, run_id, "selfcheck", "execute")
    return {key: (lvl, text) for lvl, key, text in items(events) if key.startswith("core:")}


def test_selfcheck_reports_an_available_update_in_yellow(host: CoreHost) -> None:
    publish_xray(host)
    publish_hy2(host, tag="app/v2.8.2")
    got = _selfcheck(host, 70)
    assert got["core:xray"][0] == "yellow" and f"an update is available: {XRAY_TAG}" in got["core:xray"][1]
    assert got["core:hysteria2"] == ("green", "hysteria2 app/v2.8.2: the latest release")
    cache = json.loads(host.file("/var/lib/vpn-bot-wizard/core-releases.json").read_text())
    assert cache["tags"] == {"xray": XRAY_TAG, "hysteria2": "app/v2.8.2"}


def test_selfcheck_offline_is_green_with_the_reason(host: CoreHost) -> None:
    got = _selfcheck(host, 71)
    assert {lvl for lvl, _t in got.values()} == {"green"}
    assert "the latest release is unknown: GitHub unreachable" in got["core:xray"][1]


def test_selfcheck_flags_a_binary_that_is_not_the_pinned_one(host: CoreHost) -> None:
    publish_xray(host, tag="v25.10.15")
    publish_hy2(host, tag="app/v2.8.2")
    host.set_pin({"xray": "v26.1.0"})
    got = _selfcheck(host, 72)
    assert got["core:xray"][0] == "yellow" and "the bot pinned v26.1.0" in got["core:xray"][1]
    assert "red" not in {lvl for lvl, _t in got.values()}
