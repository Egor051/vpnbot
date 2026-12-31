#!/usr/bin/env python3
"""Every service phrase that reaches a bot screen from outside the i18n catalogues.

    python scripts/service_phrases.py              the summary: phrases per source
    python scripts/service_phrases.py --write      regenerate docs/service-phrases.tsv
    python scripts/service_phrases.py --tsv        the same table on stdout

The root helpers, the relay agent and the deploy scripts answer in English, and the bot
puts that answer into a message. This script finds those texts in the sources, so the
list never depends on anyone's memory of them:

* Python helpers (``PY_SOURCES``) — read as a syntax tree: every string that is a phrase
  (words, not a path, a key or a command), whatever it is passed to, except the calls
  that only log or run something (``SKIP_CALLS``). An f-string becomes a template with
  named arguments: ``f"{old[:12]} is not an ancestor of {latest}"`` →
  ``{old} is not an ancestor of {latest}``;
* the bot's own code that answers a helper or reports an API in English (``BOT_SOURCES``);
* bash sources (``SH_SOURCES``) — the texts of ``die`` / ``warn`` / ``fail`` and the like;
* ``services/`` and friends — a ``ServiceError`` raised with a text and no catalogue key;
* the codes the answers carry (states, steps, reasons: ``CODES``);
* ``i18n/ru.py`` — the English words left in the Russian strings, except the ones that
  stay English on purpose (``i18n/keep_english.txt``).

The Russian text of a phrase lives in the table's last column. ``--write`` keeps it (by
template), so the table can be regenerated after the sources change; a new phrase comes
out with an empty cell, and tests/test_service_phrases.py names it.

Read-only and offline: it opens tracked files and writes nothing but the table.
"""

from __future__ import annotations

import argparse
import ast
import builtins
import csv
import io
import keyword
import re
import sys
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TABLE = Path("docs/service-phrases.tsv")
KEEP_ENGLISH = Path("i18n/keep_english.txt")
COLUMNS = ("источник", "код", "где показывается", "что видно сейчас", "что будет")
# The «что будет» of a phrase that never reaches a screen (a log line, a prompt, a value).
NOT_SHOWN = "—"

