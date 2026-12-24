"""The labels of the OS packages on the bot's side (docs/packages.md).

THE rules — which package is 🔴, 🟡 or 🟢 and why — are the engine's on every host
(scripts/vpn-pkg-update RISK_RULES): each package of a check comes with its label, the codes of
the reasons and the services that use it. Here is only what the admin adds in the bot: a label of
their own for a package. It is laid over a kept check at once (:func:`with_own` ==
the engine's ``label``, pinned by tests/test_package_labels.py) and goes to the host with the next
request, which keeps it for its daily check.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from services.errors import InvalidOperation
from services.service_text import coded_phrase, say

RISKS = ("green", "yellow", "red")
ICONS = {"green": "🟢", "yellow": "🟡", "red": "🔴"}
UNLABELLED = "⚪"
MAX_OWN = 40
MAX_LISTED = 400
# scripts/vpn-pkg-update _OWN_RE: what a request to a host may carry.
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9+.-]{1,54}")
# The reasons that keep a package from ever being green, whatever the admin's label says.
_FLOOR = frozenset({"epoch", "major"})
_CODES = frozenset({"own", "kernel", "awg", "boot", "glibc", "systemd", "dbus", "ssh", "network", "tls", "web", "proxy",
                    "database", "python", "epoch", "major", "used", "new", "plain"})


@dataclass(frozen=True, slots=True)
class Package:
    """One package of a check: *old* "" — a new one. *risk* "": an engine before the labels.
    *rule*: what the rules say, whatever the admin's label is."""

    name: str
    old: str
    new: str
    risk: str = ""
    rule: str = ""
    why: tuple[str, ...] = ()
    used: tuple[str, ...] = ()
    security: bool = False
    kernel: bool = False

    @property
    def icon(self) -> str:
        return ICONS.get(self.risk, UNLABELLED)


def rank(risk: str) -> int:
    """green 0 … red 2; without a label — as a red one."""
    return RISKS.index(risk) if risk in RISKS else len(RISKS) - 1


def with_own(row: Mapping[str, object], own: str | None = None) -> Package:
    """A package of a check with the admin's label *own* (None: none is set now, whatever it was
    when the host made the check)."""
    kept, rule = row.get("risk"), row.get("rule")
    risk = str(kept) if kept in RISKS else ""
    base = str(rule) if rule in RISKS else risk
    codes = row.get("why")
    why = [c for c in codes if c in _CODES and c != "own"] if isinstance(codes, list) else []
    used = row.get("used")
    old = str(row.get("from") or "")[:64]
    if base:
        risk = base
        if own in RISKS:
            floor = "yellow" if _FLOOR & set(why) else "green"
            risk = max((own, floor), key=rank)
            why = ["own", *(c for c in why if c not in ("plain", "new"))]
        elif not why:
            why = ["plain" if old else "new"]
    return Package(name=str(row.get("name") or "")[:128], old=old, new=str(row.get("to") or "")[:64], risk=risk, rule=base,
                   why=tuple(why), used=tuple(str(u)[:64] for u in used[:5]) if isinstance(used, list) else (),
                   security=row.get("security") is True, kernel=row.get("kernel") is True)


def packages_of(rows: object, own: Mapping[str, str]) -> tuple[Package, ...]:
    """The packages of a check, the higher labels first."""
    found = [with_own(r, own.get(str(r.get("name")))) for r in rows[:MAX_LISTED]
             if isinstance(r, Mapping) and r.get("name")] if isinstance(rows, list) else []
    return tuple(sorted(found, key=lambda p: -rank(p.risk) if p.risk else 0))


def risk_counts(packages: Iterable[Package]) -> dict[str, int]:
    found = [p.risk for p in packages]
    return {risk: found.count(risk) for risk in RISKS}


# The highest label a scope installs; any other scope: every one (scripts/vpn-pkg-update SCOPES).
HIGHEST = {"nored": "yellow", "green": "green", "security-nored": "yellow", "security-green": "green"}


def in_scope(package: Package, scope: str, held: Sequence[str] = ()) -> bool:
    """Whether *scope* asks for the package (scripts/vpn-pkg-update selected)."""
    if package.name in held:
        return False
    if scope.startswith("security") and not (package.security and package.old):
        return False
    return rank(package.risk) <= rank(HIGHEST.get(scope, "red"))


def consequence(package: Package) -> str:
    """What its update means for the host, in the reader's language (plain text)."""
    return "; ".join(say(coded_phrase(f"risk_{code}", **({"services": ", ".join(package.used) or "—"} if code == "used" else {})))
                     for code in package.why)


# ── the admin's own ──────────────────────────────────────────────────────────
def checked_name(raw: str) -> str:
    name = raw.strip().lower()
    if not _NAME_RE.fullmatch(name):
        raise InvalidOperation("не имя пакета", key="packages_label_bad_name")
    return name


def read_labels(raw: str | None) -> dict[str, str]:
    """The stored labels; whatever is not one is left out."""
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in list(data.items())[:MAX_OWN] if v in RISKS and _NAME_RE.fullmatch(str(k))}


def labels_word(own: Mapping[str, str]) -> str:
    """The labels as a request to a host carries them («-»: none)."""
    return ",".join(f"{name}:{risk[0]}" for name, risk in sorted(own.items())) or "-"
