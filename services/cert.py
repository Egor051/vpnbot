"""«🔐 Сертификат и DNS» — the bot's TLS certificate seen from the bot (docs/certificate.md).

The certificate itself is root's: /usr/local/sbin/vpn-bot-cert (the registry of its
readers, deploy with a rollback per group, acme.sh). The bot

* READS its status: ``vpn-bot-cert status --json`` — through sudo in the helper model
  (the exact grant ``/usr/local/sbin/vpn-bot-cert status --json``), directly as root
  otherwise; nothing else of the helper is granted to the bot;
* CHANGES it only through a run of the setup wizard's ``cert`` mode (services/wizard.py):
  a plan with the diff, the superadmin's confirmation and TOTP, apply → verify →
  rollback, in its own systemd unit. This service works out the run's parameters: the
  names (the certificate's today, else HYSTERIA2_SNI — always with ``*.<domain>``: the
  wizard leaves out what the wildcard covers and says so), and the Cloudflare zones of
  those names as the bot's ONE token sees them (services/dns.py) — the zones' NAMES: an
  id would be masked as a secret in the run's record, and root asks it with the token.
  Names in several zones of the token are one certificate (vpn-bot-cert validates each
  in its own zone — a domain change between zones keeps both in it during the grace).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from adapters.privileged_helpers import PrivilegedHelperRunner
from config.settings import Settings
from models.dto import WizardRun
from services.dns import DnsService
from services.errors import InvalidOperation, ServiceError
from services.relay_pairing import valid_dns_name
from services.users import UserService
from services.wizard import WizardService
from services.wizard_modes import MAX_NAMES
from utils.dns_names import covers, fold_names, with_wildcard

logger = logging.getLogger(__name__)

CERT_HELPER = Path("/usr/local/sbin/vpn-bot-cert")
STATUS_TIMEOUT = 90.0
ACTIONS = ("issue", "renew", "adopt", "deploy")


@dataclass(frozen=True, slots=True)
class CertStatus:
    """``vpn-bot-cert status --json``, as the screen reads it (the raw report kept)."""

    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def domain_name(self) -> str | None:
        name = self.raw.get("domain") or self.raw.get("candidate")
        return str(name) if name else None

    @property
    def adopted(self) -> bool:
        return bool(self.raw.get("adopted"))

    @property
    def candidate(self) -> str | None:
        value = self.raw.get("candidate")
        return str(value) if value else None

    @property
    def candidates(self) -> list[str]:
        """Every acme.sh domain that could be the bot's (several: the superadmin picks one)."""
        value = self.raw.get("candidates")
        return [str(v) for v in value] if isinstance(value, list) else ([self.candidate] if self.candidate else [])

    @property
    def domain(self) -> dict[str, Any] | None:
        name = self.domain_name
        if not name:
            return None
        named = [d for d in self.raw.get("domains", []) if isinstance(d, dict) and d.get("name") == name]
        # An rsa and an ecc directory share the name: the one status means.
        target = self.raw.get("target_dir")
        return next((d for d in named if d.get("dir") == target), named[0] if named else None)

    @property
    def consumers(self) -> list[dict[str, Any]]:
        return [c for c in self.raw.get("consumers", []) if isinstance(c, dict)]

    @property
    def problems(self) -> list[dict[str, Any]]:
        return [p for p in self.raw.get("problems", []) if isinstance(p, dict)]

    @property
    def written_over(self) -> bool:
        """Another acme.sh domain copies its certificate over the bot's: adopting takes that away."""
        return any(p.get("key") == "writer" for p in self.problems)

    @property
    def acme(self) -> dict[str, Any]:
        value = self.raw.get("acme")
        return value if isinstance(value, dict) else {}

    @property
    def token(self) -> dict[str, Any]:
        value = self.raw.get("token")
        return value if isinstance(value, dict) else {}

    @property
    def out_of_sync(self) -> bool:
        """A reader that «📦 Разложить заново» would change: another pair, a pair it did not
        take, or the right pair with the wrong owner / mode (deploy repairs it in place)."""
        return any(
            c.get("installed")
            and (
                c.get("in_sync") is False
                or c.get("took_current") is False
                or any(isinstance(f, dict) and f.get("exists") and f.get("perms_ok") is False for f in c.get("files") or [])
            )
            for c in self.consumers
        )

    @property
    def names(self) -> list[str]:
        dom = self.domain
        if dom is None:
            return []
        return [str(n) for n in dom.get("names") or []]

    @property
    def san(self) -> list[str]:
        return [str(n).lower() for n in (self.domain or {}).get("san") or []]

    @property
    def missing_wildcard(self) -> str | None:
        """``*.<domain>`` when the certificate has no such name; None: it has, or there is none."""
        if not self.names or not self.san:
            return None
        wildcard = with_wildcard(self.names[:1])[-1]
        return None if wildcard in self.san else wildcard


