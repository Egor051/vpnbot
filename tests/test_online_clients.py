import asyncio
from itertools import count

from services.online_clients import OnlineClients, OnlineClientsService


class _FakeAwg:
    """AWG adapter stub returning a scripted sequence of transfer snapshots."""

    def __init__(self, snapshots: list[dict[str, tuple[int, int]]]) -> None:
        self._snapshots = snapshots
        self.calls = 0

    async def list_transfer(self) -> dict[str, tuple[int, int]]:
        snap = self._snapshots[min(self.calls, len(self._snapshots) - 1)]
        self.calls += 1
        return snap


class _FakeXray:
    def __init__(self, snapshots: list[dict[str, int]]) -> None:
        self._snapshots = snapshots
        self.calls = 0

    async def query_all(self) -> dict[str, int]:
        snap = self._snapshots[min(self.calls, len(self._snapshots) - 1)]
        self.calls += 1
        return snap


class _FakeHysteria:
    """Traffic Stats /online stub: instantaneous per-key connection counts."""

    def __init__(self, snapshots: list[dict[str, int]]) -> None:
        self._snapshots = snapshots
        self.calls = 0

    async def query_online(self) -> dict[str, int]:
        snap = self._snapshots[min(self.calls, len(self._snapshots) - 1)]
        self.calls += 1
        return snap


def _xray_user(email: str, up: int, down: int) -> dict[str, int]:
    return {
        f"user>>>{email}>>>traffic>>>uplink": up,
        f"user>>>{email}>>>traffic>>>downlink": down,
    }


def test_first_poll_has_no_baseline() -> None:
    awg = _FakeAwg([{"p1": (10, 20)}])
    xray = _FakeXray([_xray_user("a@x", 1, 1)])
    svc = OnlineClientsService(awg_adapter=awg, xray_stats=xray, clock=lambda: 0.0)
    result = asyncio.run(svc.get())
    assert result == OnlineClients(wg=None, xray=None, total=None, available=False)


def test_first_poll_collecting_even_when_hysteria_reads_zero() -> None:
    # Regression: Hysteria2's /online is an instantaneous read that returns a
    # real 0 on the first poll, while WG/Xray have no baseline yet. The snapshot
    # must still report "collecting" (available=False) instead of a misleading
    # total that renders "WG: нет данных · Xray: нет данных · Hy2: 0".
    awg = _FakeAwg([{"p1": (10, 20)}])
    xray = _FakeXray([_xray_user("a@x", 1, 1)])
    hysteria = _FakeHysteria([{"k1": 0}])
    svc = OnlineClientsService(
        awg_adapter=awg, xray_stats=xray, hysteria_stats=hysteria, clock=lambda: 0.0
    )
    result = asyncio.run(svc.get())
    assert result.available is False
    assert result.wg is None and result.xray is None and result.total is None


def test_second_poll_available_with_all_three_backends() -> None:
    # After a baseline exists, WG/Xray produce real deltas and the snapshot goes
    # available, summing all three legs including the instantaneous Hy2 count.
    awg = _FakeAwg([{"p1": (10, 20)}, {"p1": (30, 40)}])
    xray = _FakeXray([_xray_user("a@x", 1, 1), _xray_user("a@x", 5, 5)])
    hysteria = _FakeHysteria([{"k1": 1}, {"k1": 1}])
    clock = count(0, 100)  # each call advances well past the TTL
    svc = OnlineClientsService(
        awg_adapter=awg, xray_stats=xray, hysteria_stats=hysteria, clock=lambda: next(clock)
    )

    asyncio.run(svc.get())  # establishes baseline (collecting)
    result = asyncio.run(svc.get())
    assert result.wg == 1
    assert result.xray == 1
    assert result.hysteria2 == 1
    assert result.total == 3
    assert result.available is True


def test_broken_delta_leg_does_not_trap_snapshot_in_collecting() -> None:
    # A permanently-failing counter-based leg reads as unavailable (None), not
    # "collecting", so once the working leg has a baseline the snapshot becomes
    # available with the broken leg shown as "no data" rather than stuck forever.
    class _BrokenAwg:
        async def list_transfer(self) -> dict[str, tuple[int, int]]:
            raise RuntimeError("interface down")

    xray = _FakeXray([_xray_user("a@x", 1, 1), _xray_user("a@x", 5, 5)])
    hysteria = _FakeHysteria([{"k1": 0}, {"k1": 0}])
    clock = count(0, 100)
    svc = OnlineClientsService(
        awg_adapter=_BrokenAwg(), xray_stats=xray, hysteria_stats=hysteria, clock=lambda: next(clock)
    )

    first = asyncio.run(svc.get())  # xray still collecting its baseline
    assert first.available is False
    second = asyncio.run(svc.get())
    assert second.available is True
    assert second.wg is None  # broken leg — unavailable, not collecting
    assert second.xray == 1


