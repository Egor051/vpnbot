"""«🔑 Ротация REALITY» seen from the bot (docs/reality-rotation.md).

The root helper scripts/wizard/vpn-bot-wizard-reality changes the host: Xray's privateKey and
shortIds (config.json), .env's XRAY_REALITY_PUBLIC_KEY and XRAY_SHORT_ID. The bot's part, asked
through the wizard (services/wizard_asks.py):

  plan    how many keys STORE the old shared shortId (``payload.short_id`` — the links and the
          subscriptions render it from there, so a new XRAY_SHORT_ID alone would change nothing
          for them), how many links were imported by hand (standalone xray keys, direct and
          relay: they carry main's pbk and sid) and of how many users. Refused: a second shortId
          rotation while a grace is open; ``finish`` while a key still stores the old shortId.
  apply   the keys that store the old shared shortId (not a managed one: ``short_id_managed``)
          get the new one — journaled FIRST (``schema_meta`` ``reality_journal``)
  verify  no key stores the old shortId any more

When the run ends without success :meth:`after_finish` puts every journaled key back. On success:
a grace is recorded (``reality_grace``: old, new, since) — «🏁 Завершить переходный период» starts
``stage=finish``; and the notice to the owners of standalone keys is armed (``reality_notice``) —
«📣 Разослать» sends it (services/ip_change.py: one message per owner, a button per key).
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from adapters.clock import ClockProvider
from config.settings import Settings
from models.dto import VpnKey, WizardRun
from models.enums import AuditEntityType, VpnKeyStatus, VpnKeyType
from repositories.failover import FailoverRepository
from repositories.vpn_keys import VpnKeyRepository
from services.audit import AuditService
from services.errors import InvalidOperation, ServiceError
from services.ip_change import IpChangeService, NoticeResult
from services.wizard import Ask, WizardError, WizardService
from services.wizard_asks import AskResponder, item, load_json
from utils.stages import OnStage, nobody

logger = logging.getLogger(__name__)

MODE = "reality"
META_GRACE = "reality_grace"
META_JOURNAL = "reality_journal"
META_NOTICE = "reality_notice"
# Every status a key can still be served in (a subscription child, a link on the config screen) —
# a suspended key as well: it returns with the shortId it stores.
LIVE_STATUSES = frozenset({VpnKeyStatus.ACTIVE, VpnKeyStatus.SUSPENDED, VpnKeyStatus.PENDING_APPLY,
                           VpnKeyStatus.APPLY_FAILED, VpnKeyStatus.PENDING_REVOKE, VpnKeyStatus.FAILED})


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


class _Users(Protocol):
    async def require_superadmin(self, user_id: int) -> object: ...


class RealityError(InvalidOperation):
    """A refused step of the REALITY rotation; ``key`` is the i18n message."""


@dataclass(frozen=True, slots=True)
class RealityOverview:
    installed: bool
    public_key: str
    short_id: str
    managed: bool
    grace: dict[str, Any] | None
    standalone_keys: int
    standalone_owners: int
    notice_keys: int
    notice_owners: int


def stored_short_id(key: VpnKey) -> str:
    return str(key.payload.get("short_id") or key.public_payload.get("short_id") or "")


def on_shared(key: VpnKey, sid: str) -> bool:
    """*key* stores the shared shortId *sid* (not one of its own — a managed one)."""
    return bool(sid) and stored_short_id(key) == sid and key.payload.get("short_id_managed") is not True


class RealityRotationService:
    def __init__(
        self,
        *,
        store: MetaStore,
        settings: Settings,
        vpn_keys: VpnKeyRepository,
        failover: FailoverRepository,
        users: _Users,
        audit: AuditService,
        clock: ClockProvider,
        answer_dir: Path,
        wizard: WizardService | None = None,
        ip_change: IpChangeService | None = None,
    ) -> None:
        self.store = store
        self.settings = settings
        self.vpn_keys = vpn_keys
        self.failover = failover
        self.users = users
        self.audit = audit
        self.clock = clock
        self.wizard = wizard
        self.ip_change = ip_change
        self.asks = AskResponder(MODE, wizard, answer_dir)
        self._notice_lock = asyncio.Lock()  # one «обновите ключ» broadcast at a time
        self.asks.on("plan", self._plan)
        self.asks.on("apply", self._apply)
        self.asks.on("verify", self._verify)
        if wizard is not None:
            wizard.register_after_finish(MODE, self.after_finish)

    # ── the state ─────────────────────────────────────────────────────────────

    async def grace(self) -> dict[str, Any] | None:
        data = load_json(await self.store.get_meta(META_GRACE))
        return data if data is not None and data.get("old_sid") else None

    async def overview(self, actor_user_id: int) -> RealityOverview:
        await self.users.require_superadmin(actor_user_id)
        keys = await self.failover.standalone_keys(["xray"], with_relays=True)
        notice = load_json(await self.store.get_meta(META_NOTICE))
        pending = await self.notice_keys(notice) if notice else []
        return RealityOverview(
            installed=self.settings.xray_config_path.exists(),
            public_key=self.settings.xray_reality_public_key,
            short_id=self.settings.xray_short_id,
            managed=self.settings.xray_manage_short_ids,
            grace=await self.grace(),
            standalone_keys=len(keys),
            standalone_owners=len({o for o, _k, _t in keys}),
            notice_keys=len(pending),
            notice_owners=len({o for o, _k, _t in pending}),
        )

    # ── starting a run ────────────────────────────────────────────────────────

    async def start(self, actor_user_id: int, *, key: bool, sid: bool, grace: bool = True,
                    chat_id: int | None = None, message_id: int | None = None) -> WizardRun:
        await self.users.require_superadmin(actor_user_id)
        if self.wizard is None:
            raise ServiceError("мастер не подключён", key="wizard_unavailable")
        if not key and not sid:
            raise RealityError("нечего менять", key="rea_err_nothing")
        if sid and await self.grace() is not None:
            raise RealityError("grace не завершён", key="rea_err_grace_open")
        return await self.wizard.start(actor_user_id, MODE, {"stage": "rotate", "key": key, "sid": sid, "grace": grace},
                                       chat_id=chat_id, message_id=message_id)

    async def finish(self, actor_user_id: int, *, chat_id: int | None = None, message_id: int | None = None) -> WizardRun:
        await self.users.require_superadmin(actor_user_id)
        if self.wizard is None:
            raise ServiceError("мастер не подключён", key="wizard_unavailable")
        grace = await self.grace()
        if grace is None:
            raise RealityError("нет grace", key="rea_err_no_grace")
        return await self.wizard.start(actor_user_id, MODE, {"stage": "finish", "old_sid": grace["old_sid"]},
                                       chat_id=chat_id, message_id=message_id)

    # ── the bot's part of a run (answers to the helper's asks) ────────────────

    async def _live_xray_keys(self) -> list[VpnKey]:
        out: list[VpnKey] = []
        after: int | None = None
        while True:
            page = await self.vpn_keys.list_by_type_statuses(VpnKeyType.XRAY, set(LIVE_STATUSES), limit=500, after_id=after)
            out += page
            if len(page) < 500:
                return out
            after = page[-1].id

    async def _plan(self, run: WizardRun, ask: Ask) -> dict[str, Any]:
        f = ask.fields
        stage, old_sid = str(f.get("stage") or ""), str(f.get("old_sid") or "")
        keys = await self._live_xray_keys()
        stored = [k for k in keys if on_shared(k, old_sid)]
        standalone = await self.failover.standalone_keys(["xray"], with_relays=True)
        owners = len({o for o, _k, _t in standalone})
        lines: list[str] = []
        blocking: list[str] = []
        if stage == "finish":
            if stored:
                blocking.append(f"{len(stored)} key(s) still store the shortId {old_sid} — their links would break")
            lines.append(f"keys storing the shortId {old_sid}: {len(stored)}")
        else:
            if f.get("sid") and await self.grace() is not None:
                blocking.append("a shortId grace is open — «Завершить переходный период» first")
            if f.get("sid"):
                lines.append(f"keys storing the shared shortId {old_sid}: {len(stored)} — they get {f.get('new_sid')} "
                             "(their links and subscriptions render it from there)")
                managed = sum(1 for k in keys if k.payload.get("short_id_managed") is True)
                if managed:
                    lines.append(f"keys with their own (managed) shortId: {managed} — not touched")
            lines.append(f"links imported by hand: {len(standalone)} standalone xray key(s) of {owners} user(s)")
        return {"ok": True, "lines": lines, "blocking": blocking, "warnings": [], "keys": len(stored),
                "standalone": len(standalone), "owners": owners}

    async def _apply(self, run: WizardRun, ask: Ask) -> dict[str, Any]:
        old_sid, new_sid = str(ask.fields.get("old_sid") or ""), str(ask.fields.get("new_sid") or "")
        if not old_sid or not new_sid or old_sid == new_sid:
            return {"ok": False, "text": "no shortId to move"}
        moved = await self.move_short_id(run.id, old_sid, new_sid)
        await self._audit(run.started_by, "reality_keys_moved", run.id, {"keys": moved, "old_sid": old_sid, "new_sid": new_sid})
        return {"ok": True, "text": f"{moved} key(s) moved to the shortId {new_sid}",
                "items": [item("green", "keys", f"{moved} key(s) store the shortId {new_sid}")]}

    async def move_short_id(self, run_id: int, old_sid: str, new_sid: str) -> int:
        """Every live xray key storing the shared *old_sid* gets *new_sid* — each journaled first
        (``reality_journal``, undone by :meth:`after_finish` when the run fails). Also the
        REALITY part of «🚨 Компрометация» (services/compromise.py)."""
        journal = load_json(await self.store.get_meta(META_JOURNAL))
        if journal is None or journal.get("run") != run_id:
            journal = {"run": run_id, "old_sid": old_sid, "new_sid": new_sid, "keys": []}
        # Written even when no key stores the old shortId: the run's shortIds are on record.
        await self.store.set_meta(META_JOURNAL, json.dumps(journal))
        moved = 0
        for listed in await self._live_xray_keys():
            if not on_shared(listed, old_sid):
                continue
            # The row as it is NOW: the list was read before the awaits above, and the payload
            # is written whole — a change made meanwhile (a fingerprint) must not be undone.
            key = await self.vpn_keys.get_by_id(listed.id)
            if key is None or not on_shared(key, old_sid):
                continue
            journal["keys"].append(key.id)
            await self.store.set_meta(META_JOURNAL, json.dumps(journal))
            await self._set_short_id(key, new_sid)
            moved += 1
        return moved

    async def _set_short_id(self, key: VpnKey, sid: str) -> None:
        payload = dict(key.payload)
        public = dict(key.public_payload)
        payload["short_id"] = sid
        if "short_id" in public:
            public["short_id"] = sid
        await self.vpn_keys.update_payload(key.id, payload, public, self.clock.now())

    async def _verify(self, run: WizardRun, ask: Ask) -> dict[str, Any]:
        old_sid, new_sid = str(ask.fields.get("old_sid") or ""), str(ask.fields.get("new_sid") or "")
        if not ask.fields.get("sid") and ask.fields.get("stage") != "finish":
            return {"ok": True, "text": "nothing of the bot's to check (the key alone: links take pbk from .env)"}
        left = [k.id for k in await self._live_xray_keys() if on_shared(k, old_sid)]
        if left:
            return {"ok": False, "text": f"{len(left)} key(s) still store the shortId {old_sid}",
                    "items": [item("red", "keys", f"keys {', '.join(f'#{k}' for k in left[:10])} store {old_sid}")]}
        return {"ok": True, "text": "no key stores the old shortId" + (f"; they store {new_sid}" if new_sid else ""),
                "items": [item("green", "keys", f"no key stores the shortId {old_sid}")]}

    # ── the end of a run ──────────────────────────────────────────────────────

    async def after_finish(self, run: WizardRun) -> str | None:
        journal = load_json(await self.store.get_meta(META_JOURNAL))
        mine = journal is not None and journal.get("run") == run.id
        p = run.params
        if run.state != "succeeded":
            if not mine or journal is None:
                return None
            back = await self._undo(journal)
            await self.store.set_meta(META_JOURNAL, "")
            await self._audit(None, "reality_keys_restored", run.id, {"keys": back})
            return f"↩️ {back} key(s) store the shortId {journal.get('old_sid')} again"
        if mine:
            await self.store.set_meta(META_JOURNAL, "")
        if p.get("stage") == "finish":
            await self.store.set_meta(META_GRACE, "")
            await self._audit(None, "reality_grace_finished", run.id, {"old_sid": p.get("old_sid")})
            return None
        notes: list[str] = []
        if p.get("sid") == "1" and p.get("grace") == "1" and journal is not None and mine:
            await self.store.set_meta(META_GRACE, json.dumps({
                "old_sid": journal.get("old_sid"), "new_sid": journal.get("new_sid"), "since": self.clock.now(), "run": run.id}))
        spec = {"reason": "reality", "types": ["xray"], "with_relays": True, "issued_before": self.clock.now(),
                "key": p.get("key") == "1", "run": run.id}
        await self.store.set_meta(META_NOTICE, json.dumps(spec))
        keys = await self.notice_keys(spec)
        if keys:
            notes.append(f"📣 «Разослать» tells {len({o for o, _k, _t in keys})} user(s) about {len(keys)} key(s) imported by hand")
        await self._audit(None, "reality_rotated", run.id, {"key": p.get("key"), "sid": p.get("sid"), "grace": p.get("grace")})
        return "\n".join(notes) or None

    async def clear_journal(self, run_id: int) -> None:
        """«🚨 Компрометация» keeps the keys it moved (an undo would bring the leaked shortId back)."""
        journal = load_json(await self.store.get_meta(META_JOURNAL))
        if journal is not None and journal.get("run") == run_id:
            await self.store.set_meta(META_JOURNAL, "")

    async def _undo(self, journal: dict[str, Any]) -> int:
        old_sid, new_sid = str(journal.get("old_sid") or ""), str(journal.get("new_sid") or "")
        back = 0
        for key_id in journal.get("keys") or []:
            key = await self.vpn_keys.get_by_id(int(key_id))
            if key is not None and stored_short_id(key) == new_sid:
                await self._set_short_id(key, old_sid)
                back += 1
        return back

    # ── «обновите ключ» ───────────────────────────────────────────────────────

    async def notice_keys(self, spec: dict[str, Any] | None) -> list[tuple[int, int, str]]:
        if not spec:
            return []
        return await self.failover.standalone_keys(["xray"], issued_before=spec.get("issued_before") or None,
                                                   with_relays=True)

    async def pending_notice(self, actor_user_id: int) -> dict[str, Any] | None:
        await self.users.require_superadmin(actor_user_id)
        return load_json(await self.store.get_meta(META_NOTICE))

    async def send_notice(self, actor_user_id: int, *, on_stage: OnStage = nobody) -> NoticeResult:
        """«Обновите ключ» to every owner of a standalone xray key that existed when the rotation
        ended — services/ip_change.py sends it (one message per owner, a button per key)."""
        if self.ip_change is None:
            raise ServiceError("смена IP не подключена", key="ipc_unavailable")
        if self._notice_lock.locked():
            raise RealityError("рассылка уже идёт", key="ipc_notice_busy")
        async with self._notice_lock:
            # Read and cleared under the lock: a second tap finds nothing to send.
            spec = await self.pending_notice(actor_user_id)
            if spec is None:
                raise RealityError("нечего рассылать", key="rea_err_no_notice")
            await self.store.set_meta(META_NOTICE, "")
            try:
                result = await self.ip_change.send_notice(actor_user_id, spec, on_stage=on_stage)
            except Exception:
                # Refused before the first message (another broadcast, the keys unreadable):
                # the notice stays pending.
                await self.store.set_meta(META_NOTICE, json.dumps(spec))
                raise
        await self._audit(actor_user_id, "reality_notice_sent", None, {"owners": result.owners, "keys": result.keys,
                                                                       "sent": result.sent, "failed": result.failed})
        return result

    async def _audit(self, actor: int | None, action: str, run_id: int | None, details: dict[str, object]) -> None:
        await self.audit.write_best_effort(
            actor_user_id=actor, action=action, entity_type=AuditEntityType.WIZARD if run_id else AuditEntityType.SYSTEM,
            entity_id=run_id, details=details,
        )


__all__ = ["RealityError", "RealityOverview", "RealityRotationService", "WizardError", "on_shared", "stored_short_id"]
