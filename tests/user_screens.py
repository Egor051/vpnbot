"""Every screen and message a user gets that holds one of the owner's texts, as {name: text}.

:func:`render` goes through the real handlers, middlewares and services. Its result on the last version
whose texts were in the catalogues (schema 57) is ``tests/fixtures/user_texts/screens_v57.json``:
tests/test_schema_v58.py holds an updated bot against it. The FAQ and the screens of every
other set of protocols are kept as one hash each (:func:`matrix`).

What the bot puts together by itself may say something new in a later version: then the fixture gets the new
answer, and with the strings of the version before nothing else may differ. So far: ``faq:key_statuses`` and
``faq:settings`` (an expired key is switched off first, and revoked later), ``faq:fingerprint`` and
``faq:trouble`` (Xray refuses most of the fingerprints they named)."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import make_relay, relay_services
from test_protocol_text_modularity import (
    OWNER,
    VPN_FLAGS,
    VPN_SUBSETS,
    _bundle,
    _Callback,
    _ids,
    _key,
    _render_bundle,
    _render_create,
    _render_faq,
    _render_key_cards,
    _services,
    _State,
    _user,
)

from bot.availability import current_availability
from bot.formatters import keys_page_text, main_menu_text
from bot.handlers.admin import _admin_prompt_route_or_note, _safe_notify, admin_issue_route, admin_issue_user_selected
from bot.handlers.admin_maintenance import _enable_and_broadcast, admin_maintenance_disable
from bot.handlers.keys import (
    _prompt_route_or_note,
    create_key_bundle_ack,
    create_key_choose_route,
    trial_request_proto,
    trial_request_start,
)
from bot.handlers.routing_rules import key_rules
from bot.handlers.start import start_command
from bot.middlewares.access import BlockedUserMiddleware
from bot.middlewares.maintenance import MaintenanceModeMiddleware
from bot.rate_limit import RateLimiter
from i18n import use_locale
from models.dto import AccessRequestResult, User
from models.enums import UserRole, VpnKeyType
from repositories.maintenance_settings import MaintenanceState
from services.announcements import AnnouncementService
from services.key_expiry import KeyExpiryService
from services.maintenance import MaintenanceService
from services.trial_access import TrialAccessService

ADMIN = 1
NAMES = {"plain": "Анна", "markup": "<b>x</b> & {rules} **y** __z__"}


class Bot:
    """Remembers what was sent: (whom, the text)."""

    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, **_kwargs: object) -> None:
        self.sent.append((chat_id, text))


def _tg(first_name: str = "Анна") -> SimpleNamespace:
    return SimpleNamespace(id=OWNER, first_name=first_name, username="anna", language_code="ru")


def _message(text: str = "/start") -> SimpleNamespace:
    said: list[str] = []

    async def answer(text: str, **_kwargs: object) -> None:
        said.append(text)

    return SimpleNamespace(text=text, from_user=_tg(), chat=SimpleNamespace(id=OWNER, type="private"), answer=answer, said=said)


async def _menu(texts: dict[str, str]) -> None:
    for name, first_name in NAMES.items():
        texts[f"menu:{name}"] = main_menu_text(_tg(first_name))  # type: ignore[arg-type]


def _keys_list(texts: dict[str, str]) -> None:
    texts["keys:list:empty"] = keys_page_text([], 0, viewer_user_id=OWNER)
    items = [_key(11, VpnKeyType.XRAY), _bundle()]
    texts["keys:list"] = keys_page_text(items, 0, viewer_user_id=OWNER)  # type: ignore[arg-type]
    texts["keys:list:of_another"] = keys_page_text(items, 0, viewer_user_id=ADMIN, owner_user_id=OWNER)  # type: ignore[arg-type]


async def _wizards(texts: dict[str, str]) -> None:
    """The steps the FAQ matrix does not reach: the route and the note, the user's and the admin's."""
    services = _services(frozenset(VPN_FLAGS))
    for name, relays in (("route", (make_relay(1, "ru1"),)), ("note", ())):
        services.relays = relay_services(*relays)
        step = _Callback("keys:create:xray")
        await _prompt_route_or_note(step, _State(), services, key_type="xray", transport="tcp")  # type: ignore[arg-type]
        texts[f"create:{name}"] = step.message.last_text
        step = _Callback("admin:ctype:xray:tcp:100")
        await _admin_prompt_route_or_note(step, _State(), services, OWNER, key_type="xray", transport="tcp")  # type: ignore[arg-type]
        texts[f"issue:{name}"] = step.message.last_text
    direct = _Callback("keys:route:direct")
    await create_key_choose_route(direct, _State({"key_type": "xray", "transport": "tcp"}), services)  # type: ignore[arg-type]
    texts["create:route:note"] = direct.message.last_text
    direct = _Callback(f"admin:croute:direct:{OWNER}")
    data = {"key_type": "xray", "transport": "tcp", "owner_user_id": OWNER}
    await admin_issue_route(direct, _State(data), services)  # type: ignore[arg-type]
    texts["issue:route:note"] = direct.message.last_text
    chosen = _Callback(f"admin:issue:{OWNER}")
    await admin_issue_user_selected(chosen, _State(), services)  # type: ignore[arg-type]
    texts["issue:type"] = chosen.message.last_text
    ack = _Callback("keys:create:bundle:ack")
    await create_key_bundle_ack(ack, _State(), services)  # type: ignore[arg-type]
    texts["bundle:ack"] = ack.message.last_text

    async def key_link(*_args: object) -> str:
        return "happ://routing/add/x"

    services.routing = SimpleNamespace(key_link=key_link)
    rules = _Callback("key:rules:11")
    await key_rules(rules, _State(), services, RateLimiter(), Bot())  # type: ignore[arg-type]
    texts["key:rules"] = rules.message.last_text


def _account(role: UserRole) -> User:
    return User(OWNER, "anna", "Анна", role, "now", "now", None)


async def _requests(texts: dict[str, str]) -> None:
    pending, blocked = _account(UserRole.PENDING_USER), _account(UserRole.BLOCKED_USER)
    request: Any = SimpleNamespace(id=5)
    results = {
        "cooldown": AccessRequestResult(pending, None, False, retry_after_seconds=4 * 3600 + 61),
        "blocked:none": AccessRequestResult(blocked, None, False),
        "blocked:created": AccessRequestResult(blocked, request, True),
        "blocked:pending": AccessRequestResult(blocked, request, False),
        "processed": AccessRequestResult(pending, None, False),
        "created": AccessRequestResult(pending, request, True),
        "pending": AccessRequestResult(pending, request, False),
        "approved": AccessRequestResult(_account(UserRole.APPROVED_USER), None, False),
    }

    async def no_keys(_user_id: int) -> list[object]:
        return []

    for name, result in results.items():
        async def create(_profile: object, result: AccessRequestResult = result) -> AccessRequestResult:
            return result

        services = _services(frozenset(VPN_FLAGS))
        services.settings.admin_ids = ()
        services.superadmin_claim = None
        services.access = SimpleNamespace(create_or_get_request=create)
        services.vpn_keys = SimpleNamespace(list_active_trial_by_owner=no_keys)
        message = _message()
        await start_command(message, services, Bot())  # type: ignore[arg-type]
        texts.update({f"start:{name}:{n}": text for n, text in enumerate(message.said)})


async def _blocked(texts: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    async def get_user(_user_id: int) -> User:
        return _account(UserRole.BLOCKED_USER)

    async def never(*_args: object) -> None:
        raise AssertionError("a blocked user reached a handler")

    monkeypatch.setattr("bot.middlewares.access.Message", SimpleNamespace)
    monkeypatch.setattr("bot.middlewares.access.CallbackQuery", _Callback)
    gate = BlockedUserMiddleware(SimpleNamespace(get_user=get_user))  # type: ignore[arg-type]
    message, pressed = _message("hi"), _Callback("keys:list")
    await gate(never, message, {"event_from_user": _tg()})  # type: ignore[arg-type]
    await gate(never, pressed, {"event_from_user": _tg()})  # type: ignore[arg-type]
    texts["blocked:message"], texts["blocked:alert"] = message.said[-1], pressed.alerts[-1]
    services = _services(frozenset(VPN_FLAGS))
    services.users = SimpleNamespace(get_user=get_user)
    asked = _Callback("trial:request")
    await trial_request_start(asked, _State(), services)  # type: ignore[arg-type]
    chosen = _Callback("trial:proto:xray")
    await trial_request_proto(chosen, _State(), services, Bot(), RateLimiter())  # type: ignore[arg-type]
    texts["blocked:trial"], texts["blocked:trial:proto"] = asked.alerts[-1], chosen.alerts[-1]


async def _notices(texts: dict[str, str], locale: str) -> None:
    bot = Bot()
    owner = SimpleNamespace(language=locale)

    async def get_user(_user_id: int) -> object:
        return owner

    services = SimpleNamespace(users=SimpleNamespace(get_user=get_user))
    for key in ("notify_approved", "notify_rejected", "notify_user_blocked"):
        await _safe_notify(bot, services, OWNER, key)  # type: ignore[arg-type]
        texts[key] = bot.sent[-1][1]

    trial = _services(frozenset(VPN_FLAGS))
    trial.settings.admin_ids = ()

    async def create_trial_request(*_args: object) -> object:
        return SimpleNamespace(id=3)

    trial.trial_access.create_trial_request = create_trial_request
    submitted = _Callback("trial:proto:xray")
    await trial_request_proto(submitted, _State(), trial, bot, RateLimiter())  # type: ignore[arg-type]
    texts["trial:submitted"] = submitted.message.last_text
    rejecting = object.__new__(TrialAccessService)
    rejecting.bot = bot  # type: ignore[assignment]
    await rejecting._notify_user_rejected(OWNER, locale)
    texts["trial:rejected"] = bot.sent[-1][1]

    expiry = object.__new__(KeyExpiryService)
    expiry.bot, expiry.users = bot, SimpleNamespace(get_by_id=get_user)  # type: ignore[assignment]
    for days in (1, 3, 7):
        await expiry._notify_owner_expiring_soon(_key(11, VpnKeyType.AWG), days, owner)  # type: ignore[arg-type]
        texts[f"expiry:{days}"] = bot.sent[-1][1]
    await expiry._notify_owner_expired(_key(11, VpnKeyType.XRAY), "key_expired_revoked")
    texts["expiry:over"] = bot.sent[-1][1]


async def _maintenance(texts: dict[str, str], locale: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def allow(*_args: object, **_kwargs: object) -> bool:
        return True

    class Repo:
        state = MaintenanceState(False, None, 0, None)

        async def get(self) -> MaintenanceState:
            return self.state

        async def set_state(self, *, enabled: bool, message: str | None, started_by: int | None) -> None:
            self.state = MaintenanceState(enabled, message, 0, started_by)

    class People:
        async def count_announcement_recipients(self) -> int:
            return 1

        async def list_announcement_recipients_after(self, *, last_seen_id: int | None, limit: int) -> list[object]:
            return [SimpleNamespace(telegram_user_id=OWNER, language=locale)] if last_seen_id is None else []

    users = SimpleNamespace(require_superadmin=allow)
    audit = SimpleNamespace(write=allow, write_best_effort=allow)
    maintenance = MaintenanceService(Repo(), users, audit)  # type: ignore[arg-type]
    services = SimpleNamespace(users=users, maintenance=maintenance, announcements=AnnouncementService(
        users=users, users_repo=People(), audit=audit, delay_seconds=0))  # type: ignore[arg-type]
    bot = Bot()
    monkeypatch.setattr("bot.middlewares.maintenance.Message", SimpleNamespace)
    monkeypatch.setattr("bot.middlewares.maintenance.CallbackQuery", _Callback)
    monkeypatch.setattr("bot.handlers.admin_maintenance.ensure_private_callback", allow)
    monkeypatch.setattr("bot.handlers.admin_maintenance.require_totp", allow)
    gate = MaintenanceModeMiddleware(maintenance, SimpleNamespace(admin_ids=()))  # type: ignore[arg-type]
    view: Any = SimpleNamespace(stage=lambda *_args: None)
    for name, banner in (("default", None), ("typed", "Перезагрузка в <22:00> & **всё**")):
        await _enable_and_broadcast(ADMIN, banner, services, bot, view)  # type: ignore[arg-type]
        message, pressed = _message("hi"), _Callback("keys:list")
        await gate(allow, message, {"event_from_user": _tg()})  # type: ignore[arg-type]
        await gate(allow, pressed, {"event_from_user": _tg()})  # type: ignore[arg-type]
        texts[f"maintenance:{name}:message"] = message.said[-1]
        texts[f"maintenance:{name}:alert"] = pressed.alerts[-1]
        texts[f"maintenance:{name}:broadcast"] = bot.sent[-1][1]
    await admin_maintenance_disable(_Callback("admin:maintenance:disable:ok"), _State(), services, bot)  # type: ignore[arg-type]
    texts["maintenance:over:broadcast"] = bot.sent[-1][1]


async def protocol_screens(vpn: frozenset[str]) -> dict[str, str]:
    """The FAQ, the wizards, the keys and the subscription with exactly *vpn* switched on."""
    services = _services(vpn)
    available = await current_availability(services)  # type: ignore[arg-type]
    texts: dict[str, str] = {}
    await _render_faq(services, texts)
    menu = await _render_create(services, texts)
    _render_key_cards(available, texts)
    await _render_bundle(services, available, menu, texts)
    return texts


async def _allow(*_args: object, **_kwargs: object) -> bool:
    return True


async def render(locale: str) -> dict[str, str]:
    """Everything, with every protocol switched on, for a user whose language is *locale*."""
    with pytest.MonkeyPatch.context() as monkeypatch, use_locale(locale):
        for module in ("common", "keys", "key_bundles", "callbacks", "admin", "routing_rules"):
            monkeypatch.setattr(f"bot.handlers.{module}.ensure_private_callback", _allow)
        texts = await protocol_screens(frozenset(VPN_FLAGS))
        await _menu(texts)
        _keys_list(texts)
        await _wizards(texts)
        await _requests(texts)
        await _blocked(texts, monkeypatch)
        await _notices(texts, locale)
        await _maintenance(texts, locale, monkeypatch)
        return texts


async def matrix(locale: str) -> dict[str, str]:
    """{the protocols that are on: the hash of every screen that depends on them}."""
    made: dict[str, str] = {}
    with pytest.MonkeyPatch.context() as monkeypatch, use_locale(locale):
        for module in ("common", "keys", "key_bundles", "callbacks"):
            monkeypatch.setattr(f"bot.handlers.{module}.ensure_private_callback", _allow)
        for vpn in VPN_SUBSETS:
            screens = await protocol_screens(vpn)
            made[_ids(vpn)] = hashlib.sha256("\0".join(f"{k}\0{v}" for k, v in sorted(screens.items())).encode()).hexdigest()
    return made


assert _user().telegram_user_id == OWNER
