"""Texts about the DNS names the bot switches: «🛡 Отказоустойчивость» → «⚙️ Дополнительно»
(docs/failover.md «The DNS names»). The section's own screens: bot/resilience.py.

Kept apart from the handlers (bot/handlers/admin_fallback.py) so the screens can be
rendered and tested without aiogram, the way bot/relays.py does it for relays.
"""

from __future__ import annotations

from collections.abc import Sequence

from adapters.cloudflare_dns import DohAnswer
from i18n import t
from models.dto import FailoverName
from services.fallback import (
    FAILOVER,
    PROXY_TITLES,
    SWITCH_STEPS,
    Candidate,
    FallbackOverview,
    NameResult,
    Preflight,
    PreflightItem,
    ProxyRoute,
    SwitchReport,
    name_settled,
)
from services.proxy_endpoint import ProxyEndpoint, ProxyEndpoints
from services.service_text import said_params, say_short
from utils.display_time import DATETIME_S, when
from utils.formatting import code, h


def _name_line(name: FailoverName, overview: FallbackOverview) -> str:
    icon = "✅" if name_settled(name, overview.mode_on, overview.spare_ipv4) else "⚠️"
    if name.applied is None:
        where = t("fb_name_untouched")
    else:
        where = t(
            "fb_name_applied",
            state=t("fb_name_state_failover") if name.applied == FAILOVER else t("fb_name_state_normal"),
            ip=code(name.applied_ipv4 or "?"),
            at=h(when(name.applied_at, DATETIME_S) if name.applied_at else "?"),
        )
    line = f"{icon} {code(name.name)} — {where}"
    if name.last_error:
        line += "\n   " + t("fb_name_error", error=h(say_short(name.last_error, 200)))
    return line


def token_line(overview: FallbackOverview) -> str:
    return t("fb_token_set", fp=code(overview.token_fingerprint or "?")) if overview.token_set else t("fb_token_none")


def origin_line(overview: FallbackOverview) -> str:
    return t("fb_origin_line", origin=code(overview.origin)) if overview.origin else t("fb_origin_none")


def addresses_line(overview: FallbackOverview) -> str:
    return t("fb_addresses", main=code(overview.main_ipv4 or "—"), spare=code(overview.spare_ipv4 or "—"))


def direct_line(overview: FallbackOverview) -> str:
    """The single keys that do not move with the names, and whose they are."""
    counts = {"keys": overview.direct_keys, "people": overview.direct_people}
    if overview.direct_host:
        return t("fb_direct_name", host=code(overview.direct_host), **counts)
    return t("fb_direct_ipv4", **counts)


def sub_header_line(overview: FallbackOverview) -> str:
    """The subscription's address through the spare server (``fallback-url``): off, on, or on and not sent — the certificate lacks the spare server's name."""
    if not overview.sub_fallback_url:
        return t("fb_sub_header_off")
    if overview.sub_header_uncovered and overview.spare is not None:
        return t("fb_sub_header_uncovered", host=code(overview.spare.host))
    return t("fb_sub_header_on")


def proxy_notice_text(kinds: Sequence[str], endpoints: ProxyEndpoints) -> str:
    """What the users of the moved proxies get: the new address of each (the same for
    everyone — logins and passwords do not change) and where the ready link is."""
    lines = [t("fb_proxy_notice_user_title"), ""]
    lines += [t("fb_proxy_notice_user_line", proxy=h(PROXY_TITLES.get(kind, kind)),
                address=code(endpoints.endpoint(kind).address)) for kind in kinds]
    lines += ["", t("fb_proxy_notice_user_tail")]
    return "\n".join(lines)


def proxy_line(kind: str, endpoint: ProxyEndpoint) -> str:
    """Where users reach a proxy now: through a relay or main."""
    key = "fb_proxy_via_relay" if endpoint.via_spare or endpoint.via_relay else "fb_proxy_direct"
    return t(key, proxy=h(PROXY_TITLES.get(kind, kind)), address=code(endpoint.address))


