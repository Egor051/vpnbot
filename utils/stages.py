"""What a long operation says of itself while it runs.

A service that takes seconds (SSH, DNS, apt) takes ``on_stage`` and calls it as it goes from one
stage to the next — and, in a loop, with how far it got. It never waits and never fails: the bot
layer hands :meth:`bot.progress.ProgressMessage.stage`, whose animation shows the change.
"""

from __future__ import annotations

from typing import Protocol


class OnStage(Protocol):
    def __call__(self, key: str, done: int | None = None, total: int | None = None) -> None: ...


def nobody(key: str, done: int | None = None, total: int | None = None) -> None:
    """Nobody watches."""
