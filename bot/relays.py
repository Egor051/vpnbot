"""Text of the ONE relay screen (admin panel → «🛰 Relay»; the wizard opens it too).

Kept apart from the handlers so the screens can be rendered and tested without
aiogram, the way ``bot/bundles.py`` does it for subscriptions.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from config.validators import format_ipv4_networks
from i18n import t
from models.dto import RELAY_LOCATIONS, Relay, RelayAgent, RelayPairing
from repositories.relays import RelayUsage
from services.relay_hardening import warning_line as hardening_warning_line
from services.relay_failover import failover_state
from services.relay_failover_monitor import upstream_text
from services.relay_net import net_card_line, since_text
from services.relay_personal_key import card_warning as personal_key_warning
from services.relay_reboot import RebootStatus, format_next, reboot_clock, reboot_days, reboot_status_of
from services.schedule import minute_of
from services.relay_health import LEVEL_ICONS, ProbeResult
from services.relay_pairing import format_port_specs
from services.service_text import say, say_code, service_text
from services.relays import (
    IssuedPairing,
    PairingOutcome,
    RelayOverview,
    RouteInfo,
    agent_uninstalled,
    host_is_ipv4,
    personal_keys_of,
)
from utils.display_time import DATETIME_S, TIME, clock, when
from utils.formatting import code, h

# Renders a probe's one-line reason (the supervisor's ``reason``).
ReasonFn = Callable[[ProbeResult], str]


def until_text(epoch: int) -> str:
    return when(epoch, TIME)


def relay_health_text(probe: ProbeResult | None, reason: ReasonFn | None = None) -> str:
    """The relay's ONE health verdict: icon, reason, time."""
    if probe is None:
        return t("relay_health_none")
    why = reason(probe) if reason is not None else ""
    return t(
        "relay_health_line",
        icon=LEVEL_ICONS.get(probe.level, "⚪️"),
        reason=why,
        time=h(when(probe.checked_at, DATETIME_S)),
    )


def relay_icon(relay: Relay, probe: ProbeResult | None) -> str:
    """⏸ for a relay switched off, else its health icon (⚪️ before the first probe)."""
    if not relay.enabled:
        return "⏸"
    return "⚪️" if probe is None else LEVEL_ICONS.get(probe.level, "⚪️")


def relay_state_text(relay: Relay) -> str:
    return t("relay_state_on") if relay.enabled else t("relay_state_off")


def relay_subs_text(relay: Relay) -> str:
    return t("relay_subs_on") if relay.in_subscriptions else t("relay_subs_off")


def basic_visibility_text(visible: bool) -> str:
    """«👁 в базовых» / «🙈 скрыт в базовых» — a server's visibility in BASIC subscriptions."""
    return t("relay_basic_shown") if visible else t("relay_basic_hidden")


def location_text(relay: Relay) -> str:
    """Where the relay stands (docs/relay-roles.md): internal, external, not chosen yet."""
    return t(f"rf_role_{relay.location}") if relay.location in RELAY_LOCATIONS else t("rf_role_unknown")


def relay_management_text(relay: Relay) -> str:
    """How the relay is managed: «агент vX» or «⚠️ без агента»."""
    agent = relay.agent
    if agent is None:
        return t("relay_managed_none")
    if agent_uninstalled(agent):
        return t("relay_managed_uninstalled")
    return t("relay_managed_agent", version=h(agent.agent_version or "?"))


def pairing_line(pairing: RelayPairing) -> str:
    key = "relay_pending_line_attach" if pairing.kind == "attach" else "relay_pending_line_new"
    return t(key, name=h(pairing.name), until=until_text(pairing.expires_at))


