"""«⬆️ Xray / Hysteria2» — scripts/wizard/vpn-bot-wizard-core (docs/core-update.md) end to end on a fake
host (tests/reality_fakes.py), and the self-check's update item.

No network: GitHub's API answers and the release assets are FIXTURE FILES the lib reads every URL
from under the test seam (VPN_BOT_WIZARD_SELFTEST_RELEASES, lib.fixture_name); a missing fixture is
"offline". The fake binaries are text files (``version=… test=… broken=…``) the stubs read.

* The plan downloads and checks the asset (the release's .dgst / hashes.txt AND the API's digest).
* apply tests the NEW binary with the live config BEFORE the swap — refused: nothing changes.
* After the swap a failure (the unit, the handshake that passed before) puts the old binary back.
* The self-check: an update available, a binary that is not the pinned one — yellow, never red.
* Any version (a prerelease, a downgrade), refused below a floor of a feature the live config
  uses; the replaced binary KEPT (the newest ``keep``) and a rollback to it without a download.
* verify: the binary the unit runs, Xray's API, the journal since the restart — red rolls back.
* Xray's geodata: a button of its own, never part of a core's update.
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
from test_wizard_helpers import WIZ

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


def _release_files(host: CoreHost, repo: str, release: dict[str, Any], latest: bool) -> None:
    """GitHub's answers for *release*: /releases/tags/<tag> always, /releases/latest when *latest*."""
    tag = release["tag_name"]
    (host.releases / _name(f"https://api.github.com/repos/{repo}/releases/tags/{quote(tag, safe='')}")).write_text(json.dumps(release))
    if latest:
        (host.releases / _name(f"https://api.github.com/repos/{repo}/releases/latest")).write_text(json.dumps(release))


def publish_xray(host: CoreHost, *, tag: str = XRAY_TAG, data: bytes | None = None, dgst_sha: str | None = None,
                 api_sha: str | None = "same", prerelease: bool = False, latest: bool = True) -> bytes:
    data = data if data is not None else _xray_zip(version=tag.lstrip("v"))
    sha = hashlib.sha256(data).hexdigest()
    base = f"https://github.com/XTLS/Xray-core/releases/download/{tag}"
    asset = {"name": "Xray-linux-64.zip", "browser_download_url": f"{base}/Xray-linux-64.zip",
             "digest": None if api_sha is None else f"sha256:{sha if api_sha == 'same' else api_sha}"}
    dgst = {"name": "Xray-linux-64.zip.dgst", "browser_download_url": f"{base}/Xray-linux-64.zip.dgst"}
    release = {"tag_name": tag, "html_url": f"https://github.com/XTLS/Xray-core/releases/tag/{tag}", "draft": False,
               "prerelease": prerelease, "assets": [asset, dgst]}
    _release_files(host, "XTLS/Xray-core", release, latest)
    (host.releases / _name(asset["browser_download_url"])).write_bytes(data)
    (host.releases / _name(dgst["browser_download_url"])).write_text(f"MD5= 00\nSHA2-256= {dgst_sha or sha}\n")
    return data


def publish_hy2(host: CoreHost, *, tag: str = HY2_TAG, test: str = "0", broken: bool = False, latest: bool = True) -> bytes:
    data = f"version={tag.rsplit('v', 1)[-1]}\ntest={test}\n{'broken=1' if broken else ''}\n".encode()
    sha = hashlib.sha256(data).hexdigest()
    base = f"https://github.com/apernet/hysteria/releases/download/{quote(tag, safe='')}"
    asset = {"name": "hysteria-linux-amd64", "browser_download_url": f"{base}/hysteria-linux-amd64", "digest": f"sha256:{sha}"}
    sums = {"name": "hashes.txt", "browser_download_url": f"{base}/hashes.txt"}
    release = {"tag_name": tag, "html_url": f"https://github.com/apernet/hysteria/releases/tag/{tag}", "draft": False,
               "prerelease": False, "assets": [asset, sums]}
    _release_files(host, "apernet/hysteria", release, latest)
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
    assert "installed: v25.10.15" in text and f"chosen:    {XRAY_TAG} — the changelog" in text
    assert f"https://github.com/XTLS/Xray-core/releases/tag/{XRAY_TAG}" in text
    assert f"{sha[:16]}… = the release's Xray-linux-64.zip.dgst = the digest GitHub's API reports" in text
    assert host.file("/var/lib/vpn-bot-wizard/core/50/Xray-linux-64.zip").read_bytes() == data, "staged for apply"


