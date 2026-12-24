"""Texts of «🧭 Роли и failover» (docs/relay-roles.md; bot/handlers/admin_relay_roles.py)."""

from __future__ import annotations

from collections.abc import Sequence

from bot.handlers.common import service_error_text
from i18n import t
from models.dto import Relay
from models.failover_settings import FailoverSettings
from services.service_text import say
from services.relay_failover import (
    ROLE_ICONS,
    FailoverPlan,
    FailoverState,
    Overview,
    RelayOutcome,
    RelayPlan,
    failover_report,
    failover_state,
)
from services.relay_failover_monitor import RuReport, upstream_text, upstreams_text
from services.relay_health import stage_text
from services.relay_net import since_text
from utils.display_time import DATETIME_S, when
from utils.formatting import code, h

STATUSES = ("ok", "failing", "network", "waiting", "dead", "switch_failed")


def role_icon(relay: Relay) -> str:
    return ROLE_ICONS.get(relay.location, ROLE_ICONS[None])


def duration(seconds: int) -> str:
    """180 → «3 мин», 3600 → «1 ч»."""
    if seconds and seconds % 3600 == 0:
        return t("rf_hours", n=seconds // 3600)
    return t("rf_minutes", n=seconds // 60)


def number_text(key: str, value: int) -> str:
    """A threshold's value as its button shows it."""
    if key == "fails":
        return str(value)
    return t("rf_back_off") if key == "back" and value == 0 else duration(value)


def mode_line(relays: Sequence[Relay]) -> str:
    """The topology in one line: only external relays (as before), or internal ones too."""
    unknown = sum(relay.location is None for relay in relays)
    line = t("rf_mode_internal") if any(r.enabled and r.internal for r in relays) else t("rf_mode_legacy")
    return line + (" " + t("rf_mode_unknown", count=unknown) if unknown else "")


def internal_lines(relay: Relay, state: FailoverState | None, *, enabled: bool) -> list[str]:
    lines = [f"🏠 <b>{h(relay.label)}</b> ({code(relay.name)})"]
    if state is None:
        lines.append("   " + (t("rf_relay_not_yet") if enabled else t("rf_relay_on_main")))
        return lines
    status = t(f"rf_status_{state.status}") if state.status in STATUSES else h(state.status or "?")
    lines.append("   " + t("rf_relay_now", current=upstream_text(state.current), status=status, at=since_text(state.at)))
    lines.append("   " + upstreams_text(state))
    if state.switched_at is not None:
        why = t("rf_why_admin") if not state.switched_auto else (
            stage_text(state.switched_stage) if state.switched_stage else t("rf_why_back"))
        lines.append("   " + t("rf_relay_last_switch", at=since_text(state.switched_at), why=why,
                               before=upstream_text(state.switched_from), after=upstream_text(state.switched_to)))
    if state.error:
        lines.append(f"   ⚠️ {h(say(state.error))}")
    if not state.conntrack:
        lines.append("   " + t("rf_no_conntrack"))
    return lines


def settings_line(config: FailoverSettings) -> str:
    return t("rf_numbers_line", fails=config.fails, window=duration(config.window), interval=duration(config.interval),
             back=t("rf_back_after", after=duration(config.back)) if config.back else t("rf_back_off"))


def screen_text(overview: Overview, checks: RuReport | None, notice: str | None = None) -> str:
    """The section's screen."""
    config = overview.settings
    lines = [notice, ""] if notice else []
    lines += [t("rf_title"), "", t("rf_mode_legacy") if overview.legacy else t("rf_mode_internal")]
    for relay, country in overview.unknown:
        lines.append(t("rf_unknown_relay", label=h(relay.label), name=code(relay.name), country=h(country or "?")))
    if overview.unknown:
        lines += [t("rf_unknown_ask")]
    if not overview.legacy:
        lines += ["", t("rf_internal_title")]
        for relay in overview.internal:
            lines += internal_lines(relay, failover_state(failover_report(relay)), enabled=config.enabled)
    if overview.external:
        lines += ["", t("rf_external_title")]
        lines += [f"{n}. 🌍 <b>{h(relay.label)}</b> ({code(relay.name)})" + (t("rf_acting_mark") if overview.acting is not None and overview.acting.id == relay.id else "")
                  for n, relay in enumerate(overview.external, start=1)]
    if not overview.internal and not overview.external:
        return "\n".join([*lines, "", t("rf_nobody")])
    lines += ["", t("rf_line_failover_on") if config.any_on else t("rf_line_failover_off"), settings_line(config)]
    if config.any_on and not config.dns:
        lines.append(t("rf_line_dns_off"))
    if overview.legacy:
        return "\n".join(lines)
    lines.append(t("rf_line_proxy_on", name=code(overview.proxy_name or "—")) if config.proxy else t("rf_line_proxy_off"))
    if config.backup:
        if overview.backup_host is None and overview.uncovered is not None:
            lines.append(t("rf_line_backup_uncovered" if overview.cert_known else "rf_line_backup_unread",
                           host=code(overview.uncovered)))
        else:
            lines.append(t("rf_line_backup_on", host=code(overview.backup_host)) if overview.backup_host
                         else t("rf_line_backup_none"))
    else:
        lines.append(t("rf_line_backup_off"))
    for row in overview.names:
        if row.moved:
            lines.append(t("rf_name_away", name=code(row.name), ip=code(row.ipv4 or "?"),
                           at=h(when(row.applied_at, DATETIME_S) if row.applied_at else "?")))
        if row.last_error:
            lines.append(t("rf_name_failed", name=code(row.name), error=h(say(row.last_error))))
    if checks is not None:
        bad = len(checks.problems)
        lines.append(t("rf_line_checks_bad", count=bad, by=h(checks.by)) if bad else t("rf_line_checks_ok", by=h(checks.by)))
    if len(overview.internal) == 1:
        lines += ["", t("rf_single_internal")]
    return "\n".join(lines)


def _ports(tcp: Sequence[int], udp: Sequence[int]) -> str:
    return ", ".join([*(f"{p}/tcp" for p in tcp), *(f"{p}/udp" for p in udp)])


def _plan_line(plan: RelayPlan) -> str:
    line = f"{role_icon(plan.relay)} {code(plan.relay.name)}: "
    if plan.block is not None:
        return line + "⛔ " + t(plan.block.key, **{k: h(str(v)) for k, v in plan.block.params.items()})
    parts = []
    if plan.add_tcp or plan.add_udp:
        parts.append(t("rf_plan_add", ports=_ports(plan.add_tcp, plan.add_udp)))
    if plan.drop_tcp:
        parts.append(t("rf_plan_drop", ports=_ports(plan.drop_tcp, ())))
    if plan.target:
        parts.append(t("rf_plan_target", name=h(plan.target)))
    if plan.upstreams:
        parts.append(t("rf_plan_upstreams", names=" → ".join(upstream_text(name) for name in plan.upstreams)))
    return line + ("; ".join(parts) or t("rf_plan_nothing"))


def plan_text(plan: FailoverPlan, config: FailoverSettings) -> str:
    """What «▶️ Включить» will do, relay by relay."""
    lines = [t("rf_plan_title"), "", *(_plan_line(p) for p in (*plan.external, *plan.internal)), "", settings_line(config)]
    lines += ["", t("rf_plan_dns" if plan.dns else "rf_plan_no_dns")]
    if plan.adds_backup:
        lines += ["", t("rf_plan_backup", host=code(plan.adds_backup)), t("rf_backup_risk")]
        if plan.uncovered:
            lines.append(t("rf_backup_after_reissue", host=code(plan.uncovered)))
    if plan.problem is not None:
        lines += ["", "⛔ " + t(plan.problem)]
    return "\n".join(lines)


def outcomes_text(outcomes: Sequence[RelayOutcome]) -> str:
    """The failures of a run (each is tried again by the bot itself), or «готово»."""
    failed = [o for o in outcomes if not o.ok]
    if not failed:
        return t("rf_done")
    return "\n".join([t("rf_done_partly"), *(
        f"❌ {code(o.relay)}: {h(service_error_text(o.error)) if o.error is not None else '?'}" for o in failed)])


def names_result_text(moved: Sequence[str], failed: Sequence[tuple[str, str]]) -> str:
    lines = [t("rf_names_back", names=h(", ".join(moved)))] if moved else []
    lines += [t("rf_name_failed", name=code(name), error=h(say(error))) for name, error in failed]
    return "\n".join(lines) or t("rf_names_none")