def relays_list_text(
    overviews: Sequence[RelayOverview],
    probes: dict[int, ProbeResult | None],
    *,
    pending: Sequence[RelayPairing] = (),
    reason: ReasonFn | None = None,
    main_basic_visible: bool | None = None,
    basic_has_server: bool = True,
    fallback_line: str | None = None,
) -> str:
    """The relay list: the main server's line (its visibility in BASIC subscriptions,
    when known), one entry per relay (``id`` order), then the codes still waiting.

    *basic_has_server* False adds the warning that BASIC subscriptions currently
    show nothing and are therefore served unfiltered (fail-open).
    """
    lines = [t("relays_title"), "", t("relays_intro")]
    if main_basic_visible is not None:
        lines.extend(["", t("relays_main_line", basic=basic_visibility_text(main_basic_visible))])
    if not basic_has_server:
        lines.extend(["", t("relays_basic_fail_open")])
    if fallback_line:
        lines.extend(["", fallback_line])
    if not overviews and not pending:
        lines.extend(["", t("relays_empty")])
        return "\n".join(lines)
    for overview in overviews:
        relay = overview.relay
        probe = probes.get(relay.id)
        lines.append("")
        lines.append(
            t(
                "relays_list_line",
                icon=relay_icon(relay, probe),
                label=h(relay.label),
                name=code(relay.name),
                host=code(relay.host),
                state=relay_state_text(relay),
                subs=relay_subs_text(relay),
                basic=basic_visibility_text(relay.basic_visible),
                keys=overview.active_keys,
                health=relay_health_text(probe, reason),
                managed=relay_management_text(relay),
            )
        )
    if pending:
        lines.extend(["", t("relays_pending_title")])
        lines.extend(pairing_line(pairing) for pairing in pending)
    return "\n".join(lines)


def _agent_status_lines(agent: RelayAgent) -> list[str]:
    status: dict[str, Any] = dict(agent.last_status or {})
    if not status:
        return [t("relay_agent_status_none")]
    lines = [t("relay_agent_status_at", at=h(when(agent.last_status_at, empty="?")))]
    live = status.get("live_target")
    if live:
        lines.append(t("relay_agent_status_live", target=h(str(live))))
    failover = failover_state(status["failover"]) if isinstance(status.get("failover"), dict) else None
    if failover is not None:
        # It chooses its upstream itself (docs/relay-roles.md): the one in use now.
        lines.append(t("relay_agent_status_upstream", name=upstream_text(failover.current), at=since_text(failover.at)))
    units = status.get("units")
    if isinstance(units, dict):
        lines.append(t("relay_agent_status_units", units=h(", ".join(f"{k} — {say_code('unit_state', v)}" for k, v in sorted(units.items())))))
    check = status.get("check")
    if isinstance(check, dict):
        lines.append(t("relay_agent_status_check", rc=h(str(check.get("rc")))))
    checkout = status.get("checkout")
    if isinstance(checkout, dict) and checkout.get("describe"):
        lines.append(t("relay_agent_status_version", version=h(str(checkout["describe"]))))
    update = status.get("update")
    if isinstance(update, dict) and update.get("state"):
        lines.append(
            t("relay_agent_status_update", state=h(say_code("relay_update", update["state"])),
              message=h(say(service_text(update, "message"))))
        )
    input_status = status.get("input_status")
    if isinstance(input_status, str) and input_status:
        lines.append(t("relay_agent_status_input", status=h(say(input_status))))
    jump = status.get("jump")
    if isinstance(jump, dict) and isinstance(jump.get("open"), list):
        lines.append(t("relay_agent_status_jump", open=h(", ".join(map(str, jump["open"])) or "—")))
    personal = personal_keys_of(status)
    if personal is not None:
        # root's authorized_keys lines without command= (agent 9+); 0 also has the bold warning.
        lines.append(t("relay_agent_status_personal_keys", count=personal))
    lines.extend(reboot_lines(reboot_status_of(status)))
    net = net_card_line(status)
    if net:
        # The relay's DNS and egress (agent 13+): its update is refused while they fail.
        lines.append(net)
    return lines


def _calendar_clock(text: str) -> str:
    """systemd's «HH:MM» (UTC) in the display zone; as given when it is not that."""
    minute = minute_of(text)
    return text if minute is None else clock(minute)


