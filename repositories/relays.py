"""Persistence for the ``relays`` table — every L4 relay — and its pairing codes.

ONE model: a relay is one ``relays`` row, and how it is managed (its agent) is a
property of that row — the agent columns, all set when the bot manages it over SSH
and all NULL for a relay set up by hand (:class:`models.dto.RelayAgent`).
``relay_pairings`` holds the codes issued to add a relay or to connect an agent to
an existing one (temporary rows).

Reads are shared by both processes that need relays: the bot (through
:class:`services.relays.RelayService`, which caches a snapshot) and the
subscription endpoint, which reads the table on every request through its
read-only connection. Writes happen only in the bot, only through the relay
service.

``vpn_keys.relay`` is deliberately not a foreign key to ``relays.name`` (see
db/schema.sql), so the questions "how many keys use this relay" and "is this name
still referenced" are answered here, with plain queries over ``vpn_keys``.
"""

from __future__ import annotations

import ipaddress
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from aiosqlite import Row

from config.validators import format_ipv4_networks, parse_ipv4_networks
from db.database import Database
from models.dto import (
    AGENT_UNINSTALLED_KEY,
    RELAY_LOCATIONS,
    SINGLES_ALL,
    SUBS_OFF,
    SUBS_ON,
    Relay,
    RelayAgent,
    RelayName,
    RelayPairing,
    ServerPolicy,
)
from models.enums import VpnKeyStatus, VpnKeyType
from models.failover_settings import FailoverSettings, FailoverView
from repositories.suspension import IN_USE, ISSUED
from repositories.vpn_keys import BUNDLE_OWNED

_COLUMNS = (
    "id, name, label, host, source_ips, enabled, note, "
    "created_at, updated_at, created_by, updated_by, "
    "ssh_host, ssh_port, host_key, target_host, tcp_ports, udp_ports, "
    "agent_version, agent_paired_at, agent_status_json, agent_status_at, via_hub, location, "
    "subs, singles, protocols_off, closed, closed_at, notified_at, "
    "(SELECT group_concat(template_id) FROM server_hidden_templates h WHERE h.server_id = relays.id) AS hidden"
)
# Every relay with its policy (server_policies, docs/servers.md).
_FROM = "relays LEFT JOIN server_policies ON server_policies.server_id = relays.id"
# server_policies.server_id of the main server.
MAIN_SERVER_ID = 0
# The agent columns, written all together and cleared all together.
AGENT_COLUMNS: tuple[str, ...] = (
    "ssh_host", "ssh_port", "host_key", "target_host", "tcp_ports", "udp_ports",
    "agent_version", "agent_paired_at", "agent_status_json", "agent_status_at",
)
_PAIRING_COLUMNS = (
    "id, name, token, target_host, tcp_ports, udp_ports, state, expires_at, created_by, created_at, "
    "relay_id, completed_at, kind, relay_host"
)
PAIRING_STATES = frozenset({"pending", "completed", "cancelled", "expired"})
# What patch_agent_status may replace on its own (a fixed set: the key is a JSON path).
PATCHABLE_STATUS_KEYS = frozenset({"reboot", "failover", "optional_tcp", "tcp", "udp", "packages", "main_watch"})
PAIRING_KINDS = frozenset({"new", "attach"})

# Columns an update may change. ``name`` is absent on purpose: it is the value
# keys carry in vpn_keys.relay and must never change once the row exists.
UPDATABLE_COLUMNS: frozenset[str] = frozenset({"label", "host", "source_ips", "enabled", "note"})
# schema_meta key of the direct links' host (repositories.failover.META_DIRECT_HOST
# is the same string; the fallback service writes it).
DIRECT_HOST_META_KEY = "failover_direct_host"
# schema_meta keys of the failover, read together with the table (:meth:`RelayRepository.failover`);
# repositories.failover has them too, only the failover's services write them. "on": the DNS
# names point at a spare relay; its id; the settings (models/failover_settings.py).
FALLBACK_MODE_META_KEY = "failover_mode"
ACTING_SPARE_META_KEY = "failover_spare"
RELAY_FAILOVER_META_KEY = "relay_failover"
# schema_meta key of the operators' SSH keys the bot pushes to a new relay (a JSON list
# of key lines; services/relay_operator_keys.py OPERATOR_KEYS_META_KEY is the same string).
OPERATOR_KEYS_META_KEY = "relay_operator_ssh_keys"
# schema_meta key of the scheduled reboots' slots the bot itself gave ({relay id: minutes}, JSON):
# any other slot in a relay's .env is the admin's (services/relay_reboot.py plan_slots).
REBOOT_SLOTS_META_KEY = "relay_reboot_slots"
# What is read of it at most (8 keys of an ssh-rsa 16384 and a comment fit many times).
OPERATOR_KEYS_META_MAX = 256 * 1024

_DELETED = VpnKeyStatus.DELETED.value
_ACTIVE = VpnKeyStatus.ACTIVE.value
_SUSPENDED = VpnKeyStatus.SUSPENDED.value


def _ports(value: str) -> tuple[int, ...]:
    return tuple(sorted(int(p) for p in value.split(",") if p.strip()))


def format_ports(ports: Sequence[int]) -> str:
    return ",".join(str(p) for p in sorted(ports))


def _status(value: object) -> dict[str, object] | None:
    if value is None:
        return None
    try:
        data = json.loads(str(value))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def status_json(status: Mapping[str, object] | None) -> str | None:
    return None if status is None else json.dumps(dict(status), sort_keys=True)


