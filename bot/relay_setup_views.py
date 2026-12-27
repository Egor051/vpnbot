"""The screens of a relay's installation by the bot (services/relay_setup.py,
bot/handlers/admin_relay_setup.py, docs/relay.md «The bot installs a relay»)."""

from __future__ import annotations

from collections.abc import Sequence

from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup

from bot import nav
from bot.progress import Step
from i18n import t
from services import relay_setup as rs
from services.notices import with_ok
from services.relay_access import AccessReport
from services.relay_operator_keys import OperatorKey
from services.relay_setup import Setup
from services.relays import HARDEN_SSH_PORT
from services.service_text import say, with_source
from utils.formatting import code, h

# ssh errors with words of their own here: those of the relay screens name buttons a server that is
# no relay yet does not have.
_SSH = {
    "relay_ssh_bad_password": "rsetup_ssh_bad_password",
    "relay_ssh_password_disabled": "rsetup_ssh_password_disabled",
    "relay_ssh_password_expired": "rsetup_ssh_password_expired",
    "relay_ssh_root_disabled": "rsetup_ssh_root_disabled",
    "relay_ssh_key_refused": "rsetup_ssh_key_refused",
    "relay_ssh_host_key_changed": "rsetup_ssh_host_key_changed",
    **dict.fromkeys(("relay_ssh_timeout", "relay_ssh_tcp_timeout", "relay_ssh_banner_timeout", "relay_ssh_banner_cut", "relay_ssh_refused",
                     "relay_ssh_no_route", "relay_ssh_dropped", "relay_ssh_failed"), "rsetup_ssh_away"),
}
# What scripts/vpn-relay-setup and scripts/install.sh stop with, and the bot's own words.
CODES = (
    "not_root", "os", "arch", "systemd", "space", "tools", "sshd_broken", "sshd_key_login", "main_server", "foreign", "foreign_relay",
    "port_busy", "ufw", "ufw_rules", "no_route", "no_dns", "no_github", "target_dns", "clock", "ufw_off", "unit", "apt_busy", "apt_broken",
    "apt_failed", "download", "checksum", "installer", "internal", "refused", "checkout", "checkout_perms", "busy", "code_refused",
    "interrupted", "agent_there", "lost", "gone", "password", "error", "ufw_back", "keys",
)
INSTALL_STEPS = ("check", "packages", "checkout", "files", "start", "verify")
_WORDS = {**{one: f"rsetup_{one}" for one in CODES}, **{f"step_{one}": f"rsetup_step_{one}_failed" for one in INSTALL_STEPS}, **_SSH}
_ARGS = ("user", "found", "free", "names", "option", "path", "port", "program", "rules", "host", "minutes")
_SUB = {
    **{one: f"rsetup_sub_{one}" for one in ("apt", "download", "reconnect", *INSTALL_STEPS)},
    **{one: f"relay_work_{one}" for one in ("hello", "checks", "setup")},
    **{one: f"relay_harden_step_{one}" for one in ("sshd_check", "filter_on", "filter_confirm", "ssh_set", "ssh_finish")},
}
ICONS = {rs.RUN: "▶️", rs.STOPPED: "⚠️"}


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [nav.button(text, data)]


def _keyboard(*rows: Sequence[InlineKeyboardButton]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[list(row) for row in rows])


def _ssh(setup: Setup) -> str:
    return code(f"{setup.ssh_host}:{setup.ssh_port}")


def title_of(setup: Setup) -> str:
    return t("rsetup_title", name=h(setup.name))


def _cancel(setup: Setup) -> list[InlineKeyboardButton]:
    return _row(t("btn_cancel"), f"rset:{setup.id}:end")


# ── «Добавить relay»: where it stands, how the bot gets in ──────────────────
def where_screen(name: str) -> tuple[str, InlineKeyboardMarkup]:
    return t("rsetup_where", name=h(name)), _keyboard(
        _row(t("btn_rsetup_inside"), "rset:loc:internal"), _row(t("btn_rsetup_abroad"), "rset:loc:external"), _row(t("btn_cancel"), "admin:relays"))


def way_screen(name: str) -> tuple[str, InlineKeyboardMarkup]:
    return t("rsetup_way", name=h(name)), _keyboard(
        _row(t("btn_rsetup_password"), "rset:way:password"), _row(t("btn_rsetup_key"), "rset:way:key"),
        _row(t("btn_rsetup_console"), "rset:way:console"), _row(t("btn_cancel"), "admin:relays"))


# ── what is asked before the run ─────────────────────────────────────────────
def address_screen(setup: Setup, public_key: str) -> tuple[str, InlineKeyboardMarkup]:
    """*public_key*: the bot's, shown first on the way by it."""
    if setup.way != rs.KEY:
        return f"{title_of(setup)}\n\n{t('rsetup_ask_address')}", _keyboard(_cancel(setup))
    return (f"{title_of(setup)}\n\n{t('rsetup_key_first', pub=code(public_key))}\n\n{t('rsetup_ask_address')}",
            _keyboard([InlineKeyboardButton(text=t("btn_rsetup_copy_key"), copy_text=CopyTextButton(text=public_key))], _cancel(setup)))


