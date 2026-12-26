"""Texts of «🛡 Отказоустойчивость» (docs/failover.md; bot/handlers/admin_resilience.py): the one
screen, «⚙️ Дополнительно», the plans and the drill. The DNS names' own texts: bot/fallback.py."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from bot.fallback import addresses_line, direct_line, origin_line, proxy_line, sub_header_line, token_line
from bot.handlers.common import service_error_text
from i18n import t
from models.dto import Relay
from models.failover_settings import FailoverSettings
from services.failover_outlook import Facts, Line, outlooks
from services.failover_start import Need, backup_line
from services.fallback import PROXY_TITLES, FallbackOverview
from services.relay_drill import DrillOption, DrillReport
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
from services.relay_failover_monitor import RuReport, upstream_text
from services.relay_health import stage_text
from services.relay_net import since_text
from utils.display_time import DATETIME, DATETIME_S, when
from utils.formatting import code, h

STATUSES = ("failing", "network", "waiting", "dead", "switch_failed")
# Servers whose «если упадёт» is written out; the message has to fit into one of Telegram's.
MAX_SHOWN = 8


@dataclass(frozen=True, slots=True)
class Screen:
    """Everything the section shows, read once."""

    failover: Overview
    dns: FallbackOverview
    facts: Facts
    checks: RuReport | None = None
    drill: DrillReport | None = None
    # What it waits for before it switches itself on, or on completely (services/failover_start.py).
    needs: tuple[Need, ...] = ()

    @property
    def state(self) -> str:
        overview = self.failover
        return state_key(overview.settings, dns_ready=overview.dns_ready, internal=bool(overview.internal))

    @property
    def waits(self) -> bool:
        """The bot will do the rest by itself: not everything is on, and not by the admin's «⏹»."""
        return self.state not in ("ft_state_on", "ft_state_off")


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


# ── the state ─────────────────────────────────────────────────────────────────


def state_key(config: FailoverSettings, *, dns_ready: bool, internal: bool) -> str:
    """One word for both halves: what the relays in Russia do, what the bot does with the names."""
    if not config.enabled and not config.dns:
        return "ft_state_off" if config.off else "ft_state_waiting"
    if config.dns and dns_ready:
        return "ft_state_on" if config.enabled or not internal else "ft_state_half_names"
    return "ft_state_no_dns" if not dns_ready else "ft_state_half_relays"


def relays_list_line(overview: Overview, dns: FallbackOverview) -> str:
    """The section in one line, for the list of relays."""
    if dns.state == "partial":
        line = t("ft_line_partial", count=len(dns.pending))
    elif dns.mode_on:
        line = t("ft_line_away", spare=h(dns.spare.name if dns.spare is not None else "—"))
    else:
        line = t({"ft_state_on": "ft_line_on", "ft_state_off": "ft_line_off", "ft_state_waiting": "ft_line_waiting"}.get(
            state_key(overview.settings, dns_ready=overview.dns_ready, internal=bool(overview.internal)), "ft_line_half"))
    return line + (" " + t("ft_line_unknown", count=len(overview.unknown)) if overview.unknown else "")


def _names_now(dns: FallbackOverview) -> str:
    if dns.state == "partial":
        return t("ft_now_names_partial", count=len(dns.pending))
    if not dns.names:
        return t("ft_now_names_none")
    if dns.mode_on:
        return t("ft_now_names_spare", count=len(dns.names), spare=h(dns.spare.name if dns.spare is not None else "—"),
                 at=h(when(dns.mode_at, DATETIME) if dns.mode_at else "?"))
    return t("ft_now_names_main", count=len(dns.names))


def path_line(relay: Relay, facts: Facts) -> str:
    """Where the relay's traffic goes NOW, by the address it forwards to."""
    path, common = facts.path(relay), {"icon": role_icon(relay), "name": h(relay.name)}
    if path.address is None:
        return t("ft_now_no_data", **common)
    if path.to_main:
        return t("ft_now_direct", ip=code(path.address), **common)
    if path.via is not None:
        return t("ft_now_via", via=h(path.via.name), ip=code(path.address), **common)
    return t("ft_now_elsewhere", ip=code(path.address), **common)


def _relay_now(relay: Relay, facts: Facts) -> list[str]:
    lines = [path_line(relay, facts)]
    state = failover_state(failover_report(relay)) if relay.internal else None
    return lines if state is None else [*lines, *relay_trouble_lines(state)]