def reboot_current_text(reboot: RebootStatus | None) -> str:
    """This relay's slot of the scheduled reboot in a few words (the reboot screen)."""
    if reboot is None:
        return t("relay_reboot_current_unknown")
    if reboot.offset_min is None or reboot.time is None:
        return t("relay_reboot_current_invalid")
    default = t("relay_agent_status_reboot_default") if reboot.source == "default" else ""
    return t("relay_reboot_current", time=reboot_clock(reboot.offset_min), offset=reboot.offset_min, default=default)


def reboot_lines(reboot: RebootStatus | None) -> list[str]:
    """The card's lines on the scheduled reboot (agent 11+; none from an older agent):
    the slot and the next run as systemd has them, and what is wrong with them."""
    if reboot is None:
        return []
    if reboot.offset_min is None or reboot.time is None:
        return [t("relay_reboot_warn_invalid")]
    default = t("relay_agent_status_reboot_default") if reboot.source == "default" else ""
    if not reboot.installed:
        return [t("relay_agent_status_reboot_not_installed", time=reboot_clock(reboot.offset_min), offset=reboot.offset_min,
                  default=default)]
    lines = [t("relay_agent_status_reboot", time=reboot_clock(reboot.offset_min), offset=reboot.offset_min, default=default,
               next=h(format_next(reboot.next_run) or t("relay_agent_status_reboot_no_next")))]
    if reboot.pending:
        lines.append(t("relay_reboot_warn_pending", calendar=h(_calendar_clock(reboot.calendar))))
    if not reboot.running:
        lines.append(t("relay_reboot_warn_stopped", enabled=h(reboot.timer_enabled or "?"),
                       active=h(reboot.timer_active or "?")))
    return lines


def reboot_screen_text(relay: Relay, auto: int) -> str:
    """«🔁 Перезагрузка по расписанию»: what the relay does now and the bot's proposal."""
    reboot = reboot_status_of(relay.agent.last_status if relay.agent is not None else None)
    lines = [t("relay_reboot_screen", name=code(relay.name), current=reboot_current_text(reboot),
               auto=auto, auto_time=reboot_clock(auto),
               main_time=reboot_clock(0), days=reboot_days(0))]
    extra = reboot_lines(reboot)
    if extra:
        lines.append("")
        lines.extend(extra)
    return "\n".join(lines)


def relay_card_text(
    relay: Relay,
    *,
    active_keys: int | None,
    probe: ProbeResult | None,
    reason: ReasonFn | None = None,
    pending_attach: RelayPairing | None = None,
    route: RouteInfo | None = None,
) -> str:
    """The relay page: the common fields, then how it is managed (its agent) and
    how the bot reaches it (*route*: directly, or through the hub)."""
    lines = [
        t("relay_card_title", label=h(relay.label)),
        f"{t('relay_field_name')}: {code(relay.name)} {t('relay_name_immutable')}",
        f"{t('relay_field_label')}: {code(relay.label)}",
        f"{t('relay_field_host')}: {code(relay.host)}",
        f"{t('relay_field_source_ips')}: {code(format_ipv4_networks(relay.source_ips))}",
        f"{t('relay_field_state')}: {relay_state_text(relay)} · {relay_subs_text(relay)}",
        f"{t('relay_field_basic')}: {basic_visibility_text(relay.basic_visible)}",
        f"{t('relay_field_location')}: {location_text(relay)}",
    ]
    if active_keys is not None:
        lines.append(f"{t('relay_field_keys')}: {active_keys}")
    lines.append(f"{t('relay_field_health')}: {relay_health_text(probe, reason)}")
    lines.append(f"{t('relay_field_note')}: {h(relay.note or t('none'))}")
    if relay.is_hub:
        origin = relay.agent.target_host if relay.agent is not None else "—"
        lines.append(t("relay_role_hub", origin=code(origin)))
    if host_is_ipv4(relay.host):
        lines.append(t("relay_host_ipv4_hint"))
    lines.append("")
    lines.append(f"<b>{t('relay_field_managed')}:</b> {relay_management_text(relay)}")
    agent = relay.agent
    if agent is None:
        lines.append(t("relay_no_agent_hint"))
        if pending_attach is not None:
            lines.append(t("relay_attach_pending", until=until_text(pending_attach.expires_at)))
        return "\n".join(lines)
    lines.append(
        t(
            "relay_agent_block",
            ssh=code(f"{agent.ssh_host}:{agent.ssh_port}"),
            target=code(agent.target_host),
            ports=h(format_port_specs(agent.tcp_ports, agent.udp_ports)),
        )
    )
    no_key = personal_key_warning(relay)
    if no_key:
        # Root has no personal key: no key-only login, no SSH port move (agent 9+).
        lines.append(no_key)
    warning = hardening_warning_line(relay)
    if warning:
        # SSH on 22 / no input filter (what install.sh leaves a new relay with), until «Довести».
        lines.append(warning)
    if route is not None and route.via_hub and not agent_uninstalled(agent):
        if route.hub is None:
            lines.append(t("relay_route_no_hub"))
        else:
            key = "relay_route_hub_flag" if route.reason == "flag" else "relay_route_hub_mode"
            lines.append(t(key, hub=h(f"{route.hub.label} · {route.hub.name}")))
    if agent_uninstalled(agent):
        lines.append(t("relay_agent_uninstalled"))
    else:
        lines.extend(_agent_status_lines(agent))
    return "\n".join(lines)


