"""«🌐 DNS-записи» — the zones of the bot's Cloudflare token and their records (docs/dns.md).

SUPERADMIN only, from «🔐 Сертификат и DNS». Zones → records (page by page) → a record:
its name, content, TTL and proxy changed one at a time, or deleted; «Добавить» a new
one (A, AAAA, CNAME, TXT, MX — every other type is read-only). Every change is a PLAN
first (before → after, whose the record is, what depends on it), then «✅ Применить»
behind TOTP (``dns_record``); services/dns.py applies it exactly as shown, reads it
back, undoes a write that does not hold, and writes the audit.

A record the bot owns (🤖: the server's domain, the fallback's origin, the failover set —
services/dns_impact.py) is changed only after a separate «это сломает …» step, and the
plan of a new record on such a name says the same; a record clients reach the server
through (🔗) lists who in every plan.

The page's Cloudflare ids live in the FSM data (``dns_*``), never in callback data
(bot/dns_views.py). A screen whose data is gone (30 minutes, another screen cleared
it) starts again from the zones.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Awaitable
from dataclasses import asdict
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from adapters.cloudflare_dns import EDITABLE_TYPES, PROXIABLE_TYPES, DnsRecord, DnsZone, RecordSpec
from bot import input_prompt
from bot.container import Services
from bot.dns_views import (
    add_type_keyboard,
    ask_text,
    cancel_keyboard,
    owned_warning_keyboard,
    owned_warning_text,
    plan_keyboard,
    plan_text,
    record_keyboard,
    record_text,
    records_keyboard,
    records_text,
    result_keyboard,
    result_text,
    zones_keyboard,
    zones_text,
)
from bot.fsm.states import DnsStates
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, answer_message_error, service_error_text
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.progress import reading, working
from bot.totp_gate import require_totp
from i18n import t
from services.dns import DnsService, RecordPlan, parse_ttl, record_name, spec_of, with_field
from services.dns_impact import RecordImpact
from services.errors import ServiceError
from utils.formatting import h

router = Router()
logger = logging.getLogger(__name__)

# The FSM data of the editor (one admin's own; dropped with the state's TTL).
_ZONES = "dns_zones"      # [[id, name, status], …] of the zones page shown
_ZONE = "dns_zone"        # [id, name] of the zone open
_PAGE = "dns_page"        # its records page shown
_RECS = "dns_recs"        # the ids of that page's records, in button order
_REC = "dns_rec"          # the id of the record open
_ACK = "dns_ack"          # the id of the owned record whose warning was acknowledged
_PENDING = "dns_pending"  # what «⚠️ Понимаю» continues with: e:<field> | px | del
_FIELD = "dns_field"      # the field typed now: name | content | ttl
_ADD = "dns_add"          # {"type": …, "name": …} of «Добавить»
_PLAN = "dns_plan"        # the plan shown (asdict of its parts)
_KEYS = (_ZONES, _ZONE, _PAGE, _RECS, _REC, _ACK, _PENDING, _FIELD, _ADD, _PLAN)


class _Expired(ServiceError):
    """The screen's data is gone: start again from the zones."""


def _dns(services: Services) -> DnsService:
    if services.dns is None:
        raise ServiceError("DNS не подключён", key="cert_unavailable")
    return services.dns


async def _guard(callback: CallbackQuery, services: Services) -> bool:
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return False
    if callback.from_user is None or callback.message is None or callback.data is None:
        return False
    await require_superadmin(services, callback.from_user.id)
    return True


async def _guard_message(message: Message, services: Services) -> bool:
    if message.from_user is None:
        return False
    if not await ensure_private_message(message, t("admin_private_only_text")):
        return False
    await require_superadmin(services, message.from_user.id)
    return True


# ── the FSM data ──────────────────────────────────────────────────────────────


async def _data(state: FSMContext) -> dict[str, Any]:
    return dict(await state.get_data())


