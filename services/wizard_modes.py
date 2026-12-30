"""The setup wizard's modes as the bot sees them (docs/wizard.md).

Each mode is a FIXED set of root helpers in scripts/wizard/ (installed to
/usr/local/sbin, OUT_OF_REPO_HELPERS). This table is what the bot offers and how it
types the parameters BEFORE anything is launched; the launcher checks them again
against its own table (scripts/wizard/vpn-bot-wizard-lib, MODES) —
tests/test_wizard_helpers.py fails when the two disagree.

``dangerous`` modes ask the superadmin's TOTP (services/totp.py) before they start
and again before a plan is applied, unless the user is elevated.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from services import settings_param
from services.errors import InvalidOperation
from utils.dns_names import is_dns_name


class WizardParamError(InvalidOperation):
    """A parameter that does not fit its declared type."""


# The text kinds of scripts/wizard/vpn-bot-wizard-lib, typed identically: a comma list of
# lowercase DNS names (at most MAX_NAMES, distinct), a Cloudflare zone's NAME (not its id:
# 32 hex look like a secret to utils/redact and would be masked in the run's params) and a
# comma list of zone names ("zones": a certificate whose names span zones); "" = not given.
MAX_NAMES = 10
# "digest": the first 16 hex of a sha256 (the archive «🌐 Сайт» deploys) or "" — 16, not 64:
# a longer hex run is masked as a secret by utils/redact (the run's stored params, the log).
_DIGEST_RE = re.compile(r"^[0-9a-f]{16}$")
# "ipv4": a dotted-quad unicast IPv4 without leading zeros, or "" (not given) — the lib's
# ipv4_ok exactly (tests/test_wizard_helpers.py runs both on the same values).
_IPV4_RE = re.compile(r"^(?:(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])\.){3}(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])$")
# "backup": a deploy backup's name without ".tar.gz" (backup-<short sha>-<YYYYmmddTHHMMSS>) or
# "" — «↩️ Откатить версию»; at most 16 hex (a longer run is a "secret" to utils/redact).
_BACKUP_RE = re.compile(r"^backup-[0-9a-f]{7,16}-[0-9]{8}T[0-9]{6}$")
# "sid": a REALITY shortId (2..16 lowercase hex, even length) or "" — the old shortId
# «🔑 Ротация REALITY» drops when its grace ends (the lib's "sid" exactly).
_SID_RE = re.compile(r"^(?:[0-9a-f]{2}){1,8}$")
# "tag": a core's release tag — Xray's vX.Y.Z, Hysteria2's app/vX.Y.Z — or "" (the latest stable
# release); the lib's "tag" exactly. Which form a component takes is the helper's check.
_TAG_RE = re.compile(r"^(?:app/)?v[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$")
# "labels": the admin's labels of packages, NAME:r|y|g,… («-»: none) or "" (not said); the lib's
# "labels" exactly (scripts/vpn-pkg-update --risk).
_LABELS_RE = re.compile(r"[a-z0-9][a-z0-9+.-]{1,54}:[ryg](?:,[a-z0-9][a-z0-9+.-]{1,54}:[ryg])*")
MAX_LABELS = 40
# "accept": the findings one update leaves as they are (deploy.sh's stop lines), code:hash,… or "";
# "path": one absolute path of plain characters or "" — the lib's "accept" and "path" exactly.
_ACCEPT_RE = re.compile(r"[a-z][a-z0-9_]{1,31}:[0-9a-f]{16}(?:,[a-z][a-z0-9_]{1,31}:[0-9a-f]{16})*")
MAX_ACCEPT = 24
_PATH_RE = re.compile(r"/[A-Za-z0-9._@:+/-]{1,250}")
_UNIT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9@:_.\\-]{0,120}\.(?:service|timer|socket|mount|path|target|slice|scope|swap|device|automount)")
# The findings «🔧 Привести к репозиторию» fixes: the lib's DRIFT_CODES.
DRIFT_CODES = (
    "config_xray", "config_hysteria", "unit_drift", "host_file_legacy", "host_mask", "hy2_auth_unit",
    "ssh_config", "host_beaten", "host_mismatch", "dirty_tree", "branch_held",
)
# «🔧 Починить»: what the repair mode can do.
REPAIR_ACTIONS = ("unit_start", "unit_reset", "perms", "helpers", "safe", "ufw", "warp_routes", "warp_split", "disk", "root_dir",
                  "awg_module")


def ipv4_ok(raw: str) -> bool:
    """A dotted-quad IPv4 that can be a host's address (not 0/8, loopback, multicast…)."""
    if not _IPV4_RE.match(raw):
        return False
    address = ipaddress.IPv4Address(raw)
    return not (address.is_unspecified or address.is_loopback or address.is_multicast
                or address.is_reserved or address.is_link_local or raw.endswith(".255"))


