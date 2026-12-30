"""The events of the decoy site in the bot: the line and the buttons of «🌐 Сайт», the kit, the two
notices (services/site_events.py, bot/site_views.py, bot/handlers/admin_site.py).

What the helper says and what it writes to state.json come from the REAL helper on the fake host
(tests/site_events_fakes.py), so the bot reads what the server has. No network, no waiting.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from site_events_fakes import EVENTS_HELPER, STATE_DIR, EventsHost, site
from site_fakes import DOCROOT, SITE_V2, zip_bytes
from test_admin_fallback_ui import FakeCallback
from test_admin_wizard_handlers import FakeTotp
from test_relay import ADMIN
from test_site_bot import _callbacks, _fsm, _services, make_site, report

from bot.fsm.states import TotpStates
from bot.handlers import admin_site
from bot.site_views import notice_keyboard, screen_keyboard, screen_text
from i18n import use_locale
from services.errors import ServiceError
from services.site import SiteStatus
from services.site_events import KIT_TOP, SiteEventsMonitor, build_kit, read_events

pytestmark = pytest.mark.timeout(60)
ROOT = Path(__file__).resolve().parents[1]
ON = {"state": "on", "count": 64, "pages": 4, "next_change": "2031-03-01T00:00:00Z", "last_change": "2036-12-09T04:00:00Z",
      "updated_at": "2031-01-01T00:00:00Z", "late": False, "paused": None}
CHANGED = {"code": "changed", "page": "news.html", "text": "news.html is not what the bot wrote: it was edited, and the edit is kept"}
PAUSED = {**ON, "state": "paused", "paused": CHANGED}


@pytest.fixture(autouse=True)
def _private_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    async def yes(*_: Any) -> bool:
        return True

    monkeypatch.setattr(admin_site, "ensure_private_callback", yes)


# ── the screen ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize(("events", "says", "buttons"), [
    pytest.param(None, ["Расписание событий: нет"], [], id="no_schedule"),
    pytest.param(ON, ["✅ работает", "событий: 64", "01.03.2031", "09.12.2036"], [], id="on"),
    pytest.param({**ON, "next_change": None}, ["страницы больше не изменятся"], [], id="over"),
    pytest.param({**ON, "late": True}, ["vpn-bot-site-events.timer"], [], id="late"),
    pytest.param(PAUSED, ["⏸ на паузе", "news.html изменил не бот", "Вернуть расписание"], ["site:resume"], id="paused"),
    pytest.param({**PAUSED, "paused": {"code": "source", "text": "the stored schedule is damaged or gone: send the archive again"}},
                 ["Отправьте архив ещё раз"], [], id="source_gone"),
])
def test_the_screen_says_how_the_schedule_does(events: dict[str, Any] | None, says: list[str], buttons: list[str]) -> None:
    status = SiteStatus(report(events=events))
    with use_locale("ru"):
        text = screen_text(status)
        assert not [s for s in says if s not in text], text
        assert "Traceback" not in text and "is not what the bot wrote" not in text
    with use_locale("en"):
        assert "Schedule of events" in screen_text(status)
    assert _callbacks(screen_keyboard(status)) == ["site:upload", *buttons, "site:revert", "site:pages:0", "site:kit", "site:menu", "wiz:menu"]


def test_an_older_helper_without_schedules_leaves_the_screen_as_it_was() -> None:
    status = SiteStatus(report())
    assert "events" not in status.raw
    with use_locale("ru"):
        assert "Расписание" not in screen_text(status)
    assert "site:kit" not in _callbacks(screen_keyboard(status))


def test_the_screen_of_a_real_site_names_no_event(tmp_path: Path) -> None:
    host = EventsHost(tmp_path)
    assert host.deploy(zip_bytes(site()))[0] == 0
    for page in (None, b"edited by hand"):
        if page:
            host.put_tree(DOCROOT, {"news.html": page})
        _, raw, _ = host.helper("status")
        status = SiteStatus(raw)
        with use_locale("ru"):
            text = screen_text(status)
        assert status.resumable is bool(page) and ("⏸" in text) is bool(page) and "событий: 3" in text
        assert not [title for title in ("Alpha", "Beta", "Gamma", "alpha", "gamma") if title in text]


# ── the buttons ──────────────────────────────────────────────────────────────
async def test_resume_is_a_run_of_the_mode_behind_the_totp(tmp_path: Path) -> None:
    service, _, wizard, _ = make_site(tmp_path, report(events=PAUSED))
    state = _fsm()
    await admin_site.site_resume(FakeCallback("site:resume"), state, _services(service, wizard, FakeTotp(enabled=True)))  # type: ignore[arg-type]
    assert await state.get_state() == TotpStates.gate_code.state and wizard.started == []
    await admin_site.site_resume(FakeCallback("site:resume"), _fsm(), _services(service, wizard))  # type: ignore[arg-type]
    assert wizard.raw == [{"action": "resume", "digest": ""}]
    assert wizard.started[0][1] == {"chat_id": ADMIN, "message_id": 10}


async def test_resume_without_a_pause_starts_nothing(tmp_path: Path) -> None:
    service, _, wizard, _ = make_site(tmp_path, report(events=ON))
    cb = FakeCallback("site:resume")
    await admin_site.site_resume(cb, _fsm(), _services(service, wizard))  # type: ignore[arg-type]
    assert wizard.started == [] and cb.alerts[-1][1] is True


async def test_the_kit_is_sent_as_a_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service, _, wizard, _ = make_site(tmp_path)
    sent: list[Any] = []

    async def answer_document(document: Any, **kw: Any) -> None:
        sent.append((document, kw))

    cb = FakeCallback("site:kit")
    cb.message.answer_document = answer_document  # type: ignore[attr-defined]
    await admin_site.site_kit(cb, _services(service, wizard))  # type: ignore[arg-type]
    ((document, _),) = sent
    assert document.filename == "site-events.zip" and document.data == build_kit()


def test_the_kit_has_the_engine_of_the_server_and_works(tmp_path: Path) -> None:
    """One engine: the file in the kit IS scripts/vpn-bot-site-events, and it checks the template."""
    data = build_kit()
    assert len(data) < 1 << 20
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        archive.extractall(tmp_path)
    top = tmp_path / KIT_TOP
    assert {n.split("/")[0] for n in names} == {KIT_TOP}
    assert {"README.md", "README.ru.md", "PROMPT.md", "PROMPT.ru.md", "site_events.py", "template"} == {p.name for p in top.iterdir()}
    assert (top / "site_events.py").read_bytes() == EVENTS_HELPER.read_bytes()
    done = subprocess.run([sys.executable, "-I", "site_events.py", "check", "template"], cwd=top, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0 and "events: 64" in done.stdout, done.stderr
    assert "warning: the site still says Example Brand" in done.stdout


def test_the_kit_tells_only_what_the_bot_has() -> None:
    for name in ("README.md", "README.ru.md", "PROMPT.md", "PROMPT.ru.md"):
        text = (ROOT / "deploy/site-events-kit" / name).read_text(encoding="utf-8")
        assert "site_events.py" in text
        assert not [word for word in ("site_events.py publish", "systemctl", "без поддержки", "without support") if word in text], name


def test_a_checkout_without_the_kit_says_so(tmp_path: Path) -> None:
    with pytest.raises(ServiceError) as exc:
        build_kit(tmp_path)
    assert exc.value.key == "site_err_kit"


# ── the notices ──────────────────────────────────────────────────────────────
class Store:
    def __init__(self) -> None:
        self.meta: dict[str, str] = {}

    async def get_meta(self, key: str) -> str | None:
        return self.meta.get(key)

    async def set_meta(self, key: str, value: str) -> None:
        self.meta[key] = value


class Bot:
    def __init__(self) -> None:
        self.sent: list[tuple[str, Any]] = []
        self.down = False

    async def send_message(self, chat_id: int, text: str, reply_markup: Any = None) -> None:
        if self.down:
            raise RuntimeError("no Telegram")
        self.sent.append((text, reply_markup))


def monitor(host: EventsHost, store: Store, bot: Bot) -> SiteEventsMonitor:
    made = SiteEventsMonitor(store=store, admin_ids={ADMIN}, keyboard=notice_keyboard, path=host.file(f"{STATE_DIR}/state.json"),
                             now=lambda: datetime.fromisoformat(host.now))
    made.bot = bot  # type: ignore[assignment]
    return made


async def test_a_pause_is_told_once_and_the_next_one_again(tmp_path: Path) -> None:
    host, store, bot = EventsHost(tmp_path), Store(), Bot()
    assert host.deploy(zip_bytes(site()))[0] == 0
    await monitor(host, store, bot).check_once()
    assert bot.sent == [], "a schedule that runs is no news"

    host.put_tree(DOCROOT, {"news.html": b"edited by hand"})
    assert host.tick("2031-03-01T00:00:00Z")["did"] == "paused"
    with use_locale("ru"):
        bot.down = True
        with pytest.raises(RuntimeError):
            await monitor(host, store, bot).check_once()
        bot.down = False
        for _ in range(3):     # each time a new process: a restart repeats nothing
            await monitor(host, store, bot).check_once()
    ((text, markup),) = bot.sent
    assert "news.html изменил не бот" in text and "Alpha" not in text
    assert _callbacks(markup) == ["site:menu", "notice:ok"]

    assert host.resume(2)[0] == 0
    await monitor(host, store, bot).check_once()
    assert len(bot.sent) == 1
    host.put_tree(DOCROOT, {"index.html": b"edited again"})
    assert host.tick("2031-06-01T00:00:00Z")["did"] == "paused"
    await monitor(host, store, bot).check_once()
    assert len(bot.sent) == 2 and "index.html" in bot.sent[-1][0]


async def test_the_end_is_told_once_60_days_ahead(tmp_path: Path) -> None:
    host, store, bot = EventsHost(tmp_path), Store(), Bot()
    assert host.deploy(zip_bytes(site()))[0] == 0
    host.now = "2034-11-01T00:00:00Z"
    await monitor(host, store, bot).check_once()
    assert bot.sent == []
    host.now = "2034-11-03T00:00:00Z"
    for _ in range(2):
        await monitor(host, store, bot).check_once()
    ((text, _),) = bot.sent
    assert "01.01.2035" in text and "Gamma" not in text
    # The same schedule put in place again ends on the same day: that was told.
    assert host.deploy(zip_bytes({**site(), "extra.html": b"<html></html>"}), 2)[0] == 0
    await monitor(host, store, bot).check_once()
    assert len(bot.sent) == 1


async def test_a_site_without_a_schedule_and_a_broken_state_are_silent(tmp_path: Path) -> None:
    host, store, bot = EventsHost(tmp_path), Store(), Bot()
    path = host.file(f"{STATE_DIR}/state.json")
    assert read_events(path) == {}
    assert host.deploy(zip_bytes(SITE_V2))[0] == 0
    await monitor(host, store, bot).check_once()
    for raw in ("{broken", "[]", '{"current": null}', '{"current": {"events": {"last_change": "soon"}}}'):
        path.write_text(raw, encoding="utf-8")
        await monitor(host, store, bot).check_once()
    assert bot.sent == [] and store.meta == {}


def test_a_state_file_of_any_size_is_read_with_a_limit(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    with path.open("wb") as fh:
        fh.write(json.dumps({"current": {"events": ON}}).encode())
    assert read_events(path) == ON
    with path.open("ab") as fh:
        fh.truncate(5 << 20)
    assert read_events(path) == {}


def test_the_notices_are_wired() -> None:
    app = (ROOT / "bot/app.py").read_text(encoding="utf-8")
    assert "SiteEventsMonitor(store=db, admin_ids=settings.admin_ids, keyboard=site_views.notice_keyboard)" in app
    assert "site_events_monitor.bot = bot" in app and "site_events=site_events_monitor" in app
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "site_events_loop(services.site_events)" in main and "site_events_task.cancel()" in main