def _zone_of(data: dict[str, Any]) -> DnsZone:
    raw = data.get(_ZONE)
    if not isinstance(raw, list) or len(raw) != 2:
        raise _Expired("экран устарел", key="dns_expired")
    return DnsZone(id=str(raw[0]), name=str(raw[1]))


def _record_id(data: dict[str, Any]) -> str:
    rid = data.get(_REC)
    if not isinstance(rid, str) or not rid:
        raise _Expired("экран устарел", key="dns_expired")
    return rid


def _index(raw: str, items: object) -> int:
    """The button's index into the page kept in the FSM data."""
    if not isinstance(items, list) or not raw.isdigit() or int(raw) >= len(items):
        raise _Expired("экран устарел", key="dns_expired")
    return int(raw)


def _page_arg(raw: str) -> int:
    return int(raw) if raw.isdigit() and 0 < int(raw) < 100_000 else 1


def _plan_data(plan: RecordPlan) -> dict[str, Any]:
    return {
        # The id its «Применить» carries: only the confirmation shown LAST applies.
        "id": secrets.token_hex(4),
        "zone": [plan.zone.id, plan.zone.name], "action": plan.action,
        "before": asdict(plan.before) if plan.before is not None else None,
        "after": asdict(plan.after) if plan.after is not None else None,
    }


def _plan_from(data: dict[str, Any], plan_id: str) -> RecordPlan:
    raw = data.get(_PLAN)
    if not isinstance(raw, dict) or raw.get("id") != plan_id:
        raise _Expired("экран устарел", key="dns_expired")
    zone = raw["zone"]
    before, after = raw.get("before"), raw.get("after")
    return RecordPlan(
        zone=DnsZone(id=str(zone[0]), name=str(zone[1])),
        action=str(raw["action"]),
        before=DnsRecord(**before) if isinstance(before, dict) else None,
        after=RecordSpec(**after) if isinstance(after, dict) else None,
        # Computed again by services/dns.py apply — never trusted from the screen.
        impact=RecordImpact(),
    )


# ── screens ───────────────────────────────────────────────────────────────────


async def _zones_screen(services: Services, state: FSMContext, page: int = 1) -> tuple[str, InlineKeyboardMarkup]:
    dns = _dns(services)
    await state.set_state(None)
    await state.update_data({key: None for key in _KEYS})
    if not dns.token_set():
        return zones_text(None, error=t("dns_no_token")), zones_keyboard(None, token_set=False)
    try:
        zones = await dns.zones(page)
    except ServiceError as exc:
        return zones_text(None, error=h(service_error_text(exc))), zones_keyboard(None, token_set=True)
    await state.update_data({_ZONES: [[z.id, z.name, z.status] for z in zones.items]})
    return zones_text(zones), zones_keyboard(zones, token_set=True)


async def _records_screen(
    services: Services, state: FSMContext, page: int, notice: str | None = None,
) -> tuple[str, InlineKeyboardMarkup]:
    dns = _dns(services)
    data = await _data(state)
    zone = _zone_of(data)
    await state.set_state(None)
    records = await dns.list_records(zone.id, page)
    index = await dns.impact_index()
    await state.update_data({
        _PAGE: records.page, _RECS: [r.id for r in records.items], _REC: None, _ACK: None, _PENDING: None,
        _FIELD: None, _ADD: None, _PLAN: None,
    })
    return records_text(zone, records, notice), records_keyboard(zone, records, index)


async def _record_screen(services: Services, state: FSMContext, notice: str | None = None) -> tuple[str, InlineKeyboardMarkup]:
    dns = _dns(services)
    data = await _data(state)
    zone, rid = _zone_of(data), _record_id(data)
    record = await dns.get(zone.id, rid)
    impact = (await dns.impact_index()).of(record.name, record.type)
    await state.set_state(None)
    return record_text(zone, record, impact, notice), record_keyboard(record, int(data.get(_PAGE) or 1))


