"""A backend in trouble, as the superadmins see it (docs/operations.md#a-backend-in-trouble).

The message about the fault and the one about its end (:class:`TelegramRecoveryNotifier`), and
«🔍 Диагностика серверов» (:func:`diagnostics_screen`): what is wrong, when the bot tries again by
itself, «🔁 Проверить сейчас», and «🗑 Убрать из конфига» for a client no key owns. The buttons are
handled by bot/handlers/backend_buttons.py.
"""

from __future__ import annotations

from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from datetime import datetime

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot import nav
from bot.container import Services
from bot.formatters import system_diagnostics_text
from i18n import t
from models.enums import ProxyAccessType, VpnKeyType
from services.backend_health import BackendHealth, BackendType, DegradedMark, UnknownEntry, backend_label
from services.backend_recovery import Incident, Outcome, UnitState
from services.health import run_bot_health
from services.relay_health import deliver_to_admins
from services.service_text import say
from utils.display_time import TIME, when
from utils.formatting import code, h

PREFIX = "bh:"
CHECK = f"{PREFIX}check"
# The backends whose config can hold a client no key owns.
REMOVABLE: Mapping[str, BackendType] = {"xray": VpnKeyType.XRAY, "awg": VpnKeyType.AWG}


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [nav.button(text, data)]


def entry_name(entry: UnknownEntry) -> str:
    return entry.name or t("backend_unknown_no_name", tag=entry.tag)


def remove_row(backend: BackendType, entry: UnknownEntry | None) -> list[list[InlineKeyboardButton]]:
    if entry is None or not entry.tag or backend.value not in REMOVABLE:
        return []
    return [_row(t("btn_backend_unknown_remove", name=entry_name(entry)[:40]), f"{PREFIX}rm:{backend.value}:{entry.tag}")]


