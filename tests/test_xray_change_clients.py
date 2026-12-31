"""XrayConfigAdapter.change_clients: «убрать эти, добавить эти» in one write of config.json.

A pause or a return touches every key of a subscription or of a person. One write is an
``xray run -test`` and a backup, so the number of writes is what these tests count. The other
thing is how the running core learns of it: users come and go one by one, because a rebuild of the
inbound breaks the connections of other people or keeps the old ones of the paused.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from adapters.backup import BackupAdapter
from adapters.clock import ClockProvider
from adapters.errors import XrayApplyError
from adapters.xray_config import XrayClient, XrayClientsChange, XrayConfigAdapter
from models.dto import ShellResult

TCP_TAG = "vless-in"
XHTTP_TAG = "vless-xhttp-reality"
SHORT_ID = "ff69b6f523de0d17"


def _uuid(number: int) -> str:
    return f"00000000-0000-4000-8000-{number:012d}"


def _client(number: int, **values: str) -> XrayClient:
    return XrayClient(uuid_value=_uuid(number), email_label=f"xray_tcp_{number:05d}", **values)


class _Host:
    """systemctl and the shell of the adapter: every apply passes unless told otherwise. *users*: the
    labels each running inbound lets in, which only the API of the core changes here. *online*: the labels
    with an open connection; it ends as Xray 26.12.22 ends it, with its user, its inbound or the core."""

    def __init__(self, config: Path | None = None) -> None:
        self.tests = 0
        self.applies: list[str] = []
        self.adi_fails = 0
        self.refused: set[str] = set()  # commands of the API that exit with 1
        self.users: dict[str, set[str]] = {}
        self.online: set[str] = set()
        if config is not None:
            self._start(config)

    def _start(self, config: Path) -> None:
        for inbound in json.loads(config.read_text(encoding="utf-8"))["inbounds"]:
            self.users[inbound["tag"]] = {client.get("email", "") for client in inbound["settings"]["clients"]}

    async def xray_test_config(self, path: Path) -> ShellResult:
        json.loads(path.read_text(encoding="utf-8"))
        self.tests += 1
        return ShellResult(("xray",), 0, "", "")

    async def reload(self, service_name: str) -> ShellResult:
        self.applies.append("reload")
        return ShellResult(("systemctl",), 0, "", "")

    async def restart(self, service_name: str) -> ShellResult:
        self.applies.append("restart")
        self.online.clear()
        return ShellResult(("systemctl",), 0, "", "")

    async def is_active(self, service_name: str) -> ShellResult:
        return ShellResult(("systemctl",), 0, "active", "")

    async def run(self, args: list[str], **_: Any) -> ShellResult:
        command = args[2]
        self.applies.append(command)
        if command == "adi" and self.adi_fails:
            self.adi_fails -= 1
            return ShellResult(tuple(args), 1, "", "adi refused")
        if command in self.refused:
            return ShellResult(tuple(args), 1, "", f"{command} refused")
        if command in {"adi", "adu"}:  # the file carries the private key of REALITY
            assert Path(args[-1]).stat().st_mode & 0o777 == 0o600
        said = ""
        if command == "rmi":
            self.online -= self.users.pop(args[-1], set())
            if args[-1] == TCP_TAG:  # XHTTP comes in through it too
                self.online.clear()
        elif command == "adi":
            self._start(Path(args[-1]))
        elif command == "rmu":
            tag, labels = args[4].removeprefix("-tag="), args[5:]
            done = self.users.get(tag, set()).intersection(labels)
            self.users.get(tag, set()).difference_update(done)
            self.online -= done
            said = f"Removed {len(done)} user(s) in total.\n"
        elif command == "adu":
            inbound = json.loads(Path(args[-1]).read_text(encoding="utf-8"))["inbounds"][0]
            known, done = self.users.get(inbound["tag"]), set()
            if known is not None and "decryption" in inbound["settings"]:  # the core builds the whole inbound first
                done = {client["email"] for client in inbound["settings"]["clients"]} - known
                known |= done
            said = f"processing inbound: {inbound['tag']}\nAdded {len(done)} user(s) in total.\n"
        # As the core does: 0 even if it knew none of them.
        return ShellResult(tuple(args), 0, said, "")


def _write_config(path: Path, *clients: dict[str, Any]) -> None:
    path.write_text(json.dumps({"inbounds": [
        {"tag": TCP_TAG, "protocol": "vless", "settings": {"clients": list(clients), "decryption": "none"},
         "streamSettings": {"security": "reality", "realitySettings": {"shortIds": [SHORT_ID]}}},
        {"tag": XHTTP_TAG, "protocol": "vless", "settings": {"clients": [], "decryption": "none"},
         "streamSettings": {"security": "none"}},
    ]}), encoding="utf-8")


def _adapter(path: Path, host: _Host, *, tag: str = TCP_TAG, mode: str = "reload") -> XrayConfigAdapter:
    return XrayConfigAdapter(
        config_path=path, service_name="xray", apply_mode=mode, inbound_tag=tag, allow_restart_on_rollback=False,
        backup=BackupAdapter(ClockProvider()), systemctl=host, shell=host,  # type: ignore[arg-type]
        stats_server="127.0.0.1:10085", require_reality=tag == TCP_TAG,
    )


def _inbound(path: Path, tag: str = TCP_TAG) -> dict[str, Any]:
    inbound: dict[str, Any] = next(i for i in json.loads(path.read_text(encoding="utf-8"))["inbounds"] if i["tag"] == tag)
    return inbound


def _uuids(path: Path, tag: str = TCP_TAG) -> list[str]:
    return [str(client.get("id")) for client in _inbound(path, tag)["settings"]["clients"]]


def _short_ids(path: Path) -> list[str]:
    ids: list[str] = _inbound(path)["streamSettings"]["realitySettings"]["shortIds"]
    return ids


def _labels(path: Path, tag: str = TCP_TAG) -> set[str]:
    return {client["email"] for client in _inbound(path, tag)["settings"]["clients"]}


def _backups(path: Path) -> int:
    return len(list(path.parent.glob("config.json.*.bak")))


@pytest.fixture
def config(tmp_path: Path) -> Path:
    path = tmp_path / "config.json"
    _write_config(path, *({"id": _uuid(n), "email": f"xray_tcp_{n:05d}", "flow": "xtls-rprx-vision"} for n in range(4)))
    return path


def test_a_whole_subscription_goes_and_comes_back_in_one_write_each(config: Path) -> None:
    host = _Host(config)
    adapter = _adapter(config, host, mode="api")
    before = _inbound(config)["settings"]["clients"]

    gone = asyncio.run(adapter.change_clients(remove=[_uuid(n) for n in range(3)], add=[]))
    assert gone == XrayClientsChange(removed=frozenset(_uuid(n) for n in range(3)))
    assert _uuids(config) == [_uuid(3)]
    # The current file, then the candidate; one backup; and the inbound itself stays.
    assert host.tests == 2 and _backups(config) == 1 and host.applies == ["rmu"]
    assert host.users[TCP_TAG] == _labels(config) == {"xray_tcp_00003"}

    back = asyncio.run(adapter.change_clients(
        remove=[], add=[_client(n, flow="xtls-rprx-vision", short_id=SHORT_ID) for n in range(3)]))
    assert back.added == {_uuid(n) for n in range(3)} and not back.refused
    assert host.tests == 4 and _backups(config) == 2 and host.applies == ["rmu", "adu"]
    assert host.users[TCP_TAG] == _labels(config) and len(_labels(config)) == 4
    # The very same entries: UUID, label and flow.
    assert sorted(_inbound(config)["settings"]["clients"], key=lambda c: c["id"]) == before


def test_some_go_and_some_come_in_the_same_write(config: Path) -> None:
    host = _Host()
    change = asyncio.run(_adapter(config, host).change_clients(remove=[_uuid(0)], add=[_client(9)]))
    assert change == XrayClientsChange(removed=frozenset({_uuid(0)}), added=frozenset({_uuid(9)}))
    assert _uuids(config) == [_uuid(1), _uuid(2), _uuid(3), _uuid(9)]
    assert "flow" not in _inbound(config)["settings"]["clients"][-1]
    assert host.applies == ["reload"]


@pytest.mark.parametrize(("running", "applies"), [
    pytest.param({"xray_tcp_00001"}, ["rmu", "rmi", "adi"], id="does_not_know_who_goes"),
    pytest.param({"xray_tcp_00000", "xray_tcp_00009"}, ["rmu", "adu", "rmi", "adi"], id="already_has_who_comes"),
])
def test_a_core_that_differs_from_the_config_is_rebuilt(config: Path, running: set[str], applies: list[str]) -> None:
    """The core answers 0 to a user it does not know, so the bot reads how many it did."""
    host = _Host(config)
    host.users[TCP_TAG] = running
    asyncio.run(_adapter(config, host, mode="api").change_clients(remove=[_uuid(0)], add=[_client(9)]))
    assert host.applies == applies
    assert host.users[TCP_TAG] == _labels(config) == {f"xray_tcp_{n:05d}" for n in (1, 2, 3, 9)}
    # The file for the API carries the private key of REALITY.
    assert [path.name for path in config.parent.iterdir() if "inbound" in path.name] == []


def test_a_client_without_a_label_goes_with_a_rebuild(tmp_path: Path) -> None:
    """The API of the core knows a user by the label only."""
    config = tmp_path / "config.json"
    _write_config(config, {"id": _uuid(0)}, {"id": _uuid(1), "email": "xray_tcp_00001"})
    host = _Host(config)
    asyncio.run(_adapter(config, host, mode="api").change_clients(remove=[_uuid(0)], add=[]))
    assert host.applies == ["rmi", "adi"] and host.users[TCP_TAG] == {"xray_tcp_00001"}


def test_a_repeated_change_writes_nothing(config: Path) -> None:
    host = _Host()
    adapter = _adapter(config, host)
    asyncio.run(adapter.change_clients(remove=[_uuid(0)], add=[_client(9, short_id=SHORT_ID)]))
    written, backups = config.read_bytes(), _backups(config)
    again = asyncio.run(adapter.change_clients(remove=[_uuid(0)], add=[_client(9, short_id=SHORT_ID)]))
    assert again == XrayClientsChange()
    assert config.read_bytes() == written and _backups(config) == backups and host.applies == ["reload"]


def test_a_label_of_another_client_stops_only_its_own_key(config: Path) -> None:
    """One damaged key must not keep everybody else of the batch out."""
    taken = XrayClient(uuid_value=_uuid(8), email_label="xray_tcp_00001", short_id="aaaa")
    unsafe = XrayClient(uuid_value=_uuid(7), email_label="--config")
    nameless = XrayClient(uuid_value=_uuid(6), email_label="")
    change = asyncio.run(_adapter(config, _Host()).change_clients(remove=[], add=[taken, unsafe, nameless, _client(9)]))
    assert change.added == {_uuid(9)} and change.refused == {_uuid(8), _uuid(7), _uuid(6)}
    assert _uuids(config)[-1] == _uuid(9) and len(_uuids(config)) == 5
    # Its shortId is not let in either.
    assert _short_ids(config) == [SHORT_ID]


def test_entries_somebody_else_wrote_stay_as_they_are(tmp_path: Path) -> None:
    config = tmp_path / "config.json"
    foreign = [{"email": "no-uuid"}, {"id": _uuid(5)}, {"id": _uuid(4)}]
    _write_config(config, *foreign, {"id": _uuid(0), "email": "xray_tcp_00000"})
    change = asyncio.run(_adapter(config, _Host()).change_clients(remove=["", _uuid(0)], add=[_client(4), _client(5)]))
    # An entry without a label is still the client with that UUID.
    assert change == XrayClientsChange(removed=frozenset({_uuid(0)}))
    assert _inbound(config)["settings"]["clients"] == foreign


def test_a_short_id_that_was_lost_comes_back_with_its_key(config: Path) -> None:
    host = _Host()
    adapter = _adapter(config, host, mode="api")
    asyncio.run(adapter.change_clients(remove=[], add=[_client(9, short_id="abcd"), _client(10, short_id="abcd")]))
    assert _short_ids(config) == [SHORT_ID, "abcd"]
    # Taking the keys out leaves it: they are going to return with it.
    asyncio.run(adapter.change_clients(remove=[_uuid(9), _uuid(10)], add=[]))
    assert _short_ids(config) == [SHORT_ID, "abcd"]


def test_a_client_that_is_there_still_gets_its_short_id_back(config: Path) -> None:
    host = _Host()
    change = asyncio.run(_adapter(config, host).change_clients(remove=[], add=[_client(1, short_id="abcd")]))
    assert change == XrayClientsChange() and _short_ids(config) == [SHORT_ID, "abcd"] and host.applies == ["reload"]


def test_the_xhttp_inbound_has_no_short_ids(config: Path) -> None:
    change = asyncio.run(_adapter(config, _Host(), tag=XHTTP_TAG).change_clients(remove=[], add=[_client(9, short_id="abcd")]))
    assert change.added == {_uuid(9)} and _uuids(config, XHTTP_TAG) == [_uuid(9)]
    assert _short_ids(config) == [SHORT_ID] and "realitySettings" not in _inbound(config, XHTTP_TAG)["streamSettings"]


def test_a_failed_apply_puts_the_config_back(config: Path) -> None:
    host = _Host(config)
    host.users[TCP_TAG] = set()
    host.adi_fails = 1
    before = config.read_bytes()
    with pytest.raises(XrayApplyError):
        asyncio.run(_adapter(config, host, mode="api").change_clients(remove=[_uuid(0)], add=[]))
    # Refused, the backup restored, the inbound rebuilt from it.
    assert config.read_bytes() == before and host.applies == ["rmu", *["rmi", "adi"] * 2]
    assert host.users[TCP_TAG] == _labels(config)


def test_a_new_short_id_falls_back_to_a_restart(config: Path) -> None:
    host = _Host()
    host.adi_fails = 1
    change = asyncio.run(_adapter(config, host, mode="api").change_clients(remove=[], add=[_client(9, short_id="abcd")]))
    assert change.added == {_uuid(9)} and _uuids(config)[-1] == _uuid(9)
    assert host.applies == ["rmi", "adi", "rmi", "adi", "restart"]
