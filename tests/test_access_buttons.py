"""«⏸ Пауза», «⏳ Срок» and «📊 Лимит трафика» of an admin (docs/access-limits.md#the-buttons): from every card,
through the real routers and services, to the backends and the audit."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from access_desk import Desk, desk_of
from access_world import ADMIN, ANN, BOB, EVE, MOD, World

from bot import access_views as views
from bot.access_views import KEY, PERSON, SUBSCRIPTION, Subject, Target
from bot.handlers import admin_access
from i18n import t
from models.dto import KeyBundle, UserLimits, VpnKey
from models.enums import KeyBundleKind, QuotaPeriod, UserRole
from utils.display_time import parse_day

GB = 1024**3
OPEN, STOPPED = "▶️ Доступ открыт", "⏸ Доступ приостановлен"
OK = ["notice:ok"]

pytestmark = pytest.mark.timeout(60)


@pytest_asyncio.fixture
async def desk(tmp_path: Path) -> AsyncIterator[Desk]:
    world = await World.open(tmp_path)
    try:
        with desk_of(world) as made:
            yield made.by(ADMIN)
    finally:
        await world.db.close()


async def _bundle(world: World, owner: int = ANN) -> tuple[KeyBundle, list[VpnKey]]:
    bundle = await world.bundle(owner, kind=KeyBundleKind.BASIC)
    return bundle, await world.bundles_repo.list_keys_of_bundle(bundle.id)


async def _press(desk: Desk, action: str, *values: str) -> str:
    """The button of the screen with this *action* and these last *values*."""
    found = [data for data in desk.buttons if data.startswith(f"acc:{action}:") and data.split(":")[5:][:len(values)] == list(values)]
    assert len(found) == 1, (action, values, desk.buttons)
    return await desk.tap(found[0])


async def _terms(world: World, owner: int = ANN) -> dict[int, str | None]:
    return {key.id: key.expires_at for key in await world.vpn_keys.list_by_owner(owner, limit=100)}


# ── the card of a person ──────────────────────────────────────────────────────


async def test_what_the_card_of_a_person_says(desk: Desk) -> None:
    key = await desk.world.xray_key()
    shown = await desk.tap(f"admin:user:{ANN}")
    assert OPEN in shown.splitlines() and desk.line("Срок") == "Срок: бессрочно" and "Лимит трафика" not in shown
    await desk.world.access.set_quota(ADMIN, ANN, 100 * GB, QuotaPeriod.MONTH)
    await desk.world.access.set_key_expiry(ADMIN, key.id, timedelta(days=30))
    await desk.world.access.pause_key(ADMIN, key.id)
    shown = await desk.tap(f"admin:user:{ANN}")
    assert desk.line("Лимит трафика") == "Лимит трафика: 0 из 100 ГБ, сброс 1 января"
    assert desk.line("Срок") == "Срок: до 29 января"
    assert OPEN in shown.splitlines() and "⏸ ключ приостановлен" in shown.splitlines(), "one key is not the whole access"
    await desk.world.access.pause_user(ADMIN, ANN)
    shown = await desk.tap(f"admin:user:{ANN}")
    assert STOPPED in shown.splitlines() and shown.count("⏸") == 1, "what stops everything is said once"


async def test_what_a_moderator_sees_and_may_do(desk: Desk) -> None:
    key = await desk.world.xray_key()
    await desk.world.access.set_quota(ADMIN, ANN, 100 * GB, QuotaPeriod.MONTH)
    shown = await desk.by(MOD).tap(f"admin:user:{ANN}")
    assert OPEN in shown.splitlines() and "Лимит трафика" not in shown and "Срок" not in shown
    assert "Ключей нет" not in shown, "the moderator does not see the keys, there is one"
    assert [data for data in desk.buttons if data.startswith("acc:")] == [f"acc:pause:u:{ANN}:-"]
    await _press(desk, "pause")
    assert STOPPED in await _press(desk, "p", "none")
    assert not await desk.world.works(key) and (await desk.world.details("user_paused"))["actor"] == MOD
    assert OPEN in await _press(desk, "r")
    assert await desk.world.works(key)


@pytest.mark.parametrize("data", [
    f"acc:lim:u:{ANN}:-", f"acc:q:u:{ANN}:-:month:1000", f"acc:q:u:{ANN}:-:month:none", f"acc:qo:u:{ANN}:-:month",
    f"acc:zero:u:{ANN}:-", f"acc:term:u:{ANN}:-", f"acc:t:u:{ANN}:-:30:00000000", f"acc:td:u:{ANN}:-",
    "acc:pause:k:1:0", "acc:p:k:1:0:7", "acc:pd:k:1:0", "acc:card:k:1:0", "acc:term:k:1:0", "acc:t:k:1:0:none:00000000",
    "acc:pause:b:1:0", "acc:p:b:1:0:none", "acc:r:b:1:0", "acc:card:b:1:0", "acc:td:b:1:0",
])
async def test_the_limit_the_term_and_the_cards_of_keys_are_the_superadmins(desk: Desk, data: str) -> None:
    await desk.world.xray_key()
    await desk.world.bundle()
    before = await desk.world.actions(), await _terms(desk.world), await desk.world.limits.get(ANN)
    for user_id in (MOD, BOB, ANN):
        assert await desk.by(user_id).tap(data) == "Недостаточно прав" and desk.buttons == OK
        assert await desk.state.get_state() is None
    assert (await desk.world.actions(), await _terms(desk.world), await desk.world.limits.get(ANN)) == before


async def test_a_moderator_does_not_pause_the_staff(desk: Desk) -> None:
    await desk.world.users_repo.set_role(EVE, UserRole.MODERATOR, desk.world.clock.now())
    for user_id in (ADMIN, EVE):
        shown = await desk.by(MOD).tap(f"admin:user:{user_id}")
        assert OPEN in shown.splitlines() and not [data for data in desk.buttons if data.startswith("acc:")]
        for data in (f"acc:pause:u:{user_id}:-", f"acc:p:u:{user_id}:-:7", f"acc:r:u:{user_id}:-", f"acc:pd:u:{user_id}:-"):
            assert t("err_moderator_pauses_staff") in await desk.tap(data) and desk.buttons == OK
    assert await desk.by(ADMIN).tap(f"acc:p:u:{EVE}:-:none") and STOPPED in desk.shown


async def test_who_has_no_access_has_no_buttons_for_it(desk: Desk) -> None:
    await desk.world.xray_key()
    await desk.world.users.block_user(ADMIN, ANN)
    shown = await desk.tap(f"admin:user:{ANN}")
    assert OPEN not in shown and STOPPED not in shown and not [data for data in desk.buttons if data.startswith("acc:")]
    new = 500
    await desk.world.users_repo.upsert_profile(desk.world.profile(new), UserRole.PENDING_USER, desk.world.clock.now())
    await desk.tap(f"admin:user:{new}")
    assert not [data for data in desk.buttons if data.startswith("acc:")]
    # With a trial key there is something to stop and to extend.
    await desk.world.xray_key(new, allow_pending_owner=True)
    assert OPEN in await desk.tap(f"admin:user:{new}")
    assert [data for data in desk.buttons if data.startswith("acc:")] == [
        f"acc:pause:u:{new}:-", f"acc:lim:u:{new}:-", f"acc:term:u:{new}:-"]


# ── the pause ─────────────────────────────────────────────────────────────────


async def test_a_person_a_subscription_and_a_key_are_paused_and_returned(desk: Desk) -> None:
    world = desk.world
    single = await world.xray_key()
    bundle, (child, other) = await _bundle(world)
    for scope, target_id, card, stopped, going, action in (
        (PERSON, ANN, f"admin:user:{ANN}", [single, child, other], [], "user"),
        (SUBSCRIPTION, bundle.id, f"bundle:open:{bundle.id}:{ANN}:0", [child, other], [single], "key_bundle"),
        (KEY, single.id, f"key:open:{single.id}:{ANN}:0", [single], [child, other], "vpn_key"),
        (KEY, child.id, f"key:open:{child.id}:{ANN}:0", [child], [single, other], "vpn_key"),
    ):
        await desk.tap(card)
        menu = await _press(desk, "pause")
        assert menu.startswith("⏸ Пауза") and "Пользователь получит сообщение." in menu and "Сейчас" not in menu
        card_text = await _press(desk, "p", "7")
        assert card_text.startswith("✅ Пауза поставлена.") and "вернётся 6 января в 15:00 МСК" in card_text
        assert await world.all_work(stopped) == {False} and (not going or await world.all_work(going) == {True})
        assert await world.details(f"{action}_paused") == {
            "actor": ADMIN, "until": "2027-01-06T12:00:00+00:00", **({} if scope == PERSON else {"owner_user_id": ANN})}
        # Another end is another press of the same menu; «Возобновить» stands there and on the card.
        assert "Сейчас: ⏸" in await _press(desk, "pause") and f"acc:r:{scope}:{target_id}:{'-' if scope == PERSON else 0}" in desk.buttons
        assert "вернётся" not in await _press(desk, "p", "none")
        assert (await _press(desk, "r")).startswith("✅ Пауза снята.")
        assert await world.all_work([single, child, other]) == {True}


async def test_a_pause_until_a_typed_day(desk: Desk) -> None:
    key = await desk.world.xray_key()
    await desk.tap(f"acc:pause:u:{ANN}:-")
    prompt = await _press(desk, "pd")
    assert prompt.startswith("@user100 · 100") and "МСК" in prompt and desk.buttons == [f"acc:pause:u:{ANN}:-"]
    for typed, answer in (("завтра", "Нужна дата, например"), ("31.02.2027", "Нужна дата, например"),
                          ("30.12.2026", t("err_pause_in_past")), ("01.01.0001", t("err_pause_in_past"))):
        assert (await desk.type(typed)).startswith(answer) and desk.buttons == OK
        assert await desk.state.get_state() == "AccessStates:pause" and await desk.world.works(key), typed
    shown = await desk.type(" 15.01.2027 ")
    assert shown.startswith("✅ Пауза поставлена.") and f"{STOPPED}, вернётся 15 января" in shown.splitlines()
    assert await desk.state.get_state() is None and not any("Отправьте дату" in text for text in desk.texts)
    # The start of the day where the bot lives, UTC+3.
    assert (await desk.world.limits_of()).paused_until == "2027-01-14T21:00:00+00:00" and not await desk.world.works(key)


async def test_a_way_out_of_a_typed_step(desk: Desk) -> None:
    key = await desk.world.xray_key()
    for menu, step in ((f"acc:pause:k:{key.id}:0", "pd"), (f"acc:term:k:{key.id}:0", "td"), (f"acc:lim:u:{ANN}:-", "qo")):
        await desk.tap(menu)
        await _press(desk, step)
        assert await desk.state.get_state() is not None
        await desk.tap(desk.buttons[0])
        assert await desk.state.get_state() is None and any(data.startswith(f"acc:{step}:") for data in desk.buttons), menu
    await desk.type("250")
    assert await desk.world.limits.get(ANN) is None, "nobody asked for it any more"


async def test_a_pause_a_server_has_not_taken_yet(desk: Desk) -> None:
    key = await desk.world.xray_key()
    desk.world.host.down = True
    shown = await desk.tap(f"acc:p:k:{key.id}:0:none")
    assert shown.startswith(f"✅ Пауза поставлена.\n{t('acc_waiting')}")
    desk.world.host.down = False
    await desk.world.access.settle_due()
    assert not await desk.world.works(key)


async def test_what_another_reason_holds_stays_stopped(desk: Desk) -> None:
    key = await desk.world.xray_key()
    await desk.world.access.set_quota(ADMIN, ANN, GB, QuotaPeriod.MONTH)
    await desk.world.access.pause_user(ADMIN, ANN)
    desk.world.stats.move(str(key.email_label), down=GB)
    await desk.world.poll()
    shown = await desk.tap(f"acc:r:u:{ANN}:-")
    assert shown.startswith("✅ Пауза снята.") and "⏸ Закончился трафик, вернётся 1 января" in shown.splitlines()


# ── the term ──────────────────────────────────────────────────────────────────


async def test_the_term_of_a_key_and_of_a_subscription(desk: Desk) -> None:
    world = desk.world
    single = await world.xray_key()
    bundle, children = await _bundle(world)
    for card, ids, action in ((f"key:open:{single.id}:{ANN}:0", [single.id], "vpn_key_expiry_changed"),
                              (f"bundle:open:{bundle.id}:{ANN}:0", [key.id for key in children], "key_bundle_expiry_changed")):
        await desk.tap(card)
        menu = await _press(desk, "term")
        assert menu.startswith("⏳ Срок") and "Сейчас: бессрочно" in menu and "Дни считаются от сегодня." in menu
        assert not [data for data in desk.buttons if ":none:" in data], "it has no term as it is"
        button = next(data for data in desk.buttons if data.startswith("acc:t:") and ":30:" in data)
        assert (await desk.tap(button)).startswith("✅ Срок изменён.") and "29 января" in desk.shown
        # The second press of the same button finds another term than it was drawn for.
        assert (await desk.tap(button)).startswith("Срок уже изменился") and "29 января" in desk.shown
        await _press(desk, "term")
        assert "28 февраля" in await _press(desk, "t", "30")
        assert (await world.details(action))["to"] == "2027-02-28T12:00:00+00:00"
        assert {(await _terms(world))[key_id] for key_id in ids} == {"2027-02-28T12:00:00+00:00"}
        await _press(desk, "term")
        await _press(desk, "t", "none")
        assert {(await _terms(world))[key_id] for key_id in ids} == {None}


async def test_the_term_of_a_person_is_added_to_each_of_theirs(desk: Desk) -> None:
    world = desk.world
    first, endless = await world.xray_key(), await world.awg_key()
    bundle, children = await _bundle(world)
    await world.access.set_key_expiry(ADMIN, first.id, timedelta(days=10))
    await world.access.set_bundle_expiry(ADMIN, bundle.id, timedelta(days=20))
    assert "Сейчас: разный, ближайший до 9 января" in await desk.tap(f"acc:term:u:{ANN}:-")
    button = next(data for data in desk.buttons if data.startswith("acc:t:") and ":30:" in data)
    shown = await desk.tap(button)
    assert "Срок: разный, ближайший до 8 февраля" in shown.splitlines()
    then = {first.id: "2027-02-08T12:00:00+00:00", endless.id: None, **{key.id: "2027-02-18T12:00:00+00:00" for key in children}}
    assert await _terms(world) == then
    assert (await desk.tap(button)).startswith("Срок уже изменился") and await _terms(world) == then
    assert await world.details("user_expiry_changed") == {
        "actor": ADMIN,
        "from": {f"key {first.id}": ["2027-01-09T12:00:00+00:00"], f"subscription {bundle.id}": ["2027-01-19T12:00:00+00:00"]},
        "to": {f"key {first.id}": "2027-02-08T12:00:00+00:00", f"subscription {bundle.id}": "2027-02-18T12:00:00+00:00"}}
    # A date is for everything, to the last second of that day.
    await desk.tap(f"acc:td:u:{ANN}:-")
    assert "Срок: до 31 января" in (await desk.type("31.01.2027")).splitlines()
    assert set((await _terms(world)).values()) == {"2027-01-31T20:59:59+00:00"}


async def test_a_typed_term(desk: Desk) -> None:
    key = await desk.world.xray_key()
    await desk.tap(f"acc:td:k:{key.id}:0")
    for typed, answer in (("скоро", "Нужна дата, например"), ("29.12.2026", "Срок должен закончиться в будущем"),
                          ("31.12.2030", "Срок должен закончиться в будущем"), ("31.12.9999", "Срок должен закончиться в будущем")):
        assert (await desk.type(typed)).startswith(answer) and await desk.state.get_state() == "AccessStates:term", typed
    assert await _terms(desk.world) == {key.id: None}
    # Today is a day, too: its last second is ahead.
    assert (await desk.type("30.12.2026")).startswith("✅ Срок изменён.")
    assert await _terms(desk.world) == {key.id: "2026-12-30T20:59:59+00:00"}


async def test_an_ended_term_is_counted_from_today_and_the_key_is_back(desk: Desk) -> None:
    key = await desk.world.xray_key()
    await desk.world.access.set_key_expiry(ADMIN, key.id, timedelta(days=7))
    desk.world.clock.shift(days=10)
    await desk.world.expiry.suspend_expired_keys()
    assert not await desk.world.works(key)
    assert "Сейчас: истёк 6 января" in await desk.tap(f"acc:term:k:{key.id}:0")
    await _press(desk, "t", "7")
    assert await _terms(desk.world) == {key.id: "2027-01-16T12:00:00+00:00"} and await desk.world.works(key)


async def test_the_days_that_are_out_of_reach_are_not_offered(desk: Desk) -> None:
    key = await desk.world.xray_key()
    await desk.world.access.set_key_expiry(ADMIN, key.id, timedelta(days=300))
    await desk.tap(f"acc:term:k:{key.id}:0")
    assert [data.split(":")[5] for data in desk.buttons if data.startswith("acc:t:")] == ["7", "30", "none"]
    await _press(desk, "t", "30")
    await _press(desk, "term")
    await _press(desk, "t", "30")
    await _press(desk, "term")
    assert [data.split(":")[5] for data in desk.buttons if data.startswith("acc:t:")] == ["none"], "360 of 365 days"


async def test_without_keys_there_is_no_term(desk: Desk) -> None:
    await desk.tap(f"admin:user:{ANN}")
    assert [data for data in desk.buttons if data.startswith("acc:")] == [f"acc:pause:u:{ANN}:-", f"acc:lim:u:{ANN}:-"]
    assert t("err_expiry_nothing") in await desk.tap(f"acc:t:u:{ANN}:-:30:00000000")


# ── the traffic limit ─────────────────────────────────────────────────────────


async def test_the_limit(desk: Desk) -> None:
    world = desk.world
    key = await world.xray_key()
    await desk.tap(f"admin:user:{ANN}")
    menu = await _press(desk, "lim")
    assert "Сейчас: без лимита" in menu and "SOCKS5 не измеряется" in menu
    assert not [data for data in desk.buttons if data.startswith("acc:zero:") or data.endswith(":none")]
    assert [data.split(":")[5] for data in desk.buttons if data.startswith("acc:lim:")] == ["month", "week", "day", "days30", "never"]
    await _press(desk, "lim", "week")
    assert await world.limits.get(ANN) is None, "a period alone changes nothing"
    shown = await _press(desk, "q", "week", "1000")
    assert shown.startswith("✅ Лимит трафика: 100 ГБ в неделю.") and "Лимит трафика: 0 из 100 ГБ, сброс 4 января" in shown
    limits = await world.limits_of()
    assert (limits.quota_bytes, limits.quota_period) == (100 * GB, QuotaPeriod.WEEK)
    # What is counted stays with another amount of the same period, and goes with «Обнулить расход».
    world.stats.move(str(key.email_label), down=30 * GB, up=GB // 2)
    await world.poll()
    await _press(desk, "lim")
    assert "30,5 из 200 ГБ" in await _press(desk, "q", "week", "2000")
    await _press(desk, "lim")
    assert "0 из 200 ГБ" in await _press(desk, "zero") and desk.shown.startswith("✅ Расход обнулён.")
    assert (await world.details("user_usage_reset")) == {"actor": ADMIN, "used_bytes": 30 * GB + GB // 2}
    await _press(desk, "lim")
    shown = await _press(desk, "q", "week", "none")
    assert shown.startswith("✅ Лимит трафика снят.") and not desk.line("Лимит трафика:")
    assert (await world.limits_of()).quota_bytes is None


async def test_a_typed_limit(desk: Desk) -> None:
    await desk.tap(f"acc:lim:u:{ANN}:-:never")
    prompt = await _press(desk, "qo", "never")
    assert "без сброса" in prompt and desk.buttons == [f"acc:lim:u:{ANN}:-:never"]
    for typed, answer in (("много", t("err_acc_amount")), ("1,55", t("err_acc_amount")), ("-5", t("err_acc_amount")),
                          ("٣٠", t("err_acc_amount")), ("0", t("err_quota_amount")), ("1048576,1", t("err_quota_amount"))):
        assert await desk.type(typed) == answer and desk.buttons == OK
        assert await desk.state.get_state() == "AccessStates:quota", typed
    shown = await desk.type("1,5 ГБ")
    assert shown.startswith("✅ Лимит трафика: 1,5 ГБ без сброса.") and "Лимит трафика: 0 из 1,5 ГБ" in shown.splitlines()
    assert await desk.state.get_state() is None
    # The amount that is set stands among the buttons, and pressed it is the same amount.
    await desk.tap(f"acc:lim:u:{ANN}:-")
    assert [data.split(":")[6] for data in desk.buttons if data.startswith("acc:q:")] == ["15", "500", "1000", "2000", "5000", "none"]
    before = await desk.world.limits_of()
    await _press(desk, "q", "never", "15")
    assert (await desk.world.limits_of()).quota_bytes == before.quota_bytes


async def test_a_limit_that_nobody_would_count(desk: Desk) -> None:
    desk.world.change(xray_stats_interval=0)
    assert "XRAY_STATS_INTERVAL" in await desk.tap(f"acc:q:u:{ANN}:-:month:1000") and desk.buttons == OK
    await desk.tap(f"acc:qo:u:{ANN}:-:month")
    assert "XRAY_STATS_INTERVAL" in await desk.type("10") and await desk.world.limits.get(ANN) is None
    assert await desk.state.get_state() is None, "another amount would not be counted either"


# ── what is not a button of ours, and what is gone ────────────────────────────


@pytest.mark.parametrize("data", [
    "acc:p:u:100:-:5", "acc:p:u:100:-", "acc:p:u:100:-:7:7", "acc:p:x:100:-:7", "acc:p:u:-1:-:7", "acc:p:u:100:-:07",
    "acc:p:u:100:-:٧", "acc:pause:u:abc:-", "acc:card:u:100", "acc:r:u:100:-:1", "acc:t:u:100:-:7", "acc:t:u:100:-:1:00000000",
    "acc:lim:k:1:0", "acc:lim:u:100:-:year", "acc:q:u:100:-:month", "acc:q:u:100:-:year:1000", "acc:q:u:100:-:month:-5",
    "acc:q:u:100:-:month:abc", "acc:q:k:1:0:month:1000", "acc:qo:u:100:-", "acc:zero:b:1:0",
])
async def test_a_bad_button_does_nothing(desk: Desk, data: str) -> None:
    await desk.world.xray_key()
    before = await desk.world.actions()
    assert t("invalid_callback_btn") in await desk.tap(data)
    assert await desk.world.actions() == before and await desk.state.get_state() is None


async def test_what_is_gone_is_neither_paused_nor_extended(desk: Desk) -> None:
    world = desk.world
    key = await world.xray_key()
    bundle, _ = await _bundle(world)
    await world.xray.revoke_xray_key(ADMIN, key.id)
    await world.bundles.revoke_bundle(ANN, bundle.id)
    for card in (f"key:open:{key.id}:{ANN}:0", f"bundle:open:{bundle.id}:{ANN}:0"):
        await desk.tap(card)
        assert not [data for data in desk.buttons if data.startswith("acc:")], card
    for action in ("pause", "term", "p", "td"):
        tail = ":7" if action == "p" else ""
        assert await desk.tap(f"acc:{action}:k:{key.id}:0{tail}") == t("err_access_key_not_standing")
        assert await desk.tap(f"acc:{action}:b:{bundle.id}:0{tail}") == t("err_access_bundle_not_standing")
    assert await desk.tap("acc:pause:k:999:0") == t("err_key_not_found")


async def test_what_goes_while_a_date_is_typed(desk: Desk) -> None:
    """No other date would do: the step is over."""
    key = await desk.world.xray_key()
    await desk.tap(f"acc:pd:k:{key.id}:0")
    await desk.world.xray.revoke_xray_key(ADMIN, key.id)
    assert await desk.type("15.01.2027") == t("err_access_key_not_standing") and desk.buttons == ["menu:main"]
    assert await desk.state.get_state() is None


# ── the list of a person's keys, and the way between a key and its subscription ──


async def test_the_admins_list_has_the_subscriptions(desk: Desk) -> None:
    world = desk.world
    single = await world.xray_key()
    world.clock.shift(minutes=1)
    bundle, children = await _bundle(world)
    await desk.tap(f"admin:ukeys:{ANN}:0")
    opened = [data for data in desk.buttons if data.split(":")[1] == "open"]
    assert f"bundle:open:{bundle.id}:{ANN}:0" in opened and len(opened) == 4
    assert {f"key:open:{key.id}:{ANN}:0" for key in (single, *children)} < set(opened)
    # The card has what an admin does with it, and leads back.
    await desk.tap(f"bundle:open:{bundle.id}:{ANN}:0")
    assert desk.buttons == [f"acc:pause:b:{bundle.id}:0", f"acc:term:b:{bundle.id}:0", f"admin:ukeys:{ANN}:0"]
    assert await world.details("stats_viewed") == {"actor": ADMIN, "target_user_id": ANN}
    # A key of the subscription has its term: the way there stands in its place.
    await desk.tap(f"key:open:{children[0].id}:{ANN}:0")
    assert f"acc:card:b:{bundle.id}:0" in desk.buttons and not [data for data in desk.buttons if data.startswith("acc:term:")]
    assert "All-in-One" in await desk.tap(f"acc:card:b:{bundle.id}:0") and desk.buttons[-1] == f"admin:ukeys:{ANN}:0"
    assert await desk.tap(f"acc:t:k:{children[0].id}:0:30:00000000") == t("err_expiry_of_bundle_key")
    # Nobody else's list, and nobody else.
    await desk.tap(f"admin:ukeys:{BOB}:0")
    assert not [data for data in desk.buttons if data.split(":")[1] == "open"]
    for user_id in (MOD, BOB):
        assert "All-in-One" not in await desk.by(user_id).tap(f"bundle:open:{bundle.id}:{ANN}:0")


async def test_with_the_subscriptions_switched_off(desk: Desk) -> None:
    _, children = await _bundle(desk.world)
    desk.services.settings = desk.services.key_bundle_views.settings = replace(desk.world.settings, subscription_enabled=False)
    await desk.tap(f"admin:ukeys:{ANN}:0")
    assert not [data for data in desk.buttons if data.startswith("bundle:")]
    await desk.tap(f"key:open:{children[0].id}:{ANN}:0")
    assert [data for data in desk.buttons if data.startswith("acc:")] == [f"acc:pause:k:{children[0].id}:0"]
    assert "All-in-One" not in await desk.tap(f"acc:pause:b:{children[0].id}:0")


async def test_the_admins_own_cards(desk: Desk) -> None:
    """Opened from «Мои ключи»: the buttons lead back there, and nobody is told what they do themselves."""
    world = desk.world
    key = await world.xray_key(ADMIN)
    bundle, _ = await _bundle(world, ADMIN)
    for card, scope, target_id in ((f"key:open:{key.id}", KEY, key.id), (f"bundle:open:{bundle.id}", SUBSCRIPTION, bundle.id)):
        await desk.tap(card)
        own = [data for data in desk.buttons if data.startswith("acc:")]
        assert own == [f"acc:pause:{scope}:{target_id}:-", f"acc:term:{scope}:{target_id}:-"]
        rest = [data for data in desk.buttons if not data.startswith("acc:")]
        assert "Пользователь получит сообщение" not in await desk.tap(own[0])
        await desk.tap(f"acc:card:{scope}:{target_id}:-")
        assert [data for data in desk.buttons if not data.startswith("acc:")] == rest, "the same card"
    for card in (f"key:open:{key.id}", f"bundle:open:{bundle.id}", "keys:list"):
        await desk.by(BOB).tap(card)
        assert not [data for data in desk.buttons if data.startswith("acc:")], "somebody else's"
    ours = await world.xray_key(BOB)
    await desk.by(BOB).tap(f"key:open:{ours.id}")
    assert f"key:revoke:{ours.id}" in desk.buttons and not [data for data in desk.buttons if data.startswith("acc:")]


# ── the buttons themselves ────────────────────────────────────────────────────


@pytest.mark.parametrize("target", [
    Target(PERSON, 2**53 - 1), Target(SUBSCRIPTION, 10**12, 99999), Target(KEY, 10**12, 99999), Target(KEY, 10**12),
], ids=["person", "subscription", "key", "own_key"])
def test_every_button_fits_and_comes_back(target: Target) -> None:
    limits = UserLimits(1, quota_bytes=1 << 50, quota_period=QuotaPeriod.DAYS30)
    subject = Subject(target=target, owner_id=1, name="x", state="⏸", paused=True, term="x", has_term=True, stamp="0" * 8,
                      told=True, days=views.TERM_DAYS, limits=limits)
    keyboards = [views.pause_keyboard(subject), views.term_keyboard(subject), views.cancel_to(target, "lim", "days30"),
                 *(views.quota_keyboard(subject, period) for period in QuotaPeriod)]
    for button in (button for keyboard in keyboards for row in keyboard.inline_keyboard for button in row):
        assert button.callback_data is not None and len(button.callback_data.encode()) <= 64
        parsed = views.parse_data(button.callback_data)
        assert parsed is not None and parsed[0] == target


@pytest.mark.parametrize(("typed", "tenths"), [
    ("50", 500), (" 1,5 ", 15), ("1.5 GB", 15), ("0,1 гб", 1), ("1048576", 10485760), ("007", 70), ("", None), (",5", None),
    ("1,", None), ("1 000", None), ("1e3", None), ("12345678", None), ("50 МБ", None), ("50\n60", None),
])
def test_a_typed_amount(typed: str, tenths: int | None) -> None:
    amount = views.bytes_of(typed)
    assert (views.tenths(amount) if amount is not None else None) == tenths


def test_an_amount_is_the_same_on_the_button_and_in_the_database() -> None:
    for count in (1, 3, 7, 15, 999, 10485759, 10485760):
        assert views.tenths(views.of_tenths(count)) == count


def test_the_days_of_a_button() -> None:
    assert views.days_of("none", (1, 7)) is None and views.days_of("7", (1, 7)) == timedelta(days=7)
    for raw in ("2", "", "07", "+7", "7.0"):
        with pytest.raises(ValueError):
            views.days_of(raw, (1, 7))


def test_the_example_is_a_day_that_would_do() -> None:
    day = parse_day(admin_access._example())
    assert day is not None and timedelta(days=12) < day - datetime.now(day.tzinfo) < timedelta(days=15)