def test_an_update_tests_the_new_binary_before_the_swap_then_swaps_and_verifies(host: CoreHost) -> None:
    publish_xray(host)
    events = _update(host, 51)
    assert outcome(events) == "succeeded", events
    assert host.file("/usr/local/bin/xray").read_text() == "version=26.1.0\ntest=0\n"
    # A core's update never touches the geodata: «🌍 geodata Xray» is a button of its own.
    assert host.file("/usr/local/share/xray/geoip.dat").read_text() == "geoip-old"
    calls = host.calls.read_text()
    assert calls.index("xray run -test -config /usr/local/etc/xray/config.json") < calls.index("systemctl restart xray")
    core = [e for e in events if e["event"] == "core"]
    assert core and core[-1]["version"] == XRAY_TAG and core[-1]["previous"] == "v25.10.15"
    levels = {(lvl, key) for lvl, key, _t in items(events)}
    assert {("green", "version"), ("green", "process"), ("green", "listen"), ("green", "api"), ("green", "s_client"),
            ("green", "journal"), ("green", "handshake")} <= levels
    assert not host.file("/var/lib/vpn-bot-wizard/core/51").exists(), "the staging directory is gone"
    # The old binary is in the run's backup and KEPT; no temporary file is left next to the binary.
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


@pytest.mark.parametrize("probe_delay", ["0", "1"], ids=["fast_host", "slow_host"])
def test_a_handshake_that_passed_before_and_fails_after_rolls_back(host: CoreHost, probe_delay: str) -> None:
    """``slow_host``: the client takes longer to start than the helper waits before s_client, as on
    he3 (the update to v3.8.0) — the second probe was given the first one's «ok»."""
    host.set("probe-delay", probe_delay)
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


# --------------------------------------------------------------------------- #
# Any version: a prerelease, a downgrade, the feature floors
# --------------------------------------------------------------------------- #
def _execute(host: CoreHost, run_id: int, *params: str) -> list[dict[str, Any]]:
    events = run_phase(host, run_id, "core", "plan", *params)
    assert outcome(events) == "planned", _plan_text(events)
    return run_phase(host, run_id, "core", "execute", *params)


def test_a_chosen_prerelease_is_installed_and_named_as_one(host: CoreHost) -> None:
    publish_xray(host)                                                      # the latest STABLE: v26.1.0
    publish_xray(host, tag="v26.2.0", prerelease=True, latest=False)
    events = run_phase(host, 80, "core", "plan", "component=xray", "version=v26.2.0")
    assert outcome(events) == "planned", _plan_text(events)
    text = _plan_text(events)
    assert "chosen:    v26.2.0 — a PRE-RELEASE" in text and "is a PRE-RELEASE" in text
    events = run_phase(host, 80, "core", "execute", "component=xray", "version=v26.2.0")
    assert outcome(events) == "succeeded", events
    assert host.file("/usr/local/bin/xray").read_text().startswith("version=26.2.0")


def test_without_a_version_the_plan_never_takes_a_prerelease(host: CoreHost) -> None:
    """/releases/latest answering a prerelease is refused: «the latest» means the latest stable."""
    publish_xray(host, tag="v26.2.0", prerelease=True)
    events = run_phase(host, 81, "core", "plan", "component=xray")
    assert outcome(events) == "failed" and "a draft or a prerelease" in _plan_text(events)