# Where the bot shows what each source says.
WIZARD = "Мастер настройки"
PY_SOURCES: Mapping[str, str] = {
    "scripts/vpn-relay-agent": "Карточка relay, «Обновить агент», откат, пакеты, SSH-порт, оповещения о relay",
    "scripts/vpn-relay-failover": "Карточка relay: путь к main и переключение; оповещения",
    "scripts/vpn-relay-netcheck": "Карточка relay: сеть; «Обновить агент»; оповещения о сети",
    "scripts/vpn-relay-reboot": "«📦 Пакеты»: ребут relay",
    "scripts/vpn-pkg-update": "«📦 Пакеты»; мастер → пакеты",
    "scripts/vpn-pkg-security": "«📦 Пакеты» → «🔒 Кто ставит security»",
    "scripts/vpn-bot-cert": "«🔐 Сертификат»",
    "scripts/vpn-bot-site": "«🌐 Сайт»",
    "scripts/vpn-bot-site-events": "«🌐 Сайт»",
    "scripts/vpn-bot-ssh-port": "SSH-порт: карточка relay, сообщение о смене порта",
    "scripts/vpn-bot-ufw-apply": "UFW: сообщение о смене правил, модули, мастер",
    "scripts/vpn-bot-protocol-install": "Модули: установка протокола",
    "scripts/wizard/vpn-bot-wizard": WIZARD,
    "scripts/wizard/vpn-bot-wizard-lib": f"{WIZARD}: все режимы",
    "scripts/wizard/vpn-bot-wizard-backup": f"{WIZARD}: бэкап",
    "scripts/wizard/vpn-bot-wizard-cert": f"{WIZARD}: сертификат",
    "scripts/wizard/vpn-bot-wizard-compromise": f"{WIZARD}: компрометация",
    "scripts/wizard/vpn-bot-wizard-core": f"{WIZARD}: Xray / Hysteria2",
    "scripts/wizard/vpn-bot-wizard-domain": f"{WIZARD}: смена домена",
    "scripts/wizard/vpn-bot-wizard-dump": f"{WIZARD}: диагностический дамп",
    "scripts/wizard/vpn-bot-wizard-ipchange": f"{WIZARD}: смена IP",
    "scripts/wizard/vpn-bot-wizard-packages": f"{WIZARD}: пакеты",
    "scripts/wizard/vpn-bot-wizard-postboot": f"{WIZARD}: проверка после ребута",
    "scripts/wizard/vpn-bot-wizard-protocol": f"{WIZARD}: установка протокола",
    "scripts/wizard/vpn-bot-wizard-reality": f"{WIZARD}: ротация REALITY",
    "scripts/wizard/vpn-bot-wizard-reboot": f"{WIZARD}: безопасный ребут",
    "scripts/wizard/vpn-bot-wizard-restore": f"{WIZARD}: восстановление",
    "scripts/wizard/vpn-bot-wizard-rollback": f"{WIZARD}: откат версии",
    "scripts/wizard/vpn-bot-wizard-selfcheck": f"{WIZARD}: самопроверка",
    "scripts/wizard/vpn-bot-wizard-settings": f"{WIZARD}: параметры",
    "scripts/wizard/vpn-bot-wizard-drift": f"{WIZARD}: привести к репозиторию",
    "scripts/wizard/vpn-bot-wizard-repair": f"{WIZARD}: починить",
    "scripts/wizard/vpn-bot-wizard-subscription": f"{WIZARD}: подписка",
    "scripts/wizard/vpn-bot-wizard-protoback": f"{WIZARD}: возврат протокола",
    "scripts/wizard/vpn-bot-wizard-site": f"{WIZARD}: сайт",
    "scripts/wizard/vpn-bot-wizard-snapshot": f"{WIZARD}: снимок и восстановление",
    "scripts/wizard/vpn-bot-wizard-update": f"{WIZARD}: обновление бота",
}
# The bot's own code that speaks English too: its part of a wizard's plan (the helper asks, the
# bot answers, and the answer comes back inside the plan), the errors of the DNS API and GitHub.
BOT_SOURCES: Mapping[str, str] = {
    "services/wizard.py": f"{WIZARD}: все режимы",
    "services/wizard_asks.py": f"{WIZARD}: ответ бота на вопрос мастера",
    "services/domain_change.py": f"{WIZARD}: смена домена",
    "services/ip_change.py": f"{WIZARD}: смена IP",
    "services/reality_rotation.py": f"{WIZARD}: ротация REALITY",
    "services/compromise.py": f"{WIZARD}: компрометация",
    "services/site.py": f"{WIZARD}: сайт",
    "services/first_setup.py": "Первичная настройка",
    "services/protocol_install.py": "Модули: установка протокола",
    "services/full_backup.py": "Бэкап и восстановление",
    "services/packages.py": "«📦 Пакеты»",
    "services/relays.py": "Карточка relay, «Обновить агент»",
    "services/relay_ssh.py": "Карточка relay: связь по SSH",
    "services/host_check.py": "Состояние хоста",
    "services/health.py": "Диагностика при запуске и в админке",
    "services/backend_health.py": "Диагностика: почему протокол работает с ограничениями",
    "services/ssh_port.py": "SSH-порт",
    "services/ufw.py": "UFW: сообщение о смене правил, модули, мастер",
    "services/warp_split_feeds.py": "WARP split: источники списка",
    "warp/split_manager.py": "WARP split: применение списка",
    "warp/split_merge.py": "WARP split: источники списка",
    "adapters/warp_feed_fetcher.py": "WARP split: источники списка",
    "adapters/cloudflare_dns.py": "«🔐 Сертификат и DNS», отказоустойчивость, смена домена и IP",
    "adapters/github_releases.py": "Мастер настройки: Xray / Hysteria2",
    "adapters/privileged_helpers.py": "Любое действие через root-хелпер",
}
_CONFIRM_WAY = (
    "; confirm from a NEW ssh session: the bot does it by itself (vpn-relay-agent input-confirm — through an external "
    "relay when it has to; «🛡 Подтвердить входной фильтр» on the relay's card), or run `vpn-relay-apply input-confirm` in one"
)
# Lines of a bash helper that the bot shows as they are said — a state, not the cause of a
# failure (those become a cause by code): the code and the template.
SH_LINES: Mapping[str, tuple[tuple[str, str], ...]] = {
    "scripts/vpn-relay-apply": (
        ("input_off", "off (RELAY_INPUT_FILTER=off)"),
        ("input_off_loaded", "off (RELAY_INPUT_FILTER=off) but table inet {table} is still loaded — re-apply"),
        ("input_pending", "PENDING CONFIRM (reverts at {at}){note}"),
        ("input_unconfirmed_no_timer", "UNCONFIRMED (tcp {tcp}) and NO dead-man armed — re-apply"),
        ("input_confirmed_probe", "CONFIRMED by main probe (tcp {tcp}; {at})"),
        ("input_ok", "OK (tcp {tcp}; confirmed {at})"),
        ("input_ok_by", "OK (tcp {tcp}; confirmed {at} by {by})"),
        ("input_by_session", "ssh-session"),
        ("input_by_probe", "main-probe"),
        ("input_unconfirmed", "UNCONFIRMED (no {marker}) — re-apply"),
        ("input_absent_reverted", "ABSENT — the dead-man removed it at {at} (tcp {tcp} was not confirmed)"),
        ("input_absent", "ABSENT (table inet {table} not loaded)"),
        ("input_probe_none", f" — main probe: no result for this TCP set{_CONFIRM_WAY}"),
        ("input_probe_none_short", " — main probe: no result for this TCP set"),
        ("input_probe_failed_short", " — main probe did not confirm it: {reason}"),
        ("input_probe_skipped_short", " — no main probe: {reason}"),
        ("input_probe_failed", f" — main probe did not confirm it: {{reason}}{_CONFIRM_WAY}"),
        ("input_probe_skipped", f" — no main probe: {{reason}}{_CONFIRM_WAY}"),
    ),
    "deploy/helpers/vpn-bot-protocol-uninstall": (
        ("uninstall_owns_xray_config_logs_but_shared", "owns the Xray config and logs, but is a shared system account"),
        ("uninstall_reality_self_steal_decoy_site_shar", "the REALITY self-steal / decoy site is shared with the host (vpn-bot-protocol-install puts it in place, never removes it)"),
        ("uninstall_certificates_acme_sh_also_serve_su", "certificates and acme.sh also serve the subscription endpoint and Hysteria2"),
        ("uninstall_installed_deploy_sh_managed_host_f", "installed by deploy.sh (MANAGED_HOST_FILES); missingok, inert without /var/log/xray"),
        ("uninstall_directories_hold_warp_egress_out_w", "the directories hold the WARP egress (out-warp) config too"),
        ("uninstall_warp_egress_interface_not_awg_serv", "WARP egress interface, not the AWG server"),
        ("uninstall_awg_quick_out_warp_needs_them", "awg-quick@out-warp needs them"),
        ("uninstall_warp_egress_warp_routes_only_wants", "WARP egress; warp-routes only Wants= the AWG unit, which stays masked"),
        ("uninstall_package_files_removed_apt_get_purg", "package files: removed by apt-get purge dante-server, not by hand"),
        ("uninstall_tracked_repository_source_runtime", "tracked in the repository (the source of the runtime copy)"),
        ("uninstall_tracked_repository_source_installe", "tracked in the repository (the source of the installed copy)"),
        ("uninstall_skips_hysteria2_copy_without_etc_h", "skips the Hysteria2 copy without /etc/hysteria and the restart without the unit"),
        ("uninstall_shared_nginx_subscription_endpoint", "shared with nginx and the subscription endpoint"),
        ("uninstall_masquerade_self_steal_target_share", "the masquerade's self-steal target, shared with Xray and the host (vpn-bot-protocol-install puts it in place, never removes it)"),
        ("uninstall_bot_own_account_vpnbot_hy2_auth", "the bot's own account: vpnbot-hy2-auth runs as it (protected by the deny-list)"),
        ("uninstall_not_clean_absolute_path", "not a clean absolute path"),
        ("uninstall_global_deny_list", "on the global deny-list"),
        ("uninstall_dangling_symlink", "dangling symlink"),
        ("uninstall_symlink", "is a symlink (-> {target})"),
        ("uninstall_parent_directory_symlink_realpath", "a parent directory is a symlink (realpath leaves the prefix)"),
        ("uninstall_neither_regular_file_nor_directory", "neither a regular file nor a directory"),
        ("uninstall_matches_awg_file_pattern_but_not", "matches the AWG file pattern but is not a regular file"),
        ("uninstall_tracked_repository", "tracked in the repository"),
        ("uninstall_cannot_tell_whether_tracked_git_un", "cannot tell whether it is tracked in {app_dir} (git unavailable)"),
        ("uninstall_owned_package_dpkg", "owned by the package {owner} (dpkg -S)"),
        ("uninstall_unit_global_deny_list", "unit {unit} is on the global deny-list"),
        ("uninstall_sits_under_symlink", "{dir}: is or sits under a symlink"),
        ("uninstall_apt_get_purge_failed", "apt-get -s purge {pkg} failed"),
        ("uninstall_apt_get_purge_would_also_remove", "apt-get purge {pkg} would also remove: {extra}"),
        ("uninstall_would_also_remove", "would also remove {extra}"),
        ("uninstall_dpkg_status_not_ii", "dpkg status '{status}', not 'ii'"),
        ("uninstall_protected_account_uid", "protected account (uid {uid})"),
        ("uninstall_user_uid_protected", "user {name} (uid {uid}) is protected"),
        ("uninstall_shell_not_socks5_system_user_shell", "shell {shell} is not SOCKS5_SYSTEM_USER_SHELL {want}"),
        ("uninstall_owns_files_outside_manifest_e_g", "owns files outside the manifest, e.g. {file}"),
        ("uninstall_has_running_processes", "has running processes"),
        ("uninstall_clear_exited_non_zero_verification", "{helper} clear exited non-zero ({out}); the verification below decides"),
        ("uninstall_iptables_save_not_found_hysteria2", "iptables-save not found: the Hysteria2 mangle rules could not be verified"),
        ("uninstall_changed_under_helper_symlink_deny", "{path} changed under the helper (symlink or deny-list) — refusing to remove it"),
        ("uninstall_rm_rf_failed", "rm -rf {path} failed: {out}"),
        ("uninstall_rm_f_failed", "rm -f {path} failed: {out}"),
        ("uninstall_still_exists_after_removal", "{path} still exists after removal"),
        ("uninstall_cannot_create", "cannot create {path}"),
        ("uninstall_mktemp_failed", "mktemp failed"),
        ("uninstall_not_enough_space_need_bytes_have", "not enough space in {dir}: need ~{need} bytes, have {free}"),
        ("uninstall_unexpected_archive_member", "unexpected archive member '{member}'"),
        ("uninstall_tar_failed", "tar failed: {out}"),
        ("uninstall_tar_tzf_cannot_read_archive", "tar -tzf cannot read the archive"),
        ("uninstall_archive_check_missing_from_archive", "archive check: {member} is missing from the archive"),
        ("uninstall_cannot_move_archive_into_place", "cannot move the archive into place"),
        ("uninstall_mangle_rules_hysteria2_fwmark_tagg", "mangle rules of the Hysteria2 fwmark tagger are still installed: {rules}"),
        ("uninstall_systemctl_failed", "systemctl {action} {unit} failed: {out}"),
        ("uninstall_systemctl_daemon_reload_failed", "systemctl daemon-reload failed: {out}"),
        ("uninstall_still_active_after_stop", "{unit} is still active after stop"),
        ("uninstall_apt_get_purge_failed_2", "apt-get purge {pkg} failed: {out}"),
        ("uninstall_still_installed_after_purge", "{pkg} is still installed after purge"),
        ("uninstall_changed_uid_since_plan", "{name} changed uid since the plan"),
        ("uninstall_protected", "{name} is protected"),
        ("uninstall_userdel_failed", "userdel {name} failed: {out}"),
        ("uninstall_mktemp_next_env_failed", "mktemp next to .env failed"),
        ("uninstall_cannot_find_line", "cannot find the {key} line"),
        ("uninstall_edit_would_change_more_than_one", "the edit would change more than the one {key} line"),
        ("uninstall_append_would_change_more_than_one", "the append would change more than one line"),
        ("uninstall_cannot_keep_owner_env", "cannot keep the owner of .env"),
        ("uninstall_cannot_keep_mode_env", "cannot keep the mode of .env"),
        ("uninstall_cannot_move_edited_env_into_place", "cannot move the edited .env into place"),
        ("uninstall_mktemp_failed_2", "mktemp in {dir} failed"),
        ("uninstall_cannot_write", "cannot write {path}"),
        ("uninstall_interrupted_signal_step", "interrupted by a signal at step {step}"),
        ("uninstall_interrupted_signal", "interrupted by a signal"),
        ("uninstall_restore_password", "restore password of {name}"),
        ("uninstall_symlink_2", "{path}: is a symlink (-> {target})"),
        ("uninstall_another_uninstall_running", "another uninstall is running"),
        ("uninstall_cannot_open", "cannot open {path}"),
        ("uninstall_host_changed_since_plan_made_confi", "the host changed since the plan was made — confirm the new plan"),
        ("uninstall_must_run_as_root_sudo_n", "must run as root (sudo -n {cmd} ...)"),
    ),
}
# What a line printed to stderr means in these: the step's failure cause, which the
# entry point takes from the step's output (the ``step`` event's text).
STEP_OUTPUT = "scripts/wizard/"
# These answer with lines, not JSON: the bot shows the last one.
LINE_OUTPUT = ("scripts/vpn-bot-ssh-port", "scripts/vpn-bot-ufw-apply")