def _row_to_agent(row: Row) -> RelayAgent | None:
    """The relay's agent, or None when it has none (``ssh_host IS NULL``)."""
    if row["ssh_host"] is None:
        return None
    return RelayAgent(
        ssh_host=str(row["ssh_host"]),
        ssh_port=int(row["ssh_port"]),
        host_key=str(row["host_key"]),
        target_host=str(row["target_host"]),
        tcp_ports=_ports(str(row["tcp_ports"] or "")),
        udp_ports=_ports(str(row["udp_ports"] or "")),
        agent_version=str(row["agent_version"] or ""),
        paired_at=str(row["agent_paired_at"] or ""),
        last_status=_status(row["agent_status_json"]),
        last_status_at=None if row["agent_status_at"] is None else str(row["agent_status_at"]),
    )


def _row_to_policy(row: Row) -> ServerPolicy:
    """A server's policy. A relay without a row (never written by the bot) hands out
    nothing through subscriptions, as a new one."""
    return ServerPolicy(
        subs=str(row["subs"] or SUBS_OFF),
        hidden=frozenset(int(item) for item in str(row["hidden"] or "").split(",") if item),
        singles=str(row["singles"] or SINGLES_ALL),
        protocols_off=frozenset(item for item in str(row["protocols_off"] or "").split(",") if item),
        closed=str(row["closed"] or ""),
        closed_at=None if row["closed_at"] is None else str(row["closed_at"]),
        notified_at=None if row["notified_at"] is None else str(row["notified_at"]),
    )