def test_a_downgrade_is_a_warning_and_goes_through(host: CoreHost) -> None:
    publish_xray(host, tag="v25.9.0", latest=False)
    events = _execute(host, 82, "component=xray", "version=v25.9.0")
    assert outcome(events) == "succeeded", events
    plan = next(e for e in run_phase(host, 83, "core", "plan", "component=xray", "version=v25.9.0") if e["event"] == "plan")
    assert plan["noop"] is True, "v25.9.0 is installed now"
    assert host.file("/usr/local/bin/xray").read_text().startswith("version=25.9.0")
    first = _plan_text(host.events(82))
    assert "⚠ a DOWNGRADE: v25.10.15 → v25.9.0" in first


@pytest.mark.parametrize(("tag", "breaks"), [
    pytest.param("v25.1.30", "the XHTTP profiles the bot issues", id="below_the_xhttp_profiles"),
    pytest.param("v24.10.31", "the XHTTP profiles the bot issues", id="xhttp_but_not_its_profiles"),
    pytest.param("v24.9.5", "REALITY's target", id="below_reality_target"),
])
def test_a_version_below_a_feature_the_live_config_uses_is_refused(host: CoreHost, tag: str, breaks: str) -> None:
    publish_xray(host, tag=tag, latest=False)
    events = run_phase(host, 84, "core", "plan", "component=xray", f"version={tag}")
    assert outcome(events) == "failed"
    text = _plan_text(events)
    assert f"⛔ {tag} would break {breaks}" in text
    assert not host.file("/var/lib/vpn-bot-wizard/core/84").exists(), "nothing downloaded"


def test_hysteria_below_the_bbr_profile_its_config_uses_is_refused(host: CoreHost) -> None:
    host.write("/etc/hysteria/config.yaml", host.file("/etc/hysteria/config.yaml").read_text()
               + "congestion:\n  type: bbr\n  bbrProfile: conservative\n", 0o640)
    publish_hy2(host, tag="app/v2.7.1", latest=False)
    events = run_phase(host, 85, "core", "plan", "component=hysteria2", "version=app/v2.7.1")
    assert outcome(events) == "failed"
    assert "app/v2.7.1 would break congestion.bbrProfile" in _plan_text(events)


def test_a_tag_of_the_other_core_is_refused(host: CoreHost) -> None:
    events = run_phase(host, 86, "core", "plan", "component=xray", "version=app/v2.9.0")
    assert outcome(events) == "failed" and "is not a xray release tag" in _plan_text(events)


def test_a_unit_that_does_not_give_the_capability_is_refused(host: CoreHost) -> None:
    publish_hy2(host)
    host.set("unit-show", "User=hysteria\nAmbientCapabilities=\n")
    events = run_phase(host, 87, "core", "plan", "component=hysteria2")
    assert outcome(events) == "failed"
    assert "without CAP_NET_BIND_SERVICE in AmbientCapabilities" in _plan_text(events)


# --------------------------------------------------------------------------- #
# The kept binaries: N newest, a rollback without a download
# --------------------------------------------------------------------------- #
def _kept(host: CoreHost) -> list[str]:
    index = json.loads(host.file("/var/lib/vpn-bot-wizard/core-archive.json").read_text())
    return [e["version"] for e in index["xray"]]


