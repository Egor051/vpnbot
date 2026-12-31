"""The device limit as the client apps meet it (docs/devices.md): what they send and what they get from the
endpoint, a process that opens the bot's database read-only and works while the bot is down."""

from __future__ import annotations

import hashlib
import sqlite3
import threading
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from access_world import ADMIN, ANN, BOB, NOW, World
from test_subscription_reason import Answer, fetch

import repositories.devices
import subscription_server.devices
from repositories.devices import Device, DeviceStore

HAPP = {"User-Agent": "Happ/3.5.0/ios/2512", "X-Device-OS": "iOS", "X-Ver-OS": "18.1", "X-Device-Model": "iPhone 15 Pro"}
PHONE, TABLET, LAPTOP = (HAPP | {"X-HWID": hwid} for hwid in ("phone-0001", "9C1E0D5C-55B4-4A5E-8D0B-6B0C5F2F1A11", "laptop=0003"))
SILENT = {"User-Agent": "v2rayNG/1.10.5"}
FULL = "Лимит устройств: {} из {}, отвяжите старое в боте"
NO_HWID = "Это приложение не сообщает устройство, возьмите Happ, INCY или v2RayTun"


@pytest.fixture(autouse=True)
def _patience(monkeypatch: pytest.MonkeyPatch) -> None:
    """The disk of a busy server may take longer than a subscription waits for it."""
    monkeypatch.setattr(subscription_server.devices, "WAIT_SECONDS", 60)


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    world = await World.open(tmp_path, subscription_rate_limit_seconds=0)
    yield world
    await world.db.close()


@pytest.fixture
def file(world: World) -> Path:
    return world.db.path.with_name("subscription.db")


async def limit(world: World, value: int | None, user_id: int = ANN) -> None:
    await world.devices.set_limit(ADMIN, user_id, value)


async def seen(world: World, user_id: int = ANN) -> list[Device]:
    return list((await world.devices.of_person(user_id)).devices)


def served(answer: Answer) -> bool:
    """Links, and not a word of devices."""
    return answer.status == 200 and answer.reason == "" and not [name for name in answer.headers if name.lower().startswith("x-hwid")]


async def test_a_device_is_written_down_without_a_limit(world: World, file: Path) -> None:
    bundle = await world.bundle()
    before = await fetch(world, bundle)
    assert served(before) and await fetch(world, bundle, PHONE) == before, "no app sees a difference"

    (device,) = await seen(world)
    assert device.id == hashlib.sha256(b"phone-0001").hexdigest()
    assert (device.app, device.os, device.model, device.bundle_ids) == ("Happ", "iOS 18.1", "iPhone 15 Pro", (bundle.id,))
    raw = file.read_bytes()
    assert b"phone-0001" not in raw and b"127.0.0.1" not in raw and bundle.token.encode() not in raw


async def test_the_second_phone_gets_the_reason(world: World) -> None:
    bundle = await world.bundle()
    assert served(await fetch(world, bundle, PHONE))
    await limit(world, 1)

    refused = await fetch(world, bundle, TABLET)
    assert (refused.status, refused.reason) == (200, FULL.format(1, 1))
    hwid = {name.lower(): value for name, value in refused.headers.items() if name.lower().startswith("x-hwid")}
    assert hwid == {"x-hwid-active": "true"}, "with the others an app may throw the answer away"
    assert refused.headers["Profile-Update-Interval"] == "1" and refused.headers["Cache-Control"] == "no-store"
    assert served(await fetch(world, bundle, PHONE))
    assert len(await seen(world)) == 1, "a device without a place is not written down"

    await world.devices.unbind(ANN, ANN, hashlib.sha256(b"phone-0001").hexdigest()[:12])
    assert served(await fetch(world, bundle, TABLET))
    assert (await fetch(world, bundle, PHONE)).reason == FULL.format(1, 1)


async def test_a_lowered_limit_takes_nothing_from_who_is_in(world: World) -> None:
    bundle, other = await world.bundle(), await world.bundle()
    for device in (PHONE, TABLET, LAPTOP):
        assert served(await fetch(world, bundle, device))
    await limit(world, 2)
    assert [served(await fetch(world, where, device)) for device in (PHONE, TABLET, LAPTOP) for where in (bundle, other)] == [True] * 6
    assert (await fetch(world, bundle, PHONE | {"X-HWID": "another-one"})).reason == FULL.format(3, 2)


async def test_the_common_limit_and_the_one_of_a_person(tmp_path: Path) -> None:
    world = await World.open(tmp_path, subscription_rate_limit_seconds=0, device_limit_default=1)
    try:
        bundle, bobs = await world.bundle(), await world.bundle(BOB)
        assert [served(await fetch(world, where, device)) for where in (bundle, bobs) for device in (PHONE, TABLET)] == [True, False] * 2
        await limit(world, 0)
        assert served(await fetch(world, bundle, TABLET)) and not served(await fetch(world, bobs, TABLET))
        await limit(world, 2)
        assert (await fetch(world, bundle, LAPTOP)).reason == FULL.format(2, 2)
        await limit(world, None)
        assert (await fetch(world, bundle, LAPTOP)).reason == FULL.format(2, 1)
    finally:
        await world.db.close()


async def test_a_single_key_takes_a_place(world: World) -> None:
    bundle, key = await world.bundle(), await world.awg_key()
    await limit(world, 1)
    assert (await fetch(world, bundle, PHONE)).reason == "Лимит устройств: 1 из 1, удалите одиночный ключ в боте"
    await world.access.pause_key(ADMIN, key.id)
    assert served(await fetch(world, bundle, PHONE)), "a paused key takes none"
    await world.access.resume_key(ADMIN, key.id)
    assert (await fetch(world, bundle, TABLET)).reason == FULL.format(2, 1)
    await world.awg.revoke_awg_key(ADMIN, key.id)
    assert (await fetch(world, bundle, TABLET)).reason == FULL.format(1, 1)


