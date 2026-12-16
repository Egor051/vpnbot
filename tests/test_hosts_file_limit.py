"""hosts.json: the endpoint writes it, the bot reads it — one size limit for both.

The bot read the first 4 MiB of the file while the writer had no limit at all: a
larger file was cut into invalid JSON and silently ignored. Both now use
utils.hosts_file.HOSTS_FILE_MAX_BYTES; the writer never writes more.
"""

from __future__ import annotations

import inspect
import json
import logging
from pathlib import Path

import pytest

from services.domain_change import read_sub_hosts
from subscription_server.hosts import HostCounter
from utils.hosts_file import HOSTS_FILE_MAX_BYTES

DAY = 86_400.0
T0 = 1_764_500_000.0


class _Clock:
    def __init__(self, now: float = T0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _fp(i: int) -> str:
    return f"{i:012x}"


def test_the_writer_and_the_reader_share_one_limit() -> None:
    writer = inspect.signature(HostCounter).parameters["max_bytes"].default
    reader = inspect.signature(read_sub_hosts).parameters["max_bytes"].default
    assert writer == reader == HOSTS_FILE_MAX_BYTES
    # The reader's old literal limit: nothing the endpoint wrote before is refused now.
    assert HOSTS_FILE_MAX_BYTES == 4 * 1024 * 1024


def test_the_reader_reads_a_file_at_the_limit(tmp_path: Path) -> None:
    path = tmp_path / "hosts.json"
    counter = HostCounter(path, clock=_Clock(), flush_every=0.0, max_bytes=10_000)
    for i in range(20):
        counter.record("sub.example.net", _fp(i))
    size = path.stat().st_size
    assert size <= 10_000
    days = read_sub_hosts(path, max_bytes=size)
    assert days is not None
    assert sum(len(v) for hosts in days.values() for v in hosts.values()) == 20


def test_the_reader_refuses_a_file_over_the_limit_whole(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "hosts.json"
    path.write_text(json.dumps({"version": 1, "days": {"2026-12-01": {"a.example.net": ["0" * 12] * 50}}}))
    caplog.set_level(logging.WARNING, logger="services.domain_change")
    assert read_sub_hosts(path, max_bytes=path.stat().st_size - 1) is None
    assert "not read" in caplog.text


def test_the_writer_drops_the_oldest_day_to_stay_under_the_limit(tmp_path: Path) -> None:
    path = tmp_path / "hosts.json"
    clock = _Clock()
    counter = HostCounter(path, clock=clock, flush_every=0.0, max_bytes=1_000)
    for i in range(40):
        counter.record("sub.example.net", _fp(i))
    first_day = min(counter.days)
    clock.now += DAY
    for i in range(40, 80):
        counter.record("sub.example.net", _fp(i))
    assert path.stat().st_size <= 1_000
    written = json.loads(path.read_bytes())["days"]
    assert first_day not in written
    assert len(written) == 1
    # Today keeps counting: nothing was refused.
    assert len(next(iter(written.values()))["sub.example.net"]) == 40


def test_a_day_that_alone_would_not_fit_is_never_written(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "hosts.json"
    clock = _Clock()
    counter = HostCounter(path, clock=clock, flush_every=0.0, max_bytes=600)
    caplog.set_level(logging.WARNING, logger="subscription_server.hosts")
    for i in range(200):
        counter.record("sub.example.net", _fp(i))
        assert path.stat().st_size <= 600
    last_written = path.read_bytes()
    assert "not written" in caplog.text
    # The full day counts no more, so the counter does not grow and rewrite every minute.
    today = max(counter.days)
    counted = len(counter.days[today]["sub.example.net"])
    counter.record("sub.example.net", _fp(999))
    assert len(counter.days[today]["sub.example.net"]) == counted
    assert path.read_bytes() == last_written
    # The next day counts again (the full day is dropped to make room).
    clock.now += DAY
    counter.record("sub.example.net", _fp(1000))
    written = json.loads(path.read_bytes())["days"]
    assert today not in written
    assert [_fp(1000)] in [hosts.get("sub.example.net") for hosts in written.values()]
