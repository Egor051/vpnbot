"""What people hear about their access (bot/access_notifier.py, docs/access-limits.md#what-the-person-sees): each
thing once, in their language, and nothing that is not so any more."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from access_world import ADMIN, ANN, BOB, MOD, NOW, World

from bot import access_notifier as module
from bot.access_notifier import NAMES, AccessNotifier
from bot.formatters import bundle_title, key_title
from i18n import use_locale
from models.dto import VpnKey
from models.enums import KeyBundleKind, QuotaPeriod, SuspendReason, UserRole
from services.access_state import AccessEvent, AccessNews
from services.announcements import AnnouncementService
from services.user_texts import UserTexts, show

GB = 1024**3
STAY = " Ключи останутся прежними, удалять их из приложения не нужно."
UPDATE = " Если серверы в приложении не появились, обновите подписку."


class Post:
    """The world with the notifier on: :meth:`told` sends what waits and says what it was."""

    def __init__(self, world: World) -> None:
        self.world = world
        announcements = AnnouncementService(users=world.users, users_repo=world.users_repo, audit=world.audit, delay_seconds=0)
        self.notifier = AccessNotifier(access=world.access, users=world.users_repo, vpn_keys=world.vpn_keys,
                                       bundles=world.bundles_repo, announcements=announcements)
        self.notifier.bot = world.bot  # type: ignore[assignment]
        world.access.tell = self.notifier.put

    async def told(self) -> list[tuple[int, str]]:
        while self.notifier.waiting:
            await self.notifier.send_next()
        sent, self.world.bot.sent = self.world.bot.sent, []
        return sent

    async def use(self, key: VpnKey, gigabytes: float) -> list[tuple[int, str]]:
        """*key* moves traffic, and the minute's pass comes."""
        self.world.stats.move(str(key.email_label), down=int(gigabytes * GB))
        return await self.minute()

    async def minute(self) -> list[tuple[int, str]]:
        await self.world.poll()
        await self.world.access.settle_due()
        return await self.told()


@pytest_asyncio.fixture
async def post(tmp_path: Path) -> AsyncIterator[Post]:
    world = await World.open(tmp_path)
    yield Post(world)
    await world.db.close()


# ── the quota ─────────────────────────────────────────────────────────────────


async def test_most_of_the_quota_and_all_of_it_once_a_period(post: Post) -> None:
    world = post.world
    key = await world.xray_key()
    await world.access.set_quota(ADMIN, ANN, 10 * GB, QuotaPeriod.MONTH)
    assert await post.use(key, 7.5) == []
    assert await post.use(key, 0.75) == [(ANN, "📊 Трафик заканчивается: 8,2 из 10 ГБ, сброс 1 января.")]
    assert await post.use(key, 1) == [] == await post.minute()
    assert await post.use(key, 1) == [
        (ANN, "⏸ Трафик закончился: 10,2 из 10 ГБ, сброс 1 января. Ключи и прокси остановлены.")]
    assert await post.minute() == []
    # The next month: back, and from the beginning.
    world.clock.shift(days=2)
    assert await post.minute() == [(ANN, f"▶️ Доступ снова работает: VLESS TCP #1.{UPDATE}")]
    assert await post.use(key, 8.5) == [(ANN, "📊 Трафик заканчивается: 8,5 из 10 ГБ, сброс 1 февраля.")]


async def test_past_both_at_once_only_the_end_is_said(post: Post) -> None:
    key = await post.world.xray_key()
    await post.world.access.set_quota(ADMIN, ANN, GB, QuotaPeriod.NEVER)
    assert await post.use(key, 3) == [(ANN, "⏸ Трафик закончился: 3 из 1 ГБ. Ключи и прокси остановлены.")]
    assert await post.minute() == []