def _row_to_relay(row: Row) -> Relay:
    """Map a row to a :class:`Relay`, with its agent when it has one.

    ``source_ips`` is re-parsed with the same strict parser the admin panel uses; a
    row someone edited by hand into garbage raises ``ValueError`` here rather than
    silently excluding fewer addresses than the operator believes.
    """
    return Relay(
        id=int(row["id"]),
        name=str(row["name"]),
        label=str(row["label"]),
        host=str(row["host"]),
        source_ips=parse_ipv4_networks("relays.source_ips", str(row["source_ips"])),
        enabled=bool(row["enabled"]),
        note=None if row["note"] is None else str(row["note"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        created_by=None if row["created_by"] is None else int(row["created_by"]),
        updated_by=None if row["updated_by"] is None else int(row["updated_by"]),
        agent=_row_to_agent(row),
        policy=_row_to_policy(row),
        via_hub=bool(row["via_hub"]),
        location=None if row["location"] is None else str(row["location"]),
    )


def _row_to_name(row: Row) -> RelayName:
    return RelayName(
        id=int(row["id"]),
        name=str(row["name"]),
        kind=str(row["kind"]),
        home_relay_id=None if row["home_relay_id"] is None else int(row["home_relay_id"]),
        relay_id=None if row["relay_id"] is None else int(row["relay_id"]),
        ipv4=None if row["ipv4"] is None else str(row["ipv4"]),
        applied_at=None if row["applied_at"] is None else str(row["applied_at"]),
        last_error=None if row["last_error"] is None else str(row["last_error"]),
    )


def _row_to_pairing(row: Row) -> RelayPairing:
    return RelayPairing(
        id=int(row["id"]),
        name=str(row["name"]),
        token=str(row["token"]),
        target_host=str(row["target_host"]),
        tcp_ports=_ports(str(row["tcp_ports"])),
        udp_ports=_ports(str(row["udp_ports"])),
        state=str(row["state"]),
        expires_at=int(row["expires_at"]),
        created_by=None if row["created_by"] is None else int(row["created_by"]),
        created_at=str(row["created_at"]),
        relay_id=None if row["relay_id"] is None else int(row["relay_id"]),
        completed_at=None if row["completed_at"] is None else str(row["completed_at"]),
        kind=str(row["kind"]),
        relay_host=None if row["relay_host"] is None else str(row["relay_host"]),
    )


def _agent_values(agent: RelayAgent) -> tuple[object, ...]:
    """The agent columns' values, in :data:`AGENT_COLUMNS` order."""
    return (
        agent.ssh_host,
        agent.ssh_port,
        agent.host_key,
        agent.target_host,
        format_ports(agent.tcp_ports),
        format_ports(agent.udp_ports),
        agent.agent_version,
        agent.paired_at,
        status_json(agent.last_status),
        agent.last_status_at,
    )


def _column_value(column: str, value: object) -> object:
    """Convert one updatable field to what the column stores."""
    if column == "enabled":
        return 1 if value else 0
    if column == "source_ips":
        assert isinstance(value, tuple)
        return format_ipv4_networks(value)
    return value


@dataclass(frozen=True, slots=True)
class RelayUsage:
    """How the keys of one relay are spread, for the panel and the delete flow.

    Every count excludes rows with status ``deleted``: those are history, they
    never render a link again and they do not stop a relay from being deleted.
    """

    # Keys through this relay in any status except 'deleted'.
    keys: int
    # Of those, the children of all-in-one bundles…
    bundle_keys: int
    # …spread over this many distinct bundles.
    bundles: int
    # ACTIVE keys through this relay.
    active_keys: int
    # Suspended ones: they return through this relay (docs/access-limits.md).
    suspended_keys: int
    # Keys through this relay that are NOT bundle children, active or paused — the ones a user
    # imported as a single link and must re-import after the relay's host changes.
    imported_keys: int


@dataclass(frozen=True, slots=True)
class RelayKeyRef:
    """A key to remove when a relay is deleted together with its keys."""

    id: int
    key_type: VpnKeyType
    bundle_id: int | None


@dataclass(frozen=True, slots=True)
class ServerUsage:
    """The keys issued on one server, active or suspended: those of subscriptions, how many
    subscriptions they are spread over, and the single ones."""

    bundle_keys: int = 0
    bundles: int = 0
    singles: int = 0


@dataclass(frozen=True, slots=True)
class SingleKeyRef:
    """A single key of a server, to revoke or to name to its owner."""

    id: int
    key_type: VpnKeyType
    owner_user_id: int
    # Closed because its term has ended: its owner has no access through it any more.
    expired: bool = False


class RelayRepository:
    """CRUD over ``relays`` (agent columns included), ``relay_pairings`` and the
    ``vpn_keys`` queries the relay panel needs."""

    def __init__(self, db: Database) -> None:
        self.db = db

    # ── reads ─────────────────────────────────────────────────────────────────

    async def list_all(self) -> list[Relay]:
        """Every relay, enabled or not, in ``id`` order (the order subscriptions use)."""
        rows = await self.db.conn.execute_fetchall(f"SELECT {_COLUMNS} FROM {_FROM} ORDER BY id")
        return [_row_to_relay(row) for row in rows]

    async def list_enabled(self) -> list[Relay]:
        """The relays switched on, in ``id`` order."""
        rows = await self.db.conn.execute_fetchall(
            f"SELECT {_COLUMNS} FROM {_FROM} WHERE enabled = 1 ORDER BY id"
        )
        return [_row_to_relay(row) for row in rows]

    async def get_by_id(self, relay_id: int) -> Relay | None:
        row = await self.db.conn.execute_fetchone(f"SELECT {_COLUMNS} FROM {_FROM} WHERE id = ?", (relay_id,))
        return None if row is None else _row_to_relay(row)

    async def get_by_name(self, name: str) -> Relay | None:
        row = await self.db.conn.execute_fetchone(f"SELECT {_COLUMNS} FROM {_FROM} WHERE name = ?", (name,))
        return None if row is None else _row_to_relay(row)

    async def get_by_label(self, label: str) -> Relay | None:
        row = await self.db.conn.execute_fetchone(f"SELECT {_COLUMNS} FROM {_FROM} WHERE label = ?", (label,))
        return None if row is None else _row_to_relay(row)

    async def count(self) -> int:
        row = await self.db.conn.execute_fetchone("SELECT COUNT(*) AS n FROM relays")
        return int(row["n"]) if row is not None else 0

    # ── what is handed out through a server (server_policies, docs/servers.md) ──

    async def main_policy(self) -> ServerPolicy:
        """The main server's policy. Read by both processes: the bot's catalog and, per
        request, the subscription endpoint through its read-only connection."""
        row = await self.db.conn.execute_fetchone(
            "SELECT subs, singles, protocols_off, closed, closed_at, notified_at, "
            "(SELECT group_concat(template_id) FROM server_hidden_templates h WHERE h.server_id = p.server_id) AS hidden "
            "FROM server_policies p WHERE server_id = ?", (MAIN_SERVER_ID,),
        )
        return ServerPolicy() if row is None else _row_to_policy(row)

    async def set_policy(self, server_id: int, policy: ServerPolicy) -> None:
        """Write the whole policy of a server (:data:`MAIN_SERVER_ID` or a relay's id)."""
        async with self.db.transaction():
            await self.db.conn.execute(
                """
                INSERT INTO server_policies (server_id, subs, singles, protocols_off, closed, closed_at, notified_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(server_id) DO UPDATE SET subs = excluded.subs, singles = excluded.singles,
                  protocols_off = excluded.protocols_off, closed = excluded.closed, closed_at = excluded.closed_at,
                  notified_at = excluded.notified_at
                """,
                (server_id, policy.subs, policy.singles, ",".join(sorted(policy.protocols_off)), policy.closed,
                 policy.closed_at, policy.notified_at),
            )
            await self.db.conn.execute("DELETE FROM server_hidden_templates WHERE server_id = ?", (server_id,))
            await self.db.conn.executemany(
                "INSERT INTO server_hidden_templates (server_id, template_id) VALUES (?, ?)",
                [(server_id, template_id) for template_id in sorted(policy.hidden)],
            )

    async def copy_hidden(self, source_template_id: int, template_id: int) -> None:
        """A copy of a template is hidden on the servers the template is hidden on."""
        await self.db.conn.execute(
            "INSERT OR IGNORE INTO server_hidden_templates (server_id, template_id) "
            "SELECT server_id, ? FROM server_hidden_templates WHERE template_id = ?", (template_id, source_template_id),
        )
        await self.db.commit()

    async def direct_host(self) -> str | None:
        """The DNS name direct links point at (fallback mode's setting), None: .env.

        Read here, next to the table, because it rides in the same
        :class:`services.relay.RelaySnapshot` every link builder reads.
        """
        value = ((await self.db.get_meta(DIRECT_HOST_META_KEY)) or "").strip()
        return value or None

    async def fallback_mode_on(self) -> bool:
        """The DNS names point at a spare relay (the relays in Russia are managed through an
        external one then)."""
        return await self.db.get_meta(FALLBACK_MODE_META_KEY) == "on"

    async def failover(self) -> FailoverView:
        """The failover's settings and where the DNS names were sent last."""
        acting = await self.db.get_meta(ACTING_SPARE_META_KEY) or ""
        rows = await self.db.conn.execute_fetchall(
            "SELECT DISTINCT applied_ipv4 FROM failover_names WHERE applied = 'failover' AND applied_ipv4 IS NOT NULL")
        return FailoverView(
            settings=FailoverSettings.parse(await self.db.get_meta(RELAY_FAILOVER_META_KEY)),
            mode_on=await self.fallback_mode_on(), acting=int(acting) if acting.isdigit() else None,
            held=frozenset(str(row["applied_ipv4"]) for row in rows),
        )

    # ── the operators' SSH keys (schema_meta) ─────────────────────────────────

    async def operator_ssh_keys(self) -> list[str]:
        """The key lines «🔑 Добавить мой SSH-ключ» kept (oldest first); [] when none
        or unreadable — the service parses each again before it uses one."""
        raw = (await self.db.get_meta(OPERATOR_KEYS_META_KEY)) or ""
        if not raw or len(raw) > OPERATOR_KEYS_META_MAX:
            return []
        try:
            value = json.loads(raw)
        except ValueError:
            return []
        return [line for line in value if isinstance(line, str)] if isinstance(value, list) else []

    async def set_operator_ssh_keys(self, lines: Sequence[str]) -> None:
        await self.db.set_meta(OPERATOR_KEYS_META_KEY, json.dumps(list(lines)))

    # ── the reboot slots the bot gave (schema_meta) ───────────────────────────

    async def own_reboot_slots(self) -> dict[int, int]:
        """{relay id: minutes} of the slots the bot itself gave; {} when none or unreadable (every
        slot then counts as the admin's, and is left alone)."""
        try:
            value = json.loads(await self.db.get_meta(REBOOT_SLOTS_META_KEY) or "{}")
        except ValueError:
            return {}
        if not isinstance(value, dict):
            return {}
        return {int(key): minutes for key, minutes in value.items() if key.isascii() and key.isdigit() and type(minutes) is int}

    async def set_own_reboot_slot(self, relay_id: int, minutes: int | None) -> None:
        """The slot the bot gave that relay; None: it has one of the admin's now. The relays that
        are gone are forgotten with it."""
        slots = await self.own_reboot_slots()
        known = {relay.id for relay in await self.list_all()}
        after = {i: m for i, m in {**slots, relay_id: minutes}.items() if m is not None and i in known}
        if after != slots:
            await self.db.set_meta(REBOOT_SLOTS_META_KEY, json.dumps({str(i): m for i, m in sorted(after.items())}))

    # ── writes ────────────────────────────────────────────────────────────────

    async def create(
        self,
        *,
        name: str,
        label: str,
        host: str,
        source_ips: tuple[ipaddress.IPv4Network, ...],
        now: str,
        enabled: bool = True,
        in_subscriptions: bool = False,
        note: str | None = None,
        created_by: int | None = None,
        agent: RelayAgent | None = None,
    ) -> Relay:
        """Insert a relay — with its agent in the same row when given. Values are
        validated by the caller (the relay service); the UNIQUE constraints on
        ``name``/``label`` are the backstop for a race.

        Its policy starts out of subscriptions unless *in_subscriptions*: a relay joins
        them on its page of «🖥 Серверы»."""
        agent_values = _agent_values(agent) if agent is not None else (None,) * len(AGENT_COLUMNS)
        async with self.db.transaction():
            cursor = await self.db.conn.execute(
                f"""
                INSERT INTO relays
                  (name, label, host, source_ips, enabled, note,
                   created_at, updated_at, created_by, updated_by, {", ".join(AGENT_COLUMNS)})
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, {", ".join("?" for _ in AGENT_COLUMNS)})
                """,
                (
                    name,
                    label,
                    host,
                    format_ipv4_networks(source_ips),
                    1 if enabled else 0,
                    note,
                    now,
                    now,
                    created_by,
                    created_by,
                    *agent_values,
                ),
            )
            assert cursor.lastrowid is not None
            await self.set_policy(int(cursor.lastrowid), ServerPolicy(subs=SUBS_ON if in_subscriptions else SUBS_OFF))
        relay = await self.get_by_id(int(cursor.lastrowid))
        if relay is None:
            raise RuntimeError("Relay insert failed")
        return relay

    async def update(
        self, relay_id: int, changes: Mapping[str, object], *, now: str, updated_by: int | None
    ) -> Relay | None:
        """Apply *changes* (a subset of :data:`UPDATABLE_COLUMNS`) to one relay.

        Returns the updated row, or None when the relay no longer exists.
        """
        unknown = set(changes) - UPDATABLE_COLUMNS
        if unknown:
            raise ValueError(f"relays: columns cannot be updated: {sorted(unknown)}")
        if changes:
            columns = sorted(changes)
            assignments = ", ".join(f"{column} = ?" for column in columns)
            await self.db.conn.execute(
                f"UPDATE relays SET {assignments}, updated_at = ?, updated_by = ? WHERE id = ?",
                (*(_column_value(column, changes[column]) for column in columns), now, updated_by, relay_id),
            )
            await self.db.commit()
        return await self.get_by_id(relay_id)

    async def set_via_hub(self, relay_id: int, via_hub: bool, *, now: str, updated_by: int | None) -> bool:
        """«Через hub» on / off; False when the relay is gone. Kept out of
        :data:`UPDATABLE_COLUMNS`: the relay service syncs the jump lines with it."""
        cursor = await self.db.conn.execute(
            "UPDATE relays SET via_hub = ?, updated_at = ?, updated_by = ? WHERE id = ?",
            (1 if via_hub else 0, now, updated_by, relay_id),
        )
        await self.db.commit()
        return cursor.rowcount == 1

    async def set_location(self, relay_id: int, location: str, *, now: str, updated_by: int | None) -> bool:
        """'internal' / 'external' (docs/failover.md); False when the relay is gone. Kept
        out of :data:`UPDATABLE_COLUMNS`: the roles' service changes the failover with it."""
        if location not in RELAY_LOCATIONS:
            raise ValueError(f"relays: bad location {location!r}")
        cursor = await self.db.conn.execute(
            "UPDATE relays SET location = ?, updated_at = ?, updated_by = ? WHERE id = ?",
            (location, now, updated_by, relay_id),
        )
        await self.db.commit()
        return cursor.rowcount == 1

    # ── the DNS names of the internal relays (relay_names) ────────────────────

    async def list_names(self) -> list[RelayName]:
        rows = await self.db.conn.execute_fetchall("SELECT * FROM relay_names ORDER BY id")
        return [_row_to_name(row) for row in rows]

    async def put_name(
        self, name: str, *, kind: str, home_relay_id: int | None, relay_id: int | None, ipv4: str | None,
        now: str, created_by: int | None = None,
    ) -> None:
        """What a successful write put in the record of *name* (its row made or changed;
        an existing row keeps who made it and when)."""
        await self.db.conn.execute(
            """
            INSERT INTO relay_names (name, kind, home_relay_id, relay_id, ipv4, applied_at, created_at, created_by)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET kind = excluded.kind, home_relay_id = excluded.home_relay_id,
              relay_id = excluded.relay_id, ipv4 = excluded.ipv4, applied_at = excluded.applied_at, last_error = NULL
            """,
            (name, kind, home_relay_id, relay_id, ipv4, now, now, created_by),
        )
        await self.db.commit()

    async def name_error(self, name: str, error: str) -> None:
        await self.db.conn.execute("UPDATE relay_names SET last_error = ? WHERE name = ?", (error[:300], name))
        await self.db.commit()

    async def drop_name(self, name: str) -> bool:
        cursor = await self.db.conn.execute("DELETE FROM relay_names WHERE name = ?", (name,))
        await self.db.commit()
        return cursor.rowcount == 1

    async def delete_if_unused(self, relay_id: int, *, now: str = "") -> bool:
        """Delete the relay only if no key outside status 'deleted' still names it.

        One DELETE statement, so the check and the delete cannot straddle a key
        being issued through the relay at that very moment. In the same
        transaction, BEFORE it (the foreign key nulls ``relay_pairings.relay_id``
        on delete), every pending 'attach' code of the relay is cancelled — a code
        for a relay that is gone must not linger. False (and nothing changed) when
        keys remain or the relay is already gone.
        """

        class _Kept(Exception):
            pass

        try:
            async with self.db.transaction():
                await self.db.conn.execute(
                    """
                    UPDATE relay_pairings SET state = 'cancelled', token = '', completed_at = ?
                    WHERE state = 'pending' AND kind = 'attach' AND relay_id = ?
                    """,
                    (now, relay_id),
                )
                cursor = await self.db.conn.execute(
                    """
                    DELETE FROM relays
                    WHERE id = ?
                      AND NOT EXISTS (
                        SELECT 1 FROM vpn_keys WHERE vpn_keys.relay = relays.name AND vpn_keys.status != ?
                      )
                    """,
                    (relay_id, _DELETED),
                )
                if cursor.rowcount != 1:
                    raise _Kept
                for table in ("server_policies", "server_hidden_templates"):
                    await self.db.conn.execute(f"DELETE FROM {table} WHERE server_id = ?", (relay_id,))
        except _Kept:
            return False
        return True

    # ── the agent (columns of the relay's own row) ────────────────────────────

    async def set_agent(self, relay_id: int, agent: RelayAgent, *, now: str, updated_by: int | None) -> bool:
        """Write every agent column of a relay that has NO agent yet. False when the
        relay is gone or already has one (nothing is changed then)."""
        assignments = ", ".join(f"{column} = ?" for column in AGENT_COLUMNS)
        cursor = await self.db.conn.execute(
            f"UPDATE relays SET {assignments}, updated_at = ?, updated_by = ? WHERE id = ? AND ssh_host IS NULL",
            (*_agent_values(agent), now, updated_by, relay_id),
        )
        await self.db.commit()
        return cursor.rowcount == 1

    async def clear_agent(self, relay_id: int, *, now: str, updated_by: int | None) -> bool:
        """Clear every agent column; the relay itself (name, host, keys…) stays. False
        when the relay is gone or has no agent."""
        assignments = ", ".join(f"{column} = NULL" for column in AGENT_COLUMNS)
        cursor = await self.db.conn.execute(
            f"UPDATE relays SET {assignments}, updated_at = ?, updated_by = ? WHERE id = ? AND ssh_host IS NOT NULL",
            (now, updated_by, relay_id),
        )
        await self.db.commit()
        return cursor.rowcount == 1

    async def record_agent_status(
        self, relay_id: int, status: Mapping[str, object], *, now: str, agent_version: str
    ) -> bool:
        """The last ``status`` answer of a relay's agent. False (nothing written) when
        the relay has no agent, or when ``uninstall`` already ran there and *status*
        does not carry that mark itself: a late answer of a status request that
        started before the uninstall must not erase it."""
        cursor = await self.db.conn.execute(
            "UPDATE relays SET agent_status_json = ?, agent_status_at = ?, agent_version = ? "
            "WHERE id = ? AND ssh_host IS NOT NULL AND (? OR agent_status_json IS NULL "
            "OR NOT json_valid(agent_status_json) OR json_extract(agent_status_json, ?) IS NULL)",
            (
                status_json(status), now, agent_version, relay_id,
                1 if status.get(AGENT_UNINSTALLED_KEY) else 0, f"$.{AGENT_UNINSTALLED_KEY}",
            ),
        )
        await self.db.commit()
        return cursor.rowcount == 1

    async def patch_agent_status(self, relay_id: int, key: str, value: object) -> bool:
        """One key of the last ``status`` answer replaced by what another agent call just
        returned for it (``reboot-offset-set``: ``reboot``), its time left as it is — the
        rest of the answer is no newer. False when the relay has no agent or no valid
        status, or ``uninstall`` already ran there."""
        if key not in PATCHABLE_STATUS_KEYS:
            raise ValueError(f"not a patchable status key: {key!r}")
        cursor = await self.db.conn.execute(
            "UPDATE relays SET agent_status_json = json_set(agent_status_json, ?, json(?)) "
            "WHERE id = ? AND ssh_host IS NOT NULL AND agent_status_json IS NOT NULL "
            "AND json_valid(agent_status_json) AND json_extract(agent_status_json, ?) IS NULL",
            (f"$.{key}", json.dumps(value, sort_keys=True), relay_id, f"$.{AGENT_UNINSTALLED_KEY}"),
        )
        await self.db.commit()
        return cursor.rowcount == 1

    async def update_agent_ssh_port(self, relay_id: int, port: int, *, now: str, updated_by: int | None) -> bool:
        """The port the agent answers on (the relay moved ssh there: phase 2 of the SSH
        port migration). False when the relay has no agent."""
        cursor = await self.db.conn.execute(
            "UPDATE relays SET ssh_port = ?, updated_at = ?, updated_by = ? WHERE id = ? AND ssh_host IS NOT NULL",
            (port, now, updated_by, relay_id),
        )
        await self.db.commit()
        return cursor.rowcount == 1

    async def update_agent_forward(
        self, relay_id: int, *, target_host: str, tcp_ports: Sequence[int], udp_ports: Sequence[int]
    ) -> None:
        await self.db.conn.execute(
            "UPDATE relays SET target_host = ?, tcp_ports = ?, udp_ports = ? WHERE id = ? AND ssh_host IS NOT NULL",
            (target_host, format_ports(tcp_ports), format_ports(udp_ports), relay_id),
        )
        await self.db.commit()

    # ── pairing codes (relay_pairings) ────────────────────────────────────────

    async def create_pairing(
        self,
        *,
        kind: str,
        name: str,
        token: str,
        target_host: str,
        tcp_ports: Sequence[int],
        udp_ports: Sequence[int],
        expires_at: int,
        created_by: int | None,
        now: str,
        relay_id: int | None = None,
        relay_host: str | None = None,
    ) -> RelayPairing:
        if kind not in PAIRING_KINDS:
            raise ValueError(f"relay_pairings: bad kind {kind!r}")
        if (kind == "attach") != (relay_id is not None):
            raise ValueError("relay_pairings: an 'attach' pairing names its relay, a 'new' one does not")
        cursor = await self.db.conn.execute(
            """
            INSERT INTO relay_pairings
              (name, token, target_host, tcp_ports, udp_ports, state, expires_at, created_by, created_at,
               relay_id, kind, relay_host)
            VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?)
            """,
            (
                name, token, target_host, format_ports(tcp_ports), format_ports(udp_ports), expires_at,
                created_by, now, relay_id, kind, relay_host,
            ),
        )
        await self.db.commit()
        assert cursor.lastrowid is not None
        pairing = await self.get_pairing(int(cursor.lastrowid))
        if pairing is None:
            raise RuntimeError("relay_pairings insert failed")
        return pairing

    async def get_pairing(self, pairing_id: int) -> RelayPairing | None:
        row = await self.db.conn.execute_fetchone(
            f"SELECT {_PAIRING_COLUMNS} FROM relay_pairings WHERE id = ?", (pairing_id,)
        )
        return None if row is None else _row_to_pairing(row)

    async def list_pending(self) -> list[RelayPairing]:
        rows = await self.db.conn.execute_fetchall(
            f"SELECT {_PAIRING_COLUMNS} FROM relay_pairings WHERE state = 'pending' ORDER BY id"
        )
        return [_row_to_pairing(row) for row in rows]

    async def pending_name_taken(self, name: str) -> bool:
        """A pending 'new' pairing already reserves this name."""
        row = await self.db.conn.execute_fetchone(
            "SELECT 1 FROM relay_pairings WHERE state = 'pending' AND kind = 'new' AND name = ? LIMIT 1", (name,)
        )
        return row is not None

    async def pending_attach(self, relay_id: int) -> RelayPairing | None:
        """The pending 'attach' pairing of this relay, if one was issued."""
        row = await self.db.conn.execute_fetchone(
            f"SELECT {_PAIRING_COLUMNS} FROM relay_pairings "
            "WHERE state = 'pending' AND kind = 'attach' AND relay_id = ? ORDER BY id LIMIT 1",
            (relay_id,),
        )
        return None if row is None else _row_to_pairing(row)

    async def finish_pairing(
        self, pairing_id: int, state: str, *, now: str, relay_id: int | None = None
    ) -> bool:
        """pending -> *state*, the token cleared. False when it was not pending any more."""
        if state not in PAIRING_STATES - {"pending"}:
            raise ValueError(f"relay_pairings: bad final state {state!r}")
        cursor = await self.db.conn.execute(
            """
            UPDATE relay_pairings
            SET state = ?, token = '', completed_at = ?, relay_id = COALESCE(?, relay_id)
            WHERE id = ? AND state = 'pending'
            """,
            (state, now, relay_id, pairing_id),
        )
        await self.db.commit()
        return cursor.rowcount == 1

    async def prune_final_pairings(self, *, before: str, limit: int = 500) -> int:
        """Delete up to *limit* pairings in a final state that ended before *before*.

        Retention (audit Z01-024): a completed, cancelled or expired pairing has
        its token cleared and no other row points at it; a pending one is never
        touched. One short transaction per call, the caller loops.
        """
        cursor = await self.db.conn.execute(
            """
            DELETE FROM relay_pairings WHERE id IN (
              SELECT id FROM relay_pairings
              WHERE state IN ('completed', 'cancelled', 'expired')
                AND COALESCE(completed_at, created_at) < ?
              ORDER BY id
              LIMIT ?
            )
            """,
            (before, max(0, min(limit, 500))),
        )
        await self.db.commit()
        return int(cursor.rowcount or 0)

    async def expire_pairings(self, *, before: int, now: str) -> int:
        """Every pending pairing whose window closed before *before*: expired, token cleared."""
        cursor = await self.db.conn.execute(
            """
            UPDATE relay_pairings SET state = 'expired', token = '', completed_at = ?
            WHERE state = 'pending' AND expires_at < ?
            """,
            (now, before),
        )
        await self.db.commit()
        return int(cursor.rowcount or 0)

    # ── a pairing completed: the relay (or its agent) and the code in ONE transaction

    async def complete_new(
        self,
        pairing_id: int,
        *,
        name: str,
        label: str,
        host: str,
        source_ips: tuple[ipaddress.IPv4Network, ...],
        note: str | None,
        agent: RelayAgent,
        created_by: int | None,
        now: str,
    ) -> Relay | None:
        """Create the relay with its agent AND close the code, atomically.

        None (and nothing written) when the code is no longer pending.
        """
        async with self.db.transaction():
            row = await self.db.conn.execute_fetchone(
                "SELECT 1 FROM relay_pairings WHERE id = ? AND state = 'pending'", (pairing_id,)
            )
            if row is None:
                return None
            relay = await self.create(
                name=name,
                label=label,
                host=host,
                source_ips=source_ips,
                now=now,
                # A paired relay starts OUT of subscriptions: its page of «🖥 Серверы»
                # switches it in and offers to add its keys to the issued ones.
                in_subscriptions=False,
                note=note,
                created_by=created_by,
                agent=agent,
            )
            if not await self.finish_pairing(pairing_id, "completed", now=now, relay_id=relay.id):
                raise RuntimeError("relay pairing closed inside its own transaction")
        return await self.get_by_id(relay.id)

    async def complete_attach(
        self,
        pairing_id: int,
        relay_id: int,
        *,
        agent: RelayAgent,
        source_ips: tuple[ipaddress.IPv4Network, ...] | None,
        updated_by: int | None,
        now: str,
    ) -> Relay | None:
        """Connect the agent to an existing relay AND close the code, atomically.

        Writes only the agent columns (and *source_ips* when given — the caller
        passes a superset of the current list); name, label, host and the keys are
        not touched. None — and nothing written — when the code is no longer
        pending, the relay is gone or it already has an agent.
        """
        async with self.db.transaction():
            row = await self.db.conn.execute_fetchone(
                "SELECT 1 FROM relay_pairings WHERE id = ? AND state = 'pending'", (pairing_id,)
            )
            if row is None or not await self.set_agent(relay_id, agent, now=now, updated_by=updated_by):
                return None
            if source_ips is not None:
                await self.update(relay_id, {"source_ips": source_ips}, now=now, updated_by=updated_by)
            if not await self.finish_pairing(pairing_id, "completed", now=now):
                raise RuntimeError("relay pairing closed inside its own transaction")
        return await self.get_by_id(relay_id)

    # ── keys through a relay ──────────────────────────────────────────────────

    async def name_used_by_keys(self, name: str) -> bool:
        """Whether any key row — in ANY status, 'deleted' included — names *name*.

        Such a name can never be given to a new relay: those keys (or their
        history) would silently start pointing at somebody else's host.
        """
        row = await self.db.conn.execute_fetchone("SELECT 1 FROM vpn_keys WHERE relay = ? LIMIT 1", (name,))
        return row is not None

    async def usage(self, name: str) -> RelayUsage:
        row = await self.db.conn.execute_fetchone(
            f"""
            SELECT
              COUNT(*) AS keys,
              COALESCE(SUM(CASE WHEN bundle_id IS NOT NULL THEN 1 ELSE 0 END), 0) AS bundle_keys,
              COUNT(DISTINCT bundle_id) AS bundles,
              COALESCE(SUM(CASE WHEN status = ? THEN 1 ELSE 0 END), 0) AS active_keys,
              COALESCE(SUM(CASE WHEN status = ? THEN 1 ELSE 0 END), 0) AS suspended_keys,
              COALESCE(SUM(CASE WHEN {IN_USE} THEN 1 ELSE 0 END), 0) AS in_use,
              COALESCE(SUM(CASE WHEN {IN_USE} AND bundle_id IS NOT NULL THEN 1 ELSE 0 END), 0)
                AS bundled_in_use
            FROM vpn_keys
            WHERE relay = ? AND status != ?
            """,
            (_ACTIVE, _SUSPENDED, name, _DELETED),
        )
        if row is None:
            return RelayUsage(0, 0, 0, 0, 0, 0)
        # "Imported" = in use and NOT attached to a bundle, counted as in use minus
        # attached children (a set bundle_id is the unambiguous direction — see
        # tests/test_key_bundles.py::test_no_production_query_selects_keys_by_bundle_id_is_null).
        return RelayUsage(
            keys=int(row["keys"]),
            bundle_keys=int(row["bundle_keys"]),
            bundles=int(row["bundles"]),
            active_keys=int(row["active_keys"]),
            suspended_keys=int(row["suspended_keys"]),
            imported_keys=int(row["in_use"]) - int(row["bundled_in_use"]),
        )

    async def active_key_counts(self) -> dict[str, int]:
        """ACTIVE keys per relay name, for the relay list."""
        rows = await self.db.conn.execute_fetchall(
            "SELECT relay, COUNT(*) AS n FROM vpn_keys WHERE relay IS NOT NULL AND status = ? GROUP BY relay",
            (_ACTIVE,),
        )
        return {str(row["relay"]): int(row["n"]) for row in rows}

    # ── the keys of a server (a relay's name, None: the main one) ─────────────

    async def server_usage(self) -> dict[str | None, ServerUsage]:
        rows = await self.db.conn.execute_fetchall(
            "SELECT relay, COUNT(bundle_id) AS bundled, COUNT(DISTINCT bundle_id) AS bundles, COUNT(*) AS n "
            f"FROM vpn_keys WHERE {ISSUED} GROUP BY relay",
        )
        return {
            None if row["relay"] is None else str(row["relay"]):
            ServerUsage(int(row["bundled"]), int(row["bundles"]), int(row["n"]) - int(row["bundled"]))
            for row in rows
        }

    async def server_owners(self, server: str | None, *, bundled: bool) -> set[int]:
        """Whose keys of *server* there are, in use now or after a pause: those of subscriptions or
        the single ones."""
        rows = await self.db.conn.execute_fetchall(
            f"SELECT DISTINCT owner_user_id FROM vpn_keys WHERE relay IS ? AND {IN_USE} "
            f"AND {'' if bundled else 'NOT '}{BUNDLE_OWNED}", (server,),
        )
        return {int(row["owner_user_id"]) for row in rows}

    async def single_keys(self, server: str | None) -> list[SingleKeyRef]:
        """The single keys of *server* that give access or will again (a revocation that was cut
        short included), oldest first. The key of a subscription that is being created is not
        attached yet and would be taken for one: ask while no bundle operation runs
        (:meth:`services.key_bundles.KeyBundleService.still`)."""
        rows = await self.db.conn.execute_fetchall(
            f"SELECT id, key_type, owner_user_id, {ISSUED} AND NOT {IN_USE} AS expired FROM vpn_keys "
            f"WHERE relay IS ? AND NOT {BUNDLE_OWNED} AND ({ISSUED} OR status = ?) ORDER BY id",
            (server, VpnKeyStatus.PENDING_REVOKE.value),
        )
        return [SingleKeyRef(int(row["id"]), VpnKeyType(str(row["key_type"])), int(row["owner_user_id"]),
                             expired=bool(row["expired"])) for row in rows]

    async def other_keys_of_single_owners(self, server: str | None) -> list[tuple[int, str | None, bool]]:
        """What else the owners of *server*'s single keys have: (owner, the key's relay,
        whether it belongs to a subscription) of every key in use, now or after a pause, but
        those single ones."""
        rows = await self.db.conn.execute_fetchall(
            f"SELECT DISTINCT owner_user_id, relay, {BUNDLE_OWNED} AS bundled FROM vpn_keys "
            f"WHERE {IN_USE} AND NOT (relay IS ? AND NOT {BUNDLE_OWNED}) AND owner_user_id IN "
            f"(SELECT owner_user_id FROM vpn_keys WHERE relay IS ? AND NOT {BUNDLE_OWNED} AND {IN_USE})",
            (server, server),
        )
        return [(int(row["owner_user_id"]), None if row["relay"] is None else str(row["relay"]), bool(row["bundled"]))
                for row in rows]

    async def revoked_singles(self, server: str | None, since: str) -> list[SingleKeyRef]:
        """The single keys of *server* revoked since *since*, by owner and age."""
        rows = await self.db.conn.execute_fetchall(
            f"SELECT id, key_type, owner_user_id FROM vpn_keys WHERE relay IS ? AND NOT {BUNDLE_OWNED} "
            "AND status = ? AND revoked_at >= ? ORDER BY owner_user_id, id",
            (server, VpnKeyStatus.REVOKED.value, since),
        )
        return [SingleKeyRef(int(row["id"]), VpnKeyType(str(row["key_type"])), int(row["owner_user_id"])) for row in rows]

    async def list_keys(self, name: str) -> list[RelayKeyRef]:
        """The keys through *name* outside status 'deleted', oldest first."""
        rows = await self.db.conn.execute_fetchall(
            "SELECT id, key_type, bundle_id FROM vpn_keys WHERE relay = ? AND status != ? ORDER BY id",
            (name, _DELETED),
        )
        return [
            RelayKeyRef(
                id=int(row["id"]),
                key_type=VpnKeyType(str(row["key_type"])),
                bundle_id=None if row["bundle_id"] is None else int(row["bundle_id"]),
            )
            for row in rows
        ]
