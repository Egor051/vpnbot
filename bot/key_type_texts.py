"""What «🔧 Свои типы ключей» says (bot/handlers/admin_key_types.py, admin_key_type_sources.py).

docs/key-types.md. A setting is shown by its name with the technical one in brackets; an empty one
as «обычное» with what that means.
"""

from __future__ import annotations

from collections.abc import Sequence

from bot.handlers.common import service_error_text
from bot.keyboards.admin_key_types import setting_title
from config.settings import Settings
from i18n import t
from services.key_titles import member_title
from services.key_type_document import value_word
from services.key_type_import import Imported
from services.key_types import (
    FINGERPRINT,
    KEEP_ALIVE,
    MODE,
    PADDING,
    POST_BYTES,
    SETTINGS,
    SPIDER_X,
    XMUX,
    OwnType,
    ServerLimits,
    settings_of,
    warnings_of,
)
from services.key_types_admin import TypeUsage
from services.template_document import Change
from utils.formatting import code, h

_VALUE_SHOWN = 60
_NAMES_SHOWN = 15


def _short(text: str, limit: int = _VALUE_SHOWN) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _named(name: str) -> str:
    """«Режим (mode)»."""
    return f"{h(setting_title(name))} ({code(name.removeprefix(XMUX))})"


# ── the list and a type ──────────────────────────────────────────────────────


def types_text(rows: Sequence[tuple[OwnType, int]]) -> str:
    lines = [t("kt_menu_title"), "", t("kt_menu_intro"), ""]
    lines += [t("kt_menu_row", name=h(own.name), base=h(member_title(own.base)), who=t(f"tpl_vis_{own.visibility}"), keys=keys)
              for own, keys in rows] or [t("kt_menu_empty")]
    return "\n".join(lines)


def usual_text(own: OwnType, name: str, settings: Settings) -> str:
    """What a setting that is not there means for the keys of this type."""
    if name == FINGERPRINT:
        return t("kt_usual_fingerprint")
    if name == SPIDER_X:
        return t("kt_usual_spiderx")
    if name == MODE:
        return t("kt_usual_mode", mode=code(settings.xray_xhttp_mode))
    if name.startswith(XMUX) and name != KEEP_ALIVE and any(other.startswith(XMUX) for other in own.settings):
        return t("kt_usual_unlimited")
    return t("kt_usual_client")


def _value(own: OwnType, name: str, settings: Settings) -> str:
    value = own.settings.get(name)
    return f"<b>{h(value_word(value))}</b>" if value is not None else t("kt_usual", what=usual_text(own, name, settings))


def locked_text(base: str, settings: Settings) -> list[str]:
    """«🔒 Задаёт сервер»: what a link says that a type cannot change, as main has it."""
    if base == "hysteria2":
        said = {"address": settings.hysteria2_host, "port": settings.hysteria2_port, "sni": settings.hysteria2_sni}
    else:
        own_short_id = settings.xray_manage_short_ids and base == "xray_tcp"
        said = {
            "address": settings.xray_public_host, "port": settings.xray_public_port, "sni": settings.xray_sni,
            "pbk": settings.xray_reality_public_key,
            "short_id": t("kt_locked_each") if own_short_id else settings.xray_short_id,
            **({"flow": settings.xray_flow} if base == "xray_tcp" else {"path": settings.xray_xhttp_path}),
        }
    return [t("kt_locked_title"), *(f"• {t(f'kt_locked_{name}')}: {code(_short(str(value), 100)) if value else t('none')}"
                                    for name, value in said.items()), t("kt_locked_why")]


def card_text(own: OwnType, usage: TypeUsage, settings: Settings, example: str | None) -> str:
    """The card. *example*: the name a sample key of it gets now, for a type with a name template."""
    name = code(own.name_template) if own.name_template else t("kt_name_style")
    lines = [
        t("kt_card", name=h(own.name), base=h(member_title(own.base)), who=t(f"tpl_vis_{own.visibility}"), client=name),
        *([t("kt_card_example", name=code(example))] if example else []),
        t("kt_card_usage", keys=usage.keys, subscriptions=usage.subscriptions, singles=usage.singles, templates=len(usage.templates)),
        "",
    ]
    if own.damaged:
        lines += [t("kt_card_damaged"), ""]
    names = settings_of(own.base)
    if names:
        lines += [t("kt_card_settings"), *(f"• {_named(name)}: {_value(own, name, settings)}" for name in names)]
    else:
        lines.append(t("kt_card_no_settings"))
    lines += warnings_text(own, settings)
    return "\n".join([*lines, "", *locked_text(own.base, settings)])


def warnings_text(own: OwnType, settings: Settings) -> list[str]:
    return [f"⚠️ {t(key)}" for key in warnings_of(own.base, own.settings, settings.xray_xhttp_mode)]