async def test_another_quota_is_told_of_anew_and_the_same_one_is_not(post: Post) -> None:
    world = post.world
    key = await world.xray_key()
    await world.access.set_quota(ADMIN, ANN, 10 * GB, QuotaPeriod.MONTH)
    assert len(await post.use(key, 9)) == 1
    await world.access.set_quota(ADMIN, ANN, 10 * GB, QuotaPeriod.MONTH)  # the button pressed once more
    assert await post.minute() == []
    await world.access.set_quota(ADMIN, ANN, 11 * GB, QuotaPeriod.MONTH)
    assert await post.minute() == [(ANN, "📊 Трафик заканчивается: 9 из 11 ГБ, сброс 1 января.")]
    await world.access.set_quota(ADMIN, ANN, 5 * GB, QuotaPeriod.MONTH)
    assert await post.minute() == [
        (ANN, "⏸ Трафик закончился: 9 из 5 ГБ, сброс 1 января. Ключи и прокси остановлены.")]
    # A larger one: the access is back, and nothing more is said of 45 %.
    await world.access.set_quota(ADMIN, ANN, 20 * GB, QuotaPeriod.MONTH)
    assert await post.minute() == [(ANN, f"▶️ Доступ снова работает: VLESS TCP #1.{UPDATE}")]
    await world.access.reset_usage(ADMIN, ANN)
    assert await post.use(key, 16) == [(ANN, "📊 Трафик заканчивается: 16 из 20 ГБ, сброс 1 января.")]


async def test_a_person_who_is_paused_hears_of_the_quota_afterwards(post: Post) -> None:
    world = post.world
    key = await world.xray_key()
    await world.access.set_quota(ADMIN, ANN, 10 * GB, QuotaPeriod.MONTH)
    await world.access.pause_user(ADMIN, ANN)
    await post.told()
    assert await post.use(key, 8.5) == []  # the connections that were open
    await world.access.resume_user(ADMIN, ANN)
    assert [text for _, text in await post.minute()] == [
        f"▶️ Доступ снова работает: VLESS TCP #1.{UPDATE}", "📊 Трафик заканчивается: 8,5 из 10 ГБ, сброс 1 января."]


async def test_a_quota_changed_before_the_message_went(post: Post) -> None:
    world = post.world
    key = await world.xray_key()
    await world.access.set_quota(ADMIN, ANN, 10 * GB, QuotaPeriod.MONTH)
    world.stats.move(str(key.email_label), down=9 * GB)
    await world.poll()
    await world.access.settle_due()
    await world.access.clear_quota(ADMIN, ANN)
    assert post.notifier.waiting == 1 and await post.told() == []


async def test_the_mark_of_a_warning_is_of_what_is_so_now(post: Post) -> None:
    limits, access = post.world.limits, post.world.access
    key = await post.world.xray_key()
    await access.set_quota(ADMIN, ANN, 10 * GB, QuotaPeriod.MONTH)
    post.world.stats.move(str(key.email_label), down=9 * GB)
    await post.world.poll()
    began = (await post.world.limits_of()).period_started_at
    assert not await limits.mark_warned(ANN, 100, period_started_at=began), "90 % are used"
    assert not await limits.mark_warned(ANN, 80, period_started_at="2026-11-30T21:00:00+00:00"), "of another period"
    assert await limits.mark_warned(ANN, 80, period_started_at=began)
    assert not await limits.mark_warned(ANN, 80, period_started_at=began), "told already"
    assert not await limits.mark_warned(BOB, 80, period_started_at=None), "no limits at all"


# ── the pause and the return ──────────────────────────────────────────────────


