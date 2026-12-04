"""The bot's answers to a wizard helper's ``ask`` (docs/wizard.md «A step the bot does»).

A mode helper that needs the bot (its database, its keys) writes ``{"event": "ask", "what",
"nonce"}`` into the run's status file (``vpn-bot-wizard-lib`` ask_bot) and waits for the answer in
``<HELPER_STAGING_ROOT>/wizard/<run>.<nonce>.json`` — the bot's RuntimeDirectory, a file of the
bot's user, 0600, at most 64 KiB, carrying the run and the nonce. The answer is DATA (a verdict,
counts, lines to show), never a command.

:class:`AskResponder` is that loop for one mode: a tick hook of the wizard's monitor sees the
pending ask of the active run of its mode and answers it in the background with the handler
registered for ``what``. «🌐 Смена IP» and «🌐 Смена домена» predate it and keep their own copy.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import tempfile
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from models.dto import WizardRun
from services.wizard import Ask, WizardService
from utils.redact import redact_text

logger = logging.getLogger(__name__)

ANSWER_MAX = 60_000

AskHandler = Callable[[WizardRun, Ask], Awaitable[dict[str, Any]]]


class AskResponder:
    def __init__(self, mode: str, wizard: WizardService | None, answer_dir: Path) -> None:
        self.mode = mode
        self.wizard = wizard
        self.answer_dir = answer_dir
        self._handlers: dict[str, AskHandler] = {}
        self._answering: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        if wizard is not None:
            wizard.add_tick_hook(self.tick)

    def on(self, what: str, handler: AskHandler) -> None:
        self._handlers[what] = handler

    async def tick(self) -> bool:
        """The wizard's tick hook: an ``ask`` of the active run of this mode gets its answer (in
        the background). True while one is pending."""
        if self.wizard is None:
            return False
        run = await self.wizard.active()
        if run is None or run.mode != self.mode:
            self._answering.clear()
            return False
        ask = (await self.wizard.snapshot(run.id)).pending_ask
        if ask is None:
            self._answering.clear()
            return False
        # Only the pending ask's nonce is remembered (one ask at a time): the set does not
        # grow with every ask the bot ever answered.
        self._answering.intersection_update({ask.nonce})
        if ask.nonce not in self._answering:
            self._answering.add(ask.nonce)
            task = asyncio.create_task(self._answer(run, ask))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return True

    async def wait_answers(self) -> None:
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def shutdown(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def answer_now(self, run: WizardRun, ask: Ask) -> dict[str, Any]:
        """The answer *ask* gets (the handler's, or a refusal) — written by :meth:`_answer`."""
        handler = self._handlers.get(ask.what)
        if handler is None:
            return {"ok": False, "text": f"unknown ask {ask.what}"}
        try:
            return await handler(run, ask)
        except Exception as exc:
            logger.warning("%s run %d: the %s answer failed (%s: %s)", self.mode, run.id, ask.what, type(exc).__name__, exc)
            return {"ok": False, "text": f"{type(exc).__name__}: {exc}"[:300]}

    async def _answer(self, run: WizardRun, ask: Ask) -> None:
        answer = await self.answer_now(run, ask)
        try:
            await asyncio.to_thread(self.write_answer, run.id, ask.nonce, answer)
        except OSError as exc:
            logger.warning("%s run %d: the answer could not be written (%s)", self.mode, run.id, exc)
            self._answering.discard(ask.nonce)

    def write_answer(self, run_id: int, nonce: str, answer: Mapping[str, Any]) -> None:
        directory = self.answer_dir
        if directory.is_symlink():
            raise OSError(f"{directory} is a symlink")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
        body = dict(answer)
        if isinstance(body.get("text"), str):
            body["text"] = redact_text(body["text"])
        body.update({"run": run_id, "nonce": nonce})
        data = json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")
        if len(data) > ANSWER_MAX:
            # Cutting the bytes would leave invalid JSON (the helper reads 64 KiB at most):
            # an answer too large is a refusal the helper can read.
            logger.warning("%s run %d: the answer is %d bytes (max %d) — refused", self.mode, run_id, len(data), ANSWER_MAX)
            data = json.dumps({"ok": False, "text": f"the bot's answer was {len(data)} bytes, over {ANSWER_MAX}",
                               "run": run_id, "nonce": nonce}, sort_keys=True).encode("utf-8")
        fd, tmp = tempfile.mkstemp(dir=str(directory), prefix=".answer.")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, directory / f"{run_id}.{nonce}.json")
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise


def load_json(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def item(level: str, key: str, text: str) -> dict[str, str]:
    return {"level": level, "key": key, "text": text}
