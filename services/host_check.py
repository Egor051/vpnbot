"""Superadmin alerts from the host invariants check (scripts/vpn-bot-host-check).

The check judges whether the host's EFFECTIVE state is what the repo says — a repo
sshd/sysctl/systemd value another file outranks, a live value nobody applied, a
shadowed unit (docs/host-state.md#effective-state). It runs from
vpn-bot-host-check.timer five minutes after every boot and then daily, and once more
at the end of every deploy; each run atomically rewrites
``/var/lib/vpn-bot-host-check/last.json``.

This module reads that file on a loop and tells the superadmins (``ADMIN_IDS``,
through the same :func:`services.relay_health.broadcast_to_admins` the relay alerts
use) when the state CHANGES — never on every pass:

* a row turns BEATEN or MISMATCH that was not so before (fatal: the repo's host
  state is not in effect);
* a LATENT appears that was not there before (right now, but one removal away from
  silently flipping);
* once, when the last BEATEN/MISMATCH is gone.

What was reported is kept in ``schema_meta`` (:meth:`db.database.Database.set_meta`),
so a bot restart — every deploy is one — does not report the same rows again.

The relay runs no bot. The bot has no channel to it either: relays are rows in the
database (:mod:`services.relays`) probed from outside by a TLS handshake
(:mod:`services.relay_health`), and no new channel is built for this. A relay's
verdict is in its own journal (``journalctl -u vpn-bot-host-check``, exit 1 = a
failed unit on BEATEN/MISMATCH) and in Phase 1 of every relay deploy.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Awaitable, Callable
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup

from i18n import resolve_locale, t
from services.deploy_stops import fixable_finding
from services.relay_health import broadcast_to_admins
from services.service_text import say_code, shown_length, with_source
from utils.formatting import code, h

logger = logging.getLogger(__name__)

# Written by scripts/vpn-bot-host-check (root, 0644).
STATE_PATH = Path("/var/lib/vpn-bot-host-check/last.json")
# schema_meta key: the rows already reported, as JSON {"fatal": [...], "latent": [...]}.
META_KEY = "host_check_alerted"
FATAL_VERDICTS = frozenset({"BEATEN", "MISMATCH"})
# Rows listed in one Telegram message at most; the rest is counted.
MAX_LISTED = 15
# A row's text is cut to this many characters in the message (the full row is in
# last.json and in the journal of vpn-bot-host-check.service).
MAX_TEXT = 300
# Telegram rejects a message over 4096 characters as a whole — and broadcast_to_admins
# swallows that, so an oversized alert would be lost while its rows are remembered as
# reported. The rendered length (HTML tags and entities included, so more than
# Telegram counts) is kept within this.
TELEGRAM_MESSAGE_LIMIT = 4096


class HostCheckStateError(ValueError):
    """last.json is not a state file the check writes."""


@dataclass(frozen=True, slots=True)
class Finding:
    """One row of the check: verdict, family, key, the file it is about, the text."""

    verdict: str
    family: str
    key: str
    path: str
    text: str

    @property
    def ident(self) -> str:
        """Stable identity across runs: the text may change, the row is the same."""
        return "|".join((self.verdict, self.family, self.key, self.path))

    @property
    def digest(self) -> str:
        """The row in a button's callback data."""
        return hashlib.sha256(self.ident.encode()).hexdigest()[:16]

    @property
    def stop_code(self) -> str:
        """What deploy.sh calls it (host_invariant_stop); "" for a row that stops no deploy."""
        if self.verdict == "BEATEN":
            return "host_beaten"
        if self.verdict == "MISMATCH":
            return "host_effect" if self.family == "pristine" else "host_mismatch"
        return ""

    @property
    def fixable(self) -> bool:
        """The wizard's drift mode can put it right (docs/drift.md)."""
        return fixable_finding(self.stop_code, self.path, self.family)


@dataclass(frozen=True, slots=True)
class HostCheckReport:
    generated_at: str
    role: str
    findings: tuple[Finding, ...]

    def with_verdicts(self, verdicts: frozenset[str]) -> dict[str, Finding]:
        return {f.ident: f for f in self.findings if f.verdict in verdicts}