# Bash: the functions that say something, the screen, and what the reader will see.
DETAILS = "причина по-русски по коду; сама строка — в «Технических подробностях»"
SH_SOURCES: Mapping[str, tuple[str, str]] = {
    "scripts/deploy.sh": ("Обновление бота и relay: причина остановки деплоя, предупреждения", DETAILS),
    "scripts/redeploy.sh": ("Обновление бота и relay: деплой не начался", DETAILS),
    "scripts/vpn-relay-apply": ("Карточка relay: применение правил", DETAILS),
    "scripts/vpn-bot-host-check": ("Находки проверки хоста в деплое и оповещениях", DETAILS),
    "scripts/vpn-bot-warp-iface": ("WARP: включение, выключение", DETAILS),
    "scripts/vpn-bot-warp-install": ("WARP: установка", DETAILS),
    "scripts/vpn-bot-warp-routes": ("WARP: маршруты", DETAILS),
    "scripts/vpn-bot-warp-split": ("WARP split: применение списка", DETAILS),
    "scripts/vpn-bot-warp-split-apply": ("WARP split: применение списка", DETAILS),
    "scripts/vpn-bot-warp-split-state": ("WARP split: состояние", DETAILS),
    "deploy/helpers/vpn-bot-protocol-uninstall": ("Модули: удаление протокола", DETAILS),
}
_QUOTED = r"""(?P<text>"(?:[^"\\]|\\.)*"|'[^']*')"""
SH_SAY = (
    # die "…", fail "$E_CONFIG" "…", a heredoc Python's fail("…")
    re.compile(r"\b(?:die|die_usage|die_internal|fail|warn|err|refuse|deploy_warn_marker)(?:\(f?|\s+(?:\"?\$?\w+\"?\s+)?)" + _QUOTED),
    # deploy.sh: phase1_stop <code> "<file>" "…", phase1_stop_end "<what>" "…"
    re.compile(r"\bphase1_stop\s+\w+\s+\S+\s+" + _QUOTED),
    re.compile(r"\bphase1_stop_end\s+\"[^\"]*\"\s+" + _QUOTED),
    re.compile(r"\becho\s+" + _QUOTED + r"\s*>&2"),
    re.compile(r"\b(?:reason=|die_json\s+\d+\s+\"[a-z_]+\"\s+)" + _QUOTED),  # vpn-bot-protocol-uninstall
    re.compile(r"^\s*row\s+[A-Z]+\s.*\s" + _QUOTED + r"(?:$|;)"),  # vpn-bot-host-check: a finding's text comes last
)

