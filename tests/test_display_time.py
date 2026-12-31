"""«🕒 Часовой пояс» (utils/display_time.py, services/display_zone.py, docs/timezone.md).

* The one renderer: the default is UTC+3 with the label the screens always had; an offset, an
  IANA zone with its summer time; UTC beside a time people plan by; a value that is no time.
* Reading a typed time: the display zone's, never one the clocks skip.
* The setting: a superadmin's, stored, in force at the next start; a zone the host lost.
* It moves nothing: a stored window, a key's term, a scheduled announcement are the same moment.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from bot.handlers.admin import _parse_schedule_time
from bot.packages_views import window_text
from i18n import t, use_locale
from services.display_zone import META_KEY, DisplayZoneService
from services.errors import InvalidOperation, ServiceError
from services.packages import PackagesSettings
from services.relay_reboot import reboot_clock, reboot_days, server_restart_when
from services.service_text import say
from utils import display_time as dt
from utils.formatting import format_expiry_date

pytestmark = pytest.mark.timeout(30)
WINTER, SUMMER = datetime(2026, 1, 15, 22, 30, tzinfo=UTC), datetime(2026, 7, 15, 22, 30, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _default_zone() -> Iterator[None]:
    before = dt.zone()
    yield
    dt.use_zone(before)


def _use(text: str) -> None:
    dt.use_zone(dt.parse_zone(text))


def test_the_default_is_utc_plus_three() -> None:
    assert dt.zone().key == "UTC+3"
    assert dt.when(WINTER) == "16.01.2026 01:30 МСК"
    with use_locale("en"):
        assert dt.when(WINTER, dt.TIME) == "01:30 MSK"


@pytest.mark.parametrize("value", [WINTER, WINTER.replace(tzinfo=None), int(WINTER.timestamp()), "2026-01-15T22:30:00",
                                   "2026-01-15T22:30:00Z", "2026-01-15T23:30:00+01:00", "2026-01-15 22:30:00"],
                         ids=["aware", "naive", "unix", "iso", "z", "offset", "space"])
def test_every_kind_of_moment_is_the_same_time(value: object) -> None:
    assert dt.when(value) == "16.01.2026 01:30 МСК"


def test_what_is_no_time_is_shown_as_it_is() -> None:
    assert dt.when(None) == dt.when("") == dt.when(0) == t("no_data") and dt.when(None, empty="?") == "?"
    assert dt.when("yesterday") == "yesterday" and dt.when(10**20) == str(10**20) and dt.when(True) == "True"


@pytest.mark.parametrize(("typed", "key"), [
    ("UTC+3", "UTC+3"), ("+5:30", "UTC+5:30"), ("-0330", "UTC-3:30"), ("utc", "UTC"), ("+0", "UTC"), ("GMT +14", "UTC+14"),
    ("\u22125", "UTC-5"), ("Europe/Berlin", "Europe/Berlin"), ("europe/berlin", "Europe/Berlin"),
    ("America/New York", "America/New_York")])
def test_a_zone_is_an_offset_or_a_name(typed: str, key: str) -> None:
    assert dt.parse_zone(typed).key == key and dt.parse_zone(key).key == key


@pytest.mark.parametrize("typed", ["", "+15", "-13", "+3:07", "+3:75", "Moscow", "Europe/Nowhere", "../etc/passwd",
                                   "/etc/localtime", "Europe/../UTC", "a" * 300, "3", "<b>"], ids=lambda v: v[:12] or "empty")
def test_what_is_no_zone_is_refused(typed: str) -> None:
    with pytest.raises(ValueError):
        dt.parse_zone(typed)


def test_a_named_zone_follows_its_summer_time() -> None:
    _use("Europe/Berlin")
    assert dt.when(WINTER) == "15.01.2026 23:30 UTC+1"
    assert dt.when(SUMMER) == "16.07.2026 00:30 UTC+2"
    # The window is stored in UTC: the same moment, another hour on the clock.
    assert dt.clock_range(3 * 60, 120, WINTER) == "04:00–06:00 UTC+1 (03:00–05:00 UTC)"
    assert dt.clock_range(3 * 60, 120, SUMMER) == "05:00–07:00 UTC+2 (03:00–05:00 UTC)"


def test_utc_stands_beside_with_its_day_when_that_differs() -> None:
    assert dt.when(WINTER, utc=True) == "16.01.2026 01:30 МСК (15.01 22:30 UTC)"
    assert dt.when(datetime(2026, 1, 15, 7, tzinfo=UTC), utc=True) == "15.01.2026 10:00 МСК (07:00 UTC)"
    _use("UTC")
    assert dt.when(WINTER, utc=True) == "15.01.2026 22:30 UTC", "not twice"
    assert dt.clock(60) == "01:00 UTC" and dt.clock_range(60, 60) == "01:00–02:00 UTC"


def test_a_daily_time_wraps_midnight() -> None:
    assert dt.clock(23 * 60) == "02:00 МСК (23:00 UTC)"
    assert window_text(PackagesSettings("notify", 20, 3)) == "23:00–02:00 МСК (20:00–23:00 UTC)"
    _use("+5:30")
    assert dt.clock(23 * 60) == "04:30 UTC+5:30 (23:00 UTC)"


def test_west_of_utc_the_reboot_is_the_evening_before() -> None:
    assert reboot_days(0) == t("reboot_days") and "04:00 по МСК" in server_restart_when()
    assert reboot_clock(30) == "04:30 МСК (01:30 UTC)"
    _use("UTC-5")
    assert reboot_days(0) == t("reboot_days_before")
    assert server_restart_when() == t("server_restart_when_before", time="20:00", zone="UTC-5")
    _use("UTC-3")
    assert reboot_days(0) == t("reboot_days_before") and reboot_days(120) == t("reboot_days"), "03:00 UTC is midnight there"


def test_a_typed_time_is_read_in_the_zone() -> None:
    assert dt.parse_local(" 16.01.2026 01:30 ") == WINTER
    assert dt.parse_local("2026-01-16 01:30") is None and dt.parse_local("32.01.2026 01:30") is None
    _use("Europe/Berlin")
    assert dt.parse_local("29.03.2026 02:30") is None, "the clocks go from 02:00 to 03:00"
    twice = dt.parse_local("25.10.2026 02:30")
    assert twice == datetime(2026, 10, 25, 0, 30, tzinfo=UTC), "the first of the two"
    assert dt.parse_local("29.03.2026 03:30") == datetime(2026, 3, 29, 1, 30, tzinfo=UTC)


def test_a_typed_day_begins_at_midnight_of_the_zone() -> None:
    assert dt.parse_day(" 16.01.2026 ") == datetime(2026, 1, 15, 21, tzinfo=UTC)
    for typed in ("16.01.2026 01:30", "2026-01-16", "31.02.2026", "16.01", "", "16.01.20266"):
        assert dt.parse_day(typed) is None, typed
    _use("Europe/Berlin")
    # 23 hours of the day the clocks go forward: to its last second is a sum of the wall clock.
    day = dt.parse_day("29.03.2026")
    assert day == datetime(2026, 3, 28, 23, tzinfo=UTC)
    assert day is not None and day + timedelta(hours=23, minutes=59, seconds=59) == datetime(2026, 3, 29, 21, 59, 59, tzinfo=UTC)


def test_a_scheduled_announcement_is_stored_in_utc() -> None:
    assert _parse_schedule_time("01.01.2099 00:30") == "2098-12-31T21:30:00+00:00"
    assert _parse_schedule_time("01.01.2020 00:30") is None
    _use("UTC+5")
    assert _parse_schedule_time("01.01.2099 00:30") == "2098-12-31T19:30:00+00:00"


def test_a_helpers_moment_is_shown_in_the_zone() -> None:
    from services.service_text import service_text

    text = service_text({
        "text": "reboot at 2026-12-20T01:05:00Z UTC into 6.8.0-1; the report comes after the boot",
        "msg": "reboot_utc_into_report_comes_after", "args": {"fires_at": "2026-12-20T01:05:00Z", "kernel": "6.8.0-1"}})
    assert "20.12.2026 04:05 МСК" in say(text)


# ── the setting ──────────────────────────────────────────────────────────────
class Meta:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get_meta(self, key: str) -> str | None:
        return self.values.get(key)

    async def set_meta(self, key: str, value: str) -> None:
        self.values[key] = value


class Users:
    async def require_superadmin(self, user_id: int) -> object:
        if user_id != 1:
            raise ServiceError("нет доступа", key="access_denied")
        return object()


class Audit:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def write_best_effort(self, **row: Any) -> None:
        self.rows.append(row)


def _service(meta: Meta | None = None) -> DisplayZoneService:
    return DisplayZoneService(store=meta or Meta(), users=Users(), audit=Audit())  # type: ignore[arg-type]


async def test_the_zone_is_saved_audited_and_in_force_after_a_restart() -> None:
    meta = Meta()
    service = _service(meta)
    assert (await service.load()).key == "UTC+3", "nothing stored: the default"
    await service.set(1, "europe/berlin")
    assert dt.zone().key == meta.values[META_KEY] == "Europe/Berlin"
    [row] = service.audit.rows  # type: ignore[attr-defined]
    assert row["action"] == "display_zone_changed" and row["details"] == {"from": "UTC+3", "to": "Europe/Berlin"}
    await service.set(1, "Europe/Berlin")
    assert len(service.audit.rows) == 1, "nothing changed"  # type: ignore[attr-defined]
    dt.use_zone(dt.parse_zone("UTC"))
    assert (await _service(meta).load()).key == dt.zone().key == "Europe/Berlin"


async def test_only_a_superadmin_sets_it_and_only_a_real_one() -> None:
    meta = Meta()
    with pytest.raises(ServiceError):
        await _service(meta).set(2, "UTC+5")
    with pytest.raises(InvalidOperation) as refused:
        await _service(meta).set(1, "Europe/Nowhere")
    assert refused.value.key == "tz_bad" and meta.values == {} and dt.zone().key == "UTC+3"


async def test_a_zone_the_host_lost_is_the_default(caplog: pytest.LogCaptureFixture) -> None:
    meta = Meta()
    meta.values[META_KEY] = "Europe/Nowhere"
    assert (await _service(meta).load()).key == "UTC+3" and "Europe/Nowhere" in caplog.text


async def test_a_change_of_the_zone_moves_no_moment() -> None:
    """The saved window, a key's term and a scheduled announcement: UTC, and as they were."""
    window = PackagesSettings("auto_security", 22, 2)
    term, sent = "2026-03-01T22:30:00+00:00", _parse_schedule_time("01.01.2099 00:30")
    inside = [hour for hour in range(24) if window.in_window(datetime(2026, 3, 1, hour, 59, tzinfo=UTC))]
    assert format_expiry_date(term) == "2 марта 2026" and window_text(window).startswith("01:00–03:00")
    await _service().set(1, "UTC-5")
    assert [hour for hour in range(24) if window.in_window(datetime(2026, 3, 1, hour, 59, tzinfo=UTC))] == inside == [22, 23]
    assert dt.moment(term) == datetime(2026, 3, 1, 22, 30, tzinfo=UTC), "it ends at the same moment"
    assert format_expiry_date(term) == "1 марта 2026", "another day on the calendar there"
    assert dt.when(sent) == "31.12.2098 16:30 UTC-5" and "(22:00–00:00 UTC)" in window_text(window)