def _text_field(row: dict[str, object], name: str) -> str:
    value = row.get(name)
    if not isinstance(value, str):
        raise HostCheckStateError(f"row field {name!r} is not a string")
    return value


def parse_report(raw: str) -> HostCheckReport:
    """Parse last.json; raises :class:`HostCheckStateError` on anything else."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HostCheckStateError(f"not JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise HostCheckStateError("not a JSON object")
    generated_at = data.get("generated_at")
    role = data.get("role")
    rows = data.get("rows")
    if not isinstance(generated_at, str) or not isinstance(role, str) or not isinstance(rows, list):
        raise HostCheckStateError("generated_at, role or rows missing")
    findings: list[Finding] = []
    for row in rows:
        if not isinstance(row, dict):
            raise HostCheckStateError("a row is not an object")
        findings.append(
            Finding(
                verdict=_text_field(row, "verdict"),
                family=_text_field(row, "family"),
                key=_text_field(row, "key"),
                path=_text_field(row, "path"),
                text=_text_field(row, "text"),
            )
        )
    return HostCheckReport(generated_at=generated_at, role=role, findings=tuple(findings))


def read_report(path: Path = STATE_PATH) -> HostCheckReport | None:
    """The last check's report; None when there is none or it does not read."""
    try:
        return parse_report(path.read_text(encoding="utf-8"))
    except (OSError, HostCheckStateError):
        return None


def report_document(report: HostCheckReport) -> str:
    """Every row that is not in order, as a text file: what the alert has no room for."""
    rows = [f"{f.verdict}  {f.family}  {f.key}\n    {f.path}\n    {f.text}" for f in report.findings
            if f.verdict in FATAL_VERDICTS or f.verdict == "LATENT"]
    return "\n".join([f"host check, role {report.role}, {report.generated_at}", "", *rows, ""]) if rows else ""


@dataclass(frozen=True, slots=True)
class Reported:
    """The rows already told to the superadmins."""

    fatal: frozenset[str]
    latent: frozenset[str]

    def dump(self) -> str:
        return json.dumps({"fatal": sorted(self.fatal), "latent": sorted(self.latent)})

    @classmethod
    def load(cls, raw: str | None) -> Reported:
        if not raw:
            return cls(frozenset(), frozenset())
        try:
            data = json.loads(raw)
            fatal = frozenset(str(x) for x in data.get("fatal", []))
            latent = frozenset(str(x) for x in data.get("latent", []))
        except (json.JSONDecodeError, AttributeError, TypeError):
            logger.warning("Host check: unreadable %s in schema_meta — starting from nothing reported", META_KEY)
            return cls(frozenset(), frozenset())
        return cls(fatal, latent)


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


def finding_said(verdict: str, family: str, key: str, path: str, text: str) -> str:
    """One finding for a message: what it is about, the verdict in words, the file. The check's
    own text is English: shown as it is there, in the technical details elsewhere."""
    if resolve_locale() == "en":
        where = f" [{code(path)}]" if path and path != "-" and path not in text else ""
        return t("host_check_finding", verdict=h(verdict), family=h(family), setting=code(key), text=f" — {h(text)}{where}")
    name = f"say_host_family_{family.replace('-', '_')}"
    title = t(name)
    row = f"{verdict} {family} {key}: {text}"
    return t("host_check_finding", verdict=h(say_code("host_verdict", verdict)), family=h(title if title != name else family),
             setting=code(key), text=(f" — {code(path)}" if path and path != "-" else "") + h(with_source("", [row])))


def _line(finding: Finding) -> str:
    text = finding.text if len(finding.text) <= MAX_TEXT else finding.text[: MAX_TEXT - 1] + "…"
    return finding_said(finding.verdict, finding.family, finding.key, finding.path, text)


