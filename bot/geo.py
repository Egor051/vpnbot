"""The texts of «📦 Geo-файлы» (docs/geo-files.md)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta

from bot.handlers.common import service_error_text
from i18n import t
from services.errors import ServiceError
from services.geo_admin import OFF, GeoOverview, GeoState, PathCheck, next_moment
from services.geo_files import FILE_NAMES, GEO_KINDS
from services.geo_lookup import Verdict
from services.geo_serving import OwnCategory
from utils.display_time import when, zone
from utils.formatting import code, format_bytes, h

_CATEGORIES_SHOWN = 12
_PROBLEMS_SHOWN = 5
_ENTRIES_SHOWN = 40


def release_date(tag: str) -> str:
    """The release 202612232203 in words: when it was made (its name is a time in UTC)."""
    for form, size in (("%Y%m%d%H%M", 12), ("%Y%m%d", 8)):
        try:
            return when(datetime.strptime(tag[:size], form).replace(tzinfo=UTC)) if len(tag) >= size else tag
        except ValueError:
            continue
    return tag


def _now() -> int:
    return int(datetime.now(UTC).timestamp())


def schedule_text(state: GeoState, now: int | None = None) -> str:
    """How often, and when the next time is."""
    if state.every == OFF:
        return t("geo_every_off")
    return t("geo_schedule", every=t(f"geo_every_{state.every}"), next=when(next_moment(state, now if now is not None else _now())))


def days_of(state: GeoState, now: int | None = None) -> list[tuple[int, str]]:
    """Each weekday (UTC) by what it is called where the admin is, Monday there first."""
    base = datetime.fromtimestamp(next_moment(state, now if now is not None else _now()), UTC)
    days = [base + timedelta(days=i) for i in range(7)]
    named = sorted((day.astimezone(zone().tz).weekday(), day.weekday()) for day in days)
    return [(utc, t(f"geo_day_{local}")) for local, utc in named]


def _number(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def _categories(kind: str, counts: Mapping[str, int]) -> str:
    items = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    shown = ", ".join(f"{h(name)} — {_number(count)}" for name, count in items[:_CATEGORIES_SHOWN])
    more = f", {t('geo_more', count=len(items) - _CATEGORIES_SHOWN)}" if len(items) > _CATEGORIES_SHOWN else ""
    return t("geo_categories", kind=kind, items=shown + more)


def menu_text(overview: GeoOverview) -> str:
    state, serving = overview.state, overview.serving
    lines = [t("geo_title"), "", t("geo_intro"), "", t("geo_on") if state.on else t("geo_off")]
    if state.current:
        sizes = " + ".join(format_bytes(overview.originals[kind]) for kind in GEO_KINDS if kind in overview.originals)
        lines.append(t("geo_original", tag=state.current, date=release_date(state.current), sizes=sizes or t("geo_original_gone")))
    if serving is not None:
        lines += [t("geo_served", files=", ".join(f"{FILE_NAMES[kind]} {format_bytes(serving.files[kind].size)}" for kind in GEO_KINDS),
                    when=when(serving.built_at)),
                  *(_categories(kind, serving.files[kind].categories) for kind in GEO_KINDS)]
    if overview.busy:
        lines.append(t("geo_busy"))
    if state.on:
        lines += ["", t("geo_updates", schedule=schedule_text(state))]
        if state.error:
            lines.append(t("geo_failed", reason=h(t(state.error)) if state.error.startswith("geo_err_source") else t("geo_failed_other")))
    if serving is not None:
        lines.append(t("geo_downloads", items=", ".join(f"{FILE_NAMES[kind]} — {overview.downloads.get(kind, 0)}" for kind in GEO_KINDS)))
    for name, error in overview.problems[:_PROBLEMS_SHOWN]:
        lines += ["", t("geo_problem", name=h(name), text=h(service_error_text(error)))]
    return "\n".join(lines)


def geo_failed_text(error: ServiceError) -> str:
    """To the superadmins: the scheduled update did not work out."""
    return t("geo_notice_failed", reason=h(service_error_text(error)))


def own_text(own: Sequence[OwnCategory]) -> str:
    return "\n\n".join([t("geo_own_title"), t("geo_own_help"), *([] if own else [t("geo_own_none")])])


def own_card_text(item: OwnCategory) -> str:
    lines = [t("geo_own_card", name=h(item.name)), "", t("geo_own_rules", rules=" ".join(code(rule) for rule in item.rules)), ""]
    lines += [f"• {code(entry)}" for entry in item.entries[:_ENTRIES_SHOWN]]
    if len(item.entries) > _ENTRIES_SHOWN:
        lines.append(t("aio_list_more", count=len(item.entries) - _ENTRIES_SHOWN))
    return "\n".join(lines)


def own_difference(new: OwnCategory, old: OwnCategory | None) -> str:
    before, after = dict.fromkeys(old.entries if old is not None else ()), dict.fromkeys(new.entries)
    changes = [f"➖ {code(entry)}" for entry in before if entry not in after]
    changes += [f"{chr(0x2795)} {code(entry)}" for entry in after if entry not in before]
    lines = [t("geo_own_draft", name=h(new.name), count=len(new.entries)), "", *(changes[:_ENTRIES_SHOWN] or [t("geo_own_same")])]
    if len(changes) > _ENTRIES_SHOWN:
        lines.append(t("aio_list_more", count=len(changes) - _ENTRIES_SHOWN))
    if old is None:
        lines += ["", t("geo_own_rules", rules=" ".join(code(rule) for rule in new.rules))]
    return "\n".join(lines)


def check_text(checks: Sequence[PathCheck]) -> str:
    lines = [t("geo_check_title"), ""]
    for check in checks:
        name = t("geo_check_direct") if check.relay is None else t("geo_check_relay", name=h(check.relay))
        failed = next((got for got in check.files.values() if got.failed), None)
        if failed is not None:
            lines.append(f"❌ {name}: {t(f'geo_check_{failed.failed}', status=failed.status)}")
        elif not check.same:
            lines.append(f"❌ {name}: {t('geo_check_other')}")
        else:
            items = ", ".join(t("geo_check_file", file=FILE_NAMES[kind], size=format_bytes(got.size), seconds=f"{got.seconds:.1f}")
                              for kind, got in check.files.items())
            lines.append(f"✅ {name}: {items}")
    if all(check.same for check in checks):
        lines += ["", t("geo_check_good")]
    return "\n".join(lines)


def verdict_text(profile: str, verdict: Verdict) -> str:
    lines = [t("geo_look_result", target=code(verdict.target), way=t(f"rt_way_{verdict.taken.way}")),
             t("geo_look_rule", rule=code(verdict.taken.rule)) if verdict.taken.rule else t("geo_look_rest")]
    if verdict.address:
        lines.append(t("geo_look_address", address=code(verdict.address)))
    elif verdict.addresses:
        lines.append(t("geo_look_addresses", addresses=", ".join(code(address) for address in verdict.addresses[:4])))
    found = verdict.categories
    lines += ["", t("geo_look_categories", items=", ".join(code(name) for name in found[:_CATEGORIES_SHOWN])
                    + (f", {t('geo_more', count=len(found) - _CATEGORIES_SHOWN)}" if len(found) > _CATEGORIES_SHOWN else ""))
              if found else t("geo_look_nowhere"), "", t("geo_look_profile", name=h(profile))]
    if verdict.addresses:
        lines.append(t("geo_look_dns"))
    return "\n".join(lines)


