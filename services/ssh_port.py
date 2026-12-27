"""The SSH port migration as the superadmins see it (docs/host-state.md#the-ssh-port).

``SSH_PORT`` in ``.env`` is the port ssh listens on. When it is not the port ssh
listens on now, the deploy moves ssh in two phases (scripts/vpn-bot-ssh-port):
phase 1 listens on BOTH ports, phase 2 closes the old one — and only once the new
one is PROVEN to work from outside. The state is
``/var/lib/vpn-bot/ssh-migration.json`` (root, 0644), written by the helper.

This module is the bot's part of it, on the main server:

* :class:`SshPortMonitor` reads that file on the host check's interval and tells the
  superadmins (``ADMIN_IDS``) once when phase 1 starts — with the «Подтвердить»
  button, proof (c): "SSH is on port N too — connect there and press Подтвердить" —
  once when the migration is done, and once when it was called off. What was told is
  kept in ``schema_meta``, so a restart (every deploy is one) does not repeat it.
* :meth:`SshPortMonitor.confirm` is that button: it runs
  ``vpn-bot-ssh-port confirm --port N --since S --admin ID`` — through sudo in the
  helper model (exact-path grant in deploy/sudoers.d/vpn-bot.example), directly as
  root otherwise. The helper writes the proof into the state file and starts
  vpn-bot-ssh-port.service, which closes the old port. The port and the start time
  travel in the button, so a button of an older migration is refused by the helper.

A RELAY runs no bot; its agent's ``status`` carries the migration (``ssh_migration``:
the keys of ``vpn-bot-ssh-port plan``). The same monitor reads it from every status the
bot keeps (:meth:`SshPortMonitor.relay_status`, a listener of services/relays.py) and
tells the superadmins ONCE per migration, in bold: «relay X слушает SSH на 22 и 54321 —
подтвердите закрытие 22», with «Подтвердить» / «Оставить 22». «Подтвердить» is
:meth:`services.relays.RelayService.finish_ssh_port` — the bot's agent call on the NEW
port is the proof, and phase 2 runs in it; «Оставить» holds phase 1 on the relay
(``ssh-port-keep``), and nothing asks again. The relay id, the port and the start travel
in the button, so a button of an older migration is refused by the relay's helper.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from adapters.privileged_helpers import PrivilegedHelperRunner
from i18n import t
from services.notices import with_ok
from services.service_text import say
from services.errors import InvalidOperation
from utils.display_time import when
from utils.formatting import h

logger = logging.getLogger(__name__)

# Written by scripts/vpn-bot-ssh-port (root, 0644).
STATE_PATH = Path("/var/lib/vpn-bot/ssh-migration.json")
# Installed from scripts/vpn-bot-ssh-port by deploy.sh (OUT_OF_REPO_HELPERS, required).
HELPER_PATH = Path("/usr/local/sbin/vpn-bot-ssh-port")
# schema_meta key: what was told, as JSON {"started": <since>, "done": <since>, ...}.
META_KEY = "ssh_port_alerted"
CALLBACK_PREFIX = "sshport:ok:"
# Relays: schema_meta {"<relay id>": <since told>}; buttons
# sshport:r:ok:<relay id>:<port>:<since> / sshport:r:keep:<relay id>:<since>.
RELAY_META_KEY = "relay_ssh_port_alerted"
RELAY_CALLBACK_PREFIX = "sshport:r:"
CONFIRM_TIMEOUT_SECONDS = 60.0


class SshPortStateError(ValueError):
    """The state file is not one the helper writes."""


class SshPortConfirmError(InvalidOperation):
    """The confirmation was refused (a stale button, or the helper failed)."""


@dataclass(frozen=True, slots=True)
class Migration:
    from_ports: tuple[int, ...]
    to: int
    phase: int          # 1 = both ports, 2 = done, 0 = called off
    since: int
    done_iso: str
    proof_kind: str
    proof_detail: str

    @property
    def old(self) -> str:
        return ",".join(str(p) for p in self.from_ports)

    @property
    def since_text(self) -> str:
        return when(self.since, utc=True)


def _port(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
        raise SshPortStateError(f"not a port: {value!r}")
    return value


def parse_state(raw: str) -> Migration:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SshPortStateError(f"not JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise SshPortStateError("not a JSON object")
    from_raw, phase, since = data.get("from"), data.get("phase"), data.get("since")
    if not isinstance(from_raw, list) or not from_raw:
        raise SshPortStateError("from is not a list of ports")
    if phase not in (0, 1, 2) or isinstance(phase, bool):
        raise SshPortStateError(f"phase {phase!r}")
    if not isinstance(since, int) or isinstance(since, bool) or since <= 0:
        raise SshPortStateError(f"since {since!r}")
    proof = data.get("proof")
    kind = detail = ""
    if isinstance(proof, dict):
        kind = str(proof.get("kind") or "")
        detail = str(proof.get("detail") or "")
    return Migration(
        from_ports=tuple(_port(p) for p in from_raw),
        to=_port(data.get("to")),
        phase=int(phase),
        since=since,
        done_iso=str(data.get("done_iso") or ""),
        proof_kind=kind,
        proof_detail=detail,
    )


def _digits(text: str, most: int) -> bool:
    """ASCII digits only, at most *most* of them: str.isdigit() also takes «²», which
    int() then refuses (a ValueError instead of a stale button)."""
    return 0 < len(text) <= most and text.isascii() and text.isdigit()


def migration_from_plan(plan: object) -> tuple[Migration, bool] | None:
    """A relay's ``ssh_migration`` (``vpn-bot-ssh-port plan`` keys) as a
    :class:`Migration` and whether it is held — None when it is not a migration
    (steady, refused, a plan an older agent did not send)."""
    if not isinstance(plan, dict):
        return None
    state, action = str(plan.get("state") or ""), str(plan.get("action") or "")
    try:
        from_ports = tuple(int(p) for p in str(plan.get("from") or "").split(",") if p.strip())
        to = int(str(plan.get("to") or "0"))
        since = int(str(plan.get("since") or "0"))
    except ValueError:
        return None
    if not from_ports or not 1 <= to <= 65535 or since <= 0 or not all(1 <= p <= 65535 for p in from_ports):
        return None
    if state != "phase1" or action not in ("wait", "finish"):
        return None
    m = Migration(from_ports=from_ports, to=to, phase=1, since=since, done_iso="", proof_kind="", proof_detail="")
    return m, str(plan.get("hold") or "0") == "1"


def relay_callback_data(verb: str, relay_id: int, m: Migration) -> str:
    if verb == "ok":
        return f"{RELAY_CALLBACK_PREFIX}ok:{relay_id}:{m.to}:{m.since}"
    return f"{RELAY_CALLBACK_PREFIX}{verb}:{relay_id}:{m.since}"


def parse_relay_callback(data: str) -> tuple[str, int, int, int] | None:
    """(verb, relay id, port — 0 for keep/resume, since) of a relay's SSH port button."""
    if not data.startswith(RELAY_CALLBACK_PREFIX):
        return None
    parts = data[len(RELAY_CALLBACK_PREFIX):].split(":")
    if not all(_digits(p, 12) for p in parts[1:]):
        return None
    if len(parts) == 4 and parts[0] == "ok" and 1 <= int(parts[2]) <= 65535:
        return "ok", int(parts[1]), int(parts[2]), int(parts[3])
    if len(parts) == 3 and parts[0] in ("keep", "resume"):
        return parts[0], int(parts[1]), 0, int(parts[2])
    return None


