"""«Назад» leads to where a screen was opened from — every screen with more than one way in
(bot/nav.py; the relay screen has its own file, tests/test_nav_origin.py).

The packages → «🗓 Расписание» → «⬅️ Назад» opened «🛠 Обслуживание»: the way out was hard-wired to
the first of the section's two entries. Pinned here, through the real middleware, the real routers
and the real handlers:

* the schedule, the maintenance window and the time zone, from each entry: along the whole chain,
  through a typed zone (a refused one too), «Отмена», «🔃 Обновить», «🛠 Исправить» and the TOTP
  code; the button says where it leads;
* a button from before the origins (no suffix) leads where it led;
* the other screens with two entries: the queues of requests, the diagnostics and the audit log,
  the backup, «🖥 Серверы», the Cloudflare token, a run of the wizard's history.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from test_admin_panel_structure import ROUTERS
from test_nav_origin import BIG, TELEGRAM_CALLBACK_LIMIT, _callback_query, _callbacks, _data, _fsm, _message
from test_packages_service import ADMIN, World
from test_schedule import CLASH, Callback, _services

from bot import nav, wizard_views
from bot.cert_views import cancel_keyboard, token_keyboard
from bot.dns_views import zones_keyboard
from bot.fsm.states import DisplayZoneStates, TotpStates
from bot.handlers import admin_backup, admin_schedule, security
from bot.keyboards import admin as kb_admin
from bot.keyboards import servers as kb_srv
from bot.packages_security_views import security_keyboard
from bot.packages_views import packages_keyboard
from i18n import t
from models.dto import WizardRun
from services.package_security import SecurityChoice
from services.packages import META_SETTINGS, PackagesSettings
from utils import display_time as dt

pytestmark = pytest.mark.timeout(60)

SETTINGS = PackagesSettings()
FROM_PACKAGES = _data(packages_keyboard(None, [], SETTINGS), t("btn_schedule_screen"))
FROM_OPS = _data(kb_admin.admin_group_keyboard("ops"), t("btn_schedule_screen"))
FROM_SECURITY = _data(security_keyboard(SecurityChoice(), []), t("btn_packages_window"))
# entry → (the button that opens the schedule, where «Назад» leads, what it says)
ENTRIES = {
    "packages": (FROM_PACKAGES, "pkg:menu", "btn_packages_exit"),
    "ops": (FROM_OPS, "admin:grp:ops", "btn_back"),
}


@pytest.fixture(autouse=True)
def _world(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    async def private(*_: object, **__: object) -> bool:
        return True

    for module in (admin_schedule, security):
        for name in ("ensure_private_callback", "ensure_private_message"):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, private)
    before = dt.zone()
    yield
    dt.use_zone(before)


class Driver:
    """Presses buttons and types text as the dispatcher delivers them: the real middleware, the
    handler the real routers pick."""

    def __init__(self, world: World, *, code: bool = False) -> None:
        self.services = _services(world, code=code)
        self.state: FSMContext = _fsm()
        self.mw = nav.NavOriginMiddleware()

    async def _handler(self, observer: str, event: Any) -> Any:
        raw_state = await self.state.get_state()
        for module in ROUTERS:
            for handler in getattr(module.router, observer).handlers:
                if (await handler.check(event, raw_state=raw_state, event_from_user=event.from_user, bot=None))[0]:
                    return handler
        raise AssertionError(f"no handler for {event!r}")

    async def press(self, data: str) -> InlineKeyboardMarkup:
        """The keyboard the press left: an edit of the screen, else the message under it."""
        async def inner(event: Any, _: dict[str, Any]) -> Any:
            handler = await self._handler("callback_query", event)
            fake = Pressed(event.data)
            await handler.call(fake, state=self.state, services=self.services)
            return fake.shown()

        result: InlineKeyboardMarkup = await self.mw(inner, _callback_query(data), {"state": self.state})
        return result

    async def type(self, text: str) -> InlineKeyboardMarkup:
        async def inner(event: Any, _: dict[str, Any]) -> Any:
            handler = await self._handler("message", event)
            fake = Typed(text)
            await handler.call(fake, state=self.state, services=self.services)
            return fake.markups[-1]

        result: InlineKeyboardMarkup = await self.mw(inner, _message(text), {"state": self.state})
        return result


class Typed:
    def __init__(self, text: str = "") -> None:
        self.text = text
        self.message_id = 11
        self.chat = SimpleNamespace(id=ADMIN, type="private")
        self.from_user = SimpleNamespace(id=ADMIN)
        self.markups: list[Any] = []

    async def answer(self, text: str, reply_markup: Any = None, **_: Any) -> Any:
        self.markups.append(reply_markup)
        return SimpleNamespace(message_id=12)


class Pressed(Callback):
    def __init__(self, data: str) -> None:
        super().__init__(data)
        self.under = Typed()
        self.message.answer = self.under.answer  # type: ignore[method-assign]

    def shown(self) -> Any:
        return self.message.edits[-1][1] if self.message.edits else self.under.markups[-1]


@pytest.fixture
def world(tmp_path: Any) -> World:
    return World(tmp_path)


def _way_out(markup: InlineKeyboardMarkup) -> InlineKeyboardButton:
    return markup.inline_keyboard[-1][0]


def _leads_back(markup: InlineKeyboardMarkup, entry: str) -> None:
    _, target, label = ENTRIES[entry]
    out = _way_out(markup)
    assert (out.callback_data, out.text) == (target, t(label))
    for data in _callbacks(markup):
        assert len(data.encode()) <= TELEGRAM_CALLBACK_LIMIT


# ── «🗓 Расписание» ──────────────────────────────────────────────────────────
@pytest.mark.parametrize("entry", list(ENTRIES))
async def test_the_whole_chain_leads_back_to_its_entry(world: World, entry: str) -> None:
    drive = Driver(world)
    schedule = await drive.press(ENTRIES[entry][0])
    _leads_back(schedule, entry)
    _leads_back(await drive.press(_data(schedule, t("btn_schedule_reload"))), entry)
    window = await drive.press(_data(schedule, t("btn_packages_window")))
    _leads_back(window, entry)
    longer = await drive.press(_data(window, t("btn_window_hours", hours=4)))
    _leads_back(longer, entry)
    taken = await drive.press(next(d for d in _callbacks(longer) if d.startswith("pkg:ws:5:4")))
    assert (await world.svc.settings()).window_start == 5
    _leads_back(taken, entry)
    schedule = await drive.press(_data(taken, t("btn_schedule_screen")))
    _leads_back(schedule, entry)
    zones = await drive.press(_data(schedule, t("btn_timezone")))
    _leads_back(zones, entry)
    chosen = await drive.press(next(d for d in _callbacks(zones) if d.startswith("tz:set:300")))
    assert dt.zone().key == "UTC+5"
    _leads_back(chosen, entry)
    _leads_back(await drive.press(_data(chosen, t("btn_schedule_screen"))), entry)


@pytest.mark.parametrize("entry", list(ENTRIES))
async def test_a_typed_zone_keeps_the_way_back(world: World, entry: str) -> None:
    drive = Driver(world)
    zones = await drive.press(_data(await drive.press(ENTRIES[entry][0]), t("btn_timezone")))
    asked = await drive.press(_data(zones, t("btn_timezone_other")))
    assert await drive.state.get_state() == DisplayZoneStates.zone.state
    _leads_back(await drive.press(_data(asked, t("btn_cancel"))), entry)
    await drive.press(_data(zones, t("btn_timezone_other")))
    refused = await drive.type("nowhere")
    typed = await drive.type("Europe/Berlin")
    assert dt.zone().key == "Europe/Berlin" and await drive.state.get_state() is None
    _leads_back(typed, entry)
    _leads_back(await drive.press(_data(refused, t("btn_cancel"))), entry)


@pytest.mark.parametrize("entry", list(ENTRIES))
@pytest.mark.parametrize("what", ["fix", "window"])
async def test_the_code_keeps_the_way_back(world: World, entry: str, what: str) -> None:
    """«🛠 Исправить» and a new window ask for the code: «▶️ Продолжить» is the pressed button with its
    origin, and what it opens leads back to the entry."""
    world.meta.values[META_SETTINGS] = CLASH
    drive = Driver(world, code=True)
    schedule = await drive.press(ENTRIES[entry][0])
    if what == "fix":
        pressed = _data(schedule, t("btn_schedule_fix"))
    else:
        window = await drive.press(_data(schedule, t("btn_packages_window")))
        pressed = next(d for d in _callbacks(window) if d.startswith("pkg:ws:5:2"))
    await drive.press(pressed)
    assert await drive.state.get_state() == TotpStates.gate_code.state
    resume = (await drive.state.get_data())["totp_resume"]
    assert nav.split(resume)[0] == nav.split(pressed)[0]
    await drive.state.clear()
    drive.services.totp.enabled = False  # the code was right
    _leads_back(await drive.press(resume), entry)
    assert (await world.svc.settings()).window_start == (23 if what == "fix" else 5)


async def test_a_button_from_before_leads_where_it_led(world: World) -> None:
    """No suffix: the schedule and the time zone — «🛠 Обслуживание», the window — the packages."""
    drive = Driver(world)
    _leads_back(await drive.press("sched:menu"), "ops")
    _leads_back(await drive.press("tz:menu"), "ops")
    for old in ("pkg:win", "pkg:winh", "pkg:wl:3", "pkg:ws:5:2"):
        _leads_back(await drive.press(old), "packages")


async def test_the_window_opened_from_who_installs_leads_back_there(world: World) -> None:
    drive = Driver(world)
    window = await drive.press(FROM_SECURITY)
    assert _way_out(window).callback_data == "pkg:sec"
    schedule = await drive.press(_data(window, t("btn_schedule_screen")))
    assert _way_out(schedule).callback_data == "pkg:sec"


async def test_two_messages_of_one_section_keep_their_own_way_back(world: World) -> None:
    """The origin belongs to the message: there is no «last menu» of the user."""
    drive = Driver(world)
    ours, theirs = await drive.press(FROM_PACKAGES), await drive.press(FROM_OPS)
    _leads_back(await drive.press(_data(ours, t("btn_timezone"))), "packages")
    _leads_back(await drive.press(_data(theirs, t("btn_timezone"))), "ops")


# ── the sections themselves ──────────────────────────────────────────────────
def test_every_way_out_is_a_screen_outside_its_section_and_every_letter_is_one_place() -> None:
    for section in nav.SECTIONS:
        assert section.default in section.exits
        assert set(section.implied.values()) <= set(section.exits)
        for entry, target in section.exits.items():
            assert not section.holds(target), (entry, target)
            assert len(entry) <= 1
    letters = [value for name, value in vars(nav).items() if name.isupper() and isinstance(value, str) and len(value) == 1
               and value != nav.MARK]
    assert len(letters) == len(set(letters)) and nav.LETTERS <= set(letters)
    # A callback belongs to one section only.
    for section in nav.SECTIONS:
        for prefix in section.prefixes:
            assert [s for s in nav.SECTIONS if s.holds(prefix)] == [section], prefix


def test_an_origin_never_leaks_into_another_section_nor_grows() -> None:
    with nav.origin_scope(nav.PACKAGES):
        assert nav.cb("admin:relays") == "admin:relays" and nav.cb("srv:menu") == "srv:menu"
        assert nav.cb("pkg:menu") == "pkg:menu" and nav.cb("sched:menu") == "sched:menu~p"
    path = ""
    for _ in range(20):  # the card and the server's page, there and back again
        with nav.origin_scope(path):
            path = nav.split(nav.enter(nav.CARD, f"srv:s:{BIG}"))[1]
        assert len(path) <= nav.MAX_PATH
    # Not an origin: left as it is, whoever wrote it.
    assert nav.split("sched:menu~zz") == ("sched:menu~zz", nav.ROUTING)
    assert nav.split("pkg:l:libc6~w") == ("pkg:l:libc6~w", nav.ROUTING), "outside the sections"


# ── the other screens with two ways in ───────────────────────────────────────
def _open(data: str, keyboard: Any) -> InlineKeyboardMarkup:
    """The keyboard the handler of *data* builds, with the origin the middleware sets."""
    with nav.origin_scope(nav.split(data)[1]):
        markup: InlineKeyboardMarkup = keyboard()
    return markup


def _requests() -> InlineKeyboardMarkup:
    return kb_admin.pending_requests_keyboard([SimpleNamespace(id=BIG, username="u", telegram_user_id=5)], page=1,  # type: ignore[list-item]
                                              has_next=True, total_pages=3)


@pytest.mark.parametrize(("opener", "label", "target"), [
    (lambda: kb_admin.admin_group_keyboard("people"), "btn_access_requests", "admin:grp:people"),
    (kb_admin.dashboard_keyboard, "btn_access_requests", "admin:dashboard"),
    (lambda: kb_admin.admin_panel_keyboard(pending_requests=2), "", "admin:panel"),
], ids=["people", "dashboard", "panel"])
def test_the_queue_of_requests(opener: Any, label: str, target: str) -> None:
    data = _data(opener(), t(label) if label else t("btn_pending_requests", count=2))
    listing = _open(data, _requests)
    assert _way_out(listing).callback_data == target
    # A page, one request, its confirmation and the way back to the list keep it.
    request = next(d for d in _callbacks(listing) if d.startswith(f"admin:req:{BIG}"))
    page = _open(_data(listing, t("btn_next")), _requests)
    assert _way_out(page).callback_data == target
    detail = _open(request, lambda: kb_admin.access_request_detail_keyboard(SimpleNamespace(id=BIG)))  # type: ignore[arg-type]
    asked = _open(_data(detail, t("btn_approve")), lambda: kb_admin.access_request_decision_confirm_keyboard(BIG, "approve"))
    decided = _open(_data(asked, t("btn_confirm")), lambda: kb_admin.access_request_detail_keyboard(None))
    assert _way_out(_open(_data(decided, t("btn_to_requests")), _requests)).callback_data == target
    assert all(len(d.encode()) <= TELEGRAM_CALLBACK_LIMIT for m in (listing, detail, asked) for d in _callbacks(m))


@pytest.mark.parametrize(("section", "data", "target"), [
    (nav.QUEUES, _data(kb_admin.dashboard_keyboard(), t("btn_trial_accesses")), "admin:dashboard"),
    (nav.QUEUES, _data(kb_admin.admin_panel_keyboard(pending_trials=1), t("btn_pending_trials", count=1)), "admin:panel"),
    (nav.QUEUES, "admin:trial", "admin:grp:people"),
    (nav.MONITORING, _data(kb_admin.dashboard_keyboard(), t("btn_backend_diagnostics")), "admin:dashboard"),
    (nav.MONITORING, _data(kb_admin.dashboard_keyboard(), t("btn_action_logs")), "admin:dashboard"),
    (nav.MONITORING, _data(kb_admin.admin_group_keyboard("mon"), t("btn_action_logs")), "admin:grp:mon"),
])
def test_the_dashboards_and_the_panels_shortcuts(section: nav.Section, data: str, target: str) -> None:
    with nav.origin_scope(nav.split(data)[1]):
        assert nav.way_out(section) == target


def test_the_backup() -> None:
    for data, target in ((_data(kb_admin.admin_group_keyboard("ops"), t("btn_db_backup")), "admin:grp:ops"),
                         (_data(wizard_views.menu_keyboard(active=None, daily=False), t("btn_wizard_backup")), "wiz:menu")):
        menu = _open(data, admin_backup.menu_keyboard)
        assert _way_out(menu).callback_data == target
        cancelled = _open(_data(menu, t("btn_bkp_restore")), admin_backup.cancel_keyboard)
        assert _way_out(_open(_data(cancelled, t("btn_cert_cancel")), admin_backup.menu_keyboard)).callback_data == target


def _view(server_id: int, name: str | None) -> Any:
    policy = SimpleNamespace(closed_for_subs=False, closed_for_singles=False, subs="on", singles="all", closed="", protocols_off=())
    server = SimpleNamespace(id=server_id, name=name, title="x", policy=policy, enabled=True)
    return SimpleNamespace(server=server, hidden=(), to_notify=0, usage=SimpleNamespace(bundle_keys=0, singles=0))


@pytest.mark.parametrize("from_wizard", [False, True])
def test_the_servers(from_wizard: bool) -> None:
    from bot.keyboards.admin_relays import relay_card_keyboard, relays_list_keyboard
    from conftest import make_relay

    outer = nav.WIZARD if from_wizard else nav.ROUTING
    with nav.origin_scope(outer):
        in_list = _data(relays_list_keyboard([], servers=True), t("btn_srv_section"))
        in_card = _data(relay_card_keyboard(make_relay(7, "r7")), t("btn_srv_page"))
    # From the relay list: back to it, and it still knows its own way out.
    listing = _open(in_list, lambda: kb_srv.servers_keyboard([_view(7, "r7")], subscriptions=True))
    assert _way_out(listing).callback_data == nav.cb("admin:relays", outer)
    page = _open(_callbacks(listing)[0], lambda: kb_srv.server_keyboard(_view(7, "r7"), subscriptions=True))
    assert nav.split(_way_out(page).callback_data)[0] == "srv:menu"
    assert nav.cb("admin:relay:7", outer) in _callbacks(page)
    # From the relay's card: back to the card, also through a screen below the page.
    page = _open(in_card, lambda: kb_srv.server_keyboard(_view(7, "r7"), subscriptions=True))
    assert _way_out(page).callback_data == nav.cb("admin:relay:7", outer)
    below = _open(_data(page, t("btn_srv_close")), lambda: kb_srv.close_scope_keyboard(7, "", subscriptions=True))
    page = _open(_way_out(below).callback_data or "", lambda: kb_srv.server_keyboard(_view(7, "r7"), subscriptions=True))
    assert _way_out(page).callback_data == nav.cb("admin:relay:7", outer)
    # From «🔗 All-in-One», and an old button: there; with the subscriptions off — the relays.
    listing = _open("srv:menu", lambda: kb_srv.servers_keyboard([], subscriptions=True))
    assert _way_out(listing).callback_data == "admin:aio"
    assert _way_out(kb_srv.servers_keyboard([], subscriptions=False)).callback_data == "admin:relays"
    assert _way_out(_open("srv:menu~w", lambda: kb_srv.servers_keyboard([], subscriptions=True))).callback_data == "admin:relays~w"


def test_the_token_opened_from_the_dns_records() -> None:
    data = _data(zones_keyboard(None, token_set=False), t("btn_cert_token"))
    screen = _open(data, lambda: token_keyboard(True))
    assert _way_out(screen).callback_data == "dns:zones"
    asked = _open(_data(screen, t("btn_cert_token_set")), lambda: cancel_keyboard("cert:token"))
    assert _way_out(_open(_way_out(asked).callback_data or "", lambda: token_keyboard(True))).callback_data == "dns:zones"
    assert _way_out(_open("cert:token", lambda: token_keyboard(True))).callback_data == "cert:menu"


def _run(mode: str) -> WizardRun:
    now = datetime(2026, 12, 25, tzinfo=UTC).isoformat()
    return WizardRun(
        id=5, mode=mode, state="succeeded", phase="execute", current_step="", params={}, started_by=ADMIN, origin="manual",
        chat_id=1, message_id=1, log_path="", summary="", plan_ready=True, active=False, created_at=now, updated_at=now,
        finished_at=now, reported_at=now)


def test_a_run_opened_from_the_history() -> None:
    run = _run("selfcheck")
    data = next(d for d in _callbacks(wizard_views.history_keyboard([run], 0, False)) if d.startswith("wiz:run:"))
    assert _way_out(_open(data, lambda: wizard_views.final_keyboard(run))).callback_data == "wiz:hist:0"
    assert _way_out(_open("wiz:run:5", lambda: wizard_views.final_keyboard(run))).callback_data == "wiz:menu"


def test_a_runs_result_offers_the_screen_it_was_started_from() -> None:
    """A run's message outlives the bot: it has no origin, so its result names the mode's screen."""
    for mode, (label, data) in wizard_views.RUN_SCREENS.items():
        assert _data(wizard_views.final_keyboard(_run(mode)), t(label)) == data
