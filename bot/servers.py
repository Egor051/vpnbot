"""The texts of «🖥 Серверы» (bot/handlers/admin_servers.py, docs/servers.md)."""

from __future__ import annotations

from collections.abc import Sequence

from bot.availability import Availability
from bot.keyboards.servers import PROTOCOL_NAMES
from i18n import t
from models.dto import SERVER_PROTOCOLS, ServerPolicy, User
from services.key_bundles import ReconcileOutcome
from services.protocol_availability import Protocol
from services.servers import ClosePlan, CloseReport, NoticeTo, Server, ServerView
from services.service_text import say
from utils.formatting import h

# People and keys named in one list; the rest are counted.
LIST_MAX = 15
_PROTOCOLS = {"vless": Protocol.XRAY, "xhttp": Protocol.XHTTP, "hysteria2": Protocol.HYSTERIA2}


def subs_text(policy: ServerPolicy) -> str:
    return t("srv_subs_closed" if policy.closed_for_subs else f"srv_subs_{policy.subs}")


def singles_text(policy: ServerPolicy) -> str:
    return t("srv_who_closed" if policy.closed_for_singles else f"srv_who_{policy.singles}")


def policy_line(policy: ServerPolicy) -> str:
    """The policy in one line: on the relay's own screens."""
    return t("srv_policy_line", subs=subs_text(policy), singles=singles_text(policy))


def servers_text(views: Sequence[ServerView]) -> str:
    lines = [t("srv_menu_title")]
    for view in views:
        lines.append(t(
            "srv_menu_line", icon="🖥" if view.server.name is None else "🛰", title=server_title_html(view.server),
            subs=subs_text(view.server.policy), singles=singles_text(view.server.policy),
            keys=view.usage.bundle_keys + view.usage.singles,
        ))
    return "\n\n".join([*lines, *_paths(view=views[0])])


def server_text(view: ServerView, available: Availability, notice: str | None = None) -> str:
    server, policy = view.server, view.server.policy
    subs = subs_text(policy)
    if view.hidden and policy.subs != "off" and not policy.closed_for_subs:
        subs += t("srv_hidden_in", names=h(", ".join(view.hidden)))
    protocols = []
    for protocol in SERVER_PROTOCOLS:
        mark = "🚫" if protocol in policy.protocols_off else "✅" if _PROTOCOLS[protocol] in available.protocols else "⛔"
        protocols.append(f"{PROTOCOL_NAMES[protocol]} {mark}")
    blocks = [
        notice or "",
        t("srv_page", icon="🖥" if server.name is None else "🛰", title=server_title_html(server),
          keys=view.usage.bundle_keys, bundles=view.usage.bundles, singles=view.usage.singles),
        "\n".join([t("srv_row_subs", state=subs), t("srv_row_singles", state=singles_text(policy)),
                   t("srv_row_protocols", state="  ".join(protocols))]),
        t("srv_protocol_off_everywhere") if any("⛔" in item for item in protocols) else "",
        t("srv_relay_off") if not server.enabled else "",
        *_paths(view),
        t("srv_main_note") if server.name is None else "",
    ]
    return "\n\n".join(block for block in blocks if block)


def _paths(view: ServerView) -> list[str]:
    """The warning about the only way to the keys: said once there is another server at all."""
    if view.servers < 2 or view.paths > 1:
        return []
    return [t("srv_one_path" if view.paths else "srv_no_path")]


def server_title_html(server: Server) -> str:
    return h(server.title) + (t("srv_main_suffix") if server.name is None else "")


def close_plan_text(plan: ClosePlan) -> str:
    # The issue blocks of a bulk run read the same here (bot/handlers/admin_bundles.py).
    from bot.handlers.admin_bundles import reconcile_issue_blocks

    parts = [t("srv_close_plan_title", title=server_title_html(plan.server), scope=t(f"srv_scope_{plan.scope}"))]
    counts = []
    if plan.bundles is not None:
        counts.append(t("srv_close_plan_bundles", delete=plan.bundles.keys_to_delete,
                        bundles=len(plan.bundles.with_outcome(ReconcileOutcome.PLANNED)),
                        create=plan.bundles.keys_to_create))
    if plan.scope != "subs":
        counts.append(t("srv_close_plan_singles", count=plan.singles))
    counts.append(t("srv_close_plan_people", count=plan.people))
    parts.append("\n".join(counts))
    if plan.cut_off:
        shown = [f"• {person(user)}" for user in plan.cut_off[:LIST_MAX]]
        if len(plan.cut_off) > LIST_MAX:
            shown.append(t("aio_list_more", count=len(plan.cut_off) - LIST_MAX))
        parts.append("\n".join([t("srv_close_plan_cut_off", count=len(plan.cut_off)), *shown]))
    else:
        parts.append(t("srv_close_plan_nobody_cut_off"))
    if plan.bundles is not None:
        parts.extend(reconcile_issue_blocks(plan.bundles))
    if plan.empty:
        parts.append(t("srv_close_plan_empty", names=h(", ".join(plan.empty[:LIST_MAX]))))
    if plan.scope != "singles" and plan.paths < 2:
        parts.append(t("srv_one_path" if plan.paths else "srv_no_path"))
    parts.append(t("srv_close_plan_note"))
    if plan.server.name is None:
        parts.append(t("srv_main_note"))
    return "\n\n".join(parts)


def close_report_text(view: ServerView, report: CloseReport) -> str:
    from bot.handlers.admin_bundles import reconcile_issue_blocks

    parts = [t("srv_close_report", title=server_title_html(view.server), scope=t(f"srv_scope_{view.server.policy.closed}"))]
    if report.bundles is not None:
        done = report.bundles.with_outcome(ReconcileOutcome.APPLIED, ReconcileOutcome.PARTIAL)
        parts.append(t("srv_close_report_bundles", deleted=report.bundles.keys_deleted, created=report.bundles.keys_created,
                       bundles=len(done)))
    if view.server.policy.closed_for_singles:
        parts.append(t("srv_close_report_singles", count=report.revoked))
    if report.bundles is not None:
        parts.extend(reconcile_issue_blocks(report.bundles))
    if report.failed:
        failed = [f"• #{key_id}: {h(say(exc))}" for key_id, exc in report.failed[:LIST_MAX]]
        if len(report.failed) > LIST_MAX:
            failed.append(t("aio_list_more", count=len(report.failed) - LIST_MAX))
        parts.append("\n".join([t("srv_close_report_failed", count=len(report.failed)), *failed]))
    if report.failed or report.remaining:
        parts.append(t("srv_close_report_retry"))
    if view.to_notify:
        parts.append(t("srv_close_report_notice", count=view.to_notify))
    parts.extend(_paths(view))
    return "\n\n".join(parts)


def person(user: User) -> str:
    name = f"@{user.username}" if user.username else user.first_name or ""
    return f"{h(name)} <code>{user.telegram_user_id}</code>".strip()


def notice_text(server: Server, to: NoticeTo) -> str:
    """What the owner of revoked single keys is told, in the active language."""
    ids = ", ".join(f"#{key_id}" for key_id in to.key_ids[:LIST_MAX])
    if len(to.key_ids) > LIST_MAX:
        ids += " " + t("aio_list_more", count=len(to.key_ids) - LIST_MAX)
    if server.name is None:
        return t("srv_notice_main", keys=ids)
    return t("srv_notice", server=h(server.title), keys=ids)
