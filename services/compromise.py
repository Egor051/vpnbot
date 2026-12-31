"""«🚨 Компрометация» seen from the bot (docs/compromise.md).

The superadmin ticks what may have leaked; the screen previews «затронет N пользователей»; ONE run
of the wizard's ``compromise`` mode rotates it all; ONE broadcast at the end («📣 Разослать») tells
every affected user what to re-import, with a button per link.

The root helper scripts/wizard/vpn-bot-wizard-compromise changes the host (REALITY without a grace,
the TOTP key file, a leftover claim file) and asks the bot for the rest (services/wizard_asks.py):

  plan    the preview: per category what rotates and who must re-import
  totp    every TOTP secret re-encrypted with the FIRST key of the key file (the helper has just
          written the new key above the old one — services/totp.py reads every line)
  apply   hy2      a new password per Hysteria2 key, active or suspended (hy2_auth reads the live
                   DB; the live sessions are kicked) — services/hysteria.py
          socks5   a new password per SOCKS5 access, active or suspended (the Linux user's, then
                   the stored link) — services/socks5.py
          subs     a new token per ACTIVE subscription: every old sub-URL dies
          reality  the keys that store the old shared shortId get the new one
                   (services/reality_rotation.py — kept, never undone here)
          Each item is atomic and is NOT undone by a rollback: an undo would bring the leaked
          secret back. Who must re-import what is recorded as it goes (``compromise_notice``).
  (the rescue bot's part — off, its token deleted — is the helper's alone)
  verify  every TOTP secret decrypts with the key file; nothing of a ticked category is left
          with its old secret (the counts)

Who must re-import: the owner of a STANDALONE key (a link imported by hand: Hysteria2, and VLESS
when REALITY rotated — direct and relay), of a subscription whose token changed, of a SOCKS5
access. A subscription's children follow by themselves when the client refreshes it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

import i18n
from adapters.clock import ClockProvider
from models.dto import WizardRun
from models.enums import AuditEntityType, KeyBundleStatus, ProxyAccessStatus, ProxyAccessType
from repositories.failover import FailoverRepository
from repositories.key_bundles import KeyBundleRepository
from repositories.proxy_accesses import ProxyAccessRepository
from repositories.vpn_keys import VpnKeyRepository
from services.audit import AuditService
from services.errors import InvalidOperation, ServiceError
from services.notices import with_ok
from services.wizard import Ask, WizardService
from services.wizard_asks import AskResponder, item, load_json
from utils.stages import OnStage, nobody

logger = logging.getLogger(__name__)

MODE = "compromise"
CATEGORIES = ("hy2", "socks5", "subs", "reality", "totp", "rescue")
META_NOTICE = "compromise_notice"
NOTIFY_DELAY_SECONDS = 0.05
MAX_BUTTONS = 8


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


class _Users(Protocol):
    async def require_superadmin(self, user_id: int) -> object: ...


class _Hysteria(Protocol):
    async def rotate_secret(self, key_id: int) -> Any: ...


class _Socks5(Protocol):
    async def rotate_password(self, access_id: int) -> Any: ...


class _Totp(Protocol):
    async def reencrypt_all(self) -> tuple[int, int]: ...

    async def undecryptable(self) -> list[int]: ...


class _Reality(Protocol):
    async def move_short_id(self, run_id: int, old_sid: str, new_sid: str) -> int: ...

    async def clear_journal(self, run_id: int) -> None: ...


class CompromiseError(InvalidOperation):
    """A refused step of «Компрометация»; ``key`` is the i18n message."""


@dataclass(slots=True)
class Preview:
    """What a run with *categories* would rotate and who would have to re-import."""

    categories: tuple[str, ...]
    hy2_keys: int = 0
    socks5: int = 0
    subs: int = 0
    totp: int = 0
    # owner -> what they re-import: {"hy2": [key ids], "xray": [key ids], "subs": [bundle ids], "socks5": [access ids]}
    users: dict[int, dict[str, list[int]]] = field(default_factory=dict)

    def add(self, owner: int, kind: str, ident: int) -> None:
        self.users.setdefault(owner, {}).setdefault(kind, []).append(ident)

    def count(self, kind: str) -> int:
        return sum(len(v.get(kind) or []) for v in self.users.values())


@dataclass(frozen=True, slots=True)
class NoticeResult:
    users: int
    sent: int
    failed: int


def categories_of(run: WizardRun) -> tuple[str, ...]:
    return tuple(c for c in CATEGORIES if run.params.get(c) == "1")


class CompromiseService:
    def __init__(
        self,
        *,
        store: MetaStore,
        vpn_keys: VpnKeyRepository,
        bundles: KeyBundleRepository,
        accesses: ProxyAccessRepository,
        failover: FailoverRepository,
        users: _Users,
        audit: AuditService,
        clock: ClockProvider,
        answer_dir: Path,
        hysteria: _Hysteria | None = None,
        socks5: _Socks5 | None = None,
        totp: _Totp | None = None,
        reality: _Reality | None = None,
        wizard: WizardService | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.store = store
        self.vpn_keys = vpn_keys
        self.bundles = bundles
        self.accesses = accesses
        self.failover = failover
        self.users = users
        self.audit = audit
        self.clock = clock
        self.hysteria = hysteria
        self.socks5 = socks5
        self.totp = totp
        self.reality = reality
        self.wizard = wizard
        self.sleep = sleep
        self.bot: Any = None
        self.get_user: Callable[[int], Awaitable[Any]] | None = None
        self.asks = AskResponder(MODE, wizard, answer_dir)
        self._notice_lock = asyncio.Lock()  # one broadcast at a time
        self.asks.on("plan", self._plan)
        self.asks.on("totp", self._totp)
        self.asks.on("apply", self._apply)
        self.asks.on("verify", self._verify)
        if wizard is not None:
            wizard.register_after_finish(MODE, self.after_finish)

    # ── the preview («затронет N пользователей») ──────────────────────────────

    async def _active_bundles(self) -> list[Any]:
        out = []
        for bundle_id in await self.bundles.list_ids_by_status(KeyBundleStatus.ACTIVE):
            bundle = await self.bundles.get_by_id(bundle_id)
            if bundle is not None and bundle.status == KeyBundleStatus.ACTIVE:
                out.append(bundle)
        return out

    async def _hy2_keys(self) -> list[int]:
        """The active keys and the suspended ones: those return with the password they store."""
        return [key.id for key in await self.vpn_keys.list_active_hysteria2(suspended=True)]

    async def _socks5_accesses(self) -> list[Any]:
        """The active accesses and the suspended ones, for the same reason."""
        out: list[Any] = []
        after = 0
        while True:
            page = await self.accesses.list_by_type_statuses(
                ProxyAccessType.SOCKS5, {ProxyAccessStatus.ACTIVE, ProxyAccessStatus.SUSPENDED}, limit=500, after_id=after)
            out += page
            if len(page) < 500:
                return out
            after = page[-1].id

    async def preview(self, actor_user_id: int | None, categories: Sequence[str]) -> Preview:
        if actor_user_id is not None:
            await self.users.require_superadmin(actor_user_id)
        cats = tuple(c for c in CATEGORIES if c in categories)
        p = Preview(categories=cats)
        if "hy2" in cats:
            p.hy2_keys = len(await self._hy2_keys())
            for owner, key_id, _t in await self.failover.standalone_keys(["hysteria2"], with_relays=True):
                p.add(owner, "hy2", key_id)
        if "reality" in cats:
            for owner, key_id, _t in await self.failover.standalone_keys(["xray"], with_relays=True):
                p.add(owner, "xray", key_id)
        if "subs" in cats:
            bundles = await self._active_bundles()
            p.subs = len(bundles)
            for bundle in bundles:
                p.add(int(bundle.user_id), "subs", int(bundle.id))
        if "socks5" in cats:
            accesses = await self._socks5_accesses()
            p.socks5 = len(accesses)
            for access in accesses:
                p.add(int(access.owner_user_id), "socks5", int(access.id))
        if "totp" in cats and self.totp is not None:
            repo = getattr(self.totp, "repo", None)
            p.totp = len(await repo.list_secrets()) if repo is not None else 0
        return p

    async def start(self, actor_user_id: int, categories: Sequence[str], *, chat_id: int | None = None,
                    message_id: int | None = None) -> WizardRun:
        await self.users.require_superadmin(actor_user_id)
        if self.wizard is None:
            raise ServiceError("мастер не подключён", key="wizard_unavailable")
        cats = [c for c in CATEGORIES if c in categories]
        if not cats:
            raise CompromiseError("ничего не выбрано", key="cmp_err_nothing")
        return await self.wizard.start(actor_user_id, MODE, {c: c in cats for c in CATEGORIES}, chat_id=chat_id,
                                       message_id=message_id)

    # ── the bot's part of a run ───────────────────────────────────────────────

    async def _plan(self, run: WizardRun, ask: Ask) -> dict[str, Any]:
        p = await self.preview(None, categories_of(run))
        lines, breaks = [], []
        if "hy2" in p.categories:
            lines.append(f"Hysteria2: {p.hy2_keys} key(s) get a new password; live sessions are kicked")
            breaks.append(f"Hysteria2 links imported by hand: {p.count('hy2')} key(s) — re-import "
                          "(subscriptions follow on their next refresh)")
        if "socks5" in p.categories:
            lines.append(f"SOCKS5: {p.socks5} access(es) get a new password (the Linux user's and the link)")
            breaks.append(f"SOCKS5: {p.socks5} link(s) — the old password stops at once")
        if "subs" in p.categories:
            lines.append(f"subscriptions: {p.subs} active one(s) get a new token")
            breaks.append(f"subscriptions: every old sub-URL dies — {p.subs} user link(s) to import again")
        if "reality" in p.categories:
            lines.append(f"REALITY: the keys that store the shortId {ask.fields.get('old_sid')} get "
                         f"{ask.fields.get('new_sid')}")
            breaks.append(f"VLESS links imported by hand: {p.count('xray')} key(s)")
        if "totp" in p.categories:
            lines.append(f"TOTP: {p.totp} stored secret(s) re-encrypted with the new key")
        digest = hashlib.sha256(json.dumps({k: sorted(v) for k, v in p.users.items()}, sort_keys=True, default=str)
                                .encode()).hexdigest()[:16]
        return {"ok": True, "users": len(p.users), "lines": lines, "breaks": breaks, "warnings": [], "blocking": [],
                "digest": digest}

    async def _totp(self, run: WizardRun, ask: Ask) -> dict[str, Any]:
        if self.totp is None:
            return {"ok": False, "text": "TOTP is not wired in this bot"}
        done, total = await self.totp.reencrypt_all()
        return {"ok": True, "count": done, "text": f"{done} of {total} TOTP secret(s) re-encrypted",
                "items": [item("green", "totp", f"{done} of {total} TOTP secret(s) re-encrypted with the new key")]}

    async def _apply(self, run: WizardRun, ask: Ask) -> dict[str, Any]:
        cats = categories_of(run)
        notice = {"run": run.id, "categories": list(cats), "users": {}}
        p = await self.preview(None, cats)
        failures: list[str] = []
        counts: dict[str, int] = {}

        async def record() -> None:
            notice["users"] = {str(k): v for k, v in p.users.items()}
            await self.store.set_meta(META_NOTICE, json.dumps(notice))

        await record()
        if "reality" in cats:
            old_sid, new_sid = str(ask.fields.get("old_sid") or ""), str(ask.fields.get("new_sid") or "")
            if self.reality is None or not old_sid or not new_sid:
                failures.append("REALITY: no shortId to move")
            else:
                counts["reality"] = await self.reality.move_short_id(run.id, old_sid, new_sid)
        if "hy2" in cats:
            counts["hy2"] = await self._each("hy2", await self._hy2_keys(),
                                             self.hysteria.rotate_secret if self.hysteria else None, failures)
        if "subs" in cats:
            done = 0
            for bundle in await self._active_bundles():
                try:
                    await self.bundles.rotate_token(int(bundle.id), self.clock.now())
                    done += 1
                except Exception as exc:
                    failures.append(f"subscription #{bundle.id}: {type(exc).__name__}")
            counts["subs"] = done
        if "socks5" in cats:
            counts["socks5"] = await self._each("socks5", [a.id for a in await self._socks5_accesses()],
                                                self.socks5.rotate_password if self.socks5 else None, failures)
        await record()
        await self._audit(run.started_by, "compromise_rotated", run.id, {"counts": counts, "failures": len(failures)})
        text = ", ".join(f"{k}: {v}" for k, v in counts.items()) or "nothing"
        items = [item("green", k, f"{k}: {v} rotated") for k, v in counts.items()]
        if failures:
            items += [item("red", "rotate", f) for f in failures[:10]]
            return {"ok": False, "text": f"rotated {text}; failed: {'; '.join(failures[:5])}", "items": items}
        return {"ok": True, "text": f"rotated {text}", "items": items}

    async def _each(self, kind: str, ids: list[int], rotate: Callable[[int], Awaitable[Any]] | None,
                    failures: list[str]) -> int:
        if rotate is None:
            failures.append(f"{kind}: not wired in this bot")
            return 0
        done = 0
        for ident in ids:
            try:
                await rotate(ident)
                done += 1
            except Exception as exc:
                failures.append(f"{kind} #{ident}: {type(exc).__name__}")
        return done

    async def _verify(self, run: WizardRun, ask: Ask) -> dict[str, Any]:
        cats = categories_of(run)
        items = []
        if "totp" in cats and self.totp is not None:
            bad = await self.totp.undecryptable()
            if bad:
                return {"ok": False, "text": f"{len(bad)} TOTP secret(s) do not decrypt with the key file",
                        "items": [item("red", "totp", f"{len(bad)} TOTP secret(s) do not decrypt")]}
            items.append(item("green", "totp", "every TOTP secret decrypts with the new key"))
        notice = load_json(await self.store.get_meta(META_NOTICE))
        users = len((notice or {}).get("users") or {}) if notice and notice.get("run") == run.id else 0
        return {"ok": True, "text": f"{users} user(s) to tell («📣 Разослать»)", "items": items}

    async def after_finish(self, run: WizardRun) -> str | None:
        if self.reality is not None:
            await self.reality.clear_journal(run.id)
        notice = load_json(await self.store.get_meta(META_NOTICE))
        if notice is None or notice.get("run") != run.id or not notice.get("users"):
            return None
        return f"📣 «Разослать» tells {len(notice['users'])} user(s) what to re-import"

    # ── the one broadcast ─────────────────────────────────────────────────────

    async def pending_notice(self, actor_user_id: int) -> dict[str, Any] | None:
        await self.users.require_superadmin(actor_user_id)
        notice = load_json(await self.store.get_meta(META_NOTICE))
        return notice if notice is not None and notice.get("users") else None

    async def send_notice(self, actor_user_id: int, *, on_stage: OnStage = nobody) -> NoticeResult:
        """One message per affected user: what changed for them, a button per link. *on_stage*:
        ``send``, the users counted."""
        if self._notice_lock.locked():
            raise CompromiseError("рассылка уже идёт", key="ipc_notice_busy")
        async with self._notice_lock:
            # Read and cleared under the lock: a second tap finds nothing to send.
            notice = await self.pending_notice(actor_user_id)
            if notice is None:
                raise CompromiseError("нечего рассылать", key="cmp_err_no_notice")
            await self.store.set_meta(META_NOTICE, "")
            return await self._broadcast(actor_user_id, notice, on_stage)

    async def _broadcast(self, actor_user_id: int, notice: dict[str, Any], on_stage: OnStage = nobody) -> NoticeResult:
        sent = failed = 0
        for raw_owner, what in sorted(notice["users"].items(), key=lambda kv: int(kv[0])):
            on_stage("send", sent + failed, len(notice["users"]))
            owner = int(raw_owner)
            if owner <= 0 or self.bot is None:
                failed += 1
                continue
            user = await self._recipient(owner)
            with i18n.use_locale(getattr(user, "language", None)):
                text, markup = notice_text(what), with_ok(notice_keyboard(what))
            try:
                await self.bot.send_message(owner, text, reply_markup=markup)
                sent += 1
            except Exception as exc:
                failed += 1
                logger.info("compromise notice to %d failed (%s)", owner, type(exc).__name__)
            await self.sleep(NOTIFY_DELAY_SECONDS)
        result = NoticeResult(users=len(notice["users"]), sent=sent, failed=failed)
        await self._audit(actor_user_id, "compromise_notice_sent", None, {"users": result.users, "sent": sent, "failed": failed})
        return result

    async def _recipient(self, owner: int) -> Any:
        """The owner's user row (for the language) — None when it cannot be read: a lookup
        that fails must not stop the broadcast half way."""
        if self.get_user is None:
            return None
        try:
            return await self.get_user(owner)
        except Exception as exc:
            logger.info("compromise notice: user %d not read (%s) — the default language", owner, type(exc).__name__)
            return None

    async def _audit(self, actor: int | None, action: str, run_id: int | None, details: dict[str, object]) -> None:
        await self.audit.write_best_effort(
            actor_user_id=actor, action=action, entity_type=AuditEntityType.WIZARD if run_id else AuditEntityType.SYSTEM,
            entity_id=run_id, details=details,
        )


def _ids(what: dict[str, Any], kind: str) -> list[int]:
    return [int(i) for i in what.get(kind) or [] if isinstance(i, int) or str(i).isdigit()]


def notice_text(what: dict[str, Any]) -> str:
    lines = [i18n.t("cmp_notice_title")]
    for kind in ("hy2", "xray"):
        ids = _ids(what, kind)
        if ids:
            listed = ", ".join(f"#{i}" for i in ids[:10]) + (" …" if len(ids) > 10 else "")
            lines.append(i18n.t(f"cmp_notice_{kind}", keys=listed))
    if _ids(what, "subs"):
        lines.append(i18n.t("cmp_notice_subs", count=len(_ids(what, "subs"))))
    if _ids(what, "socks5"):
        lines.append(i18n.t("cmp_notice_socks5"))
    return "\n".join(lines)


def notice_keyboard(what: dict[str, Any]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for key_id in (_ids(what, "hy2") + _ids(what, "xray"))[:MAX_BUTTONS]:
        rows.append([InlineKeyboardButton(text=i18n.t("btn_ipc_open_key", id=key_id), callback_data=f"key:open:{key_id}")])
    for bundle_id in _ids(what, "subs")[:MAX_BUTTONS]:
        rows.append([InlineKeyboardButton(text=i18n.t("btn_cmp_open_bundle", id=bundle_id),
                                          callback_data=f"bundle:open:{bundle_id}")])
    if _ids(what, "socks5"):
        rows.append([InlineKeyboardButton(text=i18n.t("btn_cmp_open_proxy"), callback_data="proxy:show")])
    rows.append([InlineKeyboardButton(text=i18n.t("btn_my_keys"), callback_data="keys:list")])
    return InlineKeyboardMarkup(inline_keyboard=rows)