async def test_a_pause_says_why_what_and_until_when(post: Post) -> None:
    world = post.world
    await world.everything()
    bundle = await world.bundle(kind=KeyBundleKind.BASIC)
    child = (await world.bundles_repo.list_keys_of_bundle(bundle.id))[0]
    week = timedelta(days=7)
    all_of_it = "All-in-One #4, Hysteria2 #3, AmneziaWG #2, VLESS TCP #1, SOCKS5"
    for pause, resume, target, reason, what in (
        (world.access.pause_user, world.access.resume_user, ANN, "Доступ приостановлен", all_of_it),
        (world.access.pause_bundle, world.access.resume_bundle, bundle.id, "Подписка приостановлена", "All-in-One #4"),
        (world.access.pause_key, world.access.resume_key, 1, "Ключ приостановлен", "VLESS TCP #1"),
        (world.access.pause_key, world.access.resume_key, child.id, "Ключ приостановлен", f"VLESS TCP #{child.id}"),
    ):
        await pause(MOD, target, week)
        [(to, text)] = await post.told()
        assert to == ANN and text.startswith(f"⏸ {reason}, вернётся 6 января в 15:00 МСК: ") and text.endswith(f".{STAY}")
        assert sorted(_named(text, ": ", STAY)) == sorted(what.split(", ")), text
        # The same button once more: nothing new. Another end is news.
        await pause(MOD, target, week)
        assert await post.told() == []
        await pause(MOD, target)
        [(_, text)] = await post.told()
        assert text.startswith(f"⏸ {reason}: ")
        await resume(MOD, target)
        [(to, text)] = await post.told()
        assert to == ANN and text.startswith("▶️ Доступ снова работает: ") and sorted(_named(text, ": ", UPDATE)) == sorted(what.split(", "))
        await resume(MOD, target)
        assert await post.told() == []


def _named(text: str, after: str, tail: str) -> list[str]:
    return text.removesuffix(tail).removesuffix(".").split(after)[-1].split(", ")


async def test_a_pause_that_ends_by_itself_is_told_of(post: Post) -> None:
    key = await post.world.hy2_key()
    await post.world.access.pause_user(ADMIN, ANN, timedelta(hours=1))
    await post.told()
    post.world.clock.shift(hours=1)
    assert await post.minute() == [(ANN, f"▶️ Доступ снова работает: Hysteria2 #{key.id}.{UPDATE}")]
    assert await post.minute() == []


async def test_a_pause_under_a_wider_one_names_its_own_reason_and_the_day_it_is_back(post: Post) -> None:
    """The day is the later of the two, and lifted under the other one it is no return."""
    world = post.world
    key = await world.xray_key()
    await world.access.pause_user(ADMIN, ANN, timedelta(days=10))
    await post.told()
    await world.access.pause_key(ADMIN, key.id, timedelta(days=1))
    assert await post.told() == [(ANN, f"⏸ Ключ приостановлен, вернётся 9 января в 15:00 МСК: VLESS TCP #1.{STAY}")]
    await world.access.resume_key(ADMIN, key.id)
    assert await post.told() == []


async def test_a_return_is_told_when_it_has_happened(post: Post) -> None:
    """Two backends, one of them down: the subscription is back with its first key, and once."""
    world = post.world
    await world.bundle(kind=KeyBundleKind.BASIC)
    single = await world.xray_key()
    await world.access.pause_user(ADMIN, ANN)
    await post.told()
    world.host.down = True
    await world.access.resume_user(ADMIN, ANN)
    assert await post.told() == [(ANN, f"▶️ Доступ снова работает: All-in-One #1.{UPDATE}")]
    world.host.down = False
    assert await post.minute() == [(ANN, f"▶️ Доступ снова работает: VLESS TCP #{single.id}.{UPDATE}")]
    assert await world.works(single)


async def test_what_is_paused_again_before_the_message_is_not_said_to_work(post: Post) -> None:
    key = await post.world.xray_key()
    await post.world.access.pause_key(ADMIN, key.id)
    await post.told()
    await post.world.access.resume_key(ADMIN, key.id)
    await post.world.access.pause_user(ADMIN, ANN)
    [(_, text)] = await post.told()
    assert text.startswith("⏸ Доступ приостановлен: ")


async def test_a_pause_of_somebody_who_has_nothing_is_no_news(post: Post) -> None:
    await post.world.access.pause_user(ADMIN, ANN)
    await post.world.access.resume_user(ADMIN, ANN)
    assert await post.told() == []


# ── the term ──────────────────────────────────────────────────────────────────


