"""The issue and the revoke of an Xray key in ``api`` mode: the other people on the inbound do not notice.

The running core changes its users (``xray api adu`` and ``rmu``) and keeps the inbound. From Xray 26.12.22 on a
rebuild (``rmi`` + ``adi``) ends the open connections of everybody on it, and up to 26.11.9 an app with a revoked
XHTTP key works on in its connection to the replaced one. The rebuild is left for what the API cannot do and for a
core that did not confirm the change. The core is the model of tests/test_xray_change_clients.py.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from access_world import ADMIN, ANN, BOB, World
from test_xray_change_clients import (
    SHORT_ID,
    TCP_TAG,
    XHTTP_TAG,
    _adapter,
    _backups,
    _Host,
    _labels,
    _short_ids,
    _uuid,
    _uuids,
    _write_config,
)

from adapters.errors import XrayApplyError
from adapters.xray_config import XrayClientApplyResult
from models.dto import ShellResult
from models.enums import KeyBundleKind

EVERYBODY = frozenset(f"xray_tcp_{n:05d}" for n in range(4))
NEW, GONE = "xray_tcp_00009", "xray_tcp_00000"


@pytest.fixture
def config(tmp_path: Path) -> Path:
    path = tmp_path / "config.json"
    _write_config(path, *({"id": _uuid(n), "email": f"xray_tcp_{n:05d}", "flow": "xtls-rprx-vision"} for n in range(4)))
    return path


@pytest.fixture
def host(config: Path) -> _Host:
    host = _Host(config)
    host.online = set(EVERYBODY)
    return host


def _issue(
    config: Path, host: _Host, number: int = 9, *, tag: str = TCP_TAG, short_id: str = SHORT_ID, managed: bool = False,
) -> XrayClientApplyResult:
    return asyncio.run(_adapter(config, host, tag=tag, mode="api").add_client(
        uuid_value=_uuid(number), email_label=f"xray_tcp_{number:05d}", short_id=short_id, flow="xtls-rprx-vision",
        manage_short_id=managed,
    ))


def _revoke(config: Path, host: _Host, number: int = 0, *, short_id: str = SHORT_ID, with_short_id: bool = False) -> None:
    asyncio.run(_adapter(config, host, mode="api").remove_client(
        uuid_value=_uuid(number), email_label=f"xray_tcp_{number:05d}", short_id=short_id, remove_short_id=with_short_id,
    ))


Act = Callable[[Path, _Host], object]
BOTH = [pytest.param("adu", _issue, id="issue"), pytest.param("rmu", _revoke, id="revoke")]


def test_a_key_comes_and_goes_and_nobody_else_notices(config: Path, host: _Host) -> None:
    assert _issue(config, host) == XrayClientApplyResult(short_id_inserted=False)
    # The current file, then the candidate; one backup; and the inbound itself stays.
    assert host.tests == 2 and _backups(config) == 1 and host.applies == ["adu"]
    assert host.users[TCP_TAG] == _labels(config) == {*EVERYBODY, NEW}
    assert host.online == EVERYBODY

    host.online.add(NEW)
    _revoke(config, host, 9)
    assert host.tests == 4 and _backups(config) == 2 and host.applies == ["adu", "rmu"]
    assert host.users[TCP_TAG] == _labels(config) == host.online == EVERYBODY, "its own connection ends, theirs go on"
    # The file for the API carries the private key of REALITY.
    assert [path.name for path in config.parent.iterdir() if "inbound" in path.name] == []


def test_each_inbound_changes_its_own_users(config: Path, host: _Host) -> None:
    _issue(config, host, tag=XHTTP_TAG)
    assert host.applies == ["adu"] and host.users == {TCP_TAG: EVERYBODY, XHTTP_TAG: {NEW}}


def test_a_client_is_found_by_its_label_alone(config: Path, host: _Host) -> None:
    asyncio.run(_adapter(config, host, mode="api").remove_client(
        uuid_value=None, email_label=GONE, short_id=None, remove_short_id=False))
    assert host.applies == ["rmu"] and host.users[TCP_TAG] == _labels(config) == EVERYBODY - {GONE}


# ── the rebuild that is left ──────────────────────────────────────────────────


@pytest.mark.parametrize(("running", "command", "act"), [
    pytest.param(EVERYBODY - {GONE}, "rmu", _revoke, id="does_not_know_who_goes"),
    pytest.param(EVERYBODY | {NEW}, "adu", _issue, id="already_has_who_comes"),
    pytest.param(None, "adu", _issue, id="has_no_such_inbound"),
])
def test_a_core_that_differs_from_the_config_is_rebuilt(
    config: Path, host: _Host, running: frozenset[str] | None, command: str, act: Act,
) -> None:
    """The core answers 0 to a user it does not know, so the bot reads how many it did."""
    del host.users[TCP_TAG]
    if running is not None:
        host.users[TCP_TAG] = set(running)
    act(config, host)
    assert host.applies == [command, "rmi", "adi"] and host.users[TCP_TAG] == _labels(config)


@pytest.mark.parametrize(("command", "act"), BOTH)
def test_a_refused_command_leaves_the_rebuild(config: Path, host: _Host, command: str, act: Act) -> None:
    """A core older than the command, for one."""
    host.refused = {command}
    act(config, host)
    assert host.applies == [command, "rmi", "adi"] and host.users[TCP_TAG] == _labels(config)


def test_a_client_without_a_label_goes_with_a_rebuild(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The API of the core knows a user by the label only."""
    config = tmp_path / "config.json"
    _write_config(config, {"id": _uuid(0)}, {"id": _uuid(1), "email": "xray_tcp_00001"})
    host = _Host(config)
    _revoke(config, host)
    assert host.applies == ["rmi", "adi"] and host.users[TCP_TAG] == {"xray_tcp_00001"}
    assert "has no label xray api can take, rebuilding the inbound" in caplog.text