def relay_trouble_lines(state: FailoverState) -> list[str]:
    """What the relay itself reports next to its way: a drill, a dead server, a failed switch."""
    lines = []
    if state.drill is not None and state.drill.ended is None and not state.on_main:
        lines.append(t("ft_now_drill"))
    if state.status in STATUSES:
        lines.append(t(f"rf_status_{state.status}"))
    if state.error:
        lines.append(f"⚠️ {h(say(state.error))}")
    if not state.conntrack:
        lines.append(t("rf_no_conntrack"))
    return ["   " + line for line in lines]


def last_switch_line(relay: Relay, state: FailoverState | None) -> str | None:
    if state is None or state.switched_at is None:
        return None
    if state.switched_reason == "drill":
        why = t("rf_why_drill")
    elif not state.switched_auto:
        why = t("rf_why_admin")
    else:
        why = stage_text(state.switched_stage) if state.switched_stage else t("rf_why_back")
    return t("rf_relay_last_switch", name=h(relay.name), at=since_text(state.switched_at), why=why,
             before=upstream_text(state.switched_from), after=upstream_text(state.switched_to))


def _outlook_line(line: Line) -> str:
    params = {key: h(str(value)) for key, value in line.params.items()}
    return ("⚠️ " if line.warn else "• ") + t(line.key, **params)


def outlook_lines(facts: Facts) -> list[str]:
    """«Если упадёт main / he2 / ru1, то …»."""
    found: list[str] = []
    every = outlooks(facts)
    for item in every[:MAX_SHOWN]:
        found += ["", t("ft_if_main") if item.relay is None else t("ft_if_relay", name=h(item.relay.name)),
                  *(_outlook_line(line) for line in item.lines)]
    if len(every) > MAX_SHOWN:
        found += ["", t("ft_if_more", count=len(every) - MAX_SHOWN)]
    return found


def order_line(facts: Facts) -> str | None:
    names = [h(r.name) + (t("ft_order_dead") if facts.alive.get(r.id) is False else "") for r in facts.external]
    return t("ft_order", names=" → ".join(names)) if names else None


def drill_line(report: DrillReport) -> str:
    return t("ft_drill_last_ok" if report.ok else "ft_drill_last_bad", at=h(when(report.at, DATETIME)), name=h(report.relay),
             spare=h(report.spare))


def needs_lines(needs: Sequence[Need]) -> list[str]:
    """«Включится само, когда: …»."""
    return [t("ft_when"), *(f"• {need.text}" for need in needs)] if needs else [t("ft_soon")]


def screen_text(screen: Screen, notice: str | None = None) -> str:
    """The section's screen."""
    overview, facts = screen.failover, screen.facts
    lines = [notice, ""] if notice else []
    lines.append(t("ft_title"))
    if not facts.relays:
        return "\n".join([*lines, "", t("ft_nobody")])
    lines.append(t(screen.state))
    if screen.waits:
        lines += needs_lines(screen.needs)
    for relay, country in overview.unknown:
        lines += ["", t("rf_unknown_relay", label=h(relay.label), name=code(relay.name), country=h(country or "?"))]
    if overview.unknown:
        lines.append(t("rf_unknown_ask"))
    lines += ["", t("ft_now_title"), _names_now(screen.dns)]
    for relay in (*facts.internal, *facts.external):
        lines += _relay_now(relay, facts)
    for row in overview.names:
        if row.moved:
            lines.append(t("rf_name_away", name=code(row.name), ip=code(row.ipv4 or "?"),
                           at=h(when(row.applied_at, DATETIME_S) if row.applied_at else "?")))
        if row.last_error:
            lines.append(t("rf_name_failed", name=code(row.name), error=h(say(row.last_error))))
    lines += outlook_lines(facts)
    order = order_line(facts)
    tail = [order] if order else []
    if screen.checks is not None:
        bad, by = len(screen.checks.problems), h(screen.checks.by)
        tail.append(t("rf_line_checks_bad", count=bad, by=by) if bad else t("rf_line_checks_ok", by=by))
    if screen.drill is not None:
        tail.append(drill_line(screen.drill))
    if screen.dns.proxy_notice:
        tail.append(t("fb_proxy_notice_pending", proxies=h(", ".join(PROXY_TITLES[k] for k in screen.dns.proxy_notice))))
    return "\n".join([*lines, "", *tail] if tail else lines)


