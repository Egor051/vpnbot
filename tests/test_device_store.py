"""``data/subscription.db``: the places of the devices (docs/devices.md), on real files and with two real
processes, as the endpoint and the bot are."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from repositories import devices
from repositories.devices import AppSeen, DeviceStore, Fetch, Places, UnbindTooSoon

NOW = 1_800_000_000
DAY = 86400
ANN, BOB = 100, 200
PHONE, TABLET, LAPTOP = "a" * 64, "b" * 64, "c" * 64
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "subscription.db"


@pytest.fixture
def store(path: Path) -> DeviceStore:
    """The endpoint's: it makes the file."""
    return DeviceStore(path, creates=True)


def of(device: str | None, *, user: int = ANN, bundle: int = 1, app: str = "Happ", at: int = NOW) -> Fetch:
    return Fetch(user, bundle, app, at, device=device, os="iOS 18.1", model="iPhone 15")


def ids(store: DeviceStore, user: int = ANN, *, live: tuple[int, ...] = (1, 2), now: int = NOW) -> list[str]:
    return [device.id for device in store.of_person(user, live, now=now)[0]]


def test_a_device_takes_a_place_once(store: DeviceStore) -> None:
    ask = {"live": (1, 2), "keys": 0, "limit": 2}
    assert store.admit(of(PHONE), **ask) is None
    assert store.admit(of(PHONE, bundle=2, at=NOW + 5), **ask) is None, "one device in two subscriptions is one place"
    assert store.admit(of(TABLET), **ask) is None
    assert store.admit(of(LAPTOP), **ask) == Places(devices=2, keys=0, limit=2)
    assert store.admit(of(LAPTOP, user=BOB, bundle=3), live=(3,), keys=0, limit=2) is None, "the places are a person's"

    phone, tablet = store.of_person(ANN, (1, 2), now=NOW)[0]
    assert (phone.id, phone.first_seen, phone.last_seen, phone.bundle_ids) == (PHONE, NOW, NOW + 5, (2, 1))
    assert (tablet.id, tablet.os, tablet.model, tablet.app) == (TABLET, "iOS 18.1", "iPhone 15", "Happ")


def test_the_limit_is_for_new_devices_only(store: DeviceStore) -> None:
    for device in (PHONE, TABLET, LAPTOP):
        assert store.admit(of(device), live=(1,), keys=0, limit=0) is None, "written down without a limit too"
    for device in (PHONE, TABLET, LAPTOP):
        assert store.admit(of(device, at=NOW + 1), live=(1,), keys=5, limit=1) is None
    assert store.admit(of("d" * 64), live=(1,), keys=0, limit=3) == Places(3, 0, 3)


def test_a_single_key_takes_a_place_and_a_dead_subscription_none(store: DeviceStore) -> None:
    store.admit(of(PHONE), live=(1,), keys=0, limit=0)
    assert store.admit(of(TABLET), live=(1,), keys=1, limit=2) == Places(1, 1, 2)
    # The subscription 1 is revoked: its devices are nowhere, and the phone has to take a place again.
    assert store.admit(of(TABLET, bundle=2), live=(2,), keys=1, limit=2) is None
    assert ids(store, live=(2,)) == [TABLET]
    assert store.admit(of(PHONE, bundle=2), live=(2,), keys=1, limit=2) == Places(1, 1, 2)


def test_what_does_not_come_for_60_days_is_forgotten(store: DeviceStore) -> None:
    store.admit(of(PHONE), live=(1,), keys=0, limit=1)
    assert store.admit(of(TABLET, at=NOW + 60 * DAY), live=(1,), keys=0, limit=1) == Places(1, 0, 1), "on the last day"
    assert store.admit(of(TABLET, at=NOW + 60 * DAY + 1), live=(1,), keys=0, limit=1) is None
    assert ids(store, now=NOW + 60 * DAY + 1) == [TABLET]
    assert store.apps(since=0, now=NOW + 121 * DAY) == []


def test_a_person_unbinds_one_device_a_day_and_an_admin_any(store: DeviceStore) -> None:
    for device in (PHONE, TABLET, LAPTOP):
        store.admit(of(device), live=(1, 2), keys=0, limit=0)
    store.admit(of(PHONE, bundle=2), live=(1, 2), keys=0, limit=0)

    gone = store.unbind(ANN, PHONE[:12], now=NOW, by_person=True)
    assert gone is not None and gone.id == PHONE and set(ids(store)) == {TABLET, LAPTOP}, "out of both subscriptions"
    assert store.of_person(ANN, (1,), now=NOW + 5)[1] == NOW + DAY
    with pytest.raises(UnbindTooSoon) as refused:
        store.unbind(ANN, TABLET[:12], now=NOW + DAY - 1, by_person=True)
    assert refused.value.again_at == NOW + DAY and TABLET in ids(store)
    assert store.unbind(ANN, "f" * 12, now=NOW + 5, by_person=True) is None, "what is not there costs nothing"
    assert store.unbind(ANN, TABLET[:12], now=NOW + 5, by_person=False) is not None
    assert store.unbind(ANN, LAPTOP[:12], now=NOW + DAY, by_person=True) is not None
    assert store.unbind(BOB, PHONE[:12], now=NOW, by_person=False) is None