# The codes an answer carries next to its text. Shown as they are today.
CODES: Mapping[str, tuple[str, str, tuple[str, ...]]] = {
    "relay_update_state": ("scripts/vpn-relay-agent", "Карточка relay: «Обновление: …»",
                           ("running", "noop", "succeeded", "failed")),
    "deploy_step": ("scripts/deploy.sh", "Обновление бота и relay: шаги",
                    ("preflight", "fetch", "tests", "checks", "backup", "install", "restart", "verify")),
    "deploy_reason": ("scripts/deploy.sh", "Обновление бота и relay: причина",
                      ("busy", "fetch", "dns", "egress", "preflight", "no_venv", "tests", "tests_oom", "ci_pending",
                       "ci_failed", "checks", "db_migration", "upstream", "rolled_back", "failed", "timeout",
                       "oom_killed", "stalled")),
    "deploy_warn": ("scripts/deploy.sh", "Обновление бота и relay: предупреждения",
                    ("upstream_preexisting", "flaky_tests", "tests_unlimited", "ci_audit", "conntrack_missing", "no_personal_key")),
    "packages_step": ("scripts/vpn-pkg-update", "Прогресс обновления пакетов relay: «🔄 <шаг> — 12/46»",
                      ("starting", "preflight", "repair", "update", "upgrade", "restart", "after", "recheck", "done")),
    "packages_fail": ("scripts/vpn-pkg-update", "Отчёт по пакетам relay: «не удалось — <причина>»",
                      ("unit", "apt_update", "apt_simulate", "apt_failed", "dpkg_lock", "dpkg_audit", "disk", "disk:boot",
                       "busy", "running", "failed", "crashed", "stopped", "systemd")),
    "packages_end": ("scripts/vpn-pkg-update", "Отчёт по пакетам relay: «Почему остановилось: …»",
                     ("oom-kill", "signal", "exit-code", "timeout", "core-dump", "watchdog", "resources", "reboot", "unknown")),
    "packages_skip": ("scripts/vpn-pkg-update", "Пакеты: плановая перезагрузка пропущена, причина",
                      ("interrupted", "dpkg_audit", "dpkg_lock", "upgrade", "kernel")),
    "packages_outcome": ("services/relays.py", "Отчёт по пакетам relay: «не подтвердилось (<итог>)»",
                         ("unconfirmed", "timeout")),
    "probe_stage": ("scripts/vpn-relay-failover", "Карточка relay: проверка апстрима", ("dns", "tcp", "tls", "http", "cut")),
    "failover_reason": ("scripts/vpn-relay-failover", "Карточка relay и оповещения: почему переключился",
                        ("dead", "return", "manual", "removed", "main_dead", "drill", "switch_failed", "refused", "busy",
                         "failed", "interval", "elsewhere")),
    "net_result": ("scripts/vpn-relay-netcheck", "Карточка relay: сеть", ("ok", "dns", "egress", "unknown")),
    "system_state": ("systemctl is-system-running", "Отчёт по пакетам: состояние systemd",
                     ("running", "degraded", "starting", "initializing", "maintenance", "stopping", "offline", "unknown")),
    "ufw_what": ("scripts/vpn-bot-ufw-apply", "UFW: сообщение о смене правил", ("incoming policy", "ufw")),
    "ufw_state": ("scripts/vpn-bot-ufw-apply", "UFW: сообщение о смене правил",
                  ("allow", "deny", "reject", "active", "inactive", "unknown")),
    "run_state": ("services/wizard.py", "Первичная настройка: чем закончился запуск мастера",
                  ("succeeded", "rolled_back", "failed", "cancelled")),
    "proxy_status": ("models/enums.py", "Прокси: статус доступа",
        ("pending_apply", "active", "suspended", "apply_failed", "pending_revoke", "revoked", "revoke_failed", "inactive", "pending_delete", "delete_failed", "deleted")),
    "request_status": ("models/enums.py", "Заявка на доступ: статус",
        ("pending", "approved", "rejected")),
    "batch_status": ("services/announcements.py", "Рассылка: статус",
        ("scheduled", "pending", "sending", "completed", "failed", "cancelled")),
    "health": ("services/health.py", "Диагностика: общий итог",
        ("ok", "warning", "degraded", "failed")),
    "feed_status": ("adapters/warp_feed_fetcher.py", "WARP split: чем закончилась загрузка источника",
        ("ok", "not-modified", "cached", "error", "empty")),
    "host_verdict": ("scripts/vpn-bot-host-check", "Проверка хоста: что не так", ("BEATEN", "MISMATCH", "LATENT")),
    "host_family": ("scripts/vpn-bot-host-check", "Проверка хоста: о чём находка",
        ("sshd", "sysctl", "unit", "masked", "danted", "ufw", "ssh-port", "account", "conffile", "invariant",
         "logrotate", "pristine", "proc", "registry", "sudo", "accepted", "security")),
    "dns_purpose": ("repositories/dns_records.py", "Смена домена: зачем нужна A-запись", ("host", "fallback_origin")),
    "split_mode": ("services/warp_split_feeds.py", "WARP split: режим обновления", ("off", "review", "auto")),
    "split_decision": ("services/warp_split_feeds.py", "WARP split: история обновлений",
                       ("applied", "queued", "nochange", "rejected", "failed")),
    "split_reason": ("services/warp_split_feeds.py", "WARP split: история обновлений, причина",
                     ("mode-off", "merge-failed", "identical", "auto-applied", "approved", "declined", "guard", "shrink-add",
                      "shrink-subtract", "growth", "empty-source", "stale-source", "streak", "review-mode")),
    "proof_kind": ("scripts/vpn-bot-ssh-port", "SSH-порт: чем подтверждён переезд", ("journal", "bot", "agent", "relay-probe")),
    "dkms_state": ("dkms status", "Пакеты: почему заблокирована перезагрузка", ("missing", "added", "built", "installed")),
    "unit_state": ("systemctl is-active", "Модули, мастер, карточка relay: состояние службы",
                   ("active", "inactive", "failed", "activating", "deactivating", "reloading", "unknown")),
}