def test_the_replaced_binary_is_kept_and_only_the_newest_n_stay(host: CoreHost) -> None:
    host.set_core_settings({"keep": 2})
    for run_id, tag in ((90, "v26.1.0"), (91, "v26.2.0"), (92, "v26.3.0")):
        publish_xray(host, tag=tag, latest=False)
        assert outcome(_execute(host, run_id, "component=xray", f"version={tag}")) == "succeeded"
    assert _kept(host) == ["v26.2.0", "v26.1.0"]
    folder = host.file("/var/lib/vpn-bot-wizard/core-archive/xray")
    assert len(list(folder.iterdir())) == 2, "the dropped binary's file is gone too"
    assert oct(folder.stat().st_mode & 0o777) == "0o700"
    index = host.file("/var/lib/vpn-bot-wizard/core-archive.json")
    assert oct(index.stat().st_mode & 0o777) == "0o644", "the bot lists it"
    entry = json.loads(index.read_text())["xray"][0]
    assert entry["sha256"] == hashlib.sha256(b"version=26.2.0\ntest=0\n").hexdigest() and entry["size"] == 22


def test_a_kept_binary_is_put_back_without_a_download(host: CoreHost) -> None:
    publish_xray(host)
    assert outcome(_update(host, 93)) == "succeeded"
    for fixture in host.releases.iterdir():        # offline from here on
        fixture.unlink()
    events = run_phase(host, 94, "core", "plan", "component=xray", "version=v25.10.15")
    assert outcome(events) == "planned", _plan_text(events)
    assert "KEPT" in _plan_text(events) and "no download" in _plan_text(events)
    events = run_phase(host, 94, "core", "execute", "component=xray", "version=v25.10.15")
    assert outcome(events) == "succeeded", events
    assert host.file("/usr/local/bin/xray").read_text() == "version=25.10.15\ntest=0\n"
    assert _kept(host)[0] == XRAY_TAG, "the binary it replaced is kept in its turn"


def test_a_kept_binary_that_changed_is_refused(host: CoreHost) -> None:
    publish_xray(host)
    assert outcome(_update(host, 95)) == "succeeded"
    kept = next(host.file("/var/lib/vpn-bot-wizard/core-archive/xray").iterdir())
    kept.write_text("version=25.10.15\ntest=0\ntampered=1\n")
    events = run_phase(host, 96, "core", "plan", "component=xray", "version=v25.10.15")
    assert outcome(events) == "failed" and "is not the file that was kept" in _plan_text(events)


# --------------------------------------------------------------------------- #
# verify: the running binary, the API, the journal
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(("sd_file", "content", "key"), [
    pytest.param("exe", "/usr/local/bin/xray (deleted)", "process", id="the_replaced_binary_still_runs"),
    pytest.param("api-down", "", "api", id="the_api_does_not_answer"),
    pytest.param("journal", "Started Xray Service.\npanic: runtime error: invalid memory address\n", "journal",
                 id="a_panic_in_the_journal"),
    pytest.param("journal", "xray.service: Main process exited, code=exited, status=23/n/a\n", "journal",
                 id="the_process_died"),
])
def test_a_red_verify_puts_the_old_binary_back(host: CoreHost, sd_file: str, content: str, key: str) -> None:
    publish_xray(host)
    host.set(sd_file, content)
    events = _update(host, 97)
    assert outcome(events) == "rolled_back", events
    assert ("red", key) in {(lvl, k) for lvl, k, _t in items(events)}
    assert host.file("/usr/local/bin/xray").read_text() == "version=25.10.15\ntest=0\n"


def test_the_journal_is_read_from_before_the_restart(host: CoreHost) -> None:
    """Codex, PR #414: the window began a second AFTER `systemctl restart` returned, so a start
    that failed at once (logged while systemctl still ran) was never read."""
    publish_xray(host)
    events = _update(host, 99)
    assert outcome(events) == "succeeded", events
    restarted = float((host.bin.parent / "restarted").read_text())
    [call] = [c for c in host.calls_of("journalctl") if " -u xray --since @" in c]
    since = float(call.split("--since @", 1)[1].split()[0])
    assert since < restarted


def test_the_old_process_stop_is_not_the_new_ones_failure(host: CoreHost) -> None:
    """What systemd logs before it starts the unit again is the replaced process's stop."""
    publish_xray(host)
    host.set("journal", "xray.service: Main process exited, code=killed, status=15/TERM\n"
                        "xray.service: Failed with result 'signal'.\nStarted Xray Service.\n")
    events = _update(host, 96)
    assert outcome(events) == "succeeded", events
    assert ("green", "journal") in {(lvl, k) for lvl, k, _t in items(events)}


