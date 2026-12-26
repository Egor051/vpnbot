"""«🛟 Бот-спасатель» seen from the main bot (docs/rescue-bot.md).

The rescue bot is a process of its own (scripts/vpn-bot-rescue, vpn-bot-rescue.service) that needs
nothing of this one. This module sets it up, through that program's fixed verbs, and keeps what it
must know while the main bot does not run:

* its token — typed once, checked (``getMe``; the main bot's own is refused), handed over on stdin
  and forgotten here: it is in no database, audit record or log line;
* whom it answers: the superadmins, their language, their second factor and which of its codes is
  used up already, sent again whenever any of it changes (:meth:`RescueService.sync`, every :data:`SYNC_SECONDS` and at once after
  :meth:`RescueService.poke`).

Switched off until a superadmin connects a bot; offered once (``schema_meta``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramNotFound, TelegramUnauthorizedError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from adapters.privileged_helpers import PrivilegedHelperRunner
from i18n import t
from models.enums import AuditEntityType
from services.audit import AuditService
from services.errors import InvalidOperation
from services.relay_health import deliver_to_admins

logger = logging.getLogger(__name__)

# Installed from scripts/vpn-bot-rescue by deploy.sh (OUT_OF_REPO_HELPERS, required).
HELPER_PATH = Path("/usr/local/sbin/vpn-bot-rescue")
META_OFFERED = "rescue_offered"
META_SILENT = "rescue_codes_silent"
SYNC_SECONDS = 30.0
HELPER_TIMEOUT = 90.0
CLAIM_TIMEOUT = 10.0
# A poll takes 25 s: no answer for this long is a rescue bot that does not work.
SILENT_SECONDS = 120
TOKEN_RE = re.compile(r"[0-9]{6,12}:[A-Za-z0-9_-]{30,64}")


class RescueError(InvalidOperation):
    """A refused step; ``key`` is the i18n message."""


class _Users(Protocol):
    async def require_superadmin(self, actor_user_id: int) -> object: ...


class _Totp(Protocol):
    async def secrets_of(self, user_ids: AbstractSet[int]) -> Mapping[int, str | None]: ...

    async def used_steps(self, user_ids: AbstractSet[int]) -> Mapping[int, int]: ...


class _Meta(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


@dataclass(frozen=True, slots=True)
class RescueStatus:
    configured: bool = False
    username: str = ""
    enabled: bool = False
    active: bool = False
    # The superadmins who pressed /start there: a bot cannot write first.
    started: frozenset[int] = frozenset()
    polled_ago: int | None = None
    problem: str = ""

    @property
    def state(self) -> str:
        """off, or how it does: ok · starting · silent · stopped · token · conflict · net · api."""
        if not self.configured:
            return "off"
        if not self.active:
            return "stopped"
        if self.problem in ("token", "conflict", "net", "api"):   # not "flood": it passes by itself
            return self.problem
        if self.polled_ago is None:
            return "starting"
        return "ok" if self.polled_ago < SILENT_SECONDS else "silent"


def parse_status(raw: str) -> RescueStatus:
    try:
        data: Any = json.loads(raw)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise RescueError("the rescue helper's status is not JSON", key="rescue_err_helper")
    started, ago = data.get("started"), data.get("polled_ago")
    return RescueStatus(
        configured=data.get("configured") is True, username=str(data.get("username") or ""), enabled=data.get("enabled") is True,
        active=data.get("active") is True, started=frozenset(i for i in started if isinstance(i, int)) if isinstance(started, list) else frozenset(),
        polled_ago=ago if isinstance(ago, int) else None, problem=str(data.get("problem") or ""))


def _number(answer: dict[str, Any], key: str) -> int:
    value = answer.get(key)
    return value if type(value) is int else 0


class RescueService:
    def __init__(
        self,
        *,
        users: _Users,
        audit: AuditService,
        store: _Meta,
        totp: _Totp,
        admin_ids: AbstractSet[int],
        language: Callable[[int], Awaitable[str | None]],
        runner: PrivilegedHelperRunner,
        bot_token: str,
        api_base: str = "",
        probe: Callable[[str], Awaitable[tuple[int, str]]],
        may_offer: Callable[[], Awaitable[bool]] | None = None,
        helper: Path = HELPER_PATH,
    ) -> None:
        self.users = users
        self.audit = audit
        self.store = store
        self.totp = totp
        self.admin_ids = admin_ids
        self.language = language
        self.bot: Bot | None = None
        self._runner = runner
        self._main_id = bot_token.partition(":")[0]
        self._api_base = api_base
        self._probe = probe
        self._may_offer = may_offer
        self._helper = helper
        # Another token, or none: a relay that watches this server has the old one (services/main_watch.py).
        self.changed: Callable[[], None] | None = None
        self._lock = asyncio.Lock()
        self._changed = asyncio.Event()
        # None: nobody has looked yet.
        self._configured: bool | None = None
        self._sent = ""
        # The shared list of codes: True, it did not answer; False, it did; None, nothing new to tell.
        self._silent: bool | None = None

    # ---------------------------------------------------------------- the helper
    async def _call(self, *args: str, stdin: str | None = None, secret: str = "") -> str:
        result = await self._runner.run(self._helper, args, input_text=stdin, sensitive_values=(secret,) if secret else (),
                                        timeout=HELPER_TIMEOUT, max_output_chars=16384)
        if result.returncode != 0:
            logger.warning("vpn-bot-rescue %s failed (rc %s): %s", args[0], result.returncode, (result.stderr or result.stdout).strip()[:300])
            raise RescueError(f"vpn-bot-rescue {args[0]} failed", key="rescue_err_helper")
        return result.stdout

    def installed(self) -> bool:
        return self._helper.is_file()

    async def status(self) -> RescueStatus:
        if not self.installed():
            raise RescueError("no rescue helper on this host", key="rescue_err_missing")
        found = parse_status(await self._call("status"))
        self._configured = found.configured
        return found

    # ---------------------------------------------------------------- the superadmin's buttons
    async def connect(self, actor: int, typed: str) -> RescueStatus:
        """The bot of this token becomes the rescue bot (the first one, or another one)."""
        await self.users.require_superadmin(actor)
        token = typed.strip()
        if not TOKEN_RE.fullmatch(token):
            raise RescueError("not a bot token", key="rescue_err_token")
        if token.partition(":")[0] == self._main_id:
            raise RescueError("the main bot's own token", key="rescue_err_same")
        try:
            bot_id, username = await self._probe(token)
        except (TelegramUnauthorizedError, TelegramNotFound):
            raise RescueError("Telegram refused the token", key="rescue_err_refused") from None
        except (TelegramNetworkError, TelegramAPIError, OSError) as exc:
            logger.info("The rescue bot's token could not be checked: %s", type(exc).__name__)
            raise RescueError("Telegram did not answer", key="rescue_err_net") from None
        async with self._lock:
            before = await self.status()
            await self._call("configure", stdin=json.dumps({"token": token, "id": bot_id, "username": username, "api_base": self._api_base}), secret=token)
            await self._send_access()
            await self._call("on")
        await self.audit.write(actor_user_id=actor, action="rescue_replaced" if before.configured else "rescue_connected",
                               entity_type=AuditEntityType.SECURITY, entity_id=bot_id, details={"username": username})
        self._tell()
        return await self.status()

    async def start(self, actor: int) -> None:
        """The service again: it was stopped, or hangs."""
        await self.users.require_superadmin(actor)
        async with self._lock:
            await self._send_access()
            await self._call("on")

    async def off(self, actor: int) -> None:
        """Stopped and forgotten: the token, the list of superadmins and their secrets."""
        await self.users.require_superadmin(actor)
        async with self._lock:
            before = await self.status()
            await self._call("off")
            self._configured, self._sent = False, ""
        await self.audit.write(actor_user_id=actor, action="rescue_disconnected", entity_type=AuditEntityType.SECURITY,
                               entity_id=before.username or None)
        self._tell()

    def _tell(self) -> None:
        if self.changed is not None:
            self.changed()

    async def share(self) -> tuple[str, str] | None:
        """(token, the Bot API's address) for a relay that writes in the rescue bot's name; None:
        no rescue bot is connected. Kept nowhere here."""
        if not self.installed():
            return None
        try:
            data = json.loads(await self._call("share"))
        except ValueError:
            raise RescueError("the rescue helper's answer is not JSON", key="rescue_err_helper") from None
        token = data.get("token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
            return None
        return token, str(data.get("api_base") or "")

    async def test(self, actor: int) -> str:
        """One message from the rescue bot to *actor*: "" it arrived, else why not (start, token, net, api)."""
        await self.users.require_superadmin(actor)
        await self.sync()
        try:
            answer = json.loads(await self._call("test", str(actor)))
        except ValueError:
            return "api"
        error = str(answer.get("error") or "") if isinstance(answer, dict) else "api"
        return error if error in ("", "start", "token", "net") else "api"

    # ---------------------------------------------------------------- whom it answers
    def poke(self) -> None:
        """A superadmin, a language or a second factor changed: tell the rescue bot now."""
        self._changed.set()

    async def _access(self, closed: AbstractSet[int] = frozenset()) -> str:
        """*closed*: their second factor is on, whatever is stored, and the secret is not known yet."""
        ids = sorted(self.admin_ids)
        secrets, steps = await self.totp.secrets_of(frozenset(ids)), await self.totp.used_steps(frozenset(ids))
        return json.dumps({"admins": [{"id": i, "lang": await self.language(i) or "ru", "totp": "" if i in closed else secrets.get(i, ""), "step": steps.get(i, 0)}
                                      for i in ids]}, sort_keys=True)

    async def claim_step(self, user_id: int, step: int) -> tuple[bool, int]:
        """Before a code is taken here: it works once in the two bots together (services/totp.py). The
        helper keeps the one list of both, so the same code at the same moment works in one of them.
        False: the rescue bot took it. The number is until when no code is taken at all."""
        answer = await self._ask("claim", str(user_id), str(step))
        return answer.get("ok") is not False, _number(answer, "until")

    async def wrong_code(self, user_id: int) -> tuple[int, int, bool]:
        """A wrong code here counts there too: five guesses in all, and then both bots are closed.
        0 in a row: there is no list of both, or it did not answer."""
        answer = await self._ask("wrong", str(user_id))
        return _number(answer, "wrong"), _number(answer, "until"), answer.get("new") is True

    async def second_factor_on(self, user_id: int) -> None:
        """Before it is stored here (services/totp.py): the rescue bot does not roll back for this
        superadmin until :meth:`sync` brings the secret. No answer: they are told, like of a code."""
        if self._configured is False or (self._configured is None and not self.installed()):
            return
        try:
            async with asyncio.timeout(CLAIM_TIMEOUT), self._lock:
                if (await self.status()).configured:
                    await self._send_access(frozenset((user_id,)))
        except (RescueError, OSError, TimeoutError):
            logger.warning("The rescue bot was not told that %s has a second factor now", user_id, exc_info=True)
            self._silent = True
            self.poke()

    async def _ask(self, *args: str) -> dict[str, Any]:
        """{} when there is no rescue bot. Or no answer: a helper that is broken does not lock the main
        bot, and the superadmins are told (:meth:`tell_silent`)."""
        if self._configured is False or (self._configured is None and not self.installed()):
            return {}
        try:
            answer = json.loads(await asyncio.wait_for(self._call(*args), CLAIM_TIMEOUT))
            if not isinstance(answer, dict):
                raise ValueError("not an object")
        except (RescueError, OSError, TimeoutError, ValueError):
            logger.warning("The list of codes shared with the rescue bot did not answer", exc_info=True)
            self._silent = True
            self.poke()
            return {}
        if self._silent is None:   # a failure that is not told yet stays one
            self._silent = False
        return answer

    async def tell_silent(self) -> None:
        """The shared list did not answer: said once, and again only after it has answered in between."""
        silent, bot = self._silent, self.bot
        if silent is None or bot is None:
            return
        told = await self.store.get_meta(META_SILENT) == "1"
        if silent and not told:
            await deliver_to_admins(bot, self.admin_ids, t("rescue_codes_silent"), InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=t("btn_rescue"), callback_data="rsc:menu")]]))
        if silent != told:
            await self.store.set_meta(META_SILENT, "1" if silent else "")
        self._silent = None

    async def _send_access(self, closed: AbstractSet[int] = frozenset()) -> None:
        access = await self._access(closed)
        await self._call("access", stdin=access)
        self._sent = access

    async def sync(self) -> None:
        """What the rescue bot knows of the superadmins, brought up to date. Nothing is written
        while there is none: their secrets stay out of the file."""
        async with self._lock:
            # Asked again before a write: «Компрометация» switches it off on the host itself.
            if self._configured and await self._access() != self._sent and (await self.status()).configured:
                await self._send_access()

    async def begin(self) -> None:
        """The first pass after a start: a restored server has the token, but the unit is off."""
        found = await self.status()
        if found.configured and not (found.enabled and found.active):
            await self._send_access()
            await self._call("on")
            logger.info("The rescue bot was not running and is switched on again")

    async def offer(self) -> None:
        """Said once per installation, not in the middle of the first setup."""
        if self.bot is None or not self.admin_ids or self._configured or await self.store.get_meta(META_OFFERED):
            return
        if self._may_offer is not None and not await self._may_offer():
            return
        await deliver_to_admins(self.bot, self.admin_ids, t("rescue_offer"), InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=t("btn_rescue"), callback_data="rsc:menu")]]))
        await self.store.set_meta(META_OFFERED, "1")

    async def loop(self) -> None:
        if not self.installed():
            return
        begun = False
        while True:
            self._changed.clear()
            try:
                await self.tell_silent()   # first: the same broken helper stops the rest of the pass
            except Exception:
                logger.warning("Nobody was told that the shared list of codes does not answer", exc_info=True)
            try:
                if not begun:
                    await self.begin()
                    begun = True
                await self.sync()
                await self.offer()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("The rescue bot's list of superadmins was not brought up to date", exc_info=True)
            try:
                await asyncio.wait_for(self._changed.wait(), SYNC_SECONDS)
            except TimeoutError:
                pass