# Calls whose text is a log line, a command or a check of a value — never an answer.
SKIP_CALLS = re.compile(
    r"^(re\.|logger|self\.logger|logging|self\._log|.*\.execute|argparse|conn\.|cur\.|dst\.|db\.|parser|p\.add|p\.error|sub\.add|.*add_argument|.*add_parser|log\.write|"
    r"ctx\.log|c\.log|self\.log|.*\.log\.write|print$|sys\.exit|sys\.std|subprocess\.CompletedProcess|OSError|"
    r"write_atomic|.*\.startswith|.*\.write_text|host\.run|journal$|run$|os\.|shutil\.|ctx\.run|lib\.host_path|"
    r"_read_capped|usage)")
CODED = "phrase"  # phrase("code", "English {x}", x=…): a text that already carries its code
PLACEHOLDER = re.compile(r"(?<!\{)\{([a-z_][a-z0-9_]*)\}(?!\})")
_BOUNDARY = "\x00"
_CYRILLIC = re.compile(r"[А-Яа-яЁё]")


@dataclass(slots=True)
class Phrase:
    """One text in a source: the template, its arguments (name → expression), the phrases inside them."""

    node: ast.expr
    template: str
    args: list[tuple[str, str, ast.expr]]
    line: int
    code: str = ""
    nested: list[Phrase] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Row:
    source: str
    code: str
    where: str
    now: str
    will_be: str


# ── Python sources ───────────────────────────────────────────────────────────
def _parts(node: ast.AST) -> list[str | ast.expr] | None:
    """A string expression as literals and expressions, or None when it is not one."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        return [str(v.value) if isinstance(v, ast.Constant) else v for v in node.values]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _parts(node.left), _parts(node.right)
        if left is None and right is None:
            return None
        joined: list[str | ast.expr] = []
        joined += left if left is not None else [node.left]
        joined += right if right is not None else [node.right]
        return joined
    return None


def is_phrase(parts: Iterable[str | ast.expr]) -> bool:
    """Words for a reader: a word next to a space, not a lone key, path or flag."""
    text = "".join(p if isinstance(p, str) else _BOUNDARY for p in parts)
    literal = text.replace(_BOUNDARY, "")
    if " " in literal.strip() and re.search(r"[A-Za-z]{2,}", literal):
        return True
    return " " in text.strip() and _BOUNDARY in text and bool(re.search(r"(?:^|[ (])[A-Za-z]{2,}(?:$|[ ,:;)])", text))


# Calls that only change how a value looks: the argument is named after what is inside.
_WRAPPERS = frozenset(
    "sorted list set str int iso one short csv unroot redact redact_text round abs dict code size_text h table_name map "
    "type fingerprint Path zones_text cert_line ports_field repr".split())
_OUTPUT_CALLS = frozenset({"tail", "failure", "cert_failure", "_cf_error_text", "_deploy_reason"})
_OUTPUT_NAMES = frozenset({"text", "out", "text2", "back", "stdout", "stderr"})


def _raw_name(e: ast.expr | None) -> str:
    """What to call the argument *e*: ``out`` for another program's output, else its own name."""
    if isinstance(e, ast.Name):
        return e.id
    if isinstance(e, ast.Attribute):
        return "exc" if e.attr == "strerror" else "out" if e.attr in {"stdout", "stderr"} else e.attr
    if isinstance(e, ast.Subscript):
        if isinstance(e.slice, ast.Constant) and isinstance(e.slice.value, str):
            return e.slice.value
        return _raw_name(e.value)
    if isinstance(e, ast.Call):
        return _call_name(e)
    if isinstance(e, ast.BoolOp):
        return _raw_name(e.values[0])
    if isinstance(e, ast.BinOp):
        return _raw_name(e.right if isinstance(e.left, ast.Constant) else e.left)
    if isinstance(e, ast.IfExp):
        for x in (e.body, e.orelse, e.test):
            if not isinstance(x, (ast.Constant, ast.JoinedStr)):
                return _raw_name(x)
        for x in (e.body, e.orelse):
            for v in x.values if isinstance(x, ast.JoinedStr) else ():
                if isinstance(v, ast.FormattedValue):
                    return _raw_name(v.value)
        return _raw_name(e.test)
    if isinstance(e, ast.Compare):
        return _raw_name(e.left)
    if isinstance(e, ast.UnaryOp):
        return _raw_name(e.operand)
    if isinstance(e, ast.JoinedStr):
        return next((_raw_name(v.value) for v in e.values if isinstance(v, ast.FormattedValue)), "value")
    if isinstance(e, (ast.GeneratorExp, ast.ListComp)):
        return _raw_name(e.generators[0].iter)
    return "value"