async def test_a_revoked_subscription_holds_no_places(world: World) -> None:
    old = await world.bundle()
    await limit(world, 1)
    assert served(await fetch(world, old, PHONE))
    await world.bundles.revoke_bundle(ADMIN, old.id)
    assert (await fetch(world, old, TABLET)).status == 404
    assert served(await fetch(world, await world.bundle(), TABLET))


@pytest.mark.parametrize(("hwid", "good"), [
    ("a" * 9, False), ("a" * 10, True), ("Zz09=-" + "a" * 58, True), ("a" * 65, False), ("", False), ("with a space", False),
    ("ünicode-0001", False), ("semi;colon-1", False), ("under_score1", False),
], ids=["9", "10", "64", "65", "empty", "space", "not_ascii", "semicolon", "underscore"])
async def test_what_an_hwid_is(world: World, hwid: str, good: bool) -> None:
    bundle = await world.bundle()
    await limit(world, 5)
    answer = await fetch(world, bundle, HAPP | {"X-HWID": hwid})
    assert served(answer) is good and len(await seen(world)) == good
    if not good:
        assert answer.reason == "Приложение не сообщило устройство, включите отправку HWID в его настройках"


async def test_an_app_that_names_no_device(world: World) -> None:
    bundle = await world.bundle()
    assert served(await fetch(world, bundle, SILENT))
    # Neither uses the servers: whoever opens the link in a browser or sends it in a chat.
    for agent in ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X)", "TelegramBot (like TwitterBot)"):
        await fetch(world, bundle, {"User-Agent": agent})
    assert (await world.devices.of_person(ANN)).silent == ("v2rayNG",)

    await limit(world, 3)
    refused = await fetch(world, bundle, SILENT)
    assert refused.reason == NO_HWID and refused.headers["x-hwid-active"] == "true"
    await world.users_repo.set_language(ANN, "en", NOW)
    assert (await fetch(world, bundle, SILENT)).reason == "This app does not tell the device, use Happ, INCY or v2RayTun"


async def test_a_client_may_send_anything(world: World) -> None:
    bundle = await world.bundle()
    await fetch(world, bundle, {"User-Agent": "<b>App</b>" * 30 + "/1", "X-HWID": "device-0001", "X-Device-OS": "x" * 500,
                                "X-Ver-OS": "1", "X-Device-Model": "тел\u202eефон \udcff" + "я" * 100})
    (device,) = await seen(world)
    assert (device.app, device.os) == (("<b>App<")[:64], "x" * 64)
    assert device.model.startswith("телефон яя") and len(device.model) == 64


async def test_a_pause_is_said_before_the_limit(world: World) -> None:
    bundle = await world.bundle()
    await limit(world, 1)
    await fetch(world, bundle, PHONE)
    await world.access.pause_user(ADMIN, ANN)
    for device in (PHONE, TABLET, SILENT):
        answer = await fetch(world, bundle, device)
        assert answer.reason == "⏸ Доступ приостановлен" and "x-hwid-active" not in answer.headers


async def test_unknown_tokens_leave_no_trace(world: World, file: Path) -> None:
    assert (await fetch(world, "x" * 43, PHONE)).status == 404 and not file.exists()


# ── the file of the devices is no reason to disconnect anybody ────────────────


async def test_a_busy_file(world: World, file: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    bundle = await world.bundle()
    await limit(world, 1)
    await fetch(world, bundle, PHONE)
    monkeypatch.setattr(repositories.devices, "BUSY_SECONDS", 0.01)
    other = sqlite3.connect(file, isolation_level=None)
    try:
        other.execute("BEGIN IMMEDIATE")
        assert served(await fetch(world, bundle, PHONE)) and served(await fetch(world, bundle, TABLET))
        assert (await fetch(world, bundle, SILENT)).reason == NO_HWID, "what needs no file is said all the same"
    finally:
        other.close()
    assert [record.levelname for record in caplog.records if "is not counted" in record.message] == ["ERROR"] * 3
    assert not served(await fetch(world, bundle, TABLET))


async def test_a_broken_and_a_deleted_file(world: World, file: Path, caplog: pytest.LogCaptureFixture) -> None:
    bundle = await world.bundle()
    await limit(world, 1)
    await fetch(world, bundle, PHONE)
    file.write_bytes(b"not a database " * 1000)
    assert served(await fetch(world, bundle, TABLET)) and "is damaged" in caplog.text
    assert not served(await fetch(world, bundle, PHONE)), "counted anew: the tablet came first"
    file.unlink()
    assert served(await fetch(world, bundle, PHONE)) and len(await seen(world)) == 1


async def test_a_place_that_cannot_be_written_to(world: World, file: Path, caplog: pytest.LogCaptureFixture) -> None:
    file.mkdir()
    bundle = await world.bundle()
    await limit(world, 1)
    assert served(await fetch(world, bundle, PHONE)) and "unable to open database file" in caplog.text


async def test_a_disk_that_does_not_answer(world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    bundle, answered = await world.bundle(), threading.Event()
    monkeypatch.setattr(subscription_server.devices, "WAIT_SECONDS", 0.05)
    monkeypatch.setattr(DeviceStore, "admit", lambda *_, **__: answered.wait(30))
    try:
        assert served(await fetch(world, bundle, PHONE)) and "TimeoutError" in caplog.text
    finally:
        answered.set()
