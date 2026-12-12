"""A changed WARP ``sendThrough`` reaches the running Xray (audit Z11, sendThrough).

In ``XRAY_APPLY_MODE=api`` a pure client add/remove re-creates only the inbound
(``xray api rmi`` + ``adi``). The writer also re-asserts ``sendThrough`` on the
freedom outbound on every write, so a changed tunnel address landed in
config.json while the running Xray kept the old egress address until something
restarted it. A write that changes ``sendThrough`` now takes the restart path,
whatever the apply mode; a write that does not keeps the cheap path.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from adapters.backup import BackupAdapter
from adapters.clock import ClockProvider
from adapters.xray_config import XrayConfigAdapter
from models.dto import ShellResult

UUID = "00000000-0000-4000-8000-000000000000"
TUNNEL_IP = "172.16.0.2"


class FakeShell:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def run(self, args: list[str], **kwargs: object) -> ShellResult:
        self.calls.append(list(args))
        return ShellResult(tuple(args), 0, "", "")

    def api_calls(self) -> list[str]:
        return [c[2] for c in self.calls if c[:2] == ["xray", "api"]]


class FakeSystemctl:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def xray_test_config(self, path: Path) -> ShellResult:
        json.loads(path.read_text(encoding="utf-8"))
        return ShellResult(("xray",), 0, "", "")

    async def reload(self, service_name: str) -> ShellResult:
        self.calls.append("reload")
        return ShellResult(("systemctl",), 0, "", "")

    async def restart(self, service_name: str) -> ShellResult:
        self.calls.append("restart")
        return ShellResult(("systemctl",), 0, "", "")

    async def is_active(self, service_name: str) -> ShellResult:
        return ShellResult(("systemctl",), 0, "active", "")


def _config(path: Path, *, send_through: str | None, clients: list[dict[str, str]] | None = None) -> None:
    freedom: dict[str, object] = {"protocol": "freedom", "tag": "direct"}
    if send_through is not None:
        freedom["sendThrough"] = send_through
    path.write_text(
        json.dumps(
            {
                "inbounds": [
                    {
                        "tag": "vless-in",
                        "protocol": "vless",
                        "settings": {"clients": clients or []},
                        "streamSettings": {"security": "reality", "realitySettings": {"shortIds": []}},
                    }
                ],
                "outbounds": [freedom, {"protocol": "blackhole", "tag": "block"}],
            }
        ),
        encoding="utf-8",
    )


def _adapter(path: Path, mode: str, provider_ip: str | None) -> tuple[XrayConfigAdapter, FakeShell, FakeSystemctl]:
    shell = FakeShell()
    systemctl = FakeSystemctl()
    adapter = XrayConfigAdapter(
        config_path=path,
        service_name="xray",
        apply_mode=mode,
        inbound_tag="vless-in",
        allow_restart_on_rollback=False,
        backup=BackupAdapter(ClockProvider()),
        systemctl=systemctl,  # type: ignore[arg-type]
        shell=shell,  # type: ignore[arg-type]
        stats_server="127.0.0.1:10085",
        warp_send_through=lambda: provider_ip,
    )
    return adapter, shell, systemctl


def _add(adapter: XrayConfigAdapter) -> None:
    asyncio.run(
        adapter.add_client(
            uuid_value=UUID, email_label="user", short_id="abcd", flow="xtls-rprx-vision", manage_short_id=False
        )
    )


def _freedom(path: Path) -> dict[str, object]:
    outbounds = json.loads(path.read_text(encoding="utf-8"))["outbounds"]
    return next(o for o in outbounds if o["protocol"] == "freedom")


@pytest.mark.parametrize(
    ("on_disk", "provided"),
    [
        pytest.param(None, TUNNEL_IP, id="egress-switched-on"),
        pytest.param("172.16.0.9", TUNNEL_IP, id="tunnel-address-changed"),
        pytest.param(TUNNEL_IP, None, id="egress-switched-off"),
    ],
)
def test_an_api_mode_add_that_changes_send_through_restarts(
    tmp_path: Path, on_disk: str | None, provided: str | None
) -> None:
    path = tmp_path / "config.json"
    _config(path, send_through=on_disk)
    adapter, shell, systemctl = _adapter(path, "api", provided)

    _add(adapter)

    assert systemctl.calls == ["restart"]
    assert "rmi" not in shell.api_calls() and "adi" not in shell.api_calls()
    assert _freedom(path).get("sendThrough") == provided


def test_an_api_mode_add_with_the_same_send_through_stays_on_the_api(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    _config(path, send_through=TUNNEL_IP)
    adapter, shell, systemctl = _adapter(path, "api", TUNNEL_IP)

    _add(adapter)

    assert systemctl.calls == []
    assert shell.api_calls() == ["rmi", "adi"]


def test_an_api_mode_remove_that_changes_send_through_restarts(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    _config(path, send_through=None, clients=[{"id": UUID, "email": "user"}])
    adapter, shell, systemctl = _adapter(path, "api", TUNNEL_IP)

    asyncio.run(adapter.remove_client(uuid_value=UUID, email_label="user", short_id=None, remove_short_id=False))

    assert systemctl.calls == ["restart"]
    assert "rmi" not in shell.api_calls()
    assert _freedom(path)["sendThrough"] == TUNNEL_IP


def test_a_reload_mode_write_that_changes_send_through_restarts(tmp_path: Path) -> None:
    """A reload does not rebuild an outbound either."""
    path = tmp_path / "config.json"
    _config(path, send_through=None)
    adapter, _shell, systemctl = _adapter(path, "reload", TUNNEL_IP)

    _add(adapter)

    assert systemctl.calls == ["restart"]


def test_a_reload_mode_write_without_a_change_still_reloads(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    _config(path, send_through=TUNNEL_IP)
    adapter, _shell, systemctl = _adapter(path, "reload", TUNNEL_IP)

    _add(adapter)

    assert systemctl.calls == ["reload"]