class CertService:
    def __init__(
        self,
        *,
        runner: PrivilegedHelperRunner | None,
        wizard: WizardService | None,
        dns: DnsService,
        users: UserService,
        settings: Settings,
        helper: Path = CERT_HELPER,
    ) -> None:
        self.runner = runner
        self.wizard = wizard
        self.dns = dns
        self.users = users
        self.settings = settings
        self.helper = helper
        # The names a superadmin typed for «Выпустить» (process memory: a restart, or
        # «⬅️ Назад», falls back to the defaults).
        self._names: dict[int, list[str]] = {}
        # The subscription's other names clients may get (services/relay_failover.py): asked for
        # with the wildcard when it does not cover them, probed after an issue.
        self.client_hosts: Callable[[], Awaitable[Sequence[str]]] | None = None

    def installed(self) -> bool:
        return self.helper.is_file()

    async def status(self, actor_user_id: int) -> CertStatus:
        await self.users.require_superadmin(actor_user_id)
        return await self.read()

    async def read(self) -> CertStatus:
        """:meth:`status` for the bot itself (no actor)."""
        if self.runner is None or not self.installed():
            raise ServiceError("vpn-bot-cert не установлен", key="cert_err_not_installed", params={"path": str(self.helper)})
        try:
            result = await self.runner.run(self.helper, ["status", "--json"], timeout=STATUS_TIMEOUT, max_output_chars=200_000)
        except Exception as exc:
            logger.warning("vpn-bot-cert status could not run: %s", type(exc).__name__)
            raise ServiceError("vpn-bot-cert не запустился", key="cert_err_status", params={"error": type(exc).__name__}) from None
        raw: dict[str, Any] | None = None
        for line in (result.stdout or "").splitlines():
            if line.startswith("{"):
                try:
                    parsed = json.loads(line)
                except ValueError:
                    continue
                if isinstance(parsed, dict):
                    raw = parsed
        if result.returncode != 0 or raw is None or "consumers" not in raw:
            tail = ((result.stderr or "") + (result.stdout or "")).strip().splitlines()
            raise ServiceError("vpn-bot-cert status", key="cert_err_status",
                               params={"error": (tail[-1] if tail else f"exit {result.returncode}")[:300]})
        return CertStatus(raw)

    # ── the names of «Выпустить» ──────────────────────────────────────────────

    def default_names(self, status: CertStatus | None) -> list[str]:
        if status is not None and status.names:
            return with_wildcard(status.names)
        sni = (self.settings.hysteria2_sni or "").strip().lower()
        return with_wildcard([sni]) if valid_dns_name(sni) else []

    async def wildcard_names(self, status: CertStatus | None) -> list[str]:
        """«Issue with *.<domain>»: the default names, and every name clients may get that they
        leave uncovered — when its zone is the token's (a name outside would refuse the plan)."""
        names = self.default_names(status)
        for host in await self._client_hosts():
            if names and not covers(names, host):
                try:
                    await self.zones_of([host])
                except InvalidOperation as exc:
                    if exc.key != "cert_err_other_zone":
                        raise
                    continue
                names.append(host)
        return names

    async def _client_hosts(self) -> list[str]:
        hosts = await self.client_hosts() if self.client_hosts is not None else ()
        return list(dict.fromkeys(h.lower() for h in hosts if valid_dns_name(h.lower())))[:MAX_NAMES]

    def chosen_names(self, actor_user_id: int, status: CertStatus | None) -> list[str]:
        return list(self._names.get(actor_user_id) or self.default_names(status))

    def set_names(self, actor_user_id: int, raw: str) -> list[str]:
        names: list[str] = []
        for part in (raw or "").replace(";", ",").replace(" ", ",").split(","):
            name = part.strip().lower().rstrip(".")
            if not name:
                continue
            bare = name[2:] if name.startswith("*.") else name
            if not valid_dns_name(bare):
                raise InvalidOperation("не DNS-имя", key="cert_err_bad_name", params={"value": name[:80]})
            if name not in names:
                names.append(name)
        if not names or len(names) > MAX_NAMES:
            raise InvalidOperation("1..10 имён", key="cert_err_names_count", params={"max": MAX_NAMES})
        self._names[actor_user_id] = names
        return names

    def forget_names(self, actor_user_id: int) -> None:
        self._names.pop(actor_user_id, None)

    def token_check_names(self, status: CertStatus | None, actor_user_id: int | None = None) -> list[str]:
        """The names whose zones a new token must manage — EVERY zone among them (a
        certificate of a domain change between zones carries both): the names the
        superadmin typed for «🆕 Выпустить» (a fresh host has no certificate and maybe no
        HYSTERIA2_SNI), else the certificate's, else HYSTERIA2_SNI."""
        names = self.chosen_names(actor_user_id, status) if actor_user_id is not None else self.default_names(status)
        out = list(dict.fromkeys(n.removeprefix("*.") for n in names))
        if not out:
            raise InvalidOperation("нет имени для проверки зоны", key="cert_err_no_name")
        return out

    async def zones_of(self, names: Sequence[str]) -> list[str]:
        """The Cloudflare zones of *names* as the bot's token sees them (each once, in the
        names' order) — vpn-bot-cert validates every name in its own zone. A name in no zone
        of the token is refused here, before a plan is shown."""
        if not self.dns.token_set():
            raise InvalidOperation("нет токена", key="dns_err_no_token")
        zones: list[str] = []
        outside: list[str] = []
        for name in names:
            try:
                zone = await self.dns.zone(name.removeprefix("*."))
            except InvalidOperation as exc:
                if exc.key != "dns_err_no_zone":
                    raise
                outside.append(name)
                continue
            if zone.name not in zones:
                zones.append(zone.name)
        if outside:
            raise InvalidOperation("имена вне зон токена", key="cert_err_other_zone",
                                   params={"zone": ", ".join(zones) or "—", "names": ", ".join(outside)})
        return zones

    # ── the runs ──────────────────────────────────────────────────────────────

    async def start(
        self,
        actor_user_id: int,
        action: str,
        *,
        names: Sequence[str] = (),
        chat_id: int | None = None,
        message_id: int | None = None,
        confirmed: bool = False,
    ) -> WizardRun:
        """A run of the wizard's ``cert`` mode (its plan first). The caller holds the
        wizard's ``exclusive()`` and has checked the superadmin and the TOTP. *confirmed*:
        the superadmin confirmed it before the start (the first setup) — its plan goes on."""
        await self.users.require_superadmin(actor_user_id)
        if action not in ACTIONS:
            raise ValueError(action)
        if self.wizard is None:
            raise ServiceError("мастер не подключён", key="wizard_unavailable")
        params: dict[str, object] = {"action": action}
        if action == "issue":
            chosen = [n.lower() for n in names]
            if not chosen:
                raise InvalidOperation("нет имён", key="cert_err_no_name")
            if len(chosen) > MAX_NAMES:  # the plan names what it leaves out — when it fits
                chosen = fold_names(chosen)[0]
                if len(chosen) > MAX_NAMES:
                    raise InvalidOperation("1..10 имён", key="cert_err_names_count", params={"max": MAX_NAMES})
            params.update(names=",".join(chosen), zone=",".join(await self.zones_of(chosen)))
        elif action == "renew" and self.dns.token_set() and names:
            # Every name in a zone of the token (vpn-bot-cert pins each zone's id) — refused
            # here, before a plan is shown, not after the confirmation.
            params["zone"] = ",".join(await self.zones_of([n.lower() for n in names]))
        elif action == "adopt" and names:
            # One of several domains that could be the bot's: the screen names it.
            domain = names[0].lower()
            if not valid_dns_name(domain.removeprefix("*.")):
                raise InvalidOperation("не DNS-имя", key="cert_err_bad_name", params={"value": domain[:80]})
            params["names"] = domain
        if action != "adopt":
            params["hosts"] = ",".join(await self._client_hosts())
        if confirmed:  # the first setup: its one confirmation was given before the start
            run = await self.wizard.start(actor_user_id, "cert", params, chat_id=chat_id, message_id=message_id,
                                          confirmed=True)
        else:
            run = await self.wizard.start(actor_user_id, "cert", params, chat_id=chat_id, message_id=message_id)
        if action == "issue":
            self.forget_names(actor_user_id)
        return run