def relay_delete_text(relay: Relay, usage: RelayUsage) -> str:
    """The delete screen: what goes, and the uninstall first for a relay with an agent."""
    if usage.keys:
        text = t(
            "relay_delete_impact",
            label=h(relay.label),
            name=code(relay.name),
            keys=usage.keys,
            bundle_keys=usage.bundle_keys,
            bundles=usage.bundles,
        )
    else:
        text = t("relay_delete_confirm", label=h(relay.label), name=code(relay.name))
    if relay.agent is not None and not agent_uninstalled(relay.agent):
        text = f"{text}\n\n{t('relay_delete_uninstall_first')}"
    elif relay.agent is None:
        text = f"{text}\n\n{t('relay_delete_no_agent_note')}"
    return text


def pairing_text(issued: IssuedPairing, relay: Relay | None = None) -> str:
    """The code and the ONE command for the relay."""
    p = issued.pairing
    params = {
        "name": h(p.name),
        "target": h(p.target_host),
        "ports": h(format_port_specs(p.tcp_ports, p.udp_ports)),
        "until": until_text(p.expires_at),
        "command": code(issued.command),
    }
    if p.kind == "attach":
        return t("relay_pairing_attach", label=h(relay.label if relay is not None else p.name), **params)
    return t("relay_pairing_new", host=h(p.relay_host or "—"), **params)


def outcome_text(outcome: PairingOutcome) -> str:
    relay = outcome.relay
    agent = relay.agent
    health = (
        t("relay_paired_health_on", interval=outcome.health_interval)
        if outcome.health_interval > 0
        else t("relay_paired_health_off")
    )
    ssh = f"{agent.ssh_host}:{agent.ssh_port}" if agent is not None else "—"
    if outcome.attached:
        sources = (
            t("relay_attached_sources_added", sources=h(", ".join(outcome.added_source_ips)))
            if outcome.added_source_ips
            else t("relay_attached_sources_same")
        )
        return t(
            "relay_attached",
            label=h(relay.label),
            name=h(relay.name),
            host=h(relay.host),
            ssh=h(ssh),
            checks=h(outcome.checks.said()),
            sources=sources,
            health=health,
        )
    text = t(
        "relay_paired",
        label=h(relay.label),
        name=h(relay.name),
        host=h(relay.host),
        ssh=h(ssh),
        checks=h(outcome.checks.said()),
        sources=h(", ".join(str(n) for n in relay.source_ips)),
        health=health,
    )
    if outcome.host_mismatch is not None:
        resolved = ", ".join(outcome.host_mismatch) or t("relay_host_unresolved")
        text = f"{text}\n\n{t('relay_paired_host_mismatch', host=h(relay.host), resolved=h(resolved))}"
    return text