def test_a_client_refused_in_the_journal_is_not_a_failure(host: CoreHost) -> None:
    publish_xray(host)
    host.set("journal", "2026/12/19 rejected proxy/vless/encoding: invalid request user id\n")
    events = _update(host, 98)
    assert outcome(events) == "succeeded", events


# --------------------------------------------------------------------------- #
# Xray's geodata: a button of its own
# --------------------------------------------------------------------------- #
GEO = {"geoip": ("v2fly/geoip", "geoip.dat"), "geosite": ("v2fly/domain-list-community", "dlc.dat")}


def publish_geo(host: CoreHost, *, geoip: str = "geoip-2026", geosite: str = "geosite-2026", bad_sum: bool = False) -> None:
    for key, (repo, asset_name) in GEO.items():
        data = (geoip if key == "geoip" else geosite).encode()
        sha = hashlib.sha256(data).hexdigest()
        tag = "202612190000"
        base = f"https://github.com/{repo}/releases/download/{tag}"
        asset = {"name": asset_name, "browser_download_url": f"{base}/{asset_name}", "digest": f"sha256:{sha}"}
        sums = {"name": f"{asset_name}.sha256sum", "browser_download_url": f"{base}/{asset_name}.sha256sum"}
        release = {"tag_name": tag, "draft": False, "prerelease": False, "assets": [asset, sums]}
        (host.releases / _name(f"https://api.github.com/repos/{repo}/releases/latest")).write_text(json.dumps(release))
        (host.releases / _name(asset["browser_download_url"])).write_bytes(data)
        (host.releases / _name(sums["browser_download_url"])).write_text(f"{'0' * 64 if bad_sum else sha}  {asset_name}\n")


def test_geodata_is_tested_with_xray_before_the_swap_then_swapped(host: CoreHost) -> None:
    publish_geo(host)
    events = _execute(host, 100, "component=geodata")
    assert outcome(events) == "succeeded", events
    assert host.file("/usr/local/share/xray/geoip.dat").read_text() == "geoip-2026"
    assert host.file("/usr/local/share/xray/geosite.dat").read_text() == "geosite-2026"
    assert host.file("/usr/local/bin/xray").read_text() == "version=25.10.15\ntest=0\n", "the binary is untouched"
    assert (host.bin.parent / "asset-tested").read_text() == "/var/lib/vpn-bot-wizard/core/100"
    assert not [e for e in events if e["event"] == "core"], "no version to pin"
    calls = host.calls.read_text()
    assert calls.index("xray run -test") < calls.index("systemctl restart xray")


def test_geodata_xray_refuses_changes_nothing(host: CoreHost) -> None:
    publish_geo(host, geoip="broken geoip")
    events = _execute(host, 101, "component=geodata")
    assert outcome(events) in ("rolled_back", "failed"), events
    assert host.file("/usr/local/share/xray/geoip.dat").read_text() == "geoip-old"
    assert "systemctl restart xray" not in host.calls.read_text()


def test_geodata_already_installed_is_nothing_to_do(host: CoreHost) -> None:
    publish_geo(host, geoip="geoip-old", geosite="geosite-old")
    plan = next(e for e in run_phase(host, 102, "core", "plan", "component=geodata") if e["event"] == "plan")
    assert plan["noop"] is True and "the installed geodata is the latest" in plan["text"]


def test_geodata_whose_checksum_does_not_match_is_refused(host: CoreHost) -> None:
    publish_geo(host, bad_sum=True)
    events = run_phase(host, 103, "core", "plan", "component=geodata")
    assert outcome(events) == "failed" and "geoip.dat.sha256sum says" in _plan_text(events)
    assert not host.file("/var/lib/vpn-bot-wizard/core/103").exists()


