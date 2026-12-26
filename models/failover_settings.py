"""The settings of the failover and what is stored beside them (docs/failover.md) — read by
the bot's services and, for the subscription's second address, by the subscription endpoint."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass

from models.dto import Relay

# The numbers an admin picks from (the relay checks the ranges again, docs/failover.md).
FAILS_CHOICES = (2, 3, 5, 10)
WINDOW_CHOICES = (120, 180, 300, 600, 1200)
INTERVAL_CHOICES = (300, 600, 1800, 3600)
BACK_CHOICES = (0, 1800, 3600, 10800, 21600)
NUMBERS: dict[str, tuple[int, ...]] = {
    "fails": FAILS_CHOICES, "window": WINDOW_CHOICES, "interval": INTERVAL_CHOICES, "back": BACK_CHOICES,
}
# The relay probes every 30 s; a pass may take a little longer: N failures need this much.
SECONDS_PER_FAIL = 45
# Relays the order may name.
MAX_ORDER = 64


def least_window(fails: int) -> int:
    """The shortest window of WINDOW_CHOICES in which *fails* probes fit."""
    return next((w for w in WINDOW_CHOICES if w >= fails * SECONDS_PER_FAIL), WINDOW_CHOICES[-1])


@dataclass(frozen=True, slots=True)
class FailoverSettings:
    # The two halves of the failover. The one switch turns both on; a server where only one of
    # them worked before they had a common switch keeps just that one.
    enabled: bool = False  # the relays in Russia choose their upstream themselves
    dns: bool = False      # the bot moves the DNS names to a spare relay and back by itself
    proxy: bool = False
    backup: bool = False
    fails: int = 3
    window: int = 180
    interval: int = 600
    # How long main has to work before anything returns to it (0: by hand only).
    back: int = 21600
    # External relays by priority (ids); one that is not listed comes after them.
    order: tuple[int, ...] = ()
    # «⏹ Выключить» was the admin's own decision: the bot switches nothing on by itself until «▶️
    # Включить» (services/failover_start.py). None: not known — written by a bot before this field,
    # or damaged — and the audit is asked (RelayFailoverService.decided).
    off: bool | None = None
    # The same about the subscription's second update URL alone.
    backup_off: bool | None = None

    @classmethod
    def parse(cls, raw: str | None) -> FailoverSettings:
        """The stored value; anything damaged falls back to its default, field by field."""
        try:
            data = json.loads(raw) if raw else None
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return cls()

        def number(key: str, default: int) -> int:
            value = data.get(key)
            return value if type(value) is int and value in NUMBERS[key] else default

        def decision(key: str) -> bool | None:
            value = data.get(key)
            return value if isinstance(value, bool) else None

        fails, order = number("fails", 3), data.get("order")
        return cls(
            enabled=data.get("enabled") is True, dns=data.get("dns") is True, proxy=data.get("proxy") is True,
            backup=data.get("backup") is True,
            fails=fails, window=max(number("window", 180), least_window(fails)), interval=number("interval", 600),
            # Not readable: nothing returns by itself.
            back=number("back", 0),
            order=tuple(i for i in order if type(i) is int)[:MAX_ORDER] if isinstance(order, list) else (),
            off=decision("off"), backup_off=decision("backup_off"),
        )

    def dump(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))

    @property
    def any_on(self) -> bool:
        """Some of this is on; before that the bot moves no name by itself."""
        return self.enabled or self.dns or self.proxy or self.backup

    def ranked(self, relays: Iterable[Relay]) -> list[Relay]:
        """*relays* in the admin's order."""
        rank = {relay_id: n for n, relay_id in enumerate(self.order)}
        return sorted(relays, key=lambda r: (rank.get(r.id, len(rank)), r.id))


@dataclass(frozen=True, slots=True)
class FailoverView:
    """The settings, and where the DNS names were sent last."""

    settings: FailoverSettings = FailoverSettings()
    # The names point (or are being pointed) at a spare relay: at this one.
    mode_on: bool = False
    acting: int | None = None
    # The addresses names still hold after a switch that did not reach all of them.
    held: frozenset[str] = frozenset()

    @property
    def in_use(self) -> bool:
        """Some relay may carry others' clients: every external one has to be ready for it."""
        return self.mode_on or self.settings.enabled or self.settings.dns