def test_second_poll_counts_increased_identities() -> None:
    # p1 grows (online), p2 flat (offline); xray user a grows, b flat.
    awg = _FakeAwg([{"p1": (10, 20), "p2": (5, 5)}, {"p1": (30, 40), "p2": (5, 5)}])
    xray = _FakeXray(
        [
            {**_xray_user("a@x", 1, 1), **_xray_user("b@x", 2, 2)},
            {**_xray_user("a@x", 5, 5), **_xray_user("b@x", 2, 2)},
        ]
    )
    clock = count(0, 100)  # each call advances well past the TTL
    svc = OnlineClientsService(awg_adapter=awg, xray_stats=xray, ttl=30.0, clock=lambda: next(clock))

    asyncio.run(svc.get())  # establishes baseline
    result = asyncio.run(svc.get())
    assert result.wg == 1
    assert result.xray == 1
    assert result.total == 2
    assert result.available is True


# Invariant (audit Z04-012): an identity absent from the previous poll with
# traffic now (xray makes a user's counters on its first packet) and a counter that
# went down (the backend restarted and counts again from zero) both carried
# traffic since the last poll — they are online. A new identity at 0 is not.
def test_new_identities_and_reset_counters_count_as_online() -> None:
    awg = _FakeAwg([{"p1": (500, 500)}, {"p1": (10, 10), "p2": (1, 1), "p3": (0, 0)}])
    xray = _FakeXray([_xray_user("a@x", 100, 100), {**_xray_user("a@x", 3, 3), **_xray_user("new@x", 1, 0)}])
    clock = count(0, 100)
    svc = OnlineClientsService(awg_adapter=awg, xray_stats=xray, ttl=30.0, clock=lambda: next(clock))

    asyncio.run(svc.get())  # establishes baseline
    result = asyncio.run(svc.get())

    assert result.wg == 2
    assert result.xray == 2


# Invariant (audit Z04-013): the backends are asked together, so one slow backend
# does not add its wait to the others'.
def test_backends_are_polled_concurrently() -> None:
    running = 0
    peak = 0

    async def _slow(value):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        running -= 1
        return value

    class _SlowAwg:
        async def list_transfer(self):
            return await _slow({"p1": (1, 1)})

    class _SlowXray:
        async def query_all(self):
            return await _slow(_xray_user("a@x", 1, 1))

    class _SlowHysteria:
        async def query_online(self):
            return await _slow({"k1": 1})

    svc = OnlineClientsService(
        awg_adapter=_SlowAwg(), xray_stats=_SlowXray(), hysteria_stats=_SlowHysteria(), clock=lambda: 0.0
    )
    asyncio.run(svc.get())

    assert peak == 3


def test_cache_serves_within_ttl_without_re_polling() -> None:
    awg = _FakeAwg([{"p1": (10, 20)}, {"p1": (30, 40)}])
    xray = _FakeXray([_xray_user("a@x", 1, 1), _xray_user("a@x", 9, 9)])
    now = {"t": 0.0}
    svc = OnlineClientsService(awg_adapter=awg, xray_stats=xray, ttl=30.0, clock=lambda: now["t"])

    asyncio.run(svc.get())  # poll #1 (t=0)
    assert awg.calls == 1
    now["t"] = 5.0  # still within TTL
    asyncio.run(svc.get())  # served from cache, no new poll
    assert awg.calls == 1
    now["t"] = 40.0  # past TTL
    asyncio.run(svc.get())  # poll #2
    assert awg.calls == 2


def test_backend_failure_yields_none_without_raising() -> None:
    class _BrokenAwg:
        async def list_transfer(self) -> dict[str, tuple[int, int]]:
            raise RuntimeError("interface down")

    xray = _FakeXray([_xray_user("a@x", 1, 1), _xray_user("a@x", 5, 5)])
    clock = count(0, 100)
    svc = OnlineClientsService(awg_adapter=_BrokenAwg(), xray_stats=xray, clock=lambda: next(clock))

    asyncio.run(svc.get())  # baseline (xray only)
    result = asyncio.run(svc.get())
    assert result.wg is None  # WG unreadable
    assert result.xray == 1
    assert result.total == 1
    assert result.available is True


def test_xray_grouping_ignores_non_user_counters() -> None:
    stats = {
        **_xray_user("a@x", 1, 1),
        "inbound>>>api>>>traffic>>>uplink": 999,
        "outbound>>>direct>>>traffic>>>downlink": 999,
    }
    grouped = OnlineClientsService._group_xray_by_email(stats)
    assert grouped == {"a@x": 2}