def access_keyboard(setup: Setup, report: AccessReport) -> InlineKeyboardMarkup:
    """Nobody reached the server: the same address, the port SSH answers on, another address."""
    base = f"rset:{setup.id}"
    return _keyboard(
        *([_row(t("btn_relay_access_port", port=report.other_port), f"{base}:port:{report.other_port}")] if report.other_port else []),
        _row(t("btn_relay_access_again"), f"{base}:again"), _row(t("btn_relay_access_other_address"), f"{base}:addr"), _cancel(setup))


def _keys(setup: Setup, keys: Sequence[OperatorKey]) -> str:
    """Whoever holds one of them is root on the new server: each is named in the plan."""
    lines = [t("rsetup_plan_keys_changed"), ""] if setup.confirmed and setup.keys != [k.line for k in keys] else []
    lines += [t("rsetup_plan_keys", count=len(keys))]
    lines += [f"• {k.label} {code(k.fingerprint)}, {h(k.comment) if k.comment else t('rsetup_plan_key_unnamed')}" for k in keys]
    return "\n".join([*lines, t("rsetup_plan_keys_note")])


def question(setup: Setup, public_key: str, keys: Sequence[OperatorKey] = ()) -> tuple[str, InlineKeyboardMarkup]:
    """The screen of a stage before the run. *keys*: the plan's (RelaySetup.plan_keys)."""
    base, title = f"rset:{setup.id}", title_of(setup)
    if setup.stage == rs.ADDRESS:
        return address_screen(setup, public_key)
    if setup.stage == rs.OPERATOR:
        return f"{title}\n\n{t('rsetup_ask_operator')}", _keyboard(_cancel(setup))
    if setup.stage == rs.HOST_KEY:
        if not setup.host_key:
            return f"{title}\n\n{t('rsetup_host_key_none', ssh=_ssh(setup))}", _keyboard(_row(t("btn_rsetup_retry"), f"{base}:look"), _cancel(setup))
        return (f"{title}\n\n{t('rsetup_host_key', ssh=_ssh(setup), fingerprint=code(setup.fingerprint))}",
                _keyboard(_row(t("btn_rsetup_go_on_key"), f"{base}:ok:{setup.tag}"), _cancel(setup)))
    if setup.stage == rs.SECRET:
        text = t("rsetup_ask_password", ssh=_ssh(setup))
        return f"{title}\n\n{text}", _keyboard(_cancel(setup))
    text = t("rsetup_plan", ssh=_ssh(setup), way=t(f"rsetup_way_{setup.way}"), fingerprint=code(setup.fingerprint), port=HARDEN_SSH_PORT)
    if setup.confirmed and setup.agreed != setup.server:
        text = f"{t('rsetup_plan_server_changed')}\n\n{text}"
    return (f"{title}\n\n{text}\n\n{_keys(setup, keys)}",
            _keyboard(_row(t("btn_rsetup_install"), f"{base}:go:{setup.plan_tag([k.line for k in keys])}"), _cancel(setup)))


# ── the run, a stop, the report ──────────────────────────────────────────────
def _said(word: str, args: dict[str, str], *, need: str = "300") -> str:
    known = {name: h(args.get(name) or "?") for name in _ARGS}
    return t(_WORDS[word], **known, need=h(args.get("need") or need))


def _why(setup: Setup) -> str:
    if setup.why == "problems":
        found = [f"• {_said(str(one['code']) if one['code'] in _WORDS else 'internal', one['args'])}" for one in setup.problems]
        return "\n".join([t("rsetup_problems"), "", *found])
    if setup.why in _WORDS:
        return with_source(_said(setup.why, setup.args), [setup.detail])
    return h(say(setup.detail)) if setup.detail else t("rsetup_error")


def _report(setup: Setup) -> str:
    """What is ready, what is not, the next step."""
    partial = "rsetup_done_partial_udp" if setup.udp is False else "rsetup_done_partial_tcp" if setup.tcp is False else "rsetup_done"
    lines = [t(partial, name=h(setup.name)), ""]
    if setup.udp is None and setup.via:
        lines.append(t("rsetup_done_udp_unknown"))
    lines.append(t({False: "rsetup_done_agent_only", True: "rsetup_done_shell", None: "rsetup_done_shell_unknown"}[setup.shell]))
    for step in ("keyonly", "harden"):
        failed = setup.failed.get(step)
        text = t(f"rsetup_done_{step}_failed") if failed is not None else t(f"rsetup_done_{step}", port=HARDEN_SSH_PORT)
        lines.append(with_source(text, [failed]) if failed else text)
    if setup.names is not None and setup.ip:
        lines.append(t("rsetup_done_name" if setup.names else "rsetup_done_name_none", host=code(setup.host), ip=code(setup.ip),
                       now=code(", ".join(setup.names))) + ("" if setup.zone else f" {t('rsetup_done_name_by_hand')}"))
    if setup.renewed == "lost":
        lines.append(t("rsetup_password_lost"))
    if setup.way == rs.PASSWORD:
        lines += ["", t("rsetup_done_change_password_open" if "keyonly" in setup.failed else "rsetup_done_change_password")]
    return "\n".join([*lines, "", t("rsetup_done_next")])