def more_text(screen: Screen, notice: str | None = None) -> str:
    """«⚙️ Дополнительно»: the thresholds, the names, the token, the addresses, what goes through
    the relays."""
    overview, dns = screen.failover, screen.dns
    lines = [notice, ""] if notice else []
    lines += [t("ft_more_title"), "", settings_line(overview.settings)]
    lines += [line for relay in overview.internal if (line := last_switch_line(relay, failover_state(failover_report(relay)))) is not None]
    lines += ["", t("ft_more_names"), _names_now(dns), token_line(dns), origin_line(dns), addresses_line(dns)]
    if not overview.dns_ready or not dns.names:
        lines.append(t("ft_more_setup"))
    backup = backup_line(overview.settings, host=overview.backup_host, uncovered=overview.uncovered, cert_known=overview.cert_known)
    lines += ["", t("ft_more_addresses"), direct_line(dns), backup, sub_header_line(dns)]
    lines += [proxy_line(kind, endpoint) for kind, endpoint in dns.proxies]
    if overview.settings.proxy:
        lines.append(t("rf_line_proxy_on", name=code(overview.proxy_name or "—")))
    return "\n".join(lines)


def settings_line(config: FailoverSettings) -> str:
    return t("rf_numbers_line", fails=config.fails, window=duration(config.window), interval=duration(config.interval),
             back=t("rf_back_after", after=duration(config.back)) if config.back else t("rf_back_off"))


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
        lines += ["", "⛔ " + t(plan.problem), t("rf_plan_later")]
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


# ── «🧪 Учебная проверка» ──────────────────────────────────────────────────────


def drill_text(options: Sequence[DrillOption], last: DrillReport | None) -> str:
    """What it does, who cannot take part and why, how the last one went."""
    lines = [t("drill_title"), "", t("drill_intro")]
    blocked = [o.block for o in options if o.block is not None]
    if blocked:
        lines += ["", *("⛔ " + t(b.key, **_shown(b.params)) for b in blocked)]
    if not options:
        lines += ["", t("drill_nobody")]
    if last is not None:
        lines += ["", drill_line(last)]
    return "\n".join(lines)


def _shown(params: Mapping[str, object]) -> dict[str, str]:
    return {key: h(str(value)) for key, value in params.items()}


def drill_steps(relay: str, spare: str) -> list[tuple[str, str]]:
    return [("switch", t("drill_step_switch", name=relay, spare=spare)), ("traffic", t("drill_step_traffic")),
            ("wait", t("drill_step_wait")), ("back", t("drill_step_back", name=relay))]


def drill_report_text(report: DrillReport) -> str:
    """The report: what was checked, then what it means."""
    names = {"name": h(report.relay), "spare": h(report.spare)}
    # Nothing is wrong with the spare: the drill was cut short, or nobody watched it.
    half = report.trouble in ("stopped", "unseen") and report.returned is True
    lines = [t("drill_ok" if report.ok else "drill_half" if half else "drill_bad", **names), ""]
    if report.trouble == "not_started":
        lines.append("❌ " + t("drill_not_started", **names))
    else:
        lines.append(("✅ " if report.switched else "❌ ") + t("drill_done_switch" if report.switched else "drill_no_switch", **names))
        if report.traffic is not None:
            lines.append(("✅ " if report.traffic else "❌ ") + t("drill_done_traffic" if report.traffic else "drill_no_traffic", **names))
        if report.ms is not None and not report.stage:
            lines.append("✅ " + t("drill_done_data", ms=report.ms, **names))
        if report.udp is not None and not report.stage:
            lines.append(("✅ " if report.udp else "⚠️ ") + t("drill_done_udp" if report.udp else "drill_no_udp", **names))
        if report.trouble in ("backup", "main_dead", "stopped", "lost", "unseen"):
            lines.append(("⚠️ " if report.trouble in ("stopped", "unseen") else "❌ ") + t(
                f"drill_trouble_{report.trouble}", why=stage_text(report.stage), **names))
        if report.returned is not None:
            lines.append(("✅ " if report.returned else "❌ ") + t("drill_done_back" if report.returned else "drill_no_back", **names))
    if report.error:
        lines.append(t("drill_error", error=h(say(report.error))))
    away = report.returned is False or report.trouble in ("lost", "main_dead")
    lines += ["", t("drill_means_ok" if report.ok else "drill_means_half" if half else "drill_means_away" if away else "drill_means_bad",
                    **names)]
    return "\n".join(lines)
