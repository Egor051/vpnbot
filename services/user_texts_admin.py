"""«✏️ Тексты бота»: the only writer of the owner's texts (docs/user-texts.md).

What a slot is and how it is shown: services/user_texts.py. Here is the superadmin's side:

* a text is checked before it is stored: its length, its placeholders — none unknown, none that
  the text cannot do without left out — and that the longest screen it stands on fits one message
  (an alert: 200 characters) with the longest values, in both languages;
* the text there was stays in ``previous``: :meth:`UserTextAdmin.undo` puts the two in each
  other's place, after a save as after :meth:`UserTextAdmin.reset`;
* every write names the state it was decided over (:meth:`SlotState.version`): over another one it
  is refused, so two admins never overwrite each other unseen;
* it is seen at once — the snapshot is read again after every write — and is in the audit log, by
  the slot, the language and what was done, never with the text itself.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace

from adapters.clock import ClockProvider
from models.enums import AuditEntityType
from repositories.user_texts import StoredText, UserTextRepository
from services.audit import AuditService
from services.errors import InvalidOperation
from services.key_templates import TemplateError
from services.template_text import LANGUAGES, clean_text, parse
from services.user_texts import (
    ALERT,
    ALERT_MAX,
    HTML,
    RAW_MAX,
    SLOTS,
    Slot,
    UserTexts,
    UserTextService,
    damaged,
    drafted,
    shown,
)
from services.users import UserService

# Telegram's limit of one message.
SCREEN_MAX = 4096
# «Прошлый вариант» of both languages at once: they were changed by one press.
BOTH = "all"
# What the users see of a slot.
OWN, PLACEHOLDER, HIDDEN, AUTOMATIC = "own", "stub", "hidden", "auto"


class StaleText(InvalidOperation):
    """It was changed since the admin saw it: nothing is written."""

    def __init__(self) -> None:
        super().__init__("changed in the meantime", key="utx_err_stale")


@dataclass(frozen=True, slots=True)
class SlotState:
    """What is stored of one slot."""

    slot: Slot
    rows: Mapping[str, StoredText]
    hidden: bool = False

    def own(self, language: str) -> str | None:
        """The owner's text in *language*; None also for a damaged one, which nobody sees."""
        row = self.rows.get(language)
        return row.text if row is not None and row.text is not None and not damaged(self.slot, row.text) else None

    @property
    def kind(self) -> str:
        if self.hidden:
            return HIDDEN
        if any(self.own(language) is not None for language in LANGUAGES):
            return OWN
        return AUTOMATIC if self.slot.automatic else PLACEHOLDER

    @property
    def undoable(self) -> tuple[str, ...]:
        """What «↩️ Прошлый вариант» can bring back: :data:`BOTH` when one press changed both, else each
        language that has one."""
        rows = [self.rows[language] for language in LANGUAGES
                if language in self.rows and self.rows[language].previous is not None]
        # The clock has a resolution of a second: two people may have changed a language each in one.
        if len(rows) == 2 and (rows[0].updated_at, rows[0].updated_by) == (rows[1].updated_at, rows[1].updated_by):
            return (BOTH,)
        return tuple(row.language for row in rows)

    def version(self, language: str | None = None) -> str:
        """Which state this is — of the whole slot, or of its text in *language* alone."""
        rows = [(row.language, row.updated_at, row.text, row.previous) for row in self.rows.values()
                if language in (None, row.language)]
        state = [sorted(rows, key=lambda row: row[0]), self.hidden if language is None else None]
        return hashlib.sha256(json.dumps(state, ensure_ascii=True).encode()).hexdigest()[:8]


