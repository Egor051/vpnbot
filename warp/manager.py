"""Facade orchestrating the WARP routing module.

``WarpManager`` is the single entry point used by the bot lifecycle (startup /
shutdown hooks) and the admin-panel handlers. It owns the interface/routes
helpers, the health monitor and the persisted state, and serialises every state
transition behind one lock so concurrent admin actions can't race.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from i18n import t
from adapters.privileged_helpers import (
    PrivilegedHelperRunner,
    cleanup_staging_path,
    write_private_staging_file,
)
from adapters.shell_runner import ShellRunner
from config.settings import Settings
from db.database import Database
from models.dto import ShellResult
from repositories.warp_settings import WarpSettingsRepository
from services.errors import ServiceError
from services.notices import with_ok
from services.service_text import error_said
from warp.constants import HANDSHAKE_FRESH_SECONDS, ROUTES_LIST
from warp.health import HealthSnapshot, WarpHealthMonitor, ping_interface
from warp.interface import WarpInterface
from warp.proxy_egress import read_tunnel_address
from warp.routes import WarpRoutes
from warp.state import WarpState

if TYPE_CHECKING:
    # Not at run time: the subscription's process imports this module (services/notices.py).
    from aiogram import Bot

logger = logging.getLogger(__name__)

_INSTALLED_ROUTES_RE = re.compile(r"Installed:\s*(\d+)\s+routes")


class WarpError(ServiceError):
    """User-facing WARP failure (shown verbatim in the admin panel)."""


# The alerts that need a hand; the rest say that it has passed.
TROUBLES = ("down", "degraded", "routes-missing")

# The unit that re-installs the WARP policy rules, the hysteria fwmark rule
# included, after something removed them (deploy/warp-routes-reassert.service).
_REASSERT_UNIT = "warp-routes-reassert.service"


def _bot_is_root() -> bool:
    """Whether the bot may restart systemd units itself (module-level for tests)."""
    return os.geteuid() == 0


class WarpManager:
    def __init__(self, *, db: Database, settings: Settings, shell: ShellRunner) -> None:
        self._settings = settings
        self._repo = WarpSettingsRepository(db)
        self._runner = PrivilegedHelperRunner(shell=shell, use_sudo=True)
        # Plain (non-sudo) runner for the read-only source-rule check. `ip rule show`
        # is an unprivileged NETLINK dump (no mutation, no sudo needed); in the default
        # root+api deploy the bot is root anyway. A failed/absent read yields None
        # ("no signal"), so this never escalates and never raises a false alarm.
        self._shell = shell
        self._config_path = settings.warp_config_path
        # The AWG client subnet is a SOURCE selector: the `ip rule from <subnet>` that
        # steers client traffic into the tunnel table. It is the primary rule a
        # networkd flush wipes, so the monitor watches for its presence.
        self._client_subnet = settings.awg_network
        self._interface_name = settings.warp_interface
        self._ping_target = settings.warp_ping_target
        self._install_helper = settings.warp_install_helper_path
        self._staging_dir = settings.warp_helper_staging_dir
        self._interface = WarpInterface(
            runner=self._runner,
            iface_helper=settings.warp_iface_helper_path,
            status_helper=settings.warp_status_helper_path,
            config_path=self._config_path,
            interface_name=self._interface_name,
        )
        self._routes = WarpRoutes(
            runner=self._runner,
            routes_helper=settings.warp_routes_helper_path,
            interface_name=self._interface_name,
        )
        self._observer_mode = settings.warp_monitor_observer_mode
        self._fail_window = settings.warp_monitor_fail_window_seconds
        self._recover_window = settings.warp_monitor_recover_window_seconds
        self._interval = settings.warp_monitor_interval_seconds
        self._fast_interval = settings.warp_monitor_fast_interval_seconds
        self._lock = asyncio.Lock()
        # Serialises every ip-route mutation (monitor-driven activate/deactivate and
        # the stop-time teardown) so they can never interleave into an indeterminate
        # routing state. Separate from ``_lock`` because the monitor's route callbacks
        # run outside the state lock.
        self._route_lock = asyncio.Lock()
        self._running = False
        # Operator kill-switch, loaded from persisted state on start and updated live
        # by ``set_kill_switch``. Read by the health monitor on every down latch.
        self._kill_switch = False
        self._monitor: WarpHealthMonitor | None = None
        self._last_error: str | None = None
        self.bot: Bot | None = None

    # ── read-only accessors ────────────────────────────────────────────────

    @property
    def last_error(self) -> str | None:
        return self._last_error

    async def is_enabled(self) -> bool:
        return (await self._repo.get()).enabled

    async def get_state(self) -> WarpState:
        """Return the current persisted state without running any new probe."""
        return await self._repo.get()

    async def reset_runtime_state(self) -> None:
        """Clear stale runtime columns on bot startup."""
        await self._repo.reset_runtime()

    # ── lifecycle ──────────────────────────────────────────────────────────

    async def start(self) -> None:
        async with self._lock:
            await self._start_locked()

    async def stop(self) -> None:
        async with self._lock:
            await self._stop_locked()

    async def enable(self) -> None:
        async with self._lock:
            await self._start_locked()
            await self._repo.set_enabled(True)

    async def disable(self) -> None:
        async with self._lock:
            await self._stop_locked()
            await self._repo.set_enabled(False)
            self._last_error = None

    async def restart(self) -> None:
        async with self._lock:
            await self._stop_locked()
            await self._start_locked()

    # ── the tunnel unit (observer mode) ────────────────────────────────────

    @property
    def observer_mode(self) -> bool:
        """systemd owns the interface and the routes; the bot only watches."""
        return self._observer_mode

    @property
    def interface_unit(self) -> str:
        """The systemd unit that brings the tunnel up in observer mode."""
        return f"awg-quick@{self._interface_name}.service"

    def can_restart_interface(self) -> bool:
        """Whether the bot can apply a new config to a systemd-owned tunnel.

        Observer mode only: there systemd owns ``awg-quick@<iface>``, so a new
        config takes effect when that unit restarts, not when the bot writes
        the file. The bot can do the restart only when it runs as root (the
        default deploy). The sudo helper mode grants no unit restart, and adding
        one would be a manual sudoers step on the host, so there the panel says
        what to run instead of offering a button (audit Z11-033).
        """
        return self._observer_mode and _bot_is_root()

    async def restart_interface(self) -> None:
        """Restart ``awg-quick@<iface>`` so the installed config takes effect.

        ``warp-routes.service`` is ``PartOf=`` that unit and the split service is
        ``PartOf=`` warp-routes, so systemd re-applies both. awg-quick's own
        teardown deletes every rule that points at its table, the hysteria
        fwmark rule too; the reassert unit puts it back now rather than at its
        next tick. Raises ``WarpError`` when the restart is unavailable or fails.
        """
        if not self.can_restart_interface():
            raise WarpError(t("warp_err_iface_restart_unavailable", unit=self.interface_unit))
        async with self._lock:
            result = await self._shell.run(
                ["systemctl", "restart", "--", self.interface_unit], timeout=60
            )
            if not result.ok:
                detail = (result.stderr or result.stdout or "no output").strip()[:200]
                said: dict[str, object] = {"unit": self.interface_unit, "detail": detail}
                error = WarpError(t("warp_err_iface_restart_failed", **said), key="warp_err_iface_restart_failed", params=said)
                self._last_error = error_said(error)
                logger.warning("WARP: restart of %s failed rc=%s: %s", self.interface_unit, result.returncode, detail)
                raise error
            self._last_error = None
            logger.info("WARP: %s restarted from the bot", self.interface_unit)
            reassert = await self._shell.run(
                ["systemctl", "start", "--no-block", "--", _REASSERT_UNIT], timeout=20
            )
            if not reassert.ok:
                # Not installed on this host, or not startable: its timer, where
                # there is one, gets to it on the next tick.
                logger.info("WARP: %s not started (rc=%s)", _REASSERT_UNIT, reassert.returncode)

    async def set_kill_switch(self, enabled: bool) -> None:
        """Persist the kill-switch flag and apply it to a running monitor live.

        When ON, a tunnel-down in legacy (non-observer) mode keeps the routes in
        place so masked traffic blackholes on the dead interface instead of leaking
        out the real server IP. Off by default. Takes effect immediately: the
        monitor reads ``self._kill_switch`` on every down-latch crossing, so no
        restart (and no tunnel blip) is needed.
        """
        async with self._lock:
            await self._repo.set_kill_switch(enabled)
            self._kill_switch = enabled
            logger.info("WARP kill-switch set to %s", "on" if enabled else "off")

    # ── config management ──────────────────────────────────────────────────

    async def install_config(self, config_text: str) -> int:
        """Install a validated config via the sudo helper; return the route count.

        If the module is running it is restarted so the new config takes effect
        immediately. Raises ``WarpError`` (shown to the admin) on helper failure.
        """
        async with self._lock:
            was_running = self._running
            if was_running:
                await self._stop_locked()
            try:
                routes_count = await self._run_install(config_text)
            except WarpError:
                if was_running:
                    with suppress(Exception):
                        await self._start_locked()
                raise
            await self._repo.update_config(
                config_path=str(self._config_path),
                interface_name=self._interface_name,
                routes_count=routes_count,
            )
            self._last_error = None
            logger.info("WARP config installed with %d route(s)", routes_count)
            if was_running:
                await self._start_locked()
            return routes_count

    async def delete_config(self) -> None:
        """Stop the module, disable it and forget the installed config."""
        async with self._lock:
            await self._stop_locked()
            result = await self._runner.run(self._install_helper, ["remove"])
            if not result.ok:
                error = _helper_error(result, "warp_err_remove_failed")
                self._last_error = error_said(error)
                logger.warning(
                    "WARP config file removal failed rc=%s: %s",
                    result.returncode,
                    result.stderr,
                )
                raise error
            await self._repo.set_enabled(False)
            await self._repo.clear_config()
            self._last_error = None
            logger.info("WARP config removed from disk and DB; module disabled")

    # ── internals (lock held) ──────────────────────────────────────────────

    async def _start_locked(self) -> None:
        if self._running:
            return
        if not WarpInterface.awg_quick_available():
            self._last_error = t("warp_err_awg_quick_missing")
            logger.warning("WARP start blocked: awg-quick binary not found")
            raise WarpError(self._last_error)
        state = await self._repo.get()
        if not state.config_present:
            self._last_error = t("warp_err_no_config")
            raise WarpError(self._last_error)
        self._kill_switch = state.kill_switch

        if self._observer_mode:
            await self._start_observer_locked()
            return

        # Clean up any stale interface left by a previous run before bringing it up.
        with suppress(Exception):
            await self._interface.down()
        up = await self._interface.up()
        if not up.ok:
            error = _helper_error(up, "warp_err_up_failed")
            self._last_error = error_said(error)
            logger.warning("WARP interface up failed rc=%s: %s", up.returncode, up.stderr)
            raise error

        added = await self._routes.add()
        routes_active = added.ok
        if not added.ok:
            logger.warning("WARP routes add failed rc=%s: %s", added.returncode, added.stderr)
            # Surface the half-applied state: the interface is up but no routes were
            # installed, so nothing is being masked. The monitor still starts and
            # will retry via _activate_routes once the tunnel is confirmed healthy.
            self._last_error = error_said(_helper_error(added, "warp_err_routes_not_installed"))
        else:
            self._last_error = None
        self._running = True

        probe_ok = await self._ping()
        if not probe_ok:
            logger.warning(
                "WARP: first tunnel probe failed immediately after up. "
                "Check that 'ping' binary has cap_net_raw+ep "
                "(run: getcap $(which ping)). Health monitor will continue trying."
            )

        handshake = await self._safe_handshake()
        await self._repo.update_runtime(
            tunnel_up=True,
            routes_active=routes_active,
            fail_streak=0,
            success_streak=0,
            last_handshake=handshake,
            last_check_ts=int(time.time()),
        )
        self._monitor = WarpHealthMonitor(
            ping=self._ping,
            activate_routes=self._activate_routes,
            deactivate_routes=self._deactivate_routes,
            on_update=self._on_health_update,
            on_tunnel_down=self._notify_tunnel_down,
            on_tunnel_recovered=self._notify_tunnel_recovered,
            on_degraded=self._notify_degraded,
            on_degraded_cleared=self._notify_degraded_cleared,
            # No source-rule detector in legacy mode: there the monitor OWNS the rules
            # (it adds/removes them on the up/down latch), so an external-wipe detector
            # would double-alert on a deliberate deactivate. It belongs in observer mode,
            # where systemd owns the rules and the bot is a pure observer.
            interval=self._interval,
            fast_interval=self._fast_interval,
            fail_window=self._fail_window,
            recover_window=self._recover_window,
            initial_routes_active=routes_active,
            kill_switch=lambda: self._kill_switch,
        )
        self._monitor.start()
        logger.info(
            "WARP module started: interface up, routes %s, kill-switch %s",
            "active" if routes_active else "inactive (fallback)",
            "on" if self._kill_switch else "off",
        )

    async def _start_observer_locked(self) -> None:
        """Start the monitor as a pure observer.

        The ``out-warp`` interface and its routes are owned by systemd
        (``awg-quick@out-warp`` + ``warp-routes.service``); the bot never brings the
        interface up or touches the routes. We only confirm the interface is up and
        launch the monitor with no-op route callbacks so a flaky probe can no longer
        tear down system-owned routing.
        """
        status = await self._interface.status()
        iface_up = status.ok
        if not iface_up:
            logger.warning(
                "WARP observer: interface %s does not appear to be up (awg show rc=%s). "
                "It is managed by systemd — run: systemctl enable --now awg-quick@out-warp",
                self._interface_name,
                status.returncode,
            )
        handshake = await self._safe_handshake()
        self._last_error = None
        self._running = True
        await self._repo.update_runtime(
            tunnel_up=iface_up,
            # Routes are owned by warp-routes.service, so the bot can only report a
            # best-effort signal: the interface being up. Don't assert an
            # unconditional "active" that could mask a failed warp-routes.service.
            routes_active=iface_up,
            fail_streak=0,
            success_streak=0,
            last_handshake=handshake,
            last_check_ts=int(time.time()),
        )
        self._monitor = WarpHealthMonitor(
            ping=self._ping,
            activate_routes=_noop_route,
            deactivate_routes=_noop_route,
            on_update=self._on_health_update,
            on_tunnel_down=self._notify_tunnel_down,
            on_tunnel_recovered=self._notify_tunnel_recovered,
            on_degraded=self._notify_degraded,
            on_degraded_cleared=self._notify_degraded_cleared,
            check_source_rules=self._check_source_rules,
            on_routes_missing=self._notify_routes_missing,
            on_routes_restored=self._notify_routes_restored,
            interval=self._interval,
            fast_interval=self._fast_interval,
            fail_window=self._fail_window,
            recover_window=self._recover_window,
            initial_routes_active=iface_up,
            observer_mode=True,
            kill_switch=lambda: self._kill_switch,
        )
        self._monitor.start()
        logger.info(
            "WARP module started in observer mode: interface and routes owned by systemd, "
            "monitor watching only (interface %s)",
            "up" if iface_up else "DOWN",
        )

    async def _stop_locked(self) -> None:
        # Hold the route lock across the whole teardown so an in-flight monitor
        # route op finishes first (or, if it was only waiting for the lock, is
        # cleanly cancelled before it starts) — its out-of-lock activate/deactivate
        # calls can never race this teardown into an indeterminate routing state.
        async with self._route_lock:
            if self._monitor is not None:
                await self._monitor.stop()
                self._monitor = None
            if self._observer_mode:
                # The interface and routes are owned by systemd — leave them untouched
                # so toggling the bot's monitor off never strands the tunnel or wipes
                # the policy rules (the exact failure that prompted observer mode).
                if self._running:
                    logger.info(
                        "WARP observer stopped: interface and routes left in place (owned by systemd)"
                    )
            elif self._running:
                removed = await self._routes.remove()
                if not removed.ok:
                    logger.warning("WARP routes remove failed rc=%s: %s", removed.returncode, removed.stderr)
                down = await self._interface.down()
                if not down.ok:
                    logger.warning("WARP interface down failed rc=%s: %s", down.returncode, down.stderr)
                logger.info("WARP module stopped: routes removed, interface down")
        was_running = self._running
        self._running = False
        if not was_running and await self._runtime_view_is_clean():
            # Never started (WARP off — every bot shutdown on such a host) and
            # nothing to reset: writing last_check_ts here changed vpn.db on every
            # stop, so a restart with nothing to change was never byte-identical.
            return
        await self._repo.update_runtime(
            tunnel_up=False,
            routes_active=False,
            fail_streak=0,
            success_streak=0,
            last_handshake=0,
            last_check_ts=int(time.time()),
        )

    async def _runtime_view_is_clean(self) -> bool:
        state = await self._repo.get()
        return not (
            state.tunnel_up or state.routes_active or state.fail_streak or state.success_streak or state.last_handshake
        )

    async def _run_install(self, config_text: str) -> int:
        staging_file = write_private_staging_file(
            self._staging_dir,
            prefix="warp-upload-",
            suffix=".conf",
            content=config_text,
        )
        try:
            result = await self._runner.run(self._install_helper, ["install", str(staging_file)])
        finally:
            cleanup_staging_path(staging_file)
        if not result.ok:
            error = _helper_error(result, "warp_err_install_failed")
            self._last_error = error_said(error)
            logger.warning("WARP config install failed rc=%s: %s", result.returncode, result.stderr)
            raise error
        return _count_routes(result.stdout)

    async def _ping(self) -> bool:
        if await ping_interface(self._ping_target, self._interface_name):
            return True
        # Fallback: the fixed ICMP target may sit outside the user's AllowedIPs or
        # filter ICMP. A recent WireGuard handshake still proves the tunnel is alive,
        # so honour it instead of stranding the routes in fallback on a false "down".
        handshake = await self._safe_handshake()
        now = int(time.time())
        fresh = handshake > 0 and (now - handshake) <= HANDSHAKE_FRESH_SECONDS
        if fresh:
            # The control plane is alive but the ICMP data-plane probe failed, so
            # actual routing through the tunnel is unverified. Log the divergence so a
            # blackholed data path is not silently hidden behind a fresh handshake.
            logger.debug(
                "WARP: ICMP probe to %s failed but a handshake %ds ago keeps the tunnel "
                "'up' — data-plane routing is unverified",
                self._ping_target,
                now - handshake,
            )
        return fresh

    async def _activate_routes(self) -> bool:
        """Install the routes; False when the helper failed (the monitor retries)."""
        async with self._route_lock:
            result = await self._routes.add()
        if not result.ok:
            logger.warning("WARP route restore failed rc=%s: %s", result.returncode, result.stderr)
        return result.ok

    async def _deactivate_routes(self) -> bool:
        """Remove the routes; False when the helper failed (the monitor retries)."""
        async with self._route_lock:
            result = await self._routes.remove()
        if not result.ok:
            logger.warning("WARP route removal (fallback) failed rc=%s: %s", result.returncode, result.stderr)
        return result.ok

    async def _on_health_update(self, snapshot: HealthSnapshot) -> None:
        handshake = await self._safe_handshake() if snapshot.tunnel_up else 0
        await self._repo.update_runtime(
            tunnel_up=snapshot.tunnel_up,
            routes_active=snapshot.routes_active,
            fail_streak=snapshot.fail_streak,
            success_streak=snapshot.success_streak,
            last_handshake=handshake,
            last_check_ts=int(time.time()),
        )

    async def _notify_tunnel_down(self) -> None:
        if self.bot is None:
            return
        if self._observer_mode:
            # Observer mode no longer manages routes, so don't promise anything about
            # them — just report the tunnel state. Routes stay in place (systemd owns
            # them); if the tunnel is truly down, traffic falls back via those rules.
            text = t("warp_alert_down_observer")
        elif self._kill_switch:
            text = t("warp_alert_down_killswitch")
        else:
            text = t("warp_alert_down_direct")
        await self._broadcast_admins(text, "down")

    async def _notify_tunnel_recovered(self) -> None:
        if self._observer_mode:
            text = t("warp_alert_recovered_observer")
        else:
            text = t("warp_alert_recovered_routes")
        await self._broadcast_admins(text, "recovered")

    async def _notify_degraded(self, loss: float) -> None:
        text = t("warp_alert_degraded", loss=round(loss * 100))
        await self._broadcast_admins(text, "degraded")

    async def _notify_degraded_cleared(self) -> None:
        text = t("warp_alert_degraded_cleared")
        await self._broadcast_admins(text, "degraded-cleared")

    async def _broadcast_admins(self, text: str, kind: str) -> None:
        if self.bot is None:
            return
        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

        rows = []
        if kind in TROUBLES:  # the text names them: the check, then its repair
            rows = [[InlineKeyboardButton(text=t("wizard_mode_selfcheck"), callback_data="wiz:start:selfcheck")],
                    [InlineKeyboardButton(text=t("btn_warp"), callback_data="admin:warp")]]
        keyboard = with_ok(InlineKeyboardMarkup(inline_keyboard=rows))
        for admin_id in self._settings.admin_ids:
            try:
                await self.bot.send_message(admin_id, text, reply_markup=keyboard)
            except Exception:
                logger.warning("Failed to send WARP %s alert to admin %d", kind, admin_id, exc_info=True)

    async def _check_source_rules(self) -> bool | None:
        """Report whether the WARP source `ip rule`s are installed (observer detector).

        Returns True when every expected ``from <src>`` policy rule is present, False
        when at least one is GONE (the systemd-networkd flush), and None when the check
        is indeterminate — ``ip`` missing, a non-zero read, or no tunnel IP to build the
        expected set from. None is "no signal": the monitor keeps its last known state
        and never alerts. Read-only: this never mutates or repairs the rules.
        """
        result = await self._shell.run(["ip", "-4", "rule", "show"], timeout=10)
        if result.returncode != 0:
            return None
        rules = result.stdout
        # Always expect the client-subnet rule; add the proxy (tunnel-IP) rule only
        # when a tunnel IP resolves — a config without an [Interface] Address installs
        # no proxy rule, so requiring it there would raise a false "missing".
        expected = [self._client_subnet]
        tunnel_ip = read_tunnel_address(self._config_path)
        if tunnel_ip:
            expected.append(tunnel_ip)
        for src in expected:
            if not _rule_present(rules, src):
                return False
        return True

    async def _notify_routes_missing(self) -> None:
        text = t("warp_alert_routes_missing")
        await self._broadcast_admins(text, "routes-missing")

    async def _notify_routes_restored(self) -> None:
        text = t("warp_alert_routes_restored")
        await self._broadcast_admins(text, "routes-restored")

    async def _safe_handshake(self) -> int:
        try:
            return await self._interface.latest_handshake()
        except Exception:
            logger.debug("WARP handshake read failed", exc_info=True)
            return 0


def _rule_present(rules_output: str, src: str) -> bool:
    """True when ``ip -4 rule show`` output carries a ``from <src>`` rule.

    Token-based (not substring) so ``172.16.0.2`` never matches ``172.16.0.20`` and a
    ``/24`` never matches a longer prefix — each rule line is like
    ``1000:\tfrom 10.0.0.0/24 lookup 51820``, so the src must appear as its own token
    on a line that also carries ``from``.
    """
    for line in rules_output.splitlines():
        tokens = line.split()
        if "from" in tokens and src in tokens:
            return True
    return False


async def _noop_route() -> None:
    """Route callback used in observer mode: systemd owns the routes, so do nothing."""
    return None


def _count_routes(stdout: str) -> int:
    """Count installed routes, preferring the routes.list file over helper output."""
    try:
        text = Path(ROUTES_LIST).read_text(encoding="utf-8")
    except OSError:
        text = ""
    count = sum(1 for line in text.splitlines() if line.strip() and not line.strip().startswith("#"))
    if count:
        return count
    match = _INSTALLED_ROUTES_RE.search(stdout)
    return int(match.group(1)) if match else 0


def _helper_error(result: ShellResult, key: str) -> WarpError:
    """The error *key* with what the helper printed: whole in the log, in the technical
    details of the message."""
    detail = (result.stderr or result.stdout or "").strip()
    if not detail:
        return WarpError(t(key), key=key)
    said: dict[str, object] = {"what": t(key), "detail": detail}
    return WarpError(t("warp_err_with_detail", **said), key="warp_err_with_detail", params=said)