def _call_name(e: ast.Call) -> str:
    f = e.func
    owner = f.value if isinstance(f, ast.Attribute) else None
    name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
    first = e.args[0] if e.args else None
    if name in _OUTPUT_CALLS:
        return "out"
    if name in {"strip", "rstrip", "splitlines"} and owner is not None:
        inner = _raw_name(owner)
        return "out" if inner in _OUTPUT_NAMES else inner
    if name == "get" and isinstance(first, ast.Constant):
        return str(first.value)
    if name == "join" and first is not None:
        return _raw_name(first)
    if name == "len":
        return "count"
    if name in _WRAPPERS:
        return _raw_name(e.args[-1] if name in {"redact", "map"} and len(e.args) > 1 else first or f)
    if owner is not None and name in {"items", "values", "keys", "format", "replace", "upper", "lower", "group"}:
        return _raw_name(owner)
    return name or "value"


def arg_name(e: ast.expr) -> str:
    name = re.sub(r"\W", "_", _raw_name(e)).strip("_").lower() or "value"
    if name == "exception":
        name = "exc"
    return f"{name}_" if keyword.iskeyword(name) or name[0].isdigit() else name


def _value_phrases(e: ast.expr) -> list[ast.expr]:
    """The phrases an argument can turn into: ``"held" if hold else "released, waiting"``."""
    if isinstance(e, ast.IfExp):
        return _value_phrases(e.body) + _value_phrases(e.orelse)
    if isinstance(e, ast.BoolOp):
        return [x for v in e.values for x in _value_phrases(v)]
    if isinstance(e, ast.Call) and isinstance(e.func, ast.Attribute) and e.func.attr == "join" and e.args:
        return _value_phrases(e.args[0])
    if isinstance(e, (ast.List, ast.Tuple)):
        return [x for v in e.elts for x in _value_phrases(v)]
    if isinstance(e, ast.Call) and isinstance(e.func, ast.Name) and e.func.id == "filter" and len(e.args) == 2:
        return _value_phrases(e.args[1])
    if isinstance(e, (ast.GeneratorExp, ast.ListComp)):  # ``x for x in ("a", "b") if x``: the phrases are in the source
        return _value_phrases(e.generators[0].iter if isinstance(e.elt, ast.Name) else e.elt)
    parts = _parts(e)
    if parts is not None and re.search(r"[A-Za-z]{2,}", "".join(p for p in parts if isinstance(p, str))):
        return [e]
    return []


def build(node: ast.expr) -> Phrase:
    """*node* as a template with named arguments."""
    template, args, nested = "", [], []
    names: dict[str, str] = {}
    for part in _parts(node) or []:
        if isinstance(part, str):
            template += part.replace("{", "{{").replace("}", "}}")
            continue
        value = part.value if isinstance(part, ast.FormattedValue) else part
        source = ast.unparse(value)
        if isinstance(part, ast.FormattedValue):
            if part.conversion == ord("r"):
                source = f"repr({source})"
            if isinstance(part.format_spec, ast.JoinedStr):
                spec = "".join(str(v.value) for v in part.format_spec.values if isinstance(v, ast.Constant))
                source = f"format({source}, {spec!r})"
        if source not in names:
            base = name = arg_name(value)
            taken, n = set(names.values()), 2
            while name in taken:
                name, n = f"{base}{n}", n + 1
            names[source] = name
            args.append((name, source, value))
            nested += [build(x) for x in _value_phrases(value)]
        template += "{" + names[source] + "}"
    return Phrase(node, template, args, node.lineno, nested=nested)


def _docstrings(tree: ast.AST) -> set[ast.AST]:
    owners = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)
    return {n.body[0].value for n in ast.walk(tree)
            if isinstance(n, owners) and n.body and isinstance(n.body[0], ast.Expr)}


def _context(node: ast.AST, parents: Mapping[ast.AST, ast.AST]) -> ast.AST | None:
    up = parents.get(node)
    while up is not None and not isinstance(up, (ast.Call, ast.Dict, ast.stmt)):
        up = parents.get(up)
    return up


def _is_answer_print(call: ast.Call, source: str) -> bool:
    """A ``print`` whose line the bot shows: a wizard step's stderr, a line helper's output."""
    if not (isinstance(call.func, ast.Name) and call.func.id == "print"):
        return False
    to_stderr = any(k.arg == "file" and ast.unparse(k.value) == "sys.stderr" for k in call.keywords)
    return source in LINE_OUTPUT or (source.startswith(STEP_OUTPUT) and to_stderr)


def _is_coded(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == CODED
            and len(node.args) == 2)