# ── one setting ──────────────────────────────────────────────────────────────


def range_limits(name: str, limits: ServerLimits) -> tuple[int, int]:
    """Between what a number of the setting *name* may be on this server."""
    setting = SETTINGS[name]
    if name == PADDING:
        return limits.padding
    return setting.low, limits.post_bytes if name == POST_BYTES else setting.high


def setting_text(own: OwnType, name: str, settings: Settings, limits: ServerLimits) -> str:
    setting = SETTINGS[name]
    lines = [f"<b>{h(setting_title(name))}</b> ({code(name)})", "", t(f"kt_about_{name.rpartition('.')[2].lower()}"), "",
             t("kt_now", value=_value(own, name, settings))]
    if name == MODE and limits.modes != setting.words:
        lines += ["", t("kt_mode_limited", mode=code(limits.mode), known=", ".join(code(mode) for mode in limits.modes))]
    if setting.kind in ("range", "number"):
        low, high = range_limits(name, limits)
        lines += ["", t(f"kt_ask_{setting.kind}", low=low, high=high)]
    elif setting.kind == "path":
        lines += ["", t("kt_ask_path")]
    return "\n".join(lines)


# ── a difference ─────────────────────────────────────────────────────────────


def changes_text(changes: Sequence[Change]) -> list[str]:
    lines = []
    for change in changes:
        label = _named(change.name) if change.name in SETTINGS else h(t(f"kt_label_{change.name}"))
        empty = t("kt_empty_setting" if change.name in SETTINGS else "kt_name_style")
        old, new = (code(_short(value)) if value else empty for value in (change.old, change.new))
        lines.append(t("tpl_doc_diff_field", name=label, old=old, new=new))
    return lines


def reach_text(usage: TypeUsage, *, shown: bool) -> list[str]:
    """Whom a save reaches. *shown*: a client gets something new from it."""
    if not usage.keys:
        return []
    if not shown:
        return [t("kt_reach_nobody")]
    return [
        *([t("kt_reach_subscriptions", count=usage.subscriptions)] if usage.subscriptions else []),
        *([t("kt_reach_singles", count=usage.singles)] if usage.singles else []),
    ]


def difference_text(
    new: OwnType, changes: Sequence[Change], usage: TypeUsage, settings: Settings, *, shown: bool, stale: bool = False,
) -> str:
    """«Было → стало», the warnings of what comes out of it, whom it reaches."""
    blocks = [t("tpl_doc_stale")] if stale else []
    blocks.append("\n".join([t("tpl_doc_diff_title", name=h(new.name)), "", *changes_text(changes)]))
    for block in (warnings_text(new, settings), reach_text(usage, shown=shown)):
        if block:
            blocks.append("\n".join(block))
    return "\n\n".join(blocks)


def new_type_text(new: OwnType, settings: Settings) -> str:
    """A type that a text asks for and that is not there yet."""
    names = [name for name in settings_of(new.base) if name in new.settings]
    lines = [t("kt_new_title", name=h(new.name)), "",
             t("kt_new_fields", base=h(member_title(new.base)), who=t(f"tpl_vis_{new.visibility}"),
               client=code(new.name_template) if new.name_template else t("kt_name_style")),
             *(f"• {_named(name)}: {code(value_word(new.settings[name]))}" for name in names)]
    if not names:
        lines.append(t("kt_all_usual"))
    return "\n".join([*lines, *warnings_text(new, settings)])


# ── an import ────────────────────────────────────────────────────────────────


def _names(names: Sequence[str]) -> str:
    shown = ", ".join(code(name) for name in names[:_NAMES_SHOWN])
    return shown + (f" {t('kt_imp_more', count=len(names) - _NAMES_SHOWN)}" if len(names) > _NAMES_SHOWN else "")


def import_text(found: Imported) -> str:
    """What was taken from a link or a JSON, what our server decides and what it does not have. The
    names of the fields only: somebody's address and UUID are not repeated."""
    taken = [f"• {_named(name)}: {code(_short(value_word(value)))}" for name, value in found.settings.items()]
    blocks = [t("kt_imp_title", base=h(member_title(found.base))),
              "\n".join([t("kt_imp_taken"), *(taken or [t("kt_all_usual")])])]
    if found.refused:
        blocks.append("\n".join([t("kt_imp_refused"), *(f"• {h(service_error_text(refused.error))}" for refused in found.refused)]))
    if found.skipped:
        blocks.append(f"{t('kt_imp_skipped')}\n{_names(found.skipped)}")
    if found.unsupported:
        blocks.append(f"{t('kt_imp_unsupported')}\n{_names(found.unsupported)}")
    return "\n\n".join(blocks)