def test_the_apps_and_whether_they_name_a_device(store: DeviceStore) -> None:
    store.admit(of(PHONE), live=(1,), keys=0, limit=0)
    for at in (NOW - 40 * DAY, NOW - 1):
        store.admit(of(None, app="v2rayNG", at=at), live=(1,), keys=0, limit=1)
    store.admit(of(None, bundle=2, app="Hiddify", at=NOW - 40 * DAY), live=(2,), keys=0, limit=0)
    assert store.apps(since=NOW - 30 * DAY, now=NOW) == [AppSeen(1, "Happ", True), AppSeen(1, "v2rayNG", False)]
    assert ids(store) == [PHONE]


def test_a_client_that_changes_its_name_fills_no_disk(store: DeviceStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(devices, "MAX_DEVICE_ROWS", 3)
    monkeypatch.setattr(devices, "MAX_APPS", 2)
    for n in range(6):
        store.admit(of(f"{n:064x}", app=f"app{n}", at=NOW + n), live=(1,), keys=0, limit=0)
        store.admit(of(LAPTOP, user=BOB, bundle=7, at=NOW), live=(7,), keys=0, limit=0)
    assert ids(store) == [f"{n:064x}" for n in (5, 4, 3)] and ids(store, BOB, live=(7,)) == [LAPTOP]
    assert {seen.app for seen in store.apps(since=0, now=NOW) if seen.bundle_id == 1} == {"app5", "app4"}


_RACER = """
import sys, time
from pathlib import Path
from repositories import devices
look = devices._devices
def slow_look(*args):
    found = look(*args)
    time.sleep(0.005)  # the other process comes between the look and the place, if it can
    return found
devices._devices = slow_look
devices.BUSY_SECONDS = 60  # the disk of a busy server may take long
store = devices.DeviceStore(Path(sys.argv[1]), creates=True)
print("ready", flush=True)
for user in map(int, sys.stdin):
    fetch = devices.Fetch(user, user, "Happ", 1800000000, device=sys.argv[2] * 64)
    print(store.admit(fetch, live=(user,), keys=0, limit=1), flush=True)
"""


def test_two_processes_give_one_place_once(path: Path) -> None:
    """Two new devices of a person at the same moment, twenty times: one of the two gets the only place."""
    racers = [subprocess.Popen([sys.executable, "-c", _RACER, str(path), device], cwd=ROOT, text=True, bufsize=1,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE) for device in "ab"]
    try:
        ways = [(racer.stdin, racer.stdout) for racer in racers]
        assert [out.readline() for _, out in ways if out is not None] == ["ready\n"] * 2
        for user in range(1, 21):
            for into, _ in ways:
                assert into is not None
                into.write(f"{user}\n")
            said = sorted(out.readline().strip() for _, out in ways if out is not None)
            assert said == ["None", "Places(devices=1, keys=0, limit=1)"], user
    finally:
        for racer in racers:
            racer.kill()
            racer.communicate()


@pytest.mark.parametrize("damage", ["garbage", "header", "half"])
def test_a_damaged_file_is_put_aside(path: Path, store: DeviceStore, damage: str, caplog: pytest.LogCaptureFixture) -> None:
    store.admit(of(PHONE), live=(1,), keys=0, limit=0)
    whole = path.read_bytes()
    path.write_bytes({"garbage": b"not a database " * 400, "header": whole[:100], "half": whole[:len(whole) // 2]}[damage])
    path.with_name("subscription.db-journal").write_bytes(b"of the file that is gone")
    broken = path.read_bytes()

    with pytest.raises(sqlite3.DatabaseError):
        DeviceStore(path).of_person(ANN, (1,), now=NOW)  # the bot's: it touches nothing
    assert path.read_bytes() == broken

    assert store.admit(of(TABLET), live=(1,), keys=0, limit=1) is None
    assert ids(DeviceStore(path)) == [TABLET]
    assert path.with_name("subscription.db.broken").read_bytes() == broken
    assert sorted(file.name for file in path.parent.iterdir()) == ["subscription.db", "subscription.db.broken"]
    assert [record.levelname for record in caplog.records] == ["ERROR"]


def test_only_the_endpoint_makes_the_file(path: Path) -> None:
    bot = DeviceStore(path)
    assert bot.of_person(ANN, (1,), now=NOW) == ([], None) and bot.apps(since=0, now=NOW) == []
    assert bot.unbind(ANN, PHONE[:12], now=NOW, by_person=True) is None
    assert not path.exists()


def test_a_file_that_is_in_use_is_no_damage(path: Path, store: DeviceStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(devices, "BUSY_SECONDS", 0.01)
    store.admit(of(PHONE), live=(1,), keys=0, limit=0)
    other = sqlite3.connect(path, isolation_level=None)
    try:
        other.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            store.admit(of(TABLET), live=(1,), keys=0, limit=0)
    finally:
        other.close()
    assert ids(store) == [PHONE] and not path.with_name("subscription.db.broken").exists()
