"""«🤖 Скопировать для нейросети»: a ready question about one host's packages (docs/packages.md).

It leaves the bot by the admin's own hands, so it is built from a few known fields and nothing
else: the OS, the kernel, what the server is for, the running services and their versions, the
packages with their labels. No address, no domain, no name of a relay or a person, no apt source;
a service that no package and not this project brought is counted, not named (the engine leaves
its name out already). Whatever does not look like a package, a version or a service is left out.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from i18n import t
from services.package_labels import Package, consequence
from services.packages import HostPackages
from services.service_text import DETAILS_OPEN

ROLES = ("main", "external", "internal")
# What is left of the message for the question itself (Telegram: 4096, with the <pre>).
MESSAGE_CHARS = 3600
FILE_NAME = "os-packages.txt"
_PACKAGE_RE = re.compile(r"[a-z0-9][a-z0-9+.:-]{0,127}")
_VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+~:_-]{0,63}")
_UNIT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}@?")
_OS_RE = re.compile(r"[A-Za-z][A-Za-z0-9 ./()+-]{0,63}")


def _fits(pattern: re.Pattern[str], value: str) -> str:
    return value if pattern.fullmatch(value) else ""


def _package(package: Package, services: frozenset[str]) -> str:
    name = _fits(_PACKAGE_RE, package.name)
    if not name:
        return ""
    old = _fits(_VERSION_RE, package.old) or t("packages_new")
    # Only the services that are named above.
    used = tuple(unit for unit in package.used if unit in services)
    why = tuple(code for code in package.why if code not in ("own", "used") or (code == "used" and used))
    said = consequence(Package(package.name, package.old, package.new, why=why, used=used)).split(DETAILS_OPEN)[0]
    return (f"{package.icon} {name}: {old} → {_fits(_VERSION_RE, package.new) or '?'}" + (" [security]" if package.security else "")
            + (f" — {said}" if said else ""))


def _names(names: Iterable[str]) -> str:
    return ", ".join(n for n in names if _fits(_PACKAGE_RE, n))


def question(host: HostPackages, role: str) -> str:
    """The whole question, plain text, in the reader's language."""
    kernel = _fits(_VERSION_RE, host.kernel_running)
    lines = [t("packages_ai_ask"), "", t("packages_ai_server", role=t(f"packages_ai_role_{role if role in ROLES else 'main'}")),
             t("packages_ai_os", os=_fits(_OS_RE, host.os_name) or "Linux", kernel=kernel or "?")]
    if host.reboot_required:
        lines.append(t("packages_ai_reboot"))
    lines += ["", t("packages_ai_services")]
    named, own = [], 0
    for unit, package, version in host.services:
        name = _fits(_UNIT_RE, unit)
        if not name:
            own += 1
            continue
        named.append(name)
        lines.append(f"- {name}" + "".join(f" {part}" for part in (_fits(_PACKAGE_RE, package), _fits(_VERSION_RE, version))
                                           if part and part != name))
    if own:
        lines.append("- " + t("packages_ai_own_services", n=own))
    if not host.services:
        lines.append("- " + t("packages_ai_no_services"))
    lines += ["", t("packages_ai_packages", n=host.total)]
    services = frozenset(named)
    lines += [text for package in host.packages if (text := _package(package, services))]
    for key, names in (("packages_ai_held", host.held), ("packages_ai_kept_back", host.kept_back)):
        if listed := _names(names):
            lines += ["", t(key, names=listed)]
    return "\n".join(lines) + "\n"


def message_part(text: str) -> tuple[str, bool]:
    """As much of the question as a message holds, by whole lines; True: something is left out."""
    if len(text) <= MESSAGE_CHARS:
        return text.rstrip(), False
    return text[:MESSAGE_CHARS].rsplit("\n", 1)[0].rstrip(), True