async def test_another_term_is_told_with_what_it_is_of(post: Post) -> None:
    world = post.world
    key, endless = await world.xray_key(), await world.awg_key()
    bundle = await world.bundle(kind=KeyBundleKind.BASIC)
    await world.access.set_key_expiry(ADMIN, key.id, timedelta(days=30))
    assert await post.told() == [(ANN, "📅 Срок изменён:\n• VLESS TCP #1: до 29 января")]
    await world.access.set_bundle_expiry(ADMIN, bundle.id, datetime(2027, 3, 1, 12, tzinfo=datetime.fromisoformat(NOW).tzinfo))
    assert await post.told() == [(ANN, "📅 Срок изменён:\n• All-in-One #3: до 1 марта")]
    await world.access.set_user_expiry(ADMIN, ANN, timedelta(days=7))
    [(_, text)] = await post.told()
    assert sorted(text.splitlines()[1:]) == ["• All-in-One #3: до 8 марта", "• VLESS TCP #1: до 5 февраля"], "what has a term"
    await world.access.set_user_expiry(ADMIN, ANN, None)
    [(_, text)] = await post.told()
    assert sorted(text.splitlines()[1:]) == [
        "• All-in-One #3: бессрочно", f"• AmneziaWG #{endless.id}: бессрочно", "• VLESS TCP #1: бессрочно"]


async def test_a_longer_term_that_brings_a_key_back_is_one_message(post: Post) -> None:
    key = await post.world.xray_key()
    await post.world.access.set_key_expiry(ADMIN, key.id, timedelta(days=1))
    post.world.clock.shift(days=2)
    await post.world.expiry.suspend_expired_keys()
    await post.told()
    await post.world.access.set_key_expiry(ADMIN, key.id, timedelta(days=30))
    assert await post.world.works(key) and await post.told() == [(ANN, "📅 Срок изменён:\n• VLESS TCP #1: до 31 января")]


# ── to whom, in which words ───────────────────────────────────────────────────


async def test_in_the_language_of_the_person(post: Post) -> None:
    await post.world.users_repo.set_language(ANN, "en", NOW)
    key = await post.world.xray_key()
    await post.world.access.set_quota(ADMIN, ANN, 10 * GB, QuotaPeriod.MONTH)
    with use_locale("ru"):
        assert await post.use(key, 8.5) == [(ANN, "📊 You are running out of traffic: 8.5 of 10 GB, resets on 1 January.")]
        await post.world.access.pause_key(ADMIN, key.id)
        assert await post.told() == [(ANN, "⏸ Key paused: VLESS TCP #1. The keys stay the same, there is no need to delete them from the app.")]


async def test_nobody_is_told_what_they_did_and_the_blocked_nothing(post: Post) -> None:
    world = post.world
    key, theirs = await world.xray_key(ADMIN), await world.xray_key(ANN)
    await world.access.pause_user(ADMIN, ADMIN)
    await world.access.resume_user(ADMIN, ADMIN)
    await world.access.set_key_expiry(ADMIN, key.id, timedelta(days=30))
    assert await post.told() == []
    # But the end of a pause of their own is news for them, too.
    await world.access.pause_key(ADMIN, key.id, timedelta(hours=1))
    world.clock.shift(hours=2)
    assert await post.minute() == [(ADMIN, f"▶️ Доступ снова работает: VLESS TCP #1.{UPDATE}")]
    await world.access.pause_key(ADMIN, theirs.id)
    await world.users_repo.set_role(ANN, UserRole.BLOCKED_USER, NOW, blocked_at=NOW)
    assert post.notifier.waiting == 1 and await post.told() == []


async def test_the_owners_own_words(post: Post) -> None:
    show(UserTexts({("access_paused", "ru"): "Стоп! {reason}: {what}. Вопросы — @support"}, frozenset()))
    key = await post.world.xray_key()
    await post.world.access.pause_key(ADMIN, key.id)
    assert await post.told() == [(ANN, "Стоп! Ключ приостановлен: VLESS TCP #1. Вопросы — @support")]