def python_phrases(text: str, source: str = "") -> list[Phrase]:
    """The phrases of one Python source, in order. A phrase inside ``phrase("code", …)`` has its code."""
    tree = ast.parse(text)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    seen: set[ast.AST] = _docstrings(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            seen.update(ast.walk(node))
    found: list[Phrase] = []
    nodes = [n for n in ast.walk(tree) if isinstance(n, (ast.Constant, ast.JoinedStr, ast.BinOp, ast.Call))]
    nodes.sort(key=lambda n: (n.lineno, n.col_offset, -(n.end_lineno or 0), -(n.end_col_offset or 0)))
    for node in nodes:
        if node in seen:
            continue
        if isinstance(node, ast.Call):
            if _is_coded(node):
                code, template = node.args
                if isinstance(code, ast.Constant) and isinstance(template, ast.Constant):
                    seen.update((code, template))
                    args = [(k.arg or "", ast.unparse(k.value), k.value) for k in node.keywords]
                    found.append(Phrase(node, str(template.value), args, node.lineno, code=str(code.value)))
            continue
        if any(_is_coded(inner) for inner in ast.walk(node)):  # «"; " + phrase(…)»: the phrase counts, not the sum
            continue
        parts = _parts(node)
        if parts is None:
            continue
        seen.update(ast.walk(node))
        if not is_phrase(parts) or any(isinstance(part, str) and "\r" in part for part in parts):  # an HTTP request
            continue
        if isinstance(parents.get(node), ast.Compare):  # looked for in another program's output
            continue
        around = _context(node, parents)
        if isinstance(around, ast.Call) and SKIP_CALLS.match(ast.unparse(around.func)) and not _is_answer_print(around, source):
            continue
        found.append(build(node))
    return sorted([*found, *_assigned_words(tree, found)], key=lambda p: p.line)


def _assigned_words(tree: ast.AST, found: Iterable[Phrase]) -> Iterator[Phrase]:
    """The words a phrase takes from a variable: ``back = "restored" if ok else …`` and then ``f"… ({back})"``."""
    functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    seen = {node for phrase in flat(found) for node in ast.walk(phrase.node)}
    wanted: dict[ast.AST, set[str]] = {}
    for phrase in flat(found):
        inside = [f for f in functions if f.lineno <= phrase.line <= (f.end_lineno or 0)]
        if inside:
            names = {x.id for _, _, value in phrase.args for x in ast.walk(value) if isinstance(x, ast.Name)}
            wanted.setdefault(max(inside, key=lambda f: f.lineno), set()).update(names)
    for function, names in wanted.items():
        for node in ast.walk(function):
            if not isinstance(node, ast.Assign) or not any(isinstance(t, ast.Name) and t.id in names for t in node.targets):
                continue
            for value in _value_phrases(node.value):
                if value not in seen and isinstance(value, ast.Constant) and re.fullmatch(r"[a-z]{3,}", str(value.value)):
                    seen.add(value)
                    yield build(value)


def flat(phrases: Iterable[Phrase]) -> Iterator[Phrase]:
    for phrase in phrases:
        yield phrase
        yield from flat(phrase.nested)


# ── the other sources ────────────────────────────────────────────────────────
def shell_phrases(text: str) -> list[tuple[int, str]]:
    """What a bash source says through its failure and warning functions: (line, text)."""
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        found += [(number, m.group("text")[1:-1]) for say in SH_SAY for m in say.finditer(line) if " " in m.group("text")]
    return found


def _service_errors(root: Path) -> frozenset[str]:
    """The names of every class of the ServiceError family in the runtime code."""
    bases: dict[str, set[str]] = {}
    for path in runtime_files(root):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ClassDef):
                bases.setdefault(node.name, set()).update(ast.unparse(b).rsplit(".", 1)[-1] for b in node.bases)
    family = {"ServiceError"}
    while True:
        more = {name for name, of in bases.items() if of & family} - family
        if not more:
            return frozenset(family - set(dir(builtins)))
        family |= more


def runtime_files(root: Path) -> list[Path]:
    return [p for d in ("bot", "services", "adapters", "repositories", "warp", "utils") for p in sorted((root / d).rglob("*.py"))]


def keyless_errors(root: Path) -> list[tuple[str, str]]:
    """``raise SomeServiceError("text")`` without a catalogue key: (file:line, text)."""
    family = _service_errors(root)
    found = []
    for path in runtime_files(root):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call)):
                continue
            call = node.exc
            if ast.unparse(call.func).rsplit(".", 1)[-1] not in family or any(k.arg in {"key", None} for k in call.keywords):
                continue
            if not call.args or _parts(call.args[0]) is None:
                continue
            found.append((f"{path.relative_to(root)}:{node.lineno}", build(call.args[0]).template))
    return found


# What is never prose: code, tags, placeholders, links, paths, .env and other suffixes, key=value, &lt;, @names.
_MARKUP = re.compile(
    r"<(code|pre)>.*?</\1>|<[^>]+>|\{[^}]*\}|https?://\S+|&\w+;|@\w+|(?<!\w)~?/[\w.*#/-]+"
    r"|\b(?:docs|scripts|deploy|origin)/[\w.*#/-]+|(?<![\w)])\.[a-z][\w.-]*|\b[\w-]*=\w*", re.DOTALL)
_LATIN = re.compile(r"[A-Za-z][A-Za-z0-9_.+-]*")
# Names, not words: VARIABLES_LIKE_THIS, files, units, versions, snake_case identifiers.
_IDENTIFIER = re.compile(
    r"[A-Z][A-Z0-9]*(_[A-Z0-9]*)+|[a-z0-9]+(_[a-z0-9]+)+(\.\w+)*|[\w.-]+\.(sh|md|json|log|timer|service|conf|yaml|html|env|key|js|gz|net|d)"
    r"|v?\d[\w.]*|[a-z]+[A-Z]\w*")


def keep_english(root: Path = ROOT) -> frozenset[str]:
    """The terms that stay English in a Russian text (lower case), one per line."""
    lines = (root / KEEP_ENGLISH).read_text(encoding="utf-8").splitlines()
    return frozenset(line.strip().lower() for line in lines if line.strip() and not line.startswith("#"))


