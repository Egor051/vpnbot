
from dataclasses import dataclass

from models.enums import ProxyAccessType, VpnKeyType
from services.errors import InvalidOperation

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
class BackendHealthStatus:
    backend_type: BackendType
    label: str
    degraded: bool
    reason: str | None
    # Removed from the host (protocol uninstall): neither healthy nor degraded —
    # there is no backend to be either. Never counted as a fault.
    uninstalled: bool = False


class BackendHealth:
    """Tracks which backends are degraded and blocks mutations on them.

    State is in-memory only — bot restart resets all backends to healthy.
    On restart the background reconciliation loop re-discovers degraded state
    within one polling cycle, so the window of incorrect health is bounded.
    Persisting to SQLite would reduce that window to zero but is not yet
    implemented.
    """

    def __init__(self) -> None:
        self._degraded: dict[BackendType, str] = {}
        self._uninstalled: set[BackendType] = set()
        self._skipped_revocations: int = 0

    def mark_degraded(self, backend_type: BackendType, reason: str) -> None:
        """Record a backend as degraded with a human-readable reason.

        A backend removed from the host is not degraded — it is gone — so a late
        failure report about it (a probe that was already in flight) is ignored.
        """
        if backend_type in self._uninstalled:
            return
        self._degraded[backend_type] = reason

    def mark_uninstalled(self, backend_type: BackendType) -> None:
        """The protocol was removed from the host: report it as such, not as degraded."""
        self._uninstalled.add(backend_type)
        self._degraded.pop(backend_type, None)

    def is_uninstalled(self, backend_type: BackendType) -> bool:
        return backend_type in self._uninstalled

    def mark_healthy(self, backend_type: BackendType) -> None:
        """Clear degraded status for a backend."""
        self._degraded.pop(backend_type, None)

    def snapshot(self) -> tuple[BackendHealthStatus, ...]:
        """Return current health status for all known backends."""
        return tuple(
            BackendHealthStatus(
                backend_type=backend_type,
                label=label,
                degraded=backend_type in self._degraded,
                reason=self._degraded.get(backend_type),
                uninstalled=backend_type in self._uninstalled,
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
            label = _BACKEND_LABELS.get(backend_type, str(backend_type))
            raise InvalidOperation(
                f"{label} удалён с сервера: операции невозможны до переустановки.",
                key="backend_uninstalled_blocked",
                params={"label": label},
            )
        reason = self._degraded.get(backend_type)
        if reason is None:
            return
        label = _BACKEND_LABELS.get(backend_type, str(backend_type))
        raise InvalidOperation(
            f"{label}-операции временно заблокированы: backend degraded ({reason}). "
            "Проверьте конфиг/runtime на сервере и перезапустите бота после восстановления.",
            key="backend_degraded_blocked",
            params={"label": label, "reason": reason},
        )


_BACKEND_LABELS: dict[BackendType, str] = {
    VpnKeyType.XRAY: "Xray",
    VpnKeyType.AWG: "AWG",
    VpnKeyType.HYSTERIA2: "Hysteria2",
    ProxyAccessType.SOCKS5: "SOCKS5",
    ProxyAccessType.MTPROTO: "MTProto",
}
