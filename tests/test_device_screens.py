"""«📱 Устройства» in the bot (docs/devices.md#the-screens): the admin's and the person's own, through the real
routers and services."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path

import pytest
import pytest_asyncio
from access_desk import Desk, desk_of
from access_world import ADMIN, ANN, BOB, EVE, MOD, NOW, World
from test_settings_params import World as ParamWorld, world as params  # noqa: F401

from bot.device_views import ON_PAGE, common_limit_text
from i18n import t, use_locale
from models.dto import KeyBundle
from models.enums import UserRole
from repositories.devices import DeviceStore, Fetch
from services.devices import CommonLimitFacts
from services.errors import ServiceError

AT = int(datetime.fromisoformat(NOW).timestamp())
OK = ["notice:ok"]
OF_ANN = f"dev:l:a{ANN}:0"

pytestmark = pytest.mark.timeout(60)


@pytest_asyncio.fixture
async def desk(tmp_path: Path) -> AsyncIterator[Desk]:
    world = await World.open(tmp_path)
    try:
        with desk_of(world) as made:
            yield made.by(ADMIN)
    finally:
        await world.db.close()


def come(desk: Desk, bundle: KeyBundle, hwid: str | None, model: str = "iPhone 15", *, app: str = "Happ", at: int = AT) -> str:
    """A device fetches the subscription; its id in the buttons."""
    device = hwid and hwid * 64
    DeviceStore(desk.world.devices.store.path, creates=True).admit(
        Fetch(bundle.user_id, bundle.id, app, at, device=device, os="iOS 18.1", model=model), live={bundle.id}, keys=0, limit=0)
    return (device or "")[:12]


def row(desk: Desk) -> list[str]:
    """What is written on the button of a card."""
    return [label for label, data in zip(desk.labels, desk.buttons, strict=True) if data.startswith("dev:l:")]


async def test_an_admin_sees_the_devices_and_sets_the_limit(desk: Desk) -> None:
    first, second = await desk.world.bundle(), await desk.world.bundle()
    await desk.world.awg_key()
    come(desk, first, "a")
    come(desk, second, "a", at=AT + 60)
    come(desk, second, "b", "Pixel <b>8</b>", app="INCY", at=AT + 30)
    come(desk, first, None, app="v2rayNG")
    await desk.tap(f"admin:user:{ANN}")
    assert row(desk) == ["📱 Устройства: 3"]

    shown = await desk.tap(OF_ANN)
    assert shown.splitlines()[:5] == [
        "📱 Устройства", f"@user{ANN} · {ANN}", "Занято мест: 3", "Из них одиночными ключами: 1", "Лимит: нет (общий)"]
    titles = [f"All-in-One #{bundle.display_no}" for bundle in (second, first)]
    assert "1. iPhone 15, iOS 18.1\nHapp · 30.12.2026 15:01 МСК · " + " · ".join(titles) in shown
    assert f"2. Pixel <b>8</b>, iOS 18.1\nINCY · 30.12.2026 15:00 МСК · {titles[0]}" in shown, "what an app sends is text"
    assert "Не сообщают устройство: v2rayNG." in shown and "за 24 часа" not in shown

    shown = await desk.tap(f"dev:m:a{ANN}:")
    assert shown.startswith("📱 Лимит устройств") and "v2rayNG" in shown and "⚙️ Параметры → 🔗 Подписка" in shown
    shown = await desk.tap(f"dev:s:a{ANN}:2")
    assert shown.startswith("✅ Лимит устройств: 2.") and "Занято мест: 3 из 2" in shown and "Лимит: 2 (свой)" in shown
    assert await desk.world.details("user_device_limit_set") == {"actor": ADMIN, "device_limit": 2, "device_limit_before": None}
    await desk.tap(f"admin:user:{ANN}")
    assert row(desk) == ["📱 Устройства: 3 из 2"]
    assert (await desk.tap(f"dev:s:a{ANN}:0")).startswith("✅ Лимит устройств: нет.") and "Лимит: нет (свой)" in desk.shown
    assert (await desk.tap(f"dev:s:a{ANN}:common")).startswith("✅ Лимит устройств: нет.") and "общий" in desk.shown
    assert f"admin:user:{ANN}" in desk.buttons, "«Назад» is the card"


async def test_an_admin_unbinds_as_many_as_needed(desk: Desk) -> None:
    bundle = await desk.world.bundle()
    phone, tablet = come(desk, bundle, "a"), come(desk, bundle, "b", "iPad")
    await desk.tap(OF_ANN)
    shown = await desk.tap(f"dev:a:a{ANN}:{phone}")
    assert "за 24 часа" not in shown
    assert shown.startswith("Отвязать iPhone 15, iOS 18.1?") and desk.buttons == [f"dev:u:a{ANN}:{phone}", OF_ANN]
    assert (await desk.tap(f"dev:u:a{ANN}:{phone}")).startswith("✅ Устройство отвязано.") and "iPhone" not in desk.shown
    for again in (f"dev:u:a{ANN}:{phone}", f"dev:a:a{ANN}:{phone}"):
        assert (await desk.tap(again)).startswith("Этого устройства в списке уже нет.")
    shown = await desk.tap(f"dev:u:a{ANN}:{tablet}")
    assert "Пока ни одно приложение не сообщило устройство." in shown and "Занято мест: 0" in shown
    assert (await desk.world.actions()).count("user_device_unbound") == 2


async def test_a_person_sees_them_once_there_is_a_limit(desk: Desk) -> None:
    bundle = await desk.world.bundle()
    phone, tablet = come(desk, bundle, "a"), come(desk, bundle, "b", "iPad", at=AT - 5)
    desk.by(ANN)
    for card in ("settings:cabinet", f"bundle:open:{bundle.id}"):
        await desk.tap(card)
        assert row(desk) == [], "without a limit nothing is new for anybody"
    await desk.world.devices.set_limit(ADMIN, ANN, 3)
    for card, origin in (("settings:cabinet", "c0"), (f"bundle:open:{bundle.id}", f"s{bundle.id}")):
        await desk.tap(card)
        assert row(desk) == ["📱 Устройства: 2 из 3"] and f"dev:l:{origin}:0" in desk.buttons
        shown = await desk.tap(f"dev:l:{origin}:0")
        assert "Занято мест: 2 из 3" in shown and "Лимит:" not in shown and str(ANN) not in shown
        assert "Отвязать можно одно устройство за 24 часа." in shown and "All-in-One" not in shown
        assert desk.buttons == [f"dev:a:{origin}:{phone}", f"dev:a:{origin}:{tablet}", card]

    assert "Отвязать можно одно устройство за 24 часа." in await desk.tap(f"dev:a:c0:{phone}")
    shown = await desk.tap(f"dev:u:c0:{phone}")
    assert shown.startswith("✅ Устройство отвязано.") and "Следующее устройство можно отвязать после 31.12.2026 15:00 МСК." in shown
    assert desk.buttons == ["settings:cabinet"], "nothing to press until then"
    shown = await desk.tap(f"dev:u:c0:{tablet}")
    assert "Отвязать можно одно устройство за 24 часа. Следующее — после 31.12.2026 15:00 МСК." in shown and desk.buttons == OK
    desk.world.clock.shift(days=1)
    await desk.tap("dev:l:c0:0")
    assert f"dev:a:c0:{tablet}" in desk.buttons


async def test_the_devices_of_others_are_a_superadmins(desk: Desk) -> None:
    bundle = await desk.world.bundle()
    phone = come(desk, bundle, "a")
    await desk.world.devices.set_limit(ADMIN, ANN, 3)
    before = await desk.world.actions()
    for user_id in (MOD, BOB, ANN):
        desk.by(user_id)
        for data in (OF_ANN, f"dev:a:a{ANN}:{phone}", f"dev:u:a{ANN}:{phone}", f"dev:m:a{ANN}:", f"dev:s:a{ANN}:0"):
            assert await desk.tap(data) == "Недостаточно прав" and desk.buttons == OK
    # Their own screen says nothing of anybody else, and has no limit to change.
    assert "iPhone" not in await desk.by(BOB).tap(f"dev:l:s{bundle.id}:0")
    assert (await desk.tap(f"dev:u:c0:{phone}")).startswith("Этого устройства в списке уже нет.")
    for data in ("dev:m:c0:", "dev:s:c0:0", "dev:s:c0:common"):
        await desk.tap(data)
        assert desk.shown == t("invalid_callback_btn")
    assert await desk.world.actions() == before

    await desk.by(MOD).tap(f"admin:user:{ANN}")
    assert row(desk) == []
    await desk.world.users.block_user(ADMIN, ANN)
    assert "iPhone" not in await desk.by(ANN).tap("dev:l:c0:0")
    await desk.by(ADMIN).tap(f"admin:user:{ANN}")
    assert row(desk) == []


@pytest.mark.parametrize("data", ["dev:l:x1:0", "dev:l:a:0", f"dev:s:a{ANN}:many", f"dev:s:a{ANN}:101", "dev:l:a1:0:0", "dev:z:c0:0"])
async def test_a_button_nobody_drew(desk: Desk, data: str) -> None:
    before = desk.shown
    await desk.tap(data)
    assert desk.shown in (t("invalid_callback_btn"), before)
    assert await desk.world.limits.get(ANN) is None


async def test_many_devices_are_read_page_by_page(desk: Desk) -> None:
    bundle = await desk.world.bundle()
    ids = [come(desk, bundle, hwid, f"Phone {n}", at=AT - n) for n, hwid in enumerate("0123456789abc")]
    pages = []
    for page in range(3):
        shown = await desk.tap(f"dev:l:a{ANN}:{page}")
        pages.append([data.rsplit(":", 1)[1] for data in desk.buttons if data.startswith("dev:a:")])
        assert f"{page * ON_PAGE + 1}. Phone {page * ON_PAGE}" in shown and "Занято мест: 13" in shown
        assert [f"dev:l:a{ANN}:{other}" in desk.buttons for other in range(3)] == [abs(other - page) == 1 for other in range(3)]
    assert [short for page in pages for short in page] == ids and [len(page) for page in pages] == [6, 6, 1]
    assert await desk.tap(f"dev:l:a{ANN}:99") == shown, "a page that is no more: the last one"


async def test_a_client_with_a_new_name_every_time(params: ParamWorld, desk: Desk) -> None:  # noqa: F811
    """Its names do not push the end of a screen out of the message."""
    for _ in range(4):
        bundle = await desk.world.bundle()
        come(desk, bundle, "a", "M" * 64)
        for n in range(20):
            come(desk, bundle, None, app=f"{bundle.id}-{n}-".ljust(64, "a"), at=AT + n)
    shown = await desk.tap(OF_ANN)
    assert "и ещё 74. С лимитом" in shown and " · и ещё 1\n" in shown and shown.endswith("место освободится само.")
    assert max(map(len, desk.labels)) <= 64
    shown = await desk.tap(f"dev:m:a{ANN}:")
    assert "и ещё 74. С лимитом" in shown and shown.endswith("⚙️ Параметры → 🔗 Подписка».")
    params.services.devices = desk.world.devices
    shown = (await params.press("prm:p:DEVICE_LIMIT_DEFAULT")).message.edits[-1][0]
    assert "и ещё 74)" in shown and "Сейчас:" in shown


async def test_the_screens_in_english(desk: Desk) -> None:
    bundle = await desk.world.bundle(ADMIN)
    phone = come(desk, bundle, "a", "", app="")
    await desk.world.users_repo.set_language(ADMIN, "en", NOW)
    with use_locale("en"):
        shown = await desk.tap(f"dev:l:a{ADMIN}:0")
        assert "Places taken: 1" in shown and "1. iOS 18.1\nan unknown app · 30.12.2026 15:00 MSK" in shown
        assert "Limit: none (common)" in shown
        assert (await desk.tap(f"dev:a:a{ADMIN}:{phone}")).startswith("Unbind iOS 18.1?")
        assert (await desk.tap(f"dev:s:a{ADMIN}:1")).startswith("✅ Device limit: 1.")


async def test_a_single_key_that_has_no_place(desk: Desk) -> None:
    bundle = await desk.world.bundle()
    come(desk, bundle, "a")
    await desk.world.devices.set_limit(ADMIN, ANN, 1)
    with pytest.raises(ServiceError) as refused:
        await desk.world.awg_key()
    assert refused.value.key is not None
    assert t(refused.value.key, **refused.value.params).startswith("Лимит устройств: 1 из 1. Одиночный ключ занимает место")


async def test_a_file_that_cannot_be_read(desk: Desk) -> None:
    bundle = await desk.world.bundle()
    come(desk, bundle, "a")
    desk.world.devices.store.path.write_bytes(b"not a database " * 1000)
    shown = await desk.tap(f"admin:user:{ANN}")
    assert "▶️ Доступ открыт" in shown and row(desk) == [], "the card is there without the button"
    assert await desk.tap(OF_ANN) == "Список устройств сейчас не читается, попробуйте позже. Подписки работают как обычно."


# ── the common limit: «⚙️ Параметры» ─────────────────────────────────────────


def test_what_is_said_before_the_common_limit_is_set() -> None:
    assert common_limit_text(CommonLimitFacts(25, 23, 4, (("v2rayNG", 3), ("Happ", 1), ("", 1)))) == (
        "За 30 дней обновлялись подписки: 23 из 25. Те, у чьих владельцев свой лимит, не считаются.\n"
        "Из них приложением, которое не сообщает устройство: 4 (v2rayNG — 3, Happ (отправка HWID выключена) — 1, неизвестное приложение — 1). "
        "С общим лимитом эти люди останутся без подписки.")
    assert common_limit_text(CommonLimitFacts(25, 23, 0, ())).endswith("\nВсе приложения сообщают устройство.")
    assert "подождите день или два" in common_limit_text(CommonLimitFacts(25, 0, 0, ()))
    assert "\n" not in common_limit_text(CommonLimitFacts(0, 0, 0, ()))


async def test_the_card_of_the_parameter_says_it(params: ParamWorld, desk: Desk) -> None:  # noqa: F811
    bundle = await desk.world.bundle(EVE)
    come(desk, bundle, None, app="<Hiddify>")
    params.services.devices = desk.world.devices
    for data in ("prm:p:DEVICE_LIMIT_DEFAULT", "prm:v:DEVICE_LIMIT_DEFAULT:3", "prm:rst:DEVICE_LIMIT_DEFAULT"):
        shown = (await params.press(data)).message.edits[-1][0]
        assert "1 (&lt;Hiddify&gt; — 1)" in shown and "обновлялись подписки: 1 из 1" in shown
    assert "обновлялись подписки" not in (await params.press("prm:p:SUBSCRIPTION_RATE_LIMIT_BURST")).message.edits[-1][0]
    desk.world.devices.store.path.write_bytes(b"not a database " * 1000)
    assert "⚠️ Список устройств сейчас не читается" in (await params.press("prm:p:DEVICE_LIMIT_DEFAULT")).message.edits[-1][0]
