"""The admin's screens that show what a program answered, in Russian: diagnostics, the proxies,
a deploy that failed, the host check's alert, WARP and its sources, an anomaly alert.

The same rule as in tests/test_russian_screens.py: no English word outside a command, a value in
<code>, the collapsed «Технические подробности» and i18n/keep_english.txt; no Russian one in the
English interface.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from bot.availability import FULL_AVAILABILITY
from bot.deploy_views import deploy_failure_text, deploy_warnings_text
from bot.formatters import proxy_admin_combined_text, system_diagnostics_text, user_proxy_stats_text
from bot.handlers.admin_warp import warp_main_text, warp_settings_text
from bot.handlers.admin_warp_split_sources import _history_line, _source_lines
from i18n import use_locale
from models.dto import (
    ProxyAccessStatsItem,
    ProxyActiveAccessRef,
    ProxyAdminStats,
    ProxyAdminUserStats,
    ProxyLifecycleStats,
    ProxyRuntimeStats,
    ProxyUserStats,
)
from models.enums import ProxyAccessStatus, ProxyAccessType, VpnKeyType
from services.anomaly_detection import AnomalyDetectionService
from services.deploy_result import deploy_failure_from, deploy_warnings_from
from services.health import HealthCheckItem, HealthCheckResult, HealthStatus
from services.host_check import Finding, HostCheckReport, render_alert, render_cleared
from services.traffic_stats import _REASON_KEYS, reason_said
from test_russian_screens import _CYRILLIC_WORD, english_left, shown
from utils.formatting import h
from warp.feed_state import SplitRun, SplitSource
from warp.split_manager import SplitStatus
from warp.state import WarpState

AT = "2026-12-20T10:00:00+00:00"


def item(status: HealthStatus, message: str, details: str = "") -> HealthCheckItem:
    return HealthCheckItem(name="x", status=status, severity="warning", message=message, details=details)


def diagnostics() -> str:
    return system_diagnostics_text(HealthCheckResult(overall="failed", timestamp=AT, checks=(
        item("warning", "Bot running as root — must run as vpn-bot in production"),
        item("failed", "XRAY_APPLY_MODE=api requires root but running as uid=998 — Xray apply operations will fail"),
        item("ok", "PRIVILEGE_HELPERS_ENABLED=true"),
        item("failed", "PRIVILEGE_HELPERS_ENABLED=false — apply operations will fail without sudo helpers"),
        item("failed", "AmneziaWG: DEGRADED", details="startup reconciliation failed"),
        item("ok", "Xray: OK"),
        item("ok", "SOCKS5: UNINSTALLED (removed from the server)"),
        item("failed", "SQLite PRAGMA quick_check: failed", details="row 12 missing from index idx_keys"),
        item("failed", "nginx.service: not active (rc=3)"),
        item("warning", "xray.service: systemctl did not answer within 5 s"),
        item("warning", "Skipped revocations since last restart: 2",
                  details="Some automatic revocations were skipped while a backend was in trouble. Expired keys are revoked at the next expiry check; keys named in anomaly alerts are revoked from their card."),
    )), disabled_modules=[])


def _access(access_type: ProxyAccessType, status: ProxyAccessStatus, number: int) -> ProxyAccessStatsItem:
    return ProxyAccessStatsItem(
        id=number, owner_user_id=100, username="user", access_type=access_type, status=status, created_at=AT, updated_at=AT,
        activated_at=AT, last_shown_at=AT, revoked_at=None, deleted_at=None, host="203.0.113.43", port=8443,
        login=None, mtproto_mode="managed", mtproto_source=None)


def proxy_user() -> str:
    return user_proxy_stats_text(ProxyUserStats(owner_user_id=100, accesses=(
        _access(ProxyAccessType.SOCKS5, ProxyAccessStatus.ACTIVE, 1), _access(ProxyAccessType.MTPROTO, ProxyAccessStatus.ACTIVE, 2),
        _access(ProxyAccessType.MTPROTO, ProxyAccessStatus.APPLY_FAILED, 3))), FULL_AVAILABILITY)


def proxy_admin() -> str:
    counts = dict.fromkeys(ProxyAccessStatus, 1)
    return proxy_admin_combined_text(
        ProxyLifecycleStats(socks5_issued=2, socks5_active=1, socks5_revoked=1, mtproto_issued=2, mtproto_active=1, mtproto_deactivated=1,
                            mtproto_managed_issued=1, mtproto_legacy_static=1),
        ProxyAdminStats(
            total_accesses=4, active_total=2, active_socks5=1, active_mtproto=1, apply_failed=1, revoked=1, deleted=1, pending=1,
            users_with_active_proxies=1, last_issued_at=AT, last_failed_at=AT,
            type_status_counts={ProxyAccessType.SOCKS5: counts, ProxyAccessType.MTPROTO: counts}, mtproto_mode_counts={"managed": 1},
            users=(ProxyAdminUserStats(100, "user", 1, 1, 1, AT, (ProxyActiveAccessRef(1, ProxyAccessType.SOCKS5),)),), total_users=1,
            hidden_users=2,
            runtime=ProxyRuntimeStats(socks5_enabled=True, socks5_host="203.0.113.43", socks5_port=31337, socks5_systemd_active=True,
                                      mtproto_enabled=True, mtproto_port=8443, mtproto_port_listening=False,
                                      mtproto_runtime_secret_count=1, mtproto_secret_class="ee")),
        module_off=frozenset({"socks5"})).replace("@user", "")


def failed_deploy(**raw: Any) -> str:
    return deploy_failure_text(deploy_failure_from(raw))


def warnings() -> str:
    return deploy_warnings_text(deploy_warnings_from([
        {"code": "tests_unlimited", "text": "systemd-run is not here: the tests ran without a memory limit"},
        {"code": "brand_new", "text": "a finding this bot does not know yet"}]))


ROWS = [Finding("MISMATCH", "sysctl", "net.ipv4.ip_forward", "/etc/sysctl.d/90-vpn-bot.conf", "wants 1, the kernel has 0"),
        Finding("BEATEN", "sshd", "PasswordAuthentication", "/etc/ssh/sshd_config.d/10-x.conf", "10-x.conf:1 = yes beats no from 99-vpn-bot.conf"),
        Finding("LATENT", "sysctl", "net.core.rmem_max", "-", "a later file sets it too")]
HOST = HostCheckReport(generated_at=AT, role="main", findings=tuple(ROWS))
SOURCE = SplitSource(id=1, slug="google-cloud", title="A", url="http://203.0.113.9/x", kind="cidr_text", mode="subtract",
                     scope_slug="google-goog", enabled=True, include_in_list=False, refresh_interval_sec=3600,
                     last_success_ts=1797670000, last_status="error", last_error="HTTP 503")


def warp_history() -> str:
    decisions = ("applied", "queued", "nochange", "rejected", "failed")
    return "\n".join(_history_line(SplitRun(ts=1797670000, mode=mode, decision=decision, reason="streak:1/3",
                                            metrics={"prefixes_before": 10, "prefixes_after": 12}))
                     for mode in ("off", "observe", "review", "auto") for decision in decisions)


def anomaly_alert() -> str:
    """The alert on one key, taken where it goes to the admins."""
    sent: list[str] = []

    async def send(text: str) -> None:
        sent.append(text)

    async def no_revoke(*_: object, **__: object) -> tuple[bool, str]:
        return False, "the backend is unavailable"

    service: Any = object.__new__(AnomalyDetectionService)
    service.bot, service._concurrent_window_seconds, service._window_seconds = object(), 0, 3600
    service._auto_revoke_effective, service._send_alert_to_admins, service._try_auto_revoke = True, send, no_revoke
    key: Any = SimpleNamespace(id=13, key_type=VpnKeyType.XRAY, owner_user_id=100, username=None)
    asyncio.run(service._fire_alert(key, frozenset({"203.0.113.1"}), frozenset({"203.0.113.1", "198.51.100.1"})))
    return sent[0].replace("user_id=100", "")


SCREENS: dict[str, Callable[[], str]] = {
    "diagnostics": diagnostics,
    "proxy_user": proxy_user,
    "proxy_admin": proxy_admin,
    "deploy_health": lambda: failed_deploy(
        state="failed", reason="health", step="health", log="/var/log/vpn-bot-deploy.log",
        excerpt=["[deploy] vpn-bot did not become healthy within 60 s", "systemctl status vpn-bot"], message="deploy failed"),
    "deploy_old_agent": lambda: failed_deploy(state="failed", message="deploy.sh exited 1: something nobody has translated"),
    "deploy_warnings": warnings,
    "host_alert": lambda: render_alert(HOST, ROWS),
    "host_cleared": lambda: render_cleared(HOST),
    "warp_panel": lambda: warp_main_text(WarpState(config_installed=True), SplitStatus(True, "on", 10, 8, False),
                                         last_error="wg-quick: `out-warp' already exists"),
    "warp_settings": lambda: warp_settings_text(WarpState(config_installed=True, kill_switch=True)),
    "warp_sources": lambda: "\n".join(_source_lines([SOURCE])),
    "warp_history": warp_history,
    "anomaly": anomaly_alert,
    "traffic_reasons": lambda: "\n".join(h(reason_said(reason)) for reason in _REASON_KEYS),
}


@pytest.fixture(params=SCREENS, ids=str)
def screen(request: pytest.FixtureRequest) -> Callable[[], str]:
    return SCREENS[request.param]


def test_a_russian_screen_has_no_english(screen: Callable[[], str]) -> None:
    with use_locale("ru"):
        text = screen()
    assert not english_left(text), shown(text)[0]


def test_an_english_screen_has_no_russian(screen: Callable[[], str]) -> None:
    with use_locale("en"):
        text = screen()
    assert not _CYRILLIC_WORD.findall(shown(text)[0])


@pytest.mark.parametrize(("name", "source"), [
    pytest.param("diagnostics", "row 12 missing from index idx_keys", id="diagnostics"),
    pytest.param("deploy_health", "vpn-bot did not become healthy within 60 s", id="deploy"),
    pytest.param("deploy_old_agent", "something nobody has translated", id="old_agent"),
    pytest.param("deploy_warnings", "a finding this bot does not know yet", id="unknown_warning"),
    pytest.param("host_alert", "wants 1, the kernel has 0", id="host_check"),
    pytest.param("warp_panel", "already exists", id="warp"),
])
def test_the_cause_is_in_the_details(name: str, source: str) -> None:
    with use_locale("ru"):
        visible, details = shown(SCREENS[name]())
    assert source in details and source not in visible
