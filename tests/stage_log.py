"""An ``on_stage`` (utils/stages.py) that keeps what a service told it."""

from __future__ import annotations


class StageLog(list[tuple[str, int | None, int | None]]):
    def __call__(self, key: str, done: int | None = None, total: int | None = None) -> None:
        self.append((key, done, total))

    @property
    def keys(self) -> list[str]:
        """The stages in their order, each once."""
        return list(dict.fromkeys(key for key, _done, _total in self))