def _footer(setup: Setup) -> str:
    if setup.stage == rs.DONE:
        return _report(setup)
    if setup.stage == rs.ENDED:
        left = t(f"rsetup_ended_{setup.left}" if setup.left in (rs.INSTALLED, rs.NO_UFW) else f"rsetup_left_{setup.left}")
        return f"{t('rsetup_ended')} {left}"
    if setup.stage == rs.STOPPED:
        lost = f"\n\n{t('rsetup_password_lost')}" if setup.renewed == "lost" else ""
        return f"{_why(setup)}\n\n{t(f'rsetup_left_{setup.left}')}{lost}"
    return t("rsetup_run_note")


def run_view(setup: Setup) -> tuple[str, list[Step], str]:
    """The run for bot/progress.py: the title, the steps, the footer."""
    steps = []
    for name in rs.STEPS:
        step = Step(name, t(f"rsetup_step_{name}"))
        if name in setup.done:
            step.state = "fail" if name in setup.failed else "ok"
        elif name == setup.step and setup.stage in (rs.RUN, rs.STOPPED):
            step.state = "run" if setup.stage == rs.RUN else "fail"
            if setup.stage == rs.RUN and setup.doing in _SUB:
                step.note = t(_SUB[setup.doing], port=HARDEN_SSH_PORT)
        steps.append(step)
    return title_of(setup), steps, _footer(setup)


def _stop_rows(setup: Setup) -> list[list[InlineKeyboardButton]]:
    base, why = f"rset:{setup.id}", setup.why
    retry, other = _row(t("btn_rsetup_retry"), f"{base}:on"), _row(t("btn_rsetup_other_password"), f"{base}:pw")
    to_key, to_password = _row(t("btn_rsetup_to_key"), f"{base}:re:key"), _row(t("btn_rsetup_to_password"), f"{base}:re:password")
    console = _row(t("btn_rsetup_console"), f"{base}:con")
    if why in ("relay_ssh_bad_password", "relay_ssh_password_expired"):
        return [other, to_key, console] if setup.way == rs.PASSWORD else [retry, to_password, console]
    if why == "keys":
        return [_row(t("btn_rsetup_new_plan"), f"{base}:on")]
    if why == "password":
        return [other]
    if why == "relay_ssh_password_disabled":
        return [to_key, console]
    if why == "relay_ssh_root_disabled":
        return [retry, to_key if setup.way == rs.PASSWORD else to_password, console]
    if why in ("relay_ssh_key_refused", "agent_there"):
        return [retry, to_password, console] if setup.relay_id is None and not setup.keyed else [retry]
    if why == "relay_ssh_host_key_changed":
        return [_row(t("btn_rsetup_from_address"), f"{base}:re:{setup.way}")]
    if why == "problems":
        ufw = any(one["code"] == "ufw" for one in setup.problems)
        return [*([_row(t("btn_rsetup_ufw"), f"{base}:ufw")] if ufw else []), retry]
    log = setup.keyed and setup.step == "install" and why not in ("lost", "unit")
    return [retry, *([_row(t("btn_wizard_log"), f"{base}:log")] if log else [])]


def run_keyboard(setup: Setup) -> InlineKeyboardMarkup:
    base = f"rset:{setup.id}"
    if setup.stage == rs.RUN:
        return _keyboard()
    if setup.stage == rs.STOPPED and setup.why == "ufw_back" and (setup.keyed or setup.asked):
        # «⏹ Закончить» stopped here.
        return _keyboard(_row(t("btn_rsetup_retry"), f"{base}:end"), _row(t("btn_rsetup_end_no_ufw"), f"{base}:end:any"))
    if setup.stage == rs.STOPPED:
        return _keyboard(*_stop_rows(setup), _row(t("btn_rsetup_end"), f"{base}:end"))
    if setup.stage == rs.DONE and setup.relay_id is not None:
        return with_ok(_keyboard(
            _row(t("btn_rsetup_subscriptions"), f"srv:subs:{setup.relay_id}:on"),
            *([_row(t("btn_rsetup_fix_name"), f"{base}:dns")] if setup.names is not None and setup.zone and setup.ip else []),
            *([_row(t("btn_rsetup_keyonly"), f"{base}:kl")] if "keyonly" in setup.failed else []),
            *([_row(t("btn_relay_harden"), f"rhard:go:{setup.relay_id}")] if "harden" in setup.failed else []),
            _row(t("btn_relay_page"), f"admin:relay:{setup.relay_id}")))
    return with_ok(_keyboard(_row(t("btn_relays_back"), "admin:relays")))


def open_row(setup: Setup) -> list[InlineKeyboardButton]:
    """In «🛰 Relay»: the way back to an installation that is not over."""
    return _row(t("btn_rsetup_open", icon=ICONS.get(setup.stage, "✏️"), name=setup.name), "rset:open")


def new_password_text(setup: Setup, password: str) -> str:
    return t("rsetup_new_password", ssh=_ssh(setup), password=code(password))