@dataclass(frozen=True, slots=True)
class ParamSpec:
    kind: str  # "int" | "bool" | "enum" | "names" | "zone" | "zones" | "digest" | "ipv4" | "name" | "backup" | "sid" | "tag" | "labels" | "stamp" | "settings" | "accept" | "path" | "unit"
    default: str
    minimum: int = 0
    maximum: int = 0
    choices: tuple[str, ...] = ()

    def coerce(self, name: str, value: object) -> str:
        if self.kind == "int":
            if isinstance(value, bool) or not isinstance(value, (int, str)):
                raise WizardParamError(f"{name}: не число", key="wizard_param_invalid", params={"name": name})
            text = str(value).strip()
            if not re.fullmatch(r"-?[0-9]{1,9}", text) or not self.minimum <= int(text) <= self.maximum:
                raise WizardParamError(f"{name}: вне диапазона", key="wizard_param_invalid", params={"name": name})
            return str(int(text))
        if self.kind == "bool":
            if isinstance(value, bool):
                return "1" if value else "0"
            if value in ("0", "1", 0, 1):
                return str(int(value))
            raise WizardParamError(f"{name}: не 0/1", key="wizard_param_invalid", params={"name": name})
        if self.kind == "enum":
            if value not in self.choices:
                raise WizardParamError(f"{name}: не из списка", key="wizard_param_invalid", params={"name": name})
            return str(value)
        if self.kind == "names":
            raw: str | None = None
            if isinstance(value, str):
                raw = value
            elif isinstance(value, (list, tuple)) and all(isinstance(n, str) for n in value):
                raw = ",".join(value)
            names = [n.strip() for n in raw.split(",") if n.strip()] if raw is not None else None
            if (names is None or len(names) > MAX_NAMES or len(set(names)) != len(names)
                    or not all(is_dns_name(n, wildcard=True) for n in names)):
                raise WizardParamError(f"{name}: не DNS-имена", key="wizard_param_invalid", params={"name": name})
            return ",".join(names)
        if self.kind == "zone":
            if not isinstance(value, str) or (value and not is_dns_name(value)):
                raise WizardParamError(f"{name}: не имя зоны", key="wizard_param_invalid", params={"name": name})
            return value
        if self.kind == "zones":
            zones = value.split(",") if isinstance(value, str) and value else []
            if (not isinstance(value, str) or len(zones) > MAX_NAMES or len(set(zones)) != len(zones)
                    or not all(is_dns_name(z) for z in zones)):
                raise WizardParamError(f"{name}: не имена зон", key="wizard_param_invalid", params={"name": name})
            return value
        if self.kind == "digest":
            if not isinstance(value, str) or (value and not _DIGEST_RE.match(value)):
                raise WizardParamError(f"{name}: не дайджест", key="wizard_param_invalid", params={"name": name})
            return value
        if self.kind == "ipv4":
            if not isinstance(value, str) or (value and not ipv4_ok(value)):
                raise WizardParamError(f"{name}: не IPv4", key="wizard_param_invalid", params={"name": name})
            return value
        if self.kind == "name":
            # ONE lowercase DNS name, no wildcard (the lib's "name": its zone regex) — or "".
            if not isinstance(value, str) or (value and not is_dns_name(value)):
                raise WizardParamError(f"{name}: не DNS-имя", key="wizard_param_invalid", params={"name": name})
            return value
        if self.kind == "backup":
            if not isinstance(value, str) or (value and not _BACKUP_RE.match(value)):
                raise WizardParamError(f"{name}: не имя бэкапа", key="wizard_param_invalid", params={"name": name})
            return value
        if self.kind == "sid":
            if not isinstance(value, str) or (value and not _SID_RE.match(value)):
                raise WizardParamError(f"{name}: не shortId", key="wizard_param_invalid", params={"name": name})
            return value
        if self.kind == "tag":
            if not isinstance(value, str) or (value and not _TAG_RE.match(value)):
                raise WizardParamError(f"{name}: не тег релиза", key="wizard_param_invalid", params={"name": name})
            return value
        if self.kind == "labels":
            if not isinstance(value, str) or (value and value != "-" and (
                    not _LABELS_RE.fullmatch(value) or value.count(",") >= MAX_LABELS)):
                raise WizardParamError(f"{name}: не метки пакетов", key="wizard_param_invalid", params={"name": name})
            return value
        if self.kind == "stamp":
            # A time in seconds, or "" (the lib's "stamp").
            text = str(value) if isinstance(value, (int, str)) and not isinstance(value, bool) else "?"
            if text and not re.fullmatch(r"[1-9][0-9]{0,10}", text):
                raise WizardParamError(f"{name}: не время", key="wizard_param_invalid", params={"name": name})
            return text
        if self.kind == "settings":
            if not isinstance(value, str) or not settings_param.valid(value):
                raise WizardParamError(f"{name}: не параметры", key="wizard_param_invalid", params={"name": name})
            return value
        if self.kind == "accept":
            if not isinstance(value, str) or (value and (
                    not _ACCEPT_RE.fullmatch(value) or value.count(",") >= MAX_ACCEPT)):
                raise WizardParamError(f"{name}: не список расхождений", key="wizard_param_invalid", params={"name": name})
            return value
        if self.kind == "path":
            if not isinstance(value, str) or (value and (
                    not _PATH_RE.fullmatch(value) or ".." in value or "//" in value)):
                raise WizardParamError(f"{name}: не путь", key="wizard_param_invalid", params={"name": name})
            return value
        if self.kind == "unit":
            if not isinstance(value, str) or (value and not _UNIT_RE.fullmatch(value)):
                raise WizardParamError(f"{name}: не юнит", key="wizard_param_invalid", params={"name": name})
            return value
        raise WizardParamError(f"{name}: неизвестный тип", key="wizard_param_invalid", params={"name": name})