def test_a_failed_geodata_verify_puts_the_old_files_back(host: CoreHost) -> None:
    publish_geo(host)
    host.set("api-down", "")
    events = _execute(host, 104, "component=geodata")
    assert outcome(events) == "rolled_back", events
    assert host.file("/usr/local/share/xray/geoip.dat").read_text() == "geoip-old"


# --------------------------------------------------------------------------- #
# memory: the files are streamed, never held whole (a 1 GB host)
# --------------------------------------------------------------------------- #
# VmHWM, not getrusage's ru_maxrss: Linux folds the forked parent's (pytest's) RSS into the
# exec'd child's ru_maxrss; VmHWM is the peak of this process's own memory.
_PEAK_RUNNER = """\
import runpy, sys
from pathlib import Path
helper, out = sys.argv[1], Path(sys.argv[2])
sys.argv = [helper, *sys.argv[3:]]
try:
    runpy.run_path(helper, run_name="__main__")
finally:
    hwm = next(ln.split()[1] for ln in Path("/proc/self/status").read_text().splitlines() if ln.startswith("VmHWM:"))
    with out.open("a") as fh:
        fh.write(hwm + "\\n")
"""


def _publish_sparse_geo(host: CoreHost, size: int) -> None:
    """The two geodata assets as SPARSE files of *size* zero bytes (nothing in RAM, little on disk)."""
    chunk = bytes(1 << 20)
    digest = hashlib.sha256()
    for _ in range(size >> 20):
        digest.update(chunk)
    sha = digest.hexdigest()
    for repo, asset_name in GEO.values():
        tag = "202612190000"
        base = f"https://github.com/{repo}/releases/download/{tag}"
        asset = {"name": asset_name, "browser_download_url": f"{base}/{asset_name}", "digest": f"sha256:{sha}"}
        sums = {"name": f"{asset_name}.sha256sum", "browser_download_url": f"{base}/{asset_name}.sha256sum"}
        release = {"tag_name": tag, "draft": False, "prerelease": False, "assets": [asset, sums]}
        (host.releases / _name(f"https://api.github.com/repos/{repo}/releases/latest")).write_text(json.dumps(release))
        with (host.releases / _name(asset["browser_download_url"])).open("wb") as fh:
            fh.truncate(size)
        (host.releases / _name(sums["browser_download_url"])).write_text(f"{sha}  {asset_name}\n")


def _geo_peak_kib(host: CoreHost, run_id: int) -> int:
    """The largest RSS (KiB) of the helper's own process over plan, apply and verify."""
    runner = host.root.parent / "peak_runner.py"
    runner.write_text(_PEAK_RUNNER)
    peaks = host.root.parent / f"peaks-{run_id}"
    for step in ("plan", "apply", "verify"):
        done = host.run([str(runner), str(WIZ / "vpn-bot-wizard-core"), str(peaks), step, "--run", str(run_id),
                         "--param", "component=geodata"])
        assert done.returncode == 0, (step, done.stdout[-2000:], done.stderr[-2000:])
    return max(int(line) for line in peaks.read_text().split())


def test_geodata_is_streamed_never_held_whole(host: CoreHost) -> None:
    """Codex, PR #414: the plan kept both files in RAM (up to 64 MiB each), the apply read them back
    whole and held them while xray tested the config. 20 MiB each must not grow the helper's peak
    RSS by anything like their size: they go through 1 MiB chunks."""
    publish_geo(host)
    small = _geo_peak_kib(host, 140)
    _publish_sparse_geo(host, 20 << 20)
    large = _geo_peak_kib(host, 141)
    assert host.file("/usr/local/share/xray/geoip.dat").stat().st_size == 20 << 20
    assert large - small < 12 << 10, f"the helper's peak grew by {(large - small) >> 10} MiB for 2 × 20 MiB of geodata"