def render_alert(report: HostCheckReport, new: list[Finding]) -> str:
    """The message for rows that just turned BEATEN/MISMATCH or LATENT.

    Rows are listed in order (the fatal ones first) while the whole message, with the
    «… and N more» line for the rest, stays within TELEGRAM_MESSAGE_LIMIT; the technical
    details take the room that is left (bot/details.py).
    """
    fatal = sum(1 for f in report.findings if f.verdict in FATAL_VERDICTS)
    latent = sum(1 for f in report.findings if f.verdict == "LATENT")

    def message(lines: list[str]) -> str:
        return t(
            "host_check_alert",
            role=h(report.role),
            at=h(report.generated_at),
            fatal=fatal,
            latent=latent,
            lines="\n".join(lines),
        )

    def more(count: int) -> list[str]:
        return [t("host_check_alert_more", count=count)] if count > 0 else []

    lines: list[str] = []
    for finding in new[:MAX_LISTED]:
        candidate = [*lines, _line(finding)]
        if shown_length(message(candidate + more(len(new) - len(candidate)))) > TELEGRAM_MESSAGE_LIMIT:
            break
        lines = candidate
    return message(lines + more(len(new) - len(lines)))


def render_cleared(report: HostCheckReport) -> str:
    return t("host_check_cleared", role=h(report.role), at=h(report.generated_at))


class HostCheckMonitor:
    """Reads last.json, alerts on a change, remembers what it reported."""

    def __init__(
        self,
        *,
        store: MetaStore,
        admin_ids: AbstractSet[int],
        path: Path = STATE_PATH,
        bot: Bot | None = None,
        send: Callable[[str], Awaitable[None]] | None = None,
        keyboard: Callable[[HostCheckReport], InlineKeyboardMarkup] | None = None,
    ) -> None:
        self._store = store
        self._admin_ids = admin_ids
        self._path = path
        self.bot = bot
        self._send_override = send
        # The fix buttons under an alert (bot/drift_views.py host_alert_keyboard).
        self._keyboard = keyboard
        # The last problem with the file that was logged, so it is logged once.
        self._last_problem: str | None = None

    async def _send(self, text: str, report: HostCheckReport | None = None) -> None:
        if self._send_override is not None:
            await self._send_override(text)
        elif self.bot is not None:
            markup = self._keyboard(report) if self._keyboard is not None and report is not None else None
            await broadcast_to_admins(self.bot, self._admin_ids, text, reply_markup=markup)

    def _note(self, problem: str | None) -> None:
        if problem is not None and problem != self._last_problem:
            logger.warning("Host check: %s", problem)
        self._last_problem = problem

    async def _read(self) -> HostCheckReport | None:
        try:
            raw = await asyncio.to_thread(self._path.read_text, encoding="utf-8")
        except FileNotFoundError:
            self._note(f"{self._path} not found — vpn-bot-host-check has not run on this host yet")
            return None
        except OSError as exc:
            self._note(f"cannot read {self._path}: {exc}")
            return None
        try:
            report = parse_report(raw)
        except HostCheckStateError as exc:
            self._note(f"{self._path} is not a host check state file: {exc}")
            return None
        self._note(None)
        return report

    async def check_once(self) -> None:
        """One pass: alert on what changed since the last report, then remember it.

        Nothing is sent and nothing is remembered while no bot is attached, so an
        early pass cannot swallow an alert.
        """
        if self.bot is None and self._send_override is None:
            return
        report = await self._read()
        if report is None:
            return
        reported = Reported.load(await self._store.get_meta(META_KEY))
        fatal = report.with_verdicts(FATAL_VERDICTS)
        latent = report.with_verdicts(frozenset({"LATENT"}))
        new = [f for ident, f in fatal.items() if ident not in reported.fatal]
        new += [f for ident, f in latent.items() if ident not in reported.latent]
        if new:
            await self._send(render_alert(report, new), report)
        elif reported.fatal and not fatal:
            await self._send(render_cleared(report))
        now = Reported(frozenset(fatal), frozenset(latent))
        if now != reported:
            await self._store.set_meta(META_KEY, now.dump())


async def host_check_loop(monitor: HostCheckMonitor, interval: int) -> None:
    """Read the state file every *interval* seconds; a failing pass is logged."""
    while True:
        try:
            await monitor.check_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Host check alert pass failed", exc_info=True)
        await asyncio.sleep(interval)