async def _show(callback: CallbackQuery, screen: Awaitable[tuple[str, InlineKeyboardMarkup]] | tuple[str, InlineKeyboardMarkup]) -> None:
    """*screen*, or the reading of one: Cloudflare is asked with the press answered already."""
    await safe_callback_answer(callback)
    if not isinstance(screen, tuple):
        async with reading(callback.message, t("dns_title")):
            screen = await screen
    text, markup = screen
    await safe_edit_message_text(callback.message, text, reply_markup=markup)


async def _show_error(callback: CallbackQuery, state: FSMContext, exc: Exception) -> None:
    """A Cloudflare refusal (its own text, often longer than an alert holds) in the message."""
    if isinstance(exc, _Expired) or not isinstance(exc, ServiceError):
        await answer_callback_error(callback, exc)
        return
    data = await _data(state)
    back = "dns:card" if data.get(_REC) else ("dns:back" if data.get(_ZONE) else "dns:zones")
    await safe_callback_answer(callback)
    await safe_edit_message_text(
        callback.message, t("dns_error", error=h(service_error_text(exc))), reply_markup=cancel_keyboard(back),
    )


# ── zones and records ─────────────────────────────────────────────────────────


@router.callback_query(F.data == "dns:zones")
async def dns_zones(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await _show(callback, _zones_screen(services, state))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^dns:zp:\d{1,5}$"))
async def dns_zones_page(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        await _show(callback, _zones_screen(services, state, _page_arg(callback.data.rsplit(":", 1)[1])))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^dns:z:\d{1,3}$"))
async def dns_zone(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        data = await _data(state)
        zones = data.get(_ZONES)
        picked = zones[_index(callback.data.rsplit(":", 1)[1], zones)]  # type: ignore[index]
        await state.update_data({_ZONE: [str(picked[0]), str(picked[1])]})
        await _show(callback, _records_screen(services, state, 1))
    except Exception as exc:
        await _show_error(callback, state, exc)


@router.callback_query(F.data.regexp(r"^dns:rp:\d{1,5}$"))
async def dns_records_page(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        await _show(callback, _records_screen(services, state, _page_arg(callback.data.rsplit(":", 1)[1])))
    except Exception as exc:
        await _show_error(callback, state, exc)


@router.callback_query(F.data.regexp(r"^dns:r:\d{1,3}$"))
async def dns_record(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        data = await _data(state)
        recs = data.get(_RECS)
        rid = recs[_index(callback.data.rsplit(":", 1)[1], recs)]  # type: ignore[index]
        await state.update_data({_REC: str(rid), _ACK: None, _PENDING: None, _PLAN: None})
        await _show(callback, _record_screen(services, state))
    except Exception as exc:
        await _show_error(callback, state, exc)


@router.callback_query(F.data == "dns:card")
async def dns_card(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await state.update_data({_PLAN: None, _FIELD: None})
        await _show(callback, _record_screen(services, state))
    except Exception as exc:
        await _show_error(callback, state, exc)


@router.callback_query(F.data == "dns:back")
async def dns_back(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Cancel what is typed or planned: back to the zone's page (or the zones)."""
    try:
        if not await _guard(callback, services):
            return
        data = await _data(state)
        if not data.get(_ZONE):
            await _show(callback, _zones_screen(services, state))
            return
        await _show(callback, _records_screen(services, state, int(data.get(_PAGE) or 1)))
    except Exception as exc:
        await _show_error(callback, state, exc)


# ── a change of a record: the owned warning first ─────────────────────────────


@router.callback_query(F.data.regexp(r"^dns:(e:(name|content|ttl)|px|del)$"))
async def dns_change(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        await _change(callback, state, services, callback.data.removeprefix("dns:"))
    except Exception as exc:
        await _show_error(callback, state, exc)


@router.callback_query(F.data == "dns:ack")
async def dns_ack(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«⚠️ Понимаю, продолжить» on the warning of an owned record."""
    try:
        if not await _guard(callback, services):
            return
        data = await _data(state)
        pending = data.get(_PENDING)
        if pending not in ("e:name", "e:content", "e:ttl", "px", "del"):
            raise _Expired("экран устарел", key="dns_expired")
        await state.update_data({_ACK: _record_id(data)})
        await _change(callback, state, services, str(pending))
    except Exception as exc:
        await _show_error(callback, state, exc)


async def _change(callback: CallbackQuery, state: FSMContext, services: Services, action: str) -> None:
    assert callback.from_user is not None and callback.message is not None
    dns = _dns(services)
    data = await _data(state)
    zone, rid = _zone_of(data), _record_id(data)
    async with reading(callback.message, t("dns_title")):
        record = await dns.get(zone.id, rid)
        impact = (await dns.impact_index()).of(record.name, record.type)
    if record.type not in EDITABLE_TYPES:
        raise ServiceError("тип только для чтения", key="dns_err_type_read_only", params={"type": record.type})
    if impact.owned and data.get(_ACK) != rid:
        await state.update_data({_PENDING: action})
        await _show(callback, (owned_warning_text(record, impact), owned_warning_keyboard()))
        return
    actor = callback.from_user.id
    if action.startswith("e:"):
        field = action.removeprefix("e:")
        current = {"name": record.name, "ttl": str(record.ttl),
                   "content": record.content if record.type != "MX" else f"{record.priority} {record.content}"}[field]
        await state.set_state(DnsStates.value)
        await state.update_data({_FIELD: field})
        await safe_callback_answer(callback)
        input_prompt.replaces(callback.message)
        await callback.message.answer(ask_text(field, record.type, zone, current), reply_markup=cancel_keyboard("dns:card"))
        return
    if action == "px":
        if record.type not in PROXIABLE_TYPES:
            raise ServiceError("не проксируется", key="dns_err_not_proxiable", params={"type": record.type})
        spec = with_field(spec_of(record), proxied=not record.proxied)
        plan = await dns.plan_update(actor, zone, rid, spec)
    else:
        plan = await dns.plan_delete(actor, zone, rid)
    await _show(callback, (plan_text(plan), plan_keyboard(plan, await _keep_plan(state, plan))))


# ── typed values: a field of a record, or a new record ─────────────────────────


@router.message(DnsStates.value)
async def dns_value_input(message: Message, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard_message(message, services):
            return
        assert message.from_user is not None
        dns = _dns(services)
        data = await _data(state)
        zone, rid = _zone_of(data), _record_id(data)
        field = data.get(_FIELD)
        raw = (message.text or "").strip()
        record = await dns.get(zone.id, rid)
        spec = spec_of(record)
        if field == "name":
            spec = with_field(spec, name=record_name(zone, raw))
        elif field == "ttl":
            spec = with_field(spec, ttl=parse_ttl(raw))
        elif field == "content":
            # An MX typed as «host» alone keeps its priority; «20 host» sets both.
            spec = with_field(spec, content=raw, priority=spec.priority if len(raw.split()) == 1 else None)
        else:
            raise _Expired("экран устарел", key="dns_expired")
        plan = await dns.plan_update(message.from_user.id, zone, rid, spec)
        await _plan_message(message, state, plan)
    except ServiceError as exc:
        await message.answer(f"{h(service_error_text(exc))}\n{t('dns_try_again')}", reply_markup=cancel_keyboard("dns:card"))
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data == "dns:add")
async def dns_add(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        zone = _zone_of(await _data(state))
        await _show(callback, (t("dns_add_type", zone=h(zone.name)), add_type_keyboard()))
    except Exception as exc:
        await _show_error(callback, state, exc)


@router.callback_query(F.data.regexp(r"^dns:add:[A-Z]{1,5}$"))
async def dns_add_type(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.message is not None
        rtype = callback.data.rsplit(":", 1)[1]
        if rtype not in EDITABLE_TYPES:
            raise ServiceError("тип только для чтения", key="dns_err_type_read_only", params={"type": rtype})
        zone = _zone_of(await _data(state))
        await state.set_state(DnsStates.add_name)
        await state.update_data({_ADD: {"type": rtype}, _REC: None, _ACK: None, _PLAN: None})
        await safe_callback_answer(callback)
        input_prompt.replaces(callback.message)
        await callback.message.answer(ask_text("name", rtype, zone), reply_markup=cancel_keyboard())
    except Exception as exc:
        await _show_error(callback, state, exc)


@router.message(DnsStates.add_name)
async def dns_add_name_input(message: Message, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard_message(message, services):
            return
        data = await _data(state)
        zone, add = _zone_of(data), data.get(_ADD)
        if not isinstance(add, dict) or add.get("type") not in EDITABLE_TYPES:
            raise _Expired("экран устарел", key="dns_expired")
        name = record_name(zone, message.text or "")
        await state.set_state(DnsStates.add_content)
        await state.update_data({_ADD: {"type": add["type"], "name": name}})
        await message.answer(ask_text("content", str(add["type"]), zone), reply_markup=cancel_keyboard())
    except ServiceError as exc:
        await message.answer(f"{h(service_error_text(exc))}\n{t('dns_try_again')}", reply_markup=cancel_keyboard())
    except Exception as exc:
        await answer_message_error(message, exc)


@router.message(DnsStates.add_content)
async def dns_add_content_input(message: Message, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard_message(message, services):
            return
        assert message.from_user is not None
        data = await _data(state)
        zone, add = _zone_of(data), data.get(_ADD)
        if not isinstance(add, dict) or add.get("type") not in EDITABLE_TYPES or not add.get("name"):
            raise _Expired("экран устарел", key="dns_expired")
        spec = RecordSpec(type=str(add["type"]), name=str(add["name"]), content=(message.text or "").strip())
        plan = await _dns(services).plan_create(message.from_user.id, zone, spec)
        await _plan_message(message, state, plan)
    except ServiceError as exc:
        await message.answer(f"{h(service_error_text(exc))}\n{t('dns_try_again')}", reply_markup=cancel_keyboard())
    except Exception as exc:
        await answer_message_error(message, exc)


async def _keep_plan(state: FSMContext, plan: RecordPlan) -> str:
    """The plan shown, in its own state (it survives the TOTP code); its id."""
    data = _plan_data(plan)
    await state.set_state(DnsStates.plan)
    await state.update_data({_PLAN: data, _FIELD: None})
    return str(data["id"])


async def _plan_message(message: Message, state: FSMContext, plan: RecordPlan) -> None:
    plan_id = await _keep_plan(state, plan)
    await message.answer(plan_text(plan), reply_markup=plan_keyboard(plan, plan_id))


# ── «✅ Применить» ─────────────────────────────────────────────────────────────


@router.callback_query(F.data.regexp(r"^dns:go(:ack)?:[0-9a-f]{8}$"))
async def dns_apply(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        ack, plan_id = callback.data.startswith("dns:go:ack:"), callback.data.rsplit(":", 1)[-1]
        plan = _plan_from(await _data(state), plan_id)
        # keep_dialog: the plan's state and data come back after the code, so «▶️ Продолжить»
        # (this very button) finds the plan.
        if not await require_totp(callback, state, services, action="dns_record", keep_dialog=True):
            return
        await safe_callback_answer(callback)
        async with working(callback.message, t("dns_title"), t("fb_step_dns"), handled=(ServiceError,)):
            change = await _dns(services).apply(callback.from_user.id, plan, ack_owned=ack)
        data = await _data(state)
        await state.set_state(None)
        await state.update_data({_PLAN: None, _ACK: None, _PENDING: None})
        await _show(callback, (result_text(plan, change), result_keyboard(int(data.get(_PAGE) or 1))))
    except Exception as exc:
        await _show_error(callback, state, exc)
