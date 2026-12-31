"""What a stopped access looks like in the bot (docs/access-limits.md), through the real handlers and services:
the reason, the day it is back and the quota on every screen of whoever has it, and in the admin's list."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio
from access_desk import Desk, desk_of
from access_world import ADMIN, ANN, BOB, EVE, MOD, World

from bot.formatters import bundle_title
from bot.keyboards.common import back_to_menu
from i18n import t
from models.dto import KeyBundle, VpnKey
from models.enums import KeyBundleKind, QuotaPeriod

GB = 1024**3
OUT = "⏸ закончился трафик, вернётся 1 января"
QUOTA = "Лимит трафика: 1 из 1 ГБ, сброс 1 января"

pytestmark = pytest.mark.timeout(60)


@pytest_asyncio.fixture
async def desk(tmp_path: Path) -> AsyncIterator[Desk]:
    world = await World.open(tmp_path)
    try:
        with desk_of(world) as made:
            yield made
    finally:
        await world.db.close()


async def _out_of_traffic(world: World) -> tuple[VpnKey, KeyBundle]:
    """Ann has one of everything and has used up her quota; a single key of hers and her subscription."""
    xray, *_ = await world.everything()
    bundle = await world.bundle(kind=KeyBundleKind.BASIC)
    await world.access.set_quota(ADMIN, ANN, GB, QuotaPeriod.MONTH)
    world.stats.move(str(xray.email_label), down=GB)
    await world.poll()
    await world.access.settle_due()
    return xray, bundle


async def test_every_screen_says_why_and_until_when(desk: Desk) -> None:
    key, bundle = await _out_of_traffic(desk.world)
    pages = [await desk.tap("keys:list"), await desk.tap("keys:list:1")]
    assert "".join(pages).count(OUT) == 4 and all(QUOTA in page.splitlines() for page in pages)
    assert f"{bundle_title(bundle)} · {OUT}" in "".join(pages)
    await desk.tap(f"key:open:{key.id}")
    assert desk.line("Статус") == f"Статус: {OUT}"
    await desk.tap(f"bundle:open:{bundle.id}")
    assert desk.line("Статус") == f"Статус: {OUT}"
    cabinet = (await desk.tap("settings:cabinet")).splitlines()
    assert "⏸ Закончился трафик, вернётся 1 января" in cabinet and QUOTA in cabinet
    assert await desk.tap("proxy:menu") == f"SOCKS5\n{OUT}", "no login that does not work"
    assert "proxy:get:socks5" not in desk.buttons, "it comes back, a second one is not needed"
    # The first of the month: everything is back, and the count is a new one.
    desk.world.clock.shift(days=2)
    await desk.world.access.settle_due()
    shown = await desk.tap("keys:list")
    assert "⏸" not in shown and "Лимит трафика: 0 из 1 ГБ, сброс 1 февраля" in shown
    assert "⏸" not in await desk.tap("settings:cabinet") and "203.0.113.1" in await desk.tap("proxy:menu")


async def test_nobody_without_a_limit_sees_anything_new(desk: Desk) -> None:
    world = desk.world
    key, *_ = await world.everything()
    bundle = await world.bundle()
    screens = ("keys:list", f"key:open:{key.id}", f"bundle:open:{bundle.id}", "settings:cabinet", "proxy:menu")
    now = [await desk.tap(data) for data in screens]
    desk.services.access_state = None
    assert now == [await desk.tap(data) for data in screens]
    assert not any("⏸" in text or "Лимит трафика" in text for text in now)


async def test_a_subscription_with_one_key_stopped_works_and_names_it(desk: Desk) -> None:
    world = desk.world
    bundle = await world.bundle(kind=KeyBundleKind.BASIC)
    tcp, hysteria = await world.bundles_repo.list_keys_of_bundle(bundle.id)
    await world.access.pause_key(ADMIN, hysteria.id, None)
    lines = (await desk.tap(f"bundle:open:{bundle.id}")).splitlines()
    assert desk.line("Статус") == "Статус: активен"
    at = lines.index("Состав:")
    assert f"#{tcp.id}" in lines[at + 1] and lines[at + 2].endswith(f"#{hysteria.id} · ⏸ ключ приостановлен")
    # The whole of it: the reason stands in the status, nothing is served.
    await world.access.pause_key(ADMIN, tcp.id, None)
    await desk.tap(f"bundle:open:{bundle.id}")
    assert desk.line("Статус") == "Статус: ⏸ подписка приостановлена"


async def test_the_admin_sees_it_in_the_keys_of_a_person(desk: Desk) -> None:
    key, _bundle = await _out_of_traffic(desk.world)
    shown = await desk.by(ADMIN).tap(f"admin:ukeys:{ANN}:0")
    assert QUOTA in shown.splitlines() and OUT in shown
    await desk.tap(f"key:open:{key.id}:{ANN}:0")
    assert desk.line("Статус") == f"Статус: {OUT}" and f"admin:ukeys:{ANN}:0" in desk.buttons
    # Not everybody does.
    for stranger in (MOD, BOB):
        assert "⏸" not in await desk.by(stranger).tap(f"key:open:{key.id}:{ANN}:0")


async def test_a_screen_opens_when_the_reason_cannot_be_read(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    _key, bundle = await _out_of_traffic(desk.world)

    async def fails(_user_id: int) -> None:
        raise OSError("disk I/O error")

    monkeypatch.setattr(desk.world.access.rows, "of_user", fails)
    assert (await desk.tap("keys:list")).count("приостановлен") == 3
    assert "приостановлен" in desk.shown and "Лимит трафика" not in desk.shown
    await desk.tap(f"bundle:open:{bundle.id}")
    assert desk.line("Состав") == "Состав: подписка сейчас не отдаёт ни одного ключа"
    assert "SOCKS5" in await desk.tap("proxy:menu") and "приостановлен" in desk.shown


async def test_leaving_a_step_shows_the_card_its_button_opens(desk: Desk) -> None:
    """One renderer: «Отмена» and the change of a fingerprint had their own, with less on it."""
    world = desk.world
    key, bundle = await world.xray_key(EVE), await world.bundle(EVE)
    await world.access.pause_bundle(ADMIN, bundle.id, None)
    desk.by(EVE)
    for card, step in ((f"key:open:{key.id}", f"key:note:{key.id}"), (f"bundle:open:{bundle.id}", f"bundle:note:{bundle.id}")):
        opened = (await desk.tap(card), list(desk.buttons))
        assert await desk.tap(step) != opened[0]
        assert (await desk.tap("cancel"), desk.buttons) == opened
    # A card that is not there any more, or not theirs: the way to the menu.
    foreign = await world.xray_key(BOB)
    for target in (f"key:open:{foreign.id}", "bundle:open:999", "key:open:x"):
        await desk.state.update_data(cancel_target=target)
        assert await desk.tap("cancel") == t("cancel_done")
        assert desk.buttons == [str(b.callback_data) for row in back_to_menu().inline_keyboard for b in row]