@pytest.mark.parametrize(("command", "act"), BOTH)
def test_a_failed_rebuild_puts_the_config_back(config: Path, host: _Host, command: str, act: Act) -> None:
    host.refused, host.adi_fails = {command}, 1
    before = config.read_bytes()
    with pytest.raises(XrayApplyError):
        act(config, host)
    # Refused, the backup restored, the inbound rebuilt from it.
    assert config.read_bytes() == before and host.applies == [command, *["rmi", "adi"] * 2]
    assert host.users[TCP_TAG] == _labels(config) == EVERYBODY


def test_only_a_change_of_the_short_ids_rebuilds_the_inbound(config: Path, host: _Host) -> None:
    """XRAY_MANAGE_SHORT_IDS: a running inbound cannot be given another list of shortIds."""
    assert _issue(config, host, managed=True) == XrayClientApplyResult(short_id_inserted=False)
    assert host.applies == ["adu"] and host.online == EVERYBODY, "its shortId was there already"

    assert _issue(config, host, 10, short_id="abcd", managed=True) == XrayClientApplyResult(short_id_inserted=True)
    assert host.applies == ["adu", "rmi", "adi"] and _short_ids(config) == [SHORT_ID, "abcd"]
    assert host.online == set(), "docs/configuration.md says so"

    _revoke(config, host, 10, short_id="abcd", with_short_id=True)
    assert host.applies[3:] == ["rmi", "adi"] and _short_ids(config) == [SHORT_ID]
    _revoke(config, host, 9, short_id="abcd", with_short_id=True)
    assert host.applies[5:] == ["rmu"], "its shortId was gone already"
    assert host.users[TCP_TAG] == _labels(config) == EVERYBODY and len(_uuids(config)) == 4


def test_the_log_says_why_the_inbound_was_rebuilt(config: Path, host: _Host, caplog: pytest.LogCaptureFixture) -> None:
    """The core may warn at length first; what it refused stands at the end."""
    cause = f"rpc error: code = Unknown desc = proxy/vless: User {NEW} already exists."
    said = f"{'[Warning] a setting is deprecated. ' * 10}\nadd user: {NEW}\n{cause}\nAdded 0 user(s) in total.\n"

    class Shell:
        async def run(self, args: list[str], **_: Any) -> ShellResult:
            return ShellResult(tuple(args), 0, said if args[2] == "adu" else "", "")

    adapter = _adapter(config, host, mode="api")
    adapter.shell = Shell()  # type: ignore[assignment]
    with caplog.at_level(logging.WARNING, logger="adapters.xray_config"):
        asyncio.run(adapter.add_client(uuid_value=_uuid(9), email_label=NEW, short_id="", flow="", manage_short_id=False))
    assert [cause in record.getMessage() for record in caplog.records] == [True]


# ── the bot as it is set up ───────────────────────────────────────────────────


async def test_a_subscription_comes_and_goes_and_nobody_else_notices(tmp_path: Path) -> None:
    """Four VLESS keys are four changes: with a rebuild each the others were cut off four times."""
    world = await World.open(
        tmp_path, xray_apply_mode="api", xray_stats_server="127.0.0.1:10085", xray_manage_short_ids=False)
    try:
        bobs = {str(key.email_label) for key in (await world.xray_key(BOB), await world.xray_key(BOB, transport="http"))}
        world.host.online = set(bobs)
        world.host.applies.clear()

        bundle = await world.bundle(ANN, kind=KeyBundleKind.EXTENDED)
        single = await world.xray_key(ANN)
        assert world.host.applies == ["adu"] * 5
        await world.bundles.revoke_bundle(ADMIN, bundle.id)
        await world.xray.delete_xray_key(ADMIN, single.id)
        assert world.host.applies[5:] == ["rmu"] * 5
        assert world.host.online == bobs == {client["email"] for client in world.clients()}
        assert set().union(*world.host.users.values()) == bobs
    finally:
        await world.db.close()
