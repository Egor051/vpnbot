
from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal

from adapters.shell_runner import (
    COMMAND_NOT_FOUND_RETURNCODE,
    COMMAND_NOT_FOUND_STDERR,
    TIMEOUT_RETURNCODE,
    TIMEOUT_STDERR,
    ShellRunner,
)
from services.backend_health import BackendHealthStatus
from utils.redact import redact

if TYPE_CHECKING:
    from services.backend_health import BackendHealth

HealthStatus = Literal["ok", "warning", "degraded", "failed"]

_STATUS_RANK: dict[HealthStatus, int] = {"ok": 0, "warning": 1, "degraded": 2, "failed": 3}


@dataclass(frozen=True, slots=True)
class HealthCheckItem:
    name: str
    status: HealthStatus
    severity: Literal["info", "warning", "critical"]
    message: str
    details: str = field(default="")


@dataclass(frozen=True, slots=True)
class HealthCheckResult:
    overall: HealthStatus
    checks: tuple[HealthCheckItem, ...]
    timestamp: str


def aggregate_status(statuses: list[HealthStatus]) -> HealthStatus:
    """Return the most severe status from the given list."""
    if not statuses:
        return "ok"
    return max(statuses, key=lambda s: _STATUS_RANK[s])


def build_result(checks: list[HealthCheckItem]) -> HealthCheckResult:
    """Combine individual health checks into an overall timestamped result."""
    overall = aggregate_status([c.status for c in checks])
    return HealthCheckResult(
        overall=overall,
        checks=tuple(checks),
        timestamp=datetime.now(timezone.utc).isoformat(),
    )


def check_bot_non_root(*, xray_api_mode: bool = False) -> HealthCheckItem:
    """Check that the bot process is not running as root."""
    if os.name != "posix":
        return HealthCheckItem(
            name="bot_runtime",
            status="warning",
            severity="warning",
            message="Non-POSIX: cannot check process UID",
        )
    uid = os.getuid()
    if uid == 0:
        if xray_api_mode:
            return HealthCheckItem(
                name="bot_runtime",
                status="warning",
                severity="warning",
                message="Bot running as root — expected for XRAY_APPLY_MODE=api",
            )
        return HealthCheckItem(
            name="bot_runtime",
            status="failed",
            severity="critical",
            message="Bot running as root — must run as vpn-bot in production",
        )
    if xray_api_mode:
        return HealthCheckItem(
            name="bot_runtime",
            status="degraded",
            severity="warning",
            message=f"XRAY_APPLY_MODE=api requires root but running as uid={uid} — Xray apply operations will fail",
        )
    return HealthCheckItem(
        name="bot_runtime",
        status="ok",
        severity="info",
        message=f"Non-root OK (uid={uid})",
    )


def check_helper_mode(enabled: bool, *, xray_api_mode: bool = False) -> HealthCheckItem:
    """Report whether privilege helper mode is enabled."""
    if enabled:
        return HealthCheckItem(
            name="helper_mode",
            status="ok",
            severity="info",
            message="PRIVILEGE_HELPERS_ENABLED=true",
        )
    if xray_api_mode:
        return HealthCheckItem(
            name="helper_mode",
            status="warning",
            severity="warning",
            message="PRIVILEGE_HELPERS_ENABLED=false — OK for XRAY_APPLY_MODE=api",
        )
    return HealthCheckItem(
        name="helper_mode",
        status="warning",
        severity="warning",
        message="PRIVILEGE_HELPERS_ENABLED=false — apply operations will fail without sudo helpers",
    )


def check_backends(statuses: tuple[BackendHealthStatus, ...]) -> list[HealthCheckItem]:
    """Convert backend health statuses into health check items."""
    items: list[HealthCheckItem] = []
    for s in statuses:
        if s.uninstalled:
            items.append(
                HealthCheckItem(
                    name=f"backend_{s.backend_type.value}",
                    status="ok",
                    severity="info",
                    message=f"{s.label}: UNINSTALLED (removed from the server)",
                )
            )
        elif s.degraded:
            items.append(
                HealthCheckItem(
                    name=f"backend_{s.backend_type.value}",
                    status="degraded",
                    severity="warning",
                    message=f"{s.label}: DEGRADED",
                    details=redact(s.reason) if s.reason else "",
                )
            )
        else:
            items.append(
                HealthCheckItem(
                    name=f"backend_{s.backend_type.value}",
                    status="ok",
                    severity="info",
                    message=f"{s.label}: OK",
                )
            )
    return items


