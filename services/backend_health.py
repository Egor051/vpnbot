"""Which backends work, and what is refused while one does not (docs/operations.md#a-backend-in-trouble)."""

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime

from models.enums import ProxyAccessType, VpnKeyType
from services.errors import InvalidOperation
from utils.display_time import TIME, when

BackendType = VpnKeyType | ProxyAccessType

# Why a backend is degraded: English for the log, said in the reader's language on the
# diagnostics screen (services/service_text.py recognises the text).
STARTUP_FAILED = "startup reconciliation failed"
DRIFT_FAILED = "startup drift reconciliation failed"
CREATE_NOT_UNDONE = "post-apply mark_active failed and compensation failed"
STARTUP_NOT_UNDONE = "startup pending_apply mark_active failed and rollback failed"
ROLLBACK_NOT_RECORDED = "startup pending_apply rollback succeeded but DB status update failed"
UNKNOWN_XRAY_CLIENT = "ambiguous orphan client in Xray config"
UNKNOWN_AWG_PEER = "ambiguous orphan AWG config peer"
UNKNOWN_AWG_RUNTIME_PEER = "ambiguous orphan AWG runtime peer"
AWG_PEER_WITHOUT_KEY = "bot-managed orphan AWG config peer has no public key"
HY2_AUTH_SILENT = "hy2_auth /healthz does not answer"


@dataclass(frozen=True, slots=True)
class UnknownEntry:
    """A client (or an AWG peer) of a backend's config that no key of the bot owns. The bot never
    removes one by itself: services/backend_recovery.py shows it to the superadmins with a button."""

    # Finds the entry again when the button is pressed; no secret (see entry_tag).
    tag: str
    # What the config calls it: a label, an address. May be empty.
    name: str = ""


def entry_tag(*identity: str) -> str:
    """The tag of an entry by the first part of its identity that is not empty; "" — it has none."""
    value = next((part for part in identity if part), "")
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12] if value else ""


def unknown_entry(name: str, *identity: str) -> UnknownEntry:
    return UnknownEntry(entry_tag(*identity), " ".join(name.split())[:64])


@dataclass(frozen=True, slots=True)
class DegradedMark:
    reason: str
    # Grows with every mark_degraded: a reconcile that began before a mark must not clear it.
    generation: int
    # Since when the backend has been degraded without a break, whatever the reasons.
    since: datetime
    unknown: UnknownEntry | None = None


@dataclass(frozen=True, slots=True)
class BackendHealthStatus:
    backend_type: BackendType
    label: str
    degraded: bool
    reason: str | None
    # Removed from the host (protocol uninstall): neither healthy nor degraded —
    # there is no backend to be either. Never counted as a fault.
    uninstalled: bool = False
    # When the bot checks a degraded backend again by itself; None: nothing is planned.
    next_attempt: datetime | None = None
    unknown: UnknownEntry | None = None


