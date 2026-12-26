"""How a deploy's cause reads in the bot — the relay's «Обновить агент» and the main
server's «Обновить бота» (setup wizard) show the same block (services/deploy_result.py).

A failure: the cause in plain words (one of deploy.sh's reasons), the step it stopped
in («шаг неизвестен» when neither the marker nor the text tells it; «убит нехваткой памяти
(OOM)» when systemd killed the deploy unit before it could tell), where pytest went over its
memory limit (test N of M, the limit, the peak), what stopped it before any change (one entry
per finding: bot/drift_views.py) or, from an older deploy.sh, the host check's findings (the
key, file:line, what beat what) and the lines that tell it (as received; in the technical
details unless the interface is English), and that «📄 Лог» has the full log. A success
with findings: one line per ``[deploy:warn]``.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from bot.drift_views import stops_text
from i18n import resolve_locale, t
from services.deploy_result import DEPLOY_STEPS, DeployFailure, DeployWarning, HostFinding, MemoryLimitStop
from services.host_check import finding_said
from services.service_text import say, with_source
from utils.formatting import code, h


# The reports deploy.sh prints for a person (scripts/deploy.sh): what each says in one line of
# the bot, and the line of the report that names the versions.
_REPORTS: tuple[tuple[str, str, re.Pattern[str]], ...] = tuple((marker, key, re.compile(pattern, re.MULTILINE)) for marker, key, pattern in (
    ("===== DEPLOY OK", "deploy_report_ok", r"^ *deployed +: (?P<old>\S+) -> (?P<new>\S+)"),
    ("===== ROLLBACK OK", "deploy_report_rollback_ok", r"^ *rolled back +: (?P<old>\S+) -> (?P<new>\S+)"),
    ("===== ROLLBACK REPORT", "deploy_report_undone", r"(?!)"),  # it names no versions
    ("===== ROLLBACK PLAN", "deploy_report_rollback_plan",
     r"^ *running +: (?P<old>\S+)[^\n]*\n *back to +: (?P<new>\S+)"),
))


def deploy_report(text: str) -> str | None:
    """A report of deploy.sh in the reader's language, the report itself in the technical
    details (escaped); None for any other text — and in English, where it is shown as it is."""
    if resolve_locale() == "en":
        return None
    for marker, key, versions in _REPORTS:
        if marker in text:
            found = versions.search(text)
            said = [t(key, old=found["old"], new=found["new"]) if found else t(f"{key}_plain")]
            said += [say(line) for line in text.splitlines() if line.startswith("⚠ ")]  # the wizard's own note
            return h(with_source("\n".join(said), [str.__str__(text)]))
    return None


def step_title(step: str) -> str:
    return t(f"deploy_step_{step}") if step in DEPLOY_STEPS else step


def finding_line(finding: HostFinding) -> str:
    """One finding: the key, the file and line, what beat what — or the check's text."""
    beaten = finding.beaten
    if beaten is not None:
        return t(
            "deploy_finding_beaten", setting=code(finding.key), file=code(beaten["file"]), line=h(beaten["line"]),
            value=code(beaten["value"] or '""'), repo_value=code(beaten["repo_value"] or '""'),
            repo_file=code(beaten["repo_file"]),
        )
    return finding_said(finding.verdict, finding.family, finding.key, finding.path, finding.text)


def findings_text(findings: Sequence[HostFinding]) -> str:
    return "\n".join([t("deploy_fail_findings"), *(finding_line(f) for f in findings)])


def memory_stop_lines(stop: MemoryLimitStop) -> list[str]:
    """Where pytest went over its memory limit (test N of M and its node id), the limit, the peak."""
    if stop.test_no is not None:
        total = str(stop.total) if stop.total is not None else "?"
        where = t("deploy_tests_oom_at", n=stop.test_no, total=total, nodeid=code(stop.nodeid))
    elif stop.collecting:
        where = t("deploy_tests_oom_collecting")
    else:
        where = t("deploy_tests_oom_before")
    peak = t("deploy_tests_oom_peak_mib", n=stop.peak_mib) if stop.peak_mib is not None else t("deploy_tests_oom_peak_unknown")
    return [where, t("deploy_tests_oom_limit", memory_max=code(stop.memory_max), swap_max=code(stop.swap_max),
                     peak=h(peak))]


def deploy_failure_text(failure: DeployFailure) -> str:
    lines = [t("deploy_fail_cause", cause=t(f"deploy_reason_{failure.reason}"))]
    if failure.step:
        lines.append(t("deploy_fail_step", step=h(step_title(failure.step))))
    elif failure.reason == "oom_killed":
        # systemd killed the deploy unit for memory before deploy.sh could print its result.
        lines.append(t("deploy_fail_step_oom_killed"))
    else:
        # Neither deploy.sh's marker nor the result's text tells it: never a guess.
        lines.append(t("deploy_fail_step_unknown"))
    if failure.memory_stop is not None:
        lines.extend(memory_stop_lines(failure.memory_stop))
    if failure.stops:
        # One entry per finding: what it is about, both sides, what to do (bot/drift_views.py).
        # It says all that the findings and the printed lines would say again.
        lines += ["", stops_text(failure.stops)]
        if failure.log:
            lines += ["", t("deploy_fail_log")]
        return "\n".join(lines)
    if failure.findings:
        # What the host check found — the key, file:line, what beat what — not only
        # «2 fatal finding(s)».
        lines.append(findings_text(failure.findings))
    lines += _printed_lines(failure)
    if failure.log:
        lines.append(t("deploy_fail_log"))
    return "\n".join(lines)


def _printed_lines(failure: DeployFailure) -> list[str]:
    """What deploy.sh printed: in <pre> in English; else the cause above is the text, and the
    lines are the technical details."""
    if failure.excerpt:
        printed = "\n".join(failure.excerpt)
        if resolve_locale() == "en":
            return [t("deploy_fail_lines"), f"<pre>{h(printed)}</pre>"]
        return [h(with_source(t("deploy_fail_lines"), [printed]))]
    if not failure.message:
        return []
    # The findings an older agent carried inside its message are listed above.
    message = failure.message.split(". Fatal: ", 1)[0] if failure.findings else failure.message
    if resolve_locale() == "en":
        return [f"<pre>{h(message)}</pre>"]
    return [h(say(message, general=t("deploy_fail_lines")))]


def deploy_warnings_text(warnings: Sequence[DeployWarning]) -> str:
    """One line per finding; a code this bot does not know shows its text."""
    out: list[str] = []
    for warning in warnings:
        key = f"deploy_warn_{warning.code}"
        known = t(key)
        if resolve_locale() == "en":
            out.append("⚠️ " + (known if known != key else h(warning.code)) + (f": {h(warning.text)}" if warning.text else ""))
        elif known != key:
            out.append("⚠️ " + known + h(with_source("", [warning.text])))
        else:
            out.append("⚠️ " + h(say(warning.text or warning.code)))
    return "\n".join(out)