def english_words(text: str, keep: frozenset[str]) -> list[str]:
    """The English words of a Russian string that are neither kept terms nor identifiers."""
    plain = _MARKUP.sub(" ", text)
    # A kept term that is not one plain word («Let's Encrypt», «1Password») goes first, as a whole.
    for term in sorted((k for k in keep if not _LATIN.fullmatch(k)), key=len, reverse=True):
        plain = re.sub(re.escape(term), " ", plain, flags=re.IGNORECASE)
    words = []
    for match in _LATIN.finditer(plain):
        word = match.group().rstrip(".-+")
        if len(word) < 2 or word.lower() in keep or _IDENTIFIER.fullmatch(word):
            continue
        words.append(word)
    return words


# ── the table ────────────────────────────────────────────────────────────────
_STOP = frozenset("a an the of to is are was it its this that and or in on at for with by be s".split())


def slug(template: str) -> str:
    """The code of a new phrase: its first significant words."""
    words = [w.lower() for w in re.findall(r"[A-Za-z0-9]+", PLACEHOLDER.sub(" ", template))]
    return "_".join([w for w in words if w not in _STOP][:6] or words[:6])[:44].strip("_") or "text"


def read_table(root: Path = ROOT) -> list[Row]:
    path = root / TABLE
    if not path.is_file():
        return []
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle, delimiter="\t", quotechar='"'))
    return [Row(*row) for row in rows[1:] if len(row) == len(COLUMNS)]


def _phrase_rows(root: Path, before: Mapping[str, Row]) -> Iterator[Row]:
    codes: dict[str, str] = {}
    taken = {row.code for row in before.values()}
    for source, where in {**PY_SOURCES, **BOT_SOURCES}.items():
        lines: dict[str, list[int]] = {}
        given: dict[str, str] = {}
        for phrase in flat(python_phrases((root / source).read_text(encoding="utf-8"), source)):
            if phrase.template.strip() and not _CYRILLIC.search(re.sub(r"«[^»]*»", "", phrase.template)):
                lines.setdefault(phrase.template, []).append(phrase.line)
                given[phrase.template] = phrase.code
        for template, at in lines.items():
            known = before.get(template)
            code = given[template] or codes.get(template) or (known.code if known else "")
            if not code:
                base = code = slug(template)
                n = 2
                while code in taken:
                    code, n = f"{base}_{n}", n + 1
            taken.add(code)
            codes[template] = code
            will_be = known.will_be if known else ""
            yield Row(f"{source}:{','.join(map(str, at[:4]))}", code, "" if will_be == NOT_SHOWN else where, template, will_be)


def rows(root: Path = ROOT) -> list[Row]:
    """The whole table. The Russian column and the codes of known phrases come from the present one."""
    present = read_table(root)
    # One template has one row per source; a shown one outranks «не показывается».
    before: dict[str, Row] = {}
    for row in present:
        if ":" not in row.code and (row.now not in before or before[row.now].will_be in {"", NOT_SHOWN}):
            before[row.now] = row
    out = list(_phrase_rows(root, before))
    for group, (source, where, codes) in CODES.items():
        for code in codes:
            known = next((r for r in present if r.code == f"{group}:{code}"), None)
            out.append(Row(source, f"{group}:{code}", where, code, known.will_be if known else ""))
    for source, lines in SH_LINES.items():
        for code, template in lines:
            known = before.get(template)
            out.append(Row(f"{source}:1", code, SH_SOURCES[source][0], template, known.will_be if known else ""))
    for source, (where, will_be) in SH_SOURCES.items():
        for number, text in shell_phrases((root / source).read_text(encoding="utf-8")):
            out.append(Row(f"{source}:{number}", "", where, text, will_be))
    for at, text in keyless_errors(root):
        known = before.get(text)
        out.append(Row(at, "", "Ответ на действие: ошибка сервиса без ключа каталога", text, known.will_be if known else ""))
    keep = keep_english(root)
    words: dict[str, list[str]] = {}
    for key, text in russian_strings(root).items():
        for word in english_words(text, keep):
            keys = words.setdefault(word.lower(), [])
            if key not in keys:
                keys.append(key)
    for word, keys in sorted(words.items()):
        known = next((r for r in present if r.code == f"word:{word}"), None)
        more = f" … ещё {len(keys) - 6}" if len(keys) > 6 else ""
        out.append(Row("i18n/ru.py", f"word:{word}", "Строки каталога: " + ", ".join(keys[:6]) + more, word,
                       known.will_be if known else ""))
    return out


def russian_strings(root: Path = ROOT) -> dict[str, str]:
    """The ``STRINGS`` of i18n/ru.py, read without importing the bot."""
    for node in ast.parse((root / "i18n/ru.py").read_text(encoding="utf-8")).body:
        target = node.target if isinstance(node, ast.AnnAssign) else node.targets[0] if isinstance(node, ast.Assign) else None
        if isinstance(target, ast.Name) and target.id == "STRINGS" and isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value:
            value = ast.literal_eval(node.value)
            return {str(k): str(v) for k, v in value.items()}
    raise SystemExit("i18n/ru.py has no STRINGS")


def render(table: Iterable[Row]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, delimiter="\t", quotechar='"', lineterminator="\n")
    writer.writerow(COLUMNS)
    for row in table:
        writer.writerow((row.source, row.code, row.where, row.now, row.will_be))
    return out.getvalue()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="service phrases that reach the bot's screens")
    parser.add_argument("--write", action="store_true", help=f"regenerate {TABLE}")
    parser.add_argument("--tsv", action="store_true", help="print the table")
    args = parser.parse_args(argv)
    table = rows()
    if args.write:
        (ROOT / TABLE).write_text(render(table), encoding="utf-8")
    if args.tsv:
        sys.stdout.write(render(table))
        return 0
    known = {*PY_SOURCES, *BOT_SOURCES, *SH_SOURCES, "i18n/ru.py"}
    counts: dict[str, int] = {}
    for row in table:
        source = re.sub(r":[\d,]+$", "", row.source)
        source = source if source in known else "other"
        counts[source] = counts.get(source, 0) + 1
    for source, n in counts.items():
        print(f"{n:5}  {source}")
    empty = [row for row in table if not row.will_be]
    print(f"{len(table):5}  rows, {len(empty)} without a Russian text")
    for row in empty[:40]:
        print(f"       {row.source}: {row.now[:100]!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