class BackendHealth:
    """Tracks which backends are degraded and blocks mutations on them.

    The marks live in memory. A start of the bot reconciles every backend and marks the ones that
    fail; Xray, AWG and SOCKS5 are then reconciled again in the background until they pass, and
    :meth:`clear` takes the mark off (services/backend_recovery.py). Hysteria2's mark follows its
    health probe. MTProto's stays until the next start, which refuses to run without it.
    """

    def __init__(self) -> None:
        self._degraded: dict[BackendType, DegradedMark] = {}
        self._generation = 0
        self._next_attempt: dict[BackendType, datetime] = {}
        self._uninstalled: set[BackendType] = set()
        self._skipped_revocations: int = 0

    def mark_degraded(self, backend_type: BackendType, reason: str, *, unknown: UnknownEntry | None = None) -> None:
        """Record a backend as degraded with a human-readable reason.

        A backend removed from the host is not degraded — it is gone — so a late
        failure report about it (a probe that was already in flight) is ignored.
        """
        if backend_type in self._uninstalled:
            return
        self._generation += 1
        before = self._degraded.get(backend_type)
        since = before.since if before is not None else datetime.now(UTC)
        self._degraded[backend_type] = DegradedMark(reason, self._generation, since, unknown)

    def mark_of(self, backend_type: BackendType) -> DegradedMark | None:
        return self._degraded.get(backend_type)

    def clear(self, backend_type: BackendType, generation: int) -> bool:
        """Take off the mark of *generation*; False when a newer one stands there — an error that
        came while the check ran is not wiped by the check's success."""
        mark = self._degraded.get(backend_type)
        if mark is None or mark.generation != generation:
            return False
        self.mark_healthy(backend_type)
        return True

    def plan_attempt(self, backend_type: BackendType, at: datetime | None) -> None:
        """When the backend is checked again: said by the refusals and the diagnostics screen."""
        if at is None:
            self._next_attempt.pop(backend_type, None)
        else:
            self._next_attempt[backend_type] = at

    def mark_uninstalled(self, backend_type: BackendType) -> None:
        """The protocol was removed from the host: report it as such, not as degraded."""
        self._uninstalled.add(backend_type)
        self.mark_healthy(backend_type)

    def is_uninstalled(self, backend_type: BackendType) -> bool:
        return backend_type in self._uninstalled

    def mark_healthy(self, backend_type: BackendType) -> None:
        """Clear degraded status for a backend."""
        self._degraded.pop(backend_type, None)
        self._next_attempt.pop(backend_type, None)

    def snapshot(self) -> tuple[BackendHealthStatus, ...]:
        """Return current health status for all known backends."""
        return tuple(
            BackendHealthStatus(
                backend_type=backend_type,
                label=label,
                degraded=backend_type in self._degraded,
                reason=mark.reason if (mark := self._degraded.get(backend_type)) is not None else None,
                uninstalled=backend_type in self._uninstalled,
                next_attempt=self._next_attempt.get(backend_type),
                unknown=mark.unknown if mark is not None else None,
            )
            for backend_type, label in _BACKEND_LABELS.items()
        )

    def record_skipped_revocation(self) -> None:
        """Increment the counter of revocations skipped due to a degraded backend."""
        self._skipped_revocations += 1

    @property
    def skipped_revocation_count(self) -> int:
        """Total revocations skipped since bot start (resets on restart)."""
        return self._skipped_revocations

    def require_mutation_allowed(self, backend_type: BackendType) -> None:
        """Raise InvalidOperation if the backend is currently degraded or removed."""
        if backend_type in self._uninstalled:
            label = backend_label(backend_type)
            raise InvalidOperation(
                f"{label} удалён с сервера: операции невозможны до переустановки.",
                key="backend_uninstalled_blocked",
                params={"label": label},
            )
        mark = self._degraded.get(backend_type)
        if mark is None:
            return
        label = backend_label(backend_type)
        params: dict[str, object] = {"label": label, "reason": mark.reason}
        key = "backend_degraded_blocked_soon"
        if backend_type == ProxyAccessType.MTPROTO:
            key = "backend_degraded_blocked_start"
        elif mark.unknown is not None:
            key = "backend_degraded_blocked_unknown"
        elif (at := self._next_attempt.get(backend_type)) is not None:
            key = "backend_degraded_blocked"
            params["at"] = when(at, TIME)
        raise InvalidOperation(
            f"{label}-операции временно заблокированы: backend degraded ({mark.reason}).", key=key, params=params,
        )


_BACKEND_LABELS: dict[BackendType, str] = {
    VpnKeyType.XRAY: "Xray",
    VpnKeyType.AWG: "AWG",
    VpnKeyType.HYSTERIA2: "Hysteria2",
    ProxyAccessType.SOCKS5: "SOCKS5",
    ProxyAccessType.MTPROTO: "MTProto",
}


def backend_label(backend_type: BackendType) -> str:
    return _BACKEND_LABELS.get(backend_type, str(backend_type))