def _route_line(route: ProxyRoute, target: str) -> str:
    params = {"proxy": h(PROXY_TITLES.get(route.kind, route.kind)), "port": route.port}
    if not route.ok:
        return t("fb_route_failed", **params)
    return t("fb_route_on" if target == FAILOVER else "fb_route_off", **params)


def preflight_item_text(item: PreflightItem) -> str:
    icon = "ℹ️" if item.info else ("✅" if item.ok else ("⚠️" if item.warning else "❌"))
    params = {key: h(str(value)) for key, value in said_params(item.params).items()}
    return f"{icon} {t(item.key, **params)}"


def preflight_text(preflight: Preflight) -> str:
    lines = [t("fb_pf_title_ok") if preflight.passed else t("fb_pf_title_fail"), ""]
    lines.extend(preflight_item_text(item) for item in preflight.items)
    return "\n".join(lines)


def _doh_text(answers: Sequence[DohAnswer]) -> str:
    return "; ".join(
        f"{h(answer.resolver)}: {h(say_short(answer.error, 200) if answer.error else ', '.join(answer.addresses) or '—')}" for answer in answers
    ) or "—"


def _result_line(result: NameResult) -> str:
    if not result.ok:
        return t("fb_result_failed", name=code(result.name), error=h(say_short(result.error or "", 200)))
    key = "fb_result_propagated" if result.propagated else "fb_result_not_yet"
    return t(key, name=code(result.name), ip=code(result.ipv4), doh=_doh_text(result.doh))


def report_text(report: SwitchReport) -> str:
    """What «Включить» / «Выключить» / «Повторить» did."""
    if report.preflight is not None and not report.preflight.passed:
        return f"{t('fb_report_blocked')}\n\n{preflight_text(report.preflight)}"
    lines = [t("fb_report_on", spare=h(report.spare.name)) if report.spare is not None else t("fb_report_off")]
    if not report.complete:
        lines.append(t("fb_report_partial", names=h(", ".join(report.failed_names))))
    lines.append("")
    lines.extend(_result_line(result) for result in report.results)
    if any(result.ok and not result.propagated for result in report.results):
        lines.extend(["", t("fb_report_not_yet_hint")])
    if report.proxies:
        lines.append("")
        lines.extend(_route_line(route, report.target) for route in report.proxies)
    return "\n".join(lines)


def names_text(overview: FallbackOverview, candidates: Sequence[str]) -> str:
    lines = [t("fb_names_screen_title"), "", t("fb_names_intro"), ""]
    if overview.names:
        lines.extend(_name_line(name, overview) for name in overview.names)
    else:
        lines.append(t("fb_names_empty"))
    if candidates:
        lines.extend(["", t("fb_names_candidates", names=", ".join(code(name) for name in candidates))])
    return "\n".join(lines)


# ── the setup, the candidates, the switch's steps (C1, C4, D) ─────────────────


def candidates_text(title: str, candidates: Sequence[Candidate], unchecked: Sequence[str]) -> str:
    """Every candidate with WHY it belongs in the set; ☑️ checked, ⬜ unchecked."""
    from bot.keyboards.admin_fallback import name_tag

    lines = [title, "", t("fb_cand_intro"), ""]
    if not candidates:
        lines.append(t("fb_cand_none"))
    for candidate in candidates:
        mark = "⬜" if name_tag(candidate.name) in unchecked else "☑️"
        why = "; ".join(
            t(reason, relays=h(", ".join(candidate.relays))) if reason == "fb_cand_why_relay" else t(reason)
            for reason in candidate.reasons
        )
        lines.append(f"{mark} {code(candidate.name)} — {why}")
    return "\n".join(lines)


def setup_step_title(step: int) -> str:
    return t("fb_setup_step", step=step, total=4)


def switch_step_titles() -> list[tuple[str, str]]:
    """The switch's steps for bot/progress.py (services.fallback.SWITCH_STEPS)."""
    return [(key, t(f"fb_step_{key}")) for key in SWITCH_STEPS]


def failure_keys(report: SwitchReport) -> list[str]:
    """The i18n keys of what blocked a switch (the fix buttons are keyed by them)."""
    if report.preflight is None:
        return []
    return [item.key for item in report.preflight.failures]