def relay_confirm_keyboard(relay_id: int, m: Migration) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t("btn_relay_ssh_port_confirm", old=m.old), callback_data=relay_callback_data("ok", relay_id, m))],
        [InlineKeyboardButton(text=t("btn_relay_ssh_port_keep", old=m.old), callback_data=relay_callback_data("keep", relay_id, m))],
    ])


def render_relay_started(name: str, m: Migration) -> str:
    return t("ssh_port_relay_started", name=h(name), old=h(m.old), new=m.to, since=h(m.since_text))


def confirm_callback_data(m: Migration) -> str:
    return f"{CALLBACK_PREFIX}{m.to}:{m.since}"


def parse_callback_data(data: str) -> tuple[int, int] | None:
    """(port, since) of a «Подтвердить» button, or None."""
    if not data.startswith(CALLBACK_PREFIX):
        return None
    port_s, _, since_s = data[len(CALLBACK_PREFIX):].partition(":")
    if not _digits(port_s, 5) or not _digits(since_s, 12) or not 1 <= int(port_s) <= 65535:
        return None
    return int(port_s), int(since_s)


def confirm_keyboard(m: Migration) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=t("btn_ssh_port_confirm", port=m.to),
                                               callback_data=confirm_callback_data(m))]]
    )


def render_started(m: Migration) -> str:
    return t("ssh_port_started", old=h(m.old), new=m.to, since=h(m.since_text))


def render_done(m: Migration) -> str:
    return t("ssh_port_done", old=h(m.old), new=m.to, at=h(m.done_iso or "?"),
             proof=h(say(m.proof_detail or m.proof_kind or "?")))


def render_cancelled(m: Migration) -> str:
    return t("ssh_port_cancelled", old=h(m.old), new=m.to)


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


Sender = Callable[[str, InlineKeyboardMarkup | None], Awaitable[None]]