@dataclass(frozen=True, slots=True)
class WizardMode:
    key: str
    helper: str
    read_only: bool
    dangerous: bool
    # A plan the superadmin confirms before anything changes. A read-only mode has
    # nothing to confirm: its execute phase starts right away.
    needs_confirmation: bool
    params: Mapping[str, ParamSpec] = field(default_factory=dict)
    # A button of its own in «🧙 Мастер настройки». False: started from its own screen
    # with the parameters that screen works out («🔐 Сертификат и DNS»).
    menu: bool = True

    def validate(self, raw: Mapping[str, object]) -> dict[str, str]:
        unknown = set(raw) - set(self.params)
        if unknown:
            name = sorted(unknown)[0]
            raise WizardParamError(f"нет параметра {name}", key="wizard_param_invalid", params={"name": name})
        out: dict[str, str] = {}
        for name, spec in self.params.items():
            out[name] = spec.coerce(name, raw[name]) if name in raw else spec.default
        return out


MODES: dict[str, WizardMode] = {
    "selfcheck": WizardMode(
        key="selfcheck",
        helper="vpn-bot-wizard-selfcheck",
        read_only=True,
        dangerous=False,
        needs_confirmation=False,
    ),
    "dump": WizardMode(
        key="dump",
        helper="vpn-bot-wizard-dump",
        read_only=True,
        # The dump carries the host's topology off the box (redacted, but still).
        dangerous=True,
        needs_confirmation=False,
        params={"lines": ParamSpec("int", "200", minimum=20, maximum=1000)},
    ),
    "update": WizardMode(
        key="update",
        helper="vpn-bot-wizard-update",
        read_only=False,
        dangerous=True,
        needs_confirmation=True,
        params={"force": ParamSpec("bool", "0"), "accept": ParamSpec("accept", "")},
    ),
    # «🔧 Привести к репозиторию» (docs/drift.md): one finding that stopped an update, brought to
    # origin/main's version. Started from the update's «⚠️ Что разошлось» screen and from the
    # host check's alert, not from the menu.
    "drift": WizardMode(
        key="drift",
        helper="vpn-bot-wizard-drift",
        read_only=False,
        dangerous=True,
        needs_confirmation=True,
        # `origin`: the update run whose screen it came from (0: the host check's alert).
        params={"code": ParamSpec("enum", "config_xray", choices=DRIFT_CODES), "path": ParamSpec("path", ""),
                "origin": ParamSpec("int", "0", maximum=2_000_000_000)},
        menu=False,
    ),
    # «🔗 All-in-One» (docs/subscription.md): the subscription endpoint on or off. Started from that
    # screen, not from the menu.
    "subscription": WizardMode(
        key="subscription",
        helper="vpn-bot-wizard-subscription",
        read_only=False,
        dangerous=True,
        needs_confirmation=True,
        params={"action": ParamSpec("enum", "on", choices=("on", "off"))},
        menu=False,
    ),
    # «↩️ Вернуть» (docs/protocol-uninstall.md): a removed protocol from the backup of its removal.
    # Started from «⚙️ Модули протоколов», not from the menu.
    "protoback": WizardMode(
        key="protoback",
        helper="vpn-bot-wizard-protoback",
        read_only=False,
        dangerous=True,
        needs_confirmation=True,
        params={"proto": ParamSpec("enum", "xray", choices=("xray", "awg", "socks5", "mtproto", "hysteria2"))},
        menu=False,
    ),
    # «🔧 Починить» (docs/repair.md): one action for one item of a self-check's report. Started
    # from the button under the item, not from the menu.
    "repair": WizardMode(
        key="repair",
        helper="vpn-bot-wizard-repair",
        read_only=False,
        dangerous=True,
        needs_confirmation=True,
        # `origin`: the run whose report the button stood under.
        params={"action": ParamSpec("enum", "safe", choices=REPAIR_ACTIONS), "unit": ParamSpec("unit", ""),
                "origin": ParamSpec("int", "0", maximum=2_000_000_000)},
        menu=False,
    ),
    # «🔐 Сертификат и DNS» (docs/certificate.md): issue / renew / adopt / deploy through the
    # root helper vpn-bot-cert — a plan with the diff first, TOTP, then apply → verify.
    "cert": WizardMode(
        key="cert",
        helper="vpn-bot-wizard-cert",
        read_only=False,
        dangerous=True,
        needs_confirmation=True,
        params={
            "action": ParamSpec("enum", "deploy", choices=("issue", "renew", "adopt", "deploy")),
            "names": ParamSpec("names", ""),
            # The zones of the names (comma-separated: names in several zones of the token).
            "zone": ParamSpec("zones", ""),
            # The subscription's other names (a relay's host): asked over TLS by verify.
            "hosts": ParamSpec("names", ""),
        },
        menu=False,
    ),
    # «📦 Установить протокол» (docs/protocol-install.md): the root helper
    # vpn-bot-protocol-install of one protocol — a plan with the diff first, TOTP, then
    # apply → verify (→ rollback). Started from «Модули протоколов», not from the menu.
    "protocol": WizardMode(
        key="protocol",
        helper="vpn-bot-wizard-protocol",
        read_only=False,
        dangerous=True,
        needs_confirmation=True,
        params={
            "proto": ParamSpec("enum", "xray", choices=("xray", "hysteria2", "socks5")),
            "domain": ParamSpec("names", ""),
        },
        menu=False,
    ),
    # «🌐 Сайт» (docs/site.md): the decoy site behind the REALITY self-steal and the Hysteria2
    # masquerade — an uploaded archive or the newest kept version, through the root helper
    # vpn-bot-site: a plan with the diff first, TOTP, then apply → verify (→ rollback).
    # Started from its own screen (the archive is staged there), not from the menu.
    "site": WizardMode(
        key="site",
        helper="vpn-bot-wizard-site",
        read_only=False,
        dangerous=True,
        needs_confirmation=True,
        params={
            "action": ParamSpec("enum", "deploy", choices=("deploy", "revert", "resume")),
            "digest": ParamSpec("digest", ""),
        },
        menu=False,
    ),
    # «🌐 Смена IP» (docs/ip-change.md): the hoster moved the main server to another IPv4.
    # The plan lists everything that names the old address — .env, the WARP anti-loop route
    # (the root helper), the bot's A records and the failover set (the bot, asked by the
    # helper) —, apply changes them step by step, verify checks from outside through a
    # relay's agent, rollback puts back what was changed. Started from its own screen
    # (the addresses are worked out there, or by the drift alert's button).
    "ipchange": WizardMode(
        key="ipchange",
        helper="vpn-bot-wizard-ipchange",
        read_only=False,
        dangerous=True,
        needs_confirmation=True,
        params={"old": ParamSpec("ipv4", ""), "new": ParamSpec("ipv4", "")},
        menu=False,
    ),
    # «🌐 Смена домена» (docs/domain-change.md): the server's domain moves in two runs of
    # this mode — `stage=add` (grace: both names work, links and the subscription say the new
    # one) and `stage=finish` (the old names go). The host's part is the root helper's
    # (certificate, REALITY serverNames, nginx, .env), the bot's part — its A records, the
    # failover set, its relays — answered through the wizard's asks. Started from its own
    # screen (services/domain_change.py works out the names and the zones).
    "domain": WizardMode(
        key="domain",
        helper="vpn-bot-wizard-domain",
        read_only=False,
        dangerous=True,
        needs_confirmation=True,
        params={
            "stage": ParamSpec("enum", "add", choices=("add", "finish")),
            "old": ParamSpec("name", ""),
            "new": ParamSpec("name", ""),
            # The new domain's zone, and the old domain's when it is another zone of the bot's
            # token ("" = the same one): vpn-bot-cert validates each name in its own zone.
            "zone": ParamSpec("zone", ""),
            "old_zone": ParamSpec("zone", ""),
        },
        menu=False,
    ),
    # «💾 Полный бэкап» (docs/backup-restore.md): READ-ONLY — the full snapshot of the host into
    # the bot's RuntimeDirectory; the bot encrypts it (the offsite key) and sends it. Dangerous:
    # it carries every secret of the host off the box. Started from «💾 Бэкап и восстановление»
    # (the key must be set) and by the offsite schedule.
    "backup": WizardMode(
        key="backup",
        helper="vpn-bot-wizard-backup",
        read_only=True,
        dangerous=True,
        needs_confirmation=False,
        menu=False,
    ),
    # «♻️ Восстановление» (docs/backup-restore.md): a full backup the bot decrypted and staged
    # (`digest`) laid over this host — the plan with the diff first, TOTP, then apply → verify
    # (→ rollback to the host's own snapshot taken first). Started from its screen.
    "restore": WizardMode(
        key="restore",
        helper="vpn-bot-wizard-restore",
        read_only=False,
        dangerous=True,
        needs_confirmation=True,
        params={"digest": ParamSpec("digest", "")},
        menu=False,
    ),
    # «↩️ Откатить версию» (docs/version-rollback.md): back to the revision of a deploy backup,
    # through deploy.sh's own rollback mechanism (ROLLBACK_ARCHIVE). The menu's button starts the
    # run with no archive: its plan is the LIST (a no-op), the bot shows it and starts the run of
    # the backup picked — whose plan says whether the DB goes back and from when records are lost.
    "rollback": WizardMode(
        key="rollback",
        helper="vpn-bot-wizard-rollback",
        read_only=False,
        dangerous=True,
        needs_confirmation=True,
        params={"archive": ParamSpec("backup", "")},
    ),
    # «🔁 Безопасный ребут» (docs/reboot.md): the gate (the amneziawg module for the kernel GRUB
    # boots, nothing running), then the reboot in `delay` s through a transient timer. The report
    # after the boot is the `postboot` mode's.
    "reboot": WizardMode(
        key="reboot",
        helper="vpn-bot-wizard-reboot",
        read_only=False,
        dangerous=True,
        needs_confirmation=True,
        params={"delay": ParamSpec("int", "60", minimum=30, maximum=600)},
    ),
    # «🔑 Ротация REALITY» (docs/reality-rotation.md): a new X25519 key and/or a new shared
    # shortId. The shortId has a grace (the old one stays until `stage=finish`); the key cannot
    # (one privateKey per inbound: every link imported by hand breaks at once — the plan says
    # so). Started from its own screen (services/reality_rotation.py works out the old shortId).
    "reality": WizardMode(
        key="reality",
        helper="vpn-bot-wizard-reality",
        read_only=False,
        dangerous=True,
        needs_confirmation=True,
        params={
            "stage": ParamSpec("enum", "rotate", choices=("rotate", "finish")),
            "key": ParamSpec("bool", "1"),
            "sid": ParamSpec("bool", "1"),
            "grace": ParamSpec("bool", "1"),
            "old_sid": ParamSpec("sid", ""),
        },
        menu=False,
    ),
    # «🚨 Компрометация» (docs/compromise.md): the ticked secrets rotated in one run — the bot's
    # (Hysteria2 / SOCKS5 passwords, subscription tokens, the TOTP secrets re-encrypted) through
    # ask_bot, the host's (REALITY without a grace, the TOTP key file, a leftover claim file) by
    # the helper. Started from its own screen (the checkboxes and the «затронет N» preview).
    "compromise": WizardMode(
        key="compromise",
        helper="vpn-bot-wizard-compromise",
        read_only=False,
        dangerous=True,
        needs_confirmation=True,
        params={
            "hy2": ParamSpec("bool", "0"),
            "socks5": ParamSpec("bool", "0"),
            "subs": ParamSpec("bool", "0"),
            "reality": ParamSpec("bool", "0"),
            "totp": ParamSpec("bool", "0"),
            "rescue": ParamSpec("bool", "0"),
        },
        menu=False,
    ),
    # «⬆️ Xray / Hysteria2» (docs/core-update.md): one core to any release (``version``; "" = the
    # latest stable) or to a binary the host kept, or Xray's geodata (``component`` geodata) —
    # checked, tested with the live config before the swap, swapped atomically and verified;
    # rollback puts the previous files back. Started from its own screen (services/core_update.py
    # lists the releases and pins the version after a success).
    "core": WizardMode(
        key="core",
        helper="vpn-bot-wizard-core",
        read_only=False,
        dangerous=True,
        needs_confirmation=True,
        params={"component": ParamSpec("enum", "xray", choices=("xray", "hysteria2", "geodata")),
                "version": ParamSpec("tag", "")},
        menu=False,
    ),
    # «📦 Пакеты» (docs/packages.md): the OS packages of the main server — security only or
    # all. plan = a fresh check (apt-get update, the simulated upgrade, the pre-checks: the
    # dpkg lock, dpkg --audit, free space); apply = scripts/vpn-pkg-update's `run` in the
    # wizard's own unit (needrestart may restart the bot itself); verify = the host after it.
    # Started from its own screen, or by the bot in the maintenance window (security only).
    "packages": WizardMode(
        key="packages",
        helper="vpn-bot-wizard-packages",
        read_only=False,
        dangerous=True,
        needs_confirmation=True,
        # repair: the packages are put in order first («🩹 Доделать»), remove: with the removal of
        # exactly this list (scripts/vpn-pkg-update removal_id); check: a fresh check, nothing to confirm.
        # owner / choice: who installs the security updates from now on (scripts/vpn-pkg-security).
        params={"scope": ParamSpec("enum", "security", choices=("security", "all", "nored", "green", "security-nored", "security-green")),
                "repair": ParamSpec("bool", "0"), "remove": ParamSpec("digest", ""), "check": ParamSpec("bool", "0"),
                "risk": ParamSpec("labels", ""),
                "owner": ParamSpec("enum", "none", choices=("none", "ubuntu", "bot")), "choice": ParamSpec("stamp", "")},
        menu=False,
    ),
    # «⚙️ Параметры» (docs/parameters.md): the owner's changes of config/settings_catalog.py's
    # parameters in .env — the candidate through the real load_settings first, then the file,
    # the services' environment files and the restarts; rollback puts the previous .env back.
    # Started from its own screen (services/settings_params.py works out `changes` and `base`).
    "settings": WizardMode(
        key="settings",
        helper="vpn-bot-wizard-settings",
        read_only=False,
        dangerous=True,
        needs_confirmation=True,
        params={"changes": ParamSpec("settings", ""), "base": ParamSpec("digest", "")},
        menu=False,
    ),
    # The report after a boot (docs/reboot.md): READ-ONLY, started by the bot once per boot id
    # (services/postboot.py) — after «🔁 Безопасный ребут» always, after any other boot (the
    # scheduled even-day-reboot.timer) only on a deviation or always, as the setting says.
    "postboot": WizardMode(
        key="postboot",
        helper="vpn-bot-wizard-postboot",
        read_only=True,
        dangerous=False,
        needs_confirmation=False,
        menu=False,
    ),
}

# The modes whose apply IS a run of deploy.sh (its steps and its verdict in the status file).
DEPLOY_MODES = frozenset({"update", "rollback"})


def get_mode(key: str) -> WizardMode:
    mode = MODES.get(key)
    if mode is None:
        raise WizardParamError(f"нет режима {key}", key="wizard_unknown_mode")
    return mode