def lasted(seconds: int) -> str:
    """«2 дн. 3 ч», «1 ч 5 мин», «4 мин», «меньше минуты»: the two largest parts."""
    minutes = seconds // 60
    parts = [("backend_lasted_d", minutes // 1440), ("backend_lasted_h", minutes // 60 % 24), ("backend_lasted_m", minutes % 60)]
    said = [t(key, n=n) for key, n in parts if n]
    return " ".join(said[:2]) or t("backend_lasted_moment")


# ── the two messages ─────────────────────────────────────────────────────────
def fault_message(backend: BackendType, mark: DegradedMark, unit: str, state: UnitState, at: datetime,
                  *, can_start: bool = True) -> tuple[str, InlineKeyboardMarkup]:
    """What happened, what works now, what to press."""
    label = h(backend_label(backend))
    server = "backend_fault_server_unknown"
    if state == "running":
        server = "backend_fault_server_running"
    elif state in ("down", "starting"):
        server = "backend_fault_server_down" if can_start else "backend_fault_server_down_only"
    lines = [t("backend_fault", label=label), "", t("backend_fault_what", reason=h(say(mark.reason)))]
    if mark.unknown is not None and mark.unknown.tag:
        lines.append(t("backend_fault_client", name=code(entry_name(mark.unknown))))
    lines.append(t(server, unit=code(unit), label=label))
    rows = remove_row(backend, mark.unknown)
    if rows:
        lines.append(t("backend_fault_next_unknown"))
        rows.append(_row(t("btn_backend_check_again"), CHECK))
    else:
        lines.append(t("backend_fault_next", at=h(when(at, TIME))))
        rows.append(_row(t("btn_backend_check"), CHECK))
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def recovered_text(backend: BackendType, incident: Incident, seconds: int, unit: str) -> str:
    did = []
    if incident.starts:
        did.append(t("backend_did_start", unit=code(unit)))
    did += [t("backend_did_remove", name=code(name)) for name in incident.removed if name]
    if incident.repaired:
        did.append(t("backend_did_repair", n=incident.repaired))
    did.append(t("backend_did_check", n=incident.attempts) if incident.attempts else t("backend_did_restart"))
    return "\n".join([t("backend_recovered", label=h(backend_label(backend))), "",
                      t("backend_recovered_lasted", lasted=lasted(seconds)), t("backend_recovered_did", did="; ".join(did))])


class TelegramRecoveryNotifier:
    """services/backend_recovery.py RecoveryNotifier: to every superadmin, «✅ Ок» under both."""

    def __init__(self, *, bot: Bot, admin_ids: AbstractSet[int], can_start: bool = True) -> None:
        self._bot = bot
        self._admin_ids = admin_ids
        self._can_start = can_start

    async def failed(self, backend: BackendType, mark: DegradedMark, unit: str, state: UnitState, at: datetime) -> None:
        text, markup = fault_message(backend, mark, unit, state, at, can_start=self._can_start)
        await deliver_to_admins(self._bot, self._admin_ids, text, markup)

    async def recovered(self, backend: BackendType, incident: Incident, seconds: int, unit: str) -> None:
        await deliver_to_admins(self._bot, self._admin_ids, recovered_text(backend, incident, seconds, unit))


# ── «🔍 Диагностика серверов» ─────────────────────────────────────────────────
def attention_lines(health: BackendHealth, off: AbstractSet[str] = frozenset()) -> list[str]:
    """What the bot does about each degraded backend, under the list of checks. *off*: the modules
    that are switched off, left alone."""
    lines = []
    for status in health.snapshot():
        if not status.degraded or status.backend_type.value in off or status.backend_type == VpnKeyType.HYSTERIA2:
            continue  # Hysteria2's mark follows its probe, which the bot repeats anyway
        label = h(status.label)
        if status.backend_type == ProxyAccessType.MTPROTO:
            lines.append(t("backend_attention_start", label=label))
        elif status.unknown is not None and status.unknown.tag:
            lines.append(t("backend_attention_unknown", label=label, name=code(entry_name(status.unknown))))
        elif status.next_attempt is not None:
            lines.append(t("backend_attention_next", label=label, at=h(when(status.next_attempt, TIME))))
        else:
            lines.append(t("backend_attention_soon", label=label))
    return lines


def outcome_lines(result: Mapping[BackendType, Outcome]) -> list[str]:
    """The result of «🔁 Проверить сейчас», a line per backend; one line when nothing could be tried."""
    if result and all(outcome == "busy" for outcome in result.values()):
        return [t("backend_check_busy")]
    return [t(f"backend_check_{outcome}", label=h(backend_label(backend))) for backend, outcome in result.items()]


async def diagnostics_screen(services: Services, head: list[str] | None = None) -> tuple[str, InlineKeyboardMarkup]:
    """The checks of the bot and the main server's services, and what can be pressed. *head*: the
    result of the button that led here."""
    settings = services.settings
    uninstall = getattr(services, "protocol_uninstall", None)

    def on_host(name: str) -> bool:
        # A protocol removed from the host has no unit to check: the module
        # list below reports it as removed instead of a failed service.
        return uninstall is None or not uninstall.is_uninstalled(name)

    service_names = ["vpn-bot"]
    if on_host("xray"):
        service_names.append(settings.xray_service_name)
    if on_host("awg"):
        service_names.append(f"awg-quick@{settings.awg_interface}")
    if settings.socks5_enabled and on_host("socks5"):
        service_names.append(settings.socks5_service_name)
    if settings.mtproto_enabled and on_host("mtproto"):
        service_names.append(settings.mtproto_service_name)
    if settings.hysteria2_enabled and on_host("hysteria2"):
        # The Hysteria2 data plane is two units: the auth endpoint the bot
        # feeds (vpnbot-hy2-auth) and hysteria-server itself. Check both so a
        # down hy2 data plane surfaces here exactly like Xray/AWG.
        service_names.append(settings.hysteria2_auth_service_name)
        service_names.append(settings.hysteria2_service_name)
    result = await run_bot_health(
        backend_health=services.backend_health,
        db=services.db,
        privilege_helpers_enabled=settings.privilege_helpers_enabled,
        xray_api_mode=settings.xray_apply_mode == "api",
        service_names=service_names,
    )
    disabled_modules = [m for m in await services.modules.get_all() if not m.enabled]
    text = system_diagnostics_text(result, disabled_modules=disabled_modules)
    parts = ["\n".join(head)] if head else []
    parts.append(text)
    if attention := attention_lines(services.backend_health, {m.name for m in disabled_modules}):
        parts.append("\n".join(attention))
    rows: list[list[InlineKeyboardButton]] = []
    if getattr(services, "backend_recovery", None) is not None:
        for status in services.backend_health.snapshot():
            rows += remove_row(status.backend_type, status.unknown)
        rows.append(_row(t("btn_backend_check"), CHECK))
    rows.append(_row(t("btn_back"), nav.way_out(nav.MONITORING)))
    return "\n\n".join(parts), InlineKeyboardMarkup(inline_keyboard=rows)