class SshPortMonitor:
    """Reads the migration state, tells the superadmins once per step, confirms."""

    def __init__(
        self,
        *,
        store: MetaStore,
        admin_ids: AbstractSet[int],
        path: Path = STATE_PATH,
        helper: Path = HELPER_PATH,
        runner: PrivilegedHelperRunner | None = None,
        bot: Bot | None = None,
        send: Sender | None = None,
    ) -> None:
        self._store = store
        self._admin_ids = admin_ids
        self._path = path
        self._helper = helper
        self._runner = runner
        self.bot = bot
        self._send_override = send
        self._last_problem: str | None = None
        # relay_status reads, sends and writes RELAY_META_KEY: statuses of two relays
        # arriving together must not each write back a map without the other's entry.
        self._relay_lock = asyncio.Lock()

    async def _send(self, text: str, markup: InlineKeyboardMarkup | None) -> None:
        if self._send_override is not None:
            await self._send_override(text, markup)
            return
        if self.bot is None:
            return
        for admin_id in self._admin_ids:
            try:
                await self.bot.send_message(admin_id, text, reply_markup=markup)
            except Exception:
                logger.warning("Failed to send the SSH port message to admin %d", admin_id, exc_info=True)

    def _note(self, problem: str | None) -> None:
        if problem is not None and problem != self._last_problem:
            logger.warning("SSH port: %s", problem)
        self._last_problem = problem

    async def read(self) -> Migration | None:
        try:
            raw = await asyncio.to_thread(self._path.read_text, encoding="utf-8")
        except FileNotFoundError:
            self._note(None)
            return None
        except OSError as exc:
            self._note(f"cannot read {self._path}: {exc}")
            return None
        try:
            m = parse_state(raw)
        except SshPortStateError as exc:
            self._note(f"{self._path} is not a migration state: {exc}")
            return None
        self._note(None)
        return m

    async def _told(self) -> dict[str, int]:
        raw = await self._store.get_meta(META_KEY)
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, int)}

    async def check_once(self) -> None:
        """One pass. Nothing is sent and nothing remembered while no bot is attached."""
        if self.bot is None and self._send_override is None:
            return
        m = await self.read()
        if m is None:
            return
        told = await self._told()
        now = dict(told)
        if m.phase == 1 and told.get("started") != m.since:
            await self._send(render_started(m), confirm_keyboard(m))
            now["started"] = m.since
        elif m.phase == 2 and told.get("done") != m.since:
            await self._send(render_done(m), with_ok())
            now["started"] = now["done"] = m.since
        elif m.phase == 0 and told.get("cancelled") != m.since:
            if told.get("started") == m.since:
                await self._send(render_cancelled(m), with_ok())
            now["cancelled"] = m.since
        if now != told:
            await self._store.set_meta(META_KEY, json.dumps(now, sort_keys=True))

    async def _relay_told(self) -> dict[str, int]:
        raw = await self._store.get_meta(RELAY_META_KEY)
        try:
            data = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, int)}

    async def relay_status(self, relay: object, payload: Mapping[str, object]) -> None:
        """A relay's kept status (a listener of services/relays.py): when it is in phase 1
        of a migration that is not held and was not told yet, ask the superadmins —
        once per migration; «Оставить» holds it on the relay, so it is not asked again."""
        if self.bot is None and self._send_override is None:
            return
        relay_id, name = getattr(relay, "id", None), getattr(relay, "name", "")
        found = migration_from_plan(payload.get("ssh_migration"))
        if not isinstance(relay_id, int) or found is None:
            return
        m, held = found
        async with self._relay_lock:
            told = await self._relay_told()
            if held or told.get(str(relay_id)) == m.since:
                return
            await self._send(render_relay_started(str(name), m), relay_confirm_keyboard(relay_id, m))
            told[str(relay_id)] = m.since
            await self._store.set_meta(RELAY_META_KEY, json.dumps(told, sort_keys=True))

    async def outdated(self, port: int, since: int) -> bool:
        """The migration a «Подтвердить» button names is over, or another one took its place.
        A state that cannot be read says nothing: the button stays."""
        m = await self.read()
        return m is not None and (m.phase != 1 or m.to != port or m.since != since)

    async def confirm(self, admin_id: int, port: int, since: int) -> str:
        """Proof (c): the superadmin connected on the new port. Returns the helper's line."""
        m = await self.read()
        if m is None or m.phase != 1 or m.to != port or m.since != since:
            raise SshPortConfirmError(
                "Эта миграция SSH-порта уже не ждёт подтверждения.", key="ssh_port_confirm_stale"
            )
        if self._runner is None:
            raise SshPortConfirmError("Нет исполнителя для vpn-bot-ssh-port.", key="ssh_port_confirm_failed", params={"source": ""})
        result = await self._runner.run(
            self._helper,
            ["confirm", "--port", str(port), "--since", str(since), "--admin", str(admin_id)],
            timeout=CONFIRM_TIMEOUT_SECONDS,
        )
        if result.returncode != 0:
            said = (result.stderr or result.stdout).strip()
            logger.warning("SSH port confirm refused (rc %s): %s", result.returncode, said)
            raise SshPortConfirmError(
                "vpn-bot-ssh-port не принял подтверждение.", key="ssh_port_confirm_failed", params={"source": said}
            )
        return result.stdout.strip()


async def ssh_port_loop(monitor: SshPortMonitor, interval: int) -> None:
    """Read the state file every *interval* seconds; a failing pass is logged."""
    while True:
        try:
            await monitor.check_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("SSH port pass failed", exc_info=True)
        await asyncio.sleep(interval)
