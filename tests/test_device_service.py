"""The bot's half of the device limit (docs/devices.md): who sets it, who unbinds a device, and the single keys,
which take a place too."""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from pathlib import Path

import pytest
from access_world import ADMIN, ANN, BOB, EVE, MOD, NOW, World

from i18n import use_locale
from models.dto import KeyBundle
from repositories.devices import DeviceStore, Fetch, Places
from services.devices import CommonLimitFacts, NoHwid, refusal_sentence
from services.errors import AccessDenied, InvalidOperation, ServiceError

AT = int(datetime.fromisoformat(NOW).timestamp())
PHONE, TABLET, LAPTOP = "a" * 64, "b" * 64, "c" * 64


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    world = await World.open(tmp_path)
    yield world
    await world.db.close()


@pytest.fixture
def endpoint(world: World) -> DeviceStore:
    return DeviceStore(world.devices.store.path, creates=True)


def come(endpoint: DeviceStore, bundle: KeyBundle, *devices: str | None, app: str = "Happ", at: int = AT) -> None:
    for device in devices:
        endpoint.admit(Fetch(bundle.user_id, bundle.id, app, at, device=device, os="iOS 18.1", model="iPhone 15"),
                       live={bundle.id}, keys=0, limit=0)


async def test_a_limit_of_a_person(world: World) -> None:
    for actor in (MOD, ANN):
        with pytest.raises(AccessDenied):
            await world.devices.set_limit(actor, ANN, 3)
    for wrong in (-1, 101):
        with pytest.raises(InvalidOperation):
            await world.devices.set_limit(ADMIN, ANN, wrong)
    assert await world.limits.get(ANN) is None and await world.actions() == []

    for value in (3, 3, 0, None):
        await world.devices.set_limit(ADMIN, ANN, value)
        person = await world.devices.of_person(ANN)
        assert (person.own_limit, person.places) == (value, Places(0, 0, value or 0))
    assert await world.actions() == ["user_device_limit_set"] * 3, "the same limit again is no change"
    assert await world.details("user_device_limit_set") == {"actor": ADMIN, "device_limit": None, "device_limit_before": 0}


async def test_the_limit_leaves_the_pause_and_the_quota_alone(world: World) -> None:
    await world.access.pause_user(ADMIN, ANN)
    await world.devices.set_limit(ADMIN, ANN, 2)
    limits = await world.limits_of()
    assert limits.paused_at is not None and limits.device_limit == 2
    await world.access.resume_user(ADMIN, ANN)
    assert (await world.limits_of()).device_limit == 2


@pytest.mark.parametrize("kind", ["xray", "awg", "hy2"])
async def test_a_single_key_beyond_the_limit_is_refused(world: World, endpoint: DeviceStore, kind: str) -> None:
    issue: Callable[..., object] = {"xray": world.xray_key, "awg": world.awg_key, "hy2": world.hy2_key}[kind]
    bundle = await world.bundle()
    await world.devices.set_limit(ADMIN, ANN, 2)
    come(endpoint, bundle, PHONE)
    first = await issue()  # type: ignore[misc]
    assert (await world.devices.of_person(ANN)).places == Places(1, 1, 2)
    with pytest.raises(InvalidOperation) as refused:
        await issue()  # type: ignore[misc]
    assert (refused.value.key, refused.value.params) == ("err_device_limit", {"used": 2, "limit": 2})
    assert await issue(BOB), "nobody else is concerned"  # type: ignore[misc]
    assert await world.bundle() and await world.proxy(), "a subscription takes places with its devices, SOCKS5 none"

    await world.access.pause_key(ADMIN, first.id)
    assert await issue()  # type: ignore[misc]


async def test_a_file_that_cannot_be_read_lets_the_keys_count(world: World, endpoint: DeviceStore) -> None:
    bundle = await world.bundle()
    come(endpoint, bundle, PHONE, TABLET)
    await world.devices.set_limit(ADMIN, ANN, 1)
    endpoint.path.write_bytes(b"not a database " * 1000)
    with pytest.raises(ServiceError) as unread:
        await world.devices.of_person(ANN)
    assert unread.value.key == "err_devices_unreadable" and isinstance(unread.value.__cause__, sqlite3.DatabaseError)
    await world.awg_key()
    with pytest.raises(InvalidOperation):
        await world.awg_key()


async def test_who_unbinds_a_device(world: World, endpoint: DeviceStore) -> None:
    bundle = await world.bundle()
    come(endpoint, bundle, PHONE, TABLET, LAPTOP)
    for actor in (MOD, BOB):
        with pytest.raises(AccessDenied):
            await world.devices.unbind(actor, ANN, PHONE[:12])

    assert await world.devices.unbind(ANN, ANN, PHONE[:12])
    assert await world.details("user_device_unbound") == {
        "actor": ANN, "device": PHONE[:12], "model": "iPhone 15", "os": "iOS 18.1", "app": "Happ"}
    with pytest.raises(InvalidOperation) as soon:
        await world.devices.unbind(ANN, ANN, TABLET[:12])
    assert (soon.value.key, soon.value.params) == ("err_device_unbind_too_soon", {"time": "31.12.2026 15:00 МСК"})
    assert (await world.devices.of_person(ANN)).unbind_from == AT + 86400

    assert await world.devices.unbind(ADMIN, ANN, TABLET[:12]) and await world.devices.unbind(ADMIN, ANN, LAPTOP[:12])
    assert await world.devices.unbind(ADMIN, ANN, LAPTOP[:12]) is None, "the second press"
    assert (await world.actions()).count("user_device_unbound") == 3

    await world.users.block_user(ADMIN, ANN, False)
    with pytest.raises(AccessDenied):
        await world.devices.unbind(ANN, ANN, PHONE[:12])


async def test_whom_the_common_limit_would_leave_without_servers(world: World, endpoint: DeviceStore) -> None:
    anns, second, bobs, eves = await world.bundle(), await world.bundle(), await world.bundle(BOB), await world.bundle(EVE)
    come(endpoint, anns, PHONE)
    come(endpoint, anns, None, app="v2rayNG")
    come(endpoint, second, None, app="v2rayNG")
    come(endpoint, second, None, app="Hiddify")
    come(endpoint, bobs, TABLET)
    come(endpoint, eves, None, app="Streisand")
    come(endpoint, bobs, None, app="Shadowrocket", at=AT - 31 * 86400)
    facts = await world.devices.common_limit_facts()
    assert facts == CommonLimitFacts(bundles=4, fetched=4, silent=3, apps=(("v2rayNG", 2), ("Hiddify", 1), ("Streisand", 1)))
    assert (await world.devices.of_person(ANN)).silent == ("Hiddify", "v2rayNG")

    # Eve has a limit of her own, of whatever size: the common one does not concern her.
    await world.devices.set_limit(ADMIN, EVE, 0)
    await world.bundles.revoke_bundle(ADMIN, second.id)
    assert await world.devices.common_limit_facts() == CommonLimitFacts(bundles=2, fetched=2, silent=1, apps=(("v2rayNG", 1),))


def test_every_refusal_fits_an_announcement() -> None:
    """Happ shows 200 characters of one."""
    refusals = (Places(100, 0, 100), Places(0, 100, 100), NoHwid(off=False), NoHwid(off=True))
    for language in ("ru", "en"):
        with use_locale(language):
            said = [refusal_sentence(refusal) for refusal in refusals]
        assert len(set(said)) == 4 and max(map(len, said)) <= 200 and not any("{" in text for text in said)