class UserTextAdmin:
    def __init__(
        self, *, repo: UserTextRepository, texts: UserTextService, users: UserService, audit: AuditService, clock: ClockProvider,
    ) -> None:
        self._repo = repo
        self._texts = texts
        self._users = users
        self._audit = audit
        self._clock = clock
        self._lock = asyncio.Lock()
        # bot/user_text_screens.longest_screen, set by the bot: how long the longest screen with this
        # slot is, in both languages. None (test doubles): only the text itself is checked.
        self.longest: Callable[[str], Awaitable[int]] | None = None

    # ── reading ──────────────────────────────────────────────────────────────

    async def states(self, actor_user_id: int) -> dict[str, SlotState]:
        """Every slot, in the order of the list."""
        await self._users.require_superadmin(actor_user_id)
        rows, hidden = await self._repo.texts(), await self._repo.hidden()
        by_slot: dict[str, dict[str, StoredText]] = {}
        for row in rows:
            by_slot.setdefault(row.slot, {})[row.language] = row
        return {slot.id: SlotState(slot, by_slot.get(slot.id, {}), slot.can_hide and slot.id in hidden) for slot in SLOTS.values()}

    async def state(self, actor_user_id: int, slot_id: str) -> SlotState:
        found = (await self.states(actor_user_id)).get(slot_id)
        if found is None:
            raise InvalidOperation("no such text", key="utx_err_unknown")
        return found

    # ── the check ────────────────────────────────────────────────────────────

    async def check(self, slot: Slot, language: str, text: str) -> str:
        """*text* as it is stored; :class:`TemplateError` says what is wrong with it."""
        if language not in LANGUAGES:
            raise InvalidOperation("no such language", key="utx_err_unknown")
        marks = slot.kind == HTML
        if len(text) > RAW_MAX:
            raise TemplateError("too long with its marks", key="utx_err_raw", params={"max": RAW_MAX, "got": len(text)})
        text = clean_text(text, limit=slot.max_len, raw_limit=RAW_MAX, known=slot.params,
                          errors="utx_err_text" if slot.params else "utx_err_bare", marks=marks)
        if not text:
            raise TemplateError("empty", key="utx_err_empty")
        # A placeholder that a mark cuts in two is a text like any other: none is filled in there.
        pieces = [run.text for run in parse(text)] if marks else [text]
        missing = [f"{{{name}}}" for name in slot.params
                   if name in slot.required and not any(f"{{{name}}}" in piece for piece in pieces)]
        if missing:
            raise TemplateError("a placeholder is missing", key="utx_err_missing", params={"names": ", ".join(missing)})
        if self.longest is not None:
            limit = ALERT_MAX if slot.kind == ALERT else SCREEN_MAX
            got = await self._longest(slot, shown().with_text(slot.id, language, text))
            # A screen that was too long before this text may be made shorter.
            if got > limit and got > await self._longest(slot, shown()):
                raise TemplateError("the screen is too long", key="utx_err_alert" if slot.kind == ALERT else "utx_err_screen",
                                    params={"max": limit, "over": got - limit})
        return text

    async def _longest(self, slot: Slot, texts: UserTexts) -> int:
        assert self.longest is not None
        # With everything shown: a text that is hidden now may come back.
        with drafted(UserTexts(texts.texts)):
            return await self.longest(slot.id)

    # ── writing ──────────────────────────────────────────────────────────────

    async def save(self, actor_user_id: int, slot_id: str, language: str, text: str, version: str) -> None:
        """*version*: :meth:`SlotState.version` of the text in this very language."""
        async with self._lock:
            state = await self.state(actor_user_id, slot_id)
            text = await self.check(state.slot, language, text)
            if state.version(language) != version:
                raise StaleText()
            before = state.rows.get(language)
            if before is not None and before.text == text:
                return
            kept = None if before is None else before.text if before.text is not None else before.previous
            await self._write(actor_user_id, [self._row(actor_user_id, slot_id, language, text, kept)], "changed")

    async def undo(self, actor_user_id: int, slot_id: str, which: str, version: str) -> None:
        """The text there was before, in the language *which* or in :data:`BOTH`."""
        async with self._lock:
            state = await self._over(actor_user_id, slot_id, version)
            if which not in state.undoable:
                raise StaleText()
            rows = [state.rows[language] for language in (LANGUAGES if which == BOTH else (which,))]
            for row in rows:
                await self.check(state.slot, row.language, row.previous or "")
            await self._write(actor_user_id, [
                self._row(actor_user_id, slot_id, row.language, row.previous, row.text) for row in rows], "previous")

    async def reset(self, actor_user_id: int, slot_id: str, version: str) -> None:
        """The placeholder again (of a whole FAQ answer: the automatic one), in both languages."""
        async with self._lock:
            state = await self._over(actor_user_id, slot_id, version)
            rows = [row for row in state.rows.values() if row.text is not None]
            if rows:
                await self._write(actor_user_id, [
                    self._row(actor_user_id, slot_id, row.language, None, row.text) for row in rows], "placeholder")

    async def set_hidden(self, actor_user_id: int, slot_id: str, hidden: bool, version: str) -> None:
        async with self._lock:
            state = await self._over(actor_user_id, slot_id, version)
            if hidden and not state.slot.can_hide:
                raise InvalidOperation("it cannot be hidden", key="utx_err_hide")
            if hidden != state.hidden:
                await self._repo.set_hidden(slot_id, hidden)
                await self._done(actor_user_id, slot_id, (), "hidden" if hidden else "shown")

    async def _over(self, actor_user_id: int, slot_id: str, version: str) -> SlotState:
        """The state a button was drawn from; :class:`StaleText` when it is another one by now."""
        state = await self.state(actor_user_id, slot_id)
        if state.version() != version:
            raise StaleText()
        return state

    def _row(self, actor_user_id: int, slot_id: str, language: str, text: str | None, previous: str | None) -> StoredText:
        return StoredText(slot_id, language, text, previous, "", actor_user_id)

    async def _write(self, actor_user_id: int, rows: Sequence[StoredText], action: str) -> None:
        now = self._clock.now()
        await self._repo.write([replace(row, updated_at=now) for row in rows])
        await self._done(actor_user_id, rows[0].slot, tuple(row.language for row in rows), action)

    async def _done(self, actor_user_id: int, slot_id: str, languages: tuple[str, ...], action: str) -> None:
        await self._texts.load()
        await self._audit.write_best_effort(
            actor_user_id=actor_user_id, action=f"user_text_{action}", entity_type=AuditEntityType.SYSTEM, entity_id=slot_id,
            details={"slot": slot_id, "languages": list(languages), "change": action})