async def check_sqlite_quick(db: Any) -> HealthCheckItem:
    """Run SQLite PRAGMA quick_check and report the result."""
    try:
        cursor = await db.conn.execute("PRAGMA quick_check")
        row = await cursor.fetchone()
        result = str(row[0]) if row else ""
        if result == "ok":
            return HealthCheckItem(
                name="db_sqlite",
                status="ok",
                severity="info",
                message="SQLite PRAGMA quick_check: ok",
            )
        return HealthCheckItem(
            name="db_sqlite",
            status="failed",
            severity="critical",
            message="SQLite PRAGMA quick_check: failed",
            details=result[:120],
        )
    except Exception as exc:
        return HealthCheckItem(
            name="db_sqlite",
            status="failed",
            severity="critical",
            message=f"SQLite quick_check error: {type(exc).__name__}",
        )


# How long one `systemctl is-active` may take. The diagnostics screen waits for every
# check, so a hung systemd/D-Bus must surface as a warning, not as a screen that never
# answers.
SERVICE_CHECK_TIMEOUT_SECONDS = 10.0


async def check_service_active(service_name: str, *, shell: ShellRunner | None = None) -> HealthCheckItem:
    """Check whether a systemd service is currently active."""
    name = f"service_{service_name}"
    if os.name != "posix":
        return HealthCheckItem(
            name=name,
            status="warning",
            severity="warning",
            message=f"{service_name}: systemctl check skipped (non-POSIX)",
        )
    runner = shell or ShellRunner()
    try:
        result = await runner.run(
            ["systemctl", "is-active", "--quiet", "--", service_name],
            timeout=SERVICE_CHECK_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        return HealthCheckItem(
            name=name,
            status="warning",
            severity="warning",
            message=f"{service_name}: systemctl check failed ({type(exc).__name__})",
        )
    if result.returncode == COMMAND_NOT_FOUND_RETURNCODE and result.stderr == COMMAND_NOT_FOUND_STDERR:
        return HealthCheckItem(
            name=name,
            status="warning",
            severity="warning",
            message=f"{service_name}: systemctl not found",
        )
    if result.returncode == TIMEOUT_RETURNCODE and result.stderr == TIMEOUT_STDERR:
        return HealthCheckItem(
            name=name,
            status="warning",
            severity="warning",
            message=f"{service_name}: systemctl did not answer within {SERVICE_CHECK_TIMEOUT_SECONDS:.0f} s",
        )
    if result.returncode == 0:
        return HealthCheckItem(
            name=name,
            status="ok",
            severity="info",
            message=f"{service_name}: active",
        )
    return HealthCheckItem(
        name=name,
        status="degraded",
        severity="warning",
        message=f"{service_name}: not active (rc={result.returncode})",
    )


async def run_bot_health(
    *,
    backend_health: BackendHealth,
    db: Any,
    privilege_helpers_enabled: bool,
    xray_api_mode: bool = False,
    service_names: list[str],
    shell: ShellRunner | None = None,
) -> HealthCheckResult:
    """Run all on-demand bot health checks. Read-only. Never modifies config or restarts services."""
    checks: list[HealthCheckItem] = []
    checks.append(check_bot_non_root(xray_api_mode=xray_api_mode))
    checks.append(check_helper_mode(privilege_helpers_enabled, xray_api_mode=xray_api_mode))
    checks.extend(check_backends(backend_health.snapshot()))
    skipped = getattr(backend_health, "skipped_revocation_count", 0)
    if skipped:
        checks.append(
            HealthCheckItem(
                name="skipped_revocations",
                status="warning",
                severity="warning",
                message=f"Skipped revocations since last restart: {skipped}",
                details="Some automatic revocations were skipped while a backend was in trouble. Expired keys are revoked "
                "at the next expiry check; keys named in anomaly alerts are revoked from their card.",
            )
        )
    sqlite_result, *service_results = await asyncio.gather(
        check_sqlite_quick(db),
        *(check_service_active(name, shell=shell) for name in service_names),
    )
    checks.append(sqlite_result)
    checks.extend(service_results)
    return build_result(checks)