async def test_a_name_an_admin_gave_is_only_a_name(post: Post, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "key_title", lambda key: f"<b>{key.id}</b> & Co")
    key = await post.world.xray_key()
    await post.world.access.pause_key(ADMIN, key.id)
    assert "&lt;b&gt;1&lt;/b&gt; &amp; Co" in (await post.told())[0][1]
    await post.world.access.set_key_expiry(ADMIN, key.id, timedelta(days=30))
    assert "&lt;b&gt;1&lt;/b&gt; &amp; Co" in (await post.told())[0][1]


async def test_a_long_list_is_cut(post: Post) -> None:
    for _ in range(NAMES + 2):
        await post.world.hy2_key()
    await post.world.access.pause_user(ADMIN, ANN)
    [(_, text)] = await post.told()
    assert text.count("Hysteria2 #") == NAMES and " и ещё 2." in text
    await post.world.access.set_user_expiry(ADMIN, ANN, timedelta(days=30))
    [(_, text)] = await post.told()
    assert text.count("•") == NAMES and text.endswith("\nи ещё 2")


async def test_a_key_that_is_gone_by_then_is_not_named(post: Post) -> None:
    first, second = await post.world.hy2_key(), await post.world.hy2_key()
    await post.world.access.pause_user(ADMIN, ANN)
    await post.world.hysteria.revoke_hysteria2_key_system(first.id, actor_user_id=ADMIN)
    [(_, text)] = await post.told()
    assert f"#{second.id}." in text and f"#{first.id}" not in text
    await post.world.access.resume_user(ADMIN, ANN)
    await post.world.hysteria.revoke_hysteria2_key_system(second.id, actor_user_id=ADMIN)
    assert post.notifier.waiting == 1 and await post.told() == []


# ── the task that sends ───────────────────────────────────────────────────────


async def test_the_messages_go_one_after_another_and_a_failed_one_stops_nothing(
    post: Post, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(module, "_PAUSE_SECONDS", 0)
    ann, bob = await post.world.xray_key(ANN), await post.world.xray_key(BOB)
    await post.world.access.pause_key(ADMIN, ann.id)
    await post.world.access.pause_key(ADMIN, bob.id)

    text = post.notifier.text

    async def broken_for_ann(event: AccessEvent) -> str | None:
        if event.user_id == ANN:
            raise RuntimeError("the database is locked")
        return await text(event)

    post.notifier.text = broken_for_ann  # type: ignore[method-assign]
    with caplog.at_level(logging.WARNING, logger=module.__name__):
        task = asyncio.create_task(post.notifier.run())
        await _until(lambda: bool(post.world.bot.sent))
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert [to for to, _ in post.world.bot.sent] == [BOB] and "is not sent" in caplog.text


async def _until(done: Callable[[], bool]) -> None:
    async with asyncio.timeout(20):
        while not done():
            await asyncio.sleep(0)


async def test_too_many_at_once_never_hold_up_the_work(caplog: pytest.LogCaptureFixture) -> None:
    nothing: Any = SimpleNamespace()
    notifier = AccessNotifier(access=nothing, users=nothing, vpn_keys=nothing, bundles=nothing, announcements=nothing)
    with caplog.at_level(logging.WARNING, logger=module.__name__):
        for user_id in range(module._WAITING + 3):
            notifier.put(AccessEvent(user_id, AccessNews.PAUSED, reason=SuspendReason.USER_PAUSED))
    assert notifier.waiting == module._WAITING and len(caplog.records) == 3


async def test_the_lists_of_the_bot_have_the_same_names(post: Post) -> None:
    key = await post.world.xray_key()
    bundle = await post.world.bundle(kind=KeyBundleKind.BASIC)
    await post.world.access.pause_user(ADMIN, ANN)
    [(_, text)] = await post.told()
    assert key_title(key) in text and bundle_title(bundle) in text
