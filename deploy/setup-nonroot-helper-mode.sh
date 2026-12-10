#!/usr/bin/env bash
set -euo pipefail

# Idempotent sudo-helper non-root production preparation.
# This script installs helpers and permissions only; it does not restart the
# active vpn-bot systemd service.

BOT_USER="${BOT_USER:-vpn-bot}"
BOT_GROUP="${BOT_GROUP:-vpn-bot}"
BOT_HOME="${BOT_HOME:-/var/lib/vpn-bot}"
BOT_SHELL="${BOT_SHELL:-/usr/sbin/nologin}"
APP_DIR="${APP_DIR:-/opt/vpn-service}"
ENV_FILE="${ENV_FILE:-${APP_DIR}/.env}"
XRAY_CONFIG_PATH="${XRAY_CONFIG_PATH:-/usr/local/etc/xray/config.json}"
AWG_CONFIG_PATH="${AWG_CONFIG_PATH:-/etc/amnezia/amneziawg/awg0.conf}"
MTPROTO_MANAGED_DIR="${MTPROTO_MANAGED_DIR:-/etc/mtproxy/vpn-bot}"
# The checkout this script belongs to: every repo file below is found from here, so
# the script works from any cwd (a relative default used to fail halfway through,
# with the helpers installed and the units not).
REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
HELPER_SOURCE_DIR="${HELPER_SOURCE_DIR:-${REPO_ROOT}/deploy/helpers}"
WARP_HELPER_SOURCE_DIR="${WARP_HELPER_SOURCE_DIR:-${REPO_ROOT}/scripts}"
SUDOERS_SOURCE="${SUDOERS_SOURCE:-${REPO_ROOT}/deploy/sudoers.d/vpn-bot.example}"
SUDOERS_TARGET="${SUDOERS_TARGET:-/etc/sudoers.d/vpn-bot}"

# Installs SUDOERS_SOURCE as SUDOERS_TARGET without ever leaving a broken file under
# the live name: a truncated or invalid /etc/sudoers.d/vpn-bot makes sudo refuse
# EVERY user, the operator included. The copy goes to an inert name in the same
# directory first (sudo skips includedir files whose names contain a '.'), is
# checked there by visudo, then renamed over the target — atomic, one filesystem.
install_sudoers() {
  local dir tmp
  visudo -cf "${SUDOERS_SOURCE}" || return 1
  dir="$(dirname -- "${SUDOERS_TARGET}")"
  tmp="$(mktemp "${dir}/.$(basename -- "${SUDOERS_TARGET}").XXXXXXXX")" || return 1
  if ! install -o root -g root -m 0440 "${SUDOERS_SOURCE}" "${tmp}" || ! visudo -cf "${tmp}"; then
    rm -f -- "${tmp}"
    echo "The installed sudoers copy did not pass visudo; ${SUDOERS_TARGET} was left as it was." >&2
    return 1
  fi
  mv -f -- "${tmp}" "${SUDOERS_TARGET}"
}

# Test seam: the suite sources this file to drive install_sudoers on tmp paths.
# shellcheck disable=SC2317  # `exit` is reached when the file is executed, not sourced
if [[ "${SETUP_NONROOT_SELFTEST:-0}" == "1" ]]; then return 0 2>/dev/null || exit 0; fi

if [[ "${EUID}" -ne 0 ]]; then
  echo "Run this script as root on the VDS." >&2
  exit 1
fi

if getent group "${BOT_GROUP}" >/dev/null; then
  echo "Group ${BOT_GROUP} already exists."
else
  groupadd --system "${BOT_GROUP}"
  echo "Created system group ${BOT_GROUP}."
fi

if id -u "${BOT_USER}" >/dev/null 2>&1; then
  echo "User ${BOT_USER} already exists."
else
  useradd \
    --system \
    --gid "${BOT_GROUP}" \
    --home-dir "${BOT_HOME}" \
    --no-create-home \
    --shell "${BOT_SHELL}" \
    --comment "VPN Telegram Bot" \
    "${BOT_USER}"
  echo "Created system user ${BOT_USER}."
fi

install -d -o "${BOT_USER}" -g "${BOT_GROUP}" -m 0700 "${APP_DIR}/data"
# Fix ownership of existing DB files left behind by a previous root-owned install.
find "${APP_DIR}/data" -maxdepth 1 -type f \( -name 'vpn.db' -o -name 'vpn.db-wal' -o -name 'vpn.db-shm' \) \
  -exec chown "${BOT_USER}:${BOT_GROUP}" {} \;
install -d -o "${BOT_USER}" -g "${BOT_GROUP}" -m 0700 "${APP_DIR}/logs"
install -d -o "${BOT_USER}" -g "${BOT_GROUP}" -m 0700 /run/vpn-bot
install -d -o "${BOT_USER}" -g "${BOT_GROUP}" -m 0700 /run/vpn-bot/xray
install -d -o "${BOT_USER}" -g "${BOT_GROUP}" -m 0700 /run/vpn-bot/awg
install -d -o "${BOT_USER}" -g "${BOT_GROUP}" -m 0700 /run/vpn-bot/mtproxy
install -d -o "${BOT_USER}" -g "${BOT_GROUP}" -m 0700 /run/vpn-bot/warp

if [[ -f "${ENV_FILE}" ]]; then
  chown root:"${BOT_GROUP}" "${ENV_FILE}"
  chmod 0640 "${ENV_FILE}"
fi

install -o root -g root -m 0755 "${HELPER_SOURCE_DIR}/vpn-bot-socks5-user" /usr/local/sbin/vpn-bot-socks5-user
install -o root -g root -m 0755 "${HELPER_SOURCE_DIR}/vpn-bot-xray-apply" /usr/local/sbin/vpn-bot-xray-apply
install -o root -g root -m 0755 "${HELPER_SOURCE_DIR}/vpn-bot-awg-apply" /usr/local/sbin/vpn-bot-awg-apply
install -o root -g root -m 0755 "${HELPER_SOURCE_DIR}/vpn-bot-mtproxy-apply" /usr/local/sbin/vpn-bot-mtproxy-apply
# Cascade removal of a protocol from the host (docs/protocol-uninstall.md). Root
# runs it from the checkout in the root model; helper mode needs this copy, which
# the sudoers file below grants by exact path.
install -o root -g root -m 0755 "${HELPER_SOURCE_DIR}/vpn-bot-protocol-uninstall" /usr/local/sbin/vpn-bot-protocol-uninstall

# WARP outbound-IP masking helpers live in scripts/ (not deploy/helpers/). They
# must be (re)installed here too, otherwise a `git reset` deploy leaves the stale
# /usr/local/sbin copy in place — which is exactly what shipped the broken routing
# helper before. Keep them byte-for-byte in sync with the checkout on every run.
install -o root -g root -m 0755 "${WARP_HELPER_SOURCE_DIR}/vpn-bot-warp-install" /usr/local/sbin/vpn-bot-warp-install
install -o root -g root -m 0755 "${WARP_HELPER_SOURCE_DIR}/vpn-bot-warp-iface" /usr/local/sbin/vpn-bot-warp-iface
install -o root -g root -m 0755 "${WARP_HELPER_SOURCE_DIR}/vpn-bot-warp-routes" /usr/local/sbin/vpn-bot-warp-routes
install -o root -g root -m 0755 "${WARP_HELPER_SOURCE_DIR}/vpn-bot-warp-status" /usr/local/sbin/vpn-bot-warp-status

# WARP post-activation layer: selective-split and boot-failsafe.
# These are additive on top of the full-tunnel base (warp-routes). They are
# installed unconditionally so a git-reset deploy keeps /usr/local/sbin in sync,
# but NOT auto-enabled — the operator enables them via the runbook.
install -o root -g root -m 0755 "${WARP_HELPER_SOURCE_DIR}/vpn-bot-warp-split" /usr/local/sbin/vpn-bot-warp-split
install -o root -g root -m 0755 "${WARP_HELPER_SOURCE_DIR}/warp-failsafe" /usr/local/sbin/warp-failsafe

# WARP split-list bot-control helper: validates + atomically writes
# /etc/vpn-bot/warp-split.list and restarts vpn-bot-warp-split. Grants are in
# the sudoers file below; the helper is root:root 0755 like all other helpers.
install -o root -g root -m 0755 "${WARP_HELPER_SOURCE_DIR}/vpn-bot-warp-split-apply" /usr/local/sbin/vpn-bot-warp-split-apply
# WARP split-routing on/off/restart/status helper: manages the per-prefix routes
# in table T + the root-owned disabled marker (honoured by vpn-bot-warp-split on
# every boot-apply). Never touches the awg-quick@out-warp interface/process.
install -o root -g root -m 0755 "${WARP_HELPER_SOURCE_DIR}/vpn-bot-warp-split-state" /usr/local/sbin/vpn-bot-warp-split-state
install -o root -g root -m 0644 "${REPO_ROOT}/deploy/vpn-bot-warp-split.service" /etc/systemd/system/vpn-bot-warp-split.service
install -o root -g root -m 0644 "${REPO_ROOT}/deploy/warp-failsafe.service" /etc/systemd/system/warp-failsafe.service
systemctl daemon-reload

# Danted WARP drop-in: install the current version and remove the legacy
# 10-after-warp.conf (After=warp-clients.service, now disabled).
install -d -o root -g root -m 0755 /etc/systemd/system/danted.service.d
install -o root -g root -m 0644 "${REPO_ROOT}/deploy/danted-warp.conf" \
  /etc/systemd/system/danted.service.d/vpn-bot-warp.conf
if [[ -f /etc/systemd/system/danted.service.d/10-after-warp.conf ]]; then
  rm -f /etc/systemd/system/danted.service.d/10-after-warp.conf
  echo "Removed stale danted drop-in 10-after-warp.conf."
fi

# Legacy WARP artifacts: the interface and its files were renamed tg-warp →
# out-warp. The pre-rename installer left /etc/amnezia/tg-warp.conf (carrying a
# PrivateKey) and tg-warp-routes.list orphaned on servers upgraded across the
# rename. Remove them so the stale key does not linger. The active out-warp.conf
# (+ its amneziawg/out-warp.conf symlink and .WORKING backup) and out-warp-routes.list
# are never touched.
if [[ -f /etc/amnezia/tg-warp.conf ]]; then
  rm -f /etc/amnezia/tg-warp.conf
  echo "Removed stale legacy WARP config tg-warp.conf."
fi
if [[ -f /etc/amnezia/tg-warp-routes.list ]]; then
  rm -f /etc/amnezia/tg-warp-routes.list
  echo "Removed stale legacy WARP routes list tg-warp-routes.list."
fi

# Legacy vpnbot -> vpn-bot rename migration. Earlier releases named the helpers,
# sudoers file, config dir and the split unit "vpnbot-*" / "/etc/vpnbot". Everything
# is now "vpn-bot-*". Move live state to the new paths and remove the stale
# old-named artifacts so the two never coexist. Each step is guarded so a re-run is a
# safe no-op. (dir renames are atomic and do not disturb a running process's open FDs.)
if [[ -d /etc/vpnbot && ! -e /etc/vpn-bot ]]; then
  mv /etc/vpnbot /etc/vpn-bot
  echo "Migrated /etc/vpnbot -> /etc/vpn-bot."
fi
if [[ -d /etc/mtproxy/vpnbot && ! -e /etc/mtproxy/vpn-bot ]]; then
  mv /etc/mtproxy/vpnbot /etc/mtproxy/vpn-bot
  echo "Migrated /etc/mtproxy/vpnbot -> /etc/mtproxy/vpn-bot."
fi
for stale in \
  vpnbot-socks5-user vpnbot-xray-apply vpnbot-awg-apply vpnbot-mtproxy-apply \
  vpnbot-warp-install vpnbot-warp-iface vpnbot-warp-routes vpnbot-warp-status \
  vpnbot-warp-split vpnbot-warp-split-apply vpnbot-warp-split-state; do
  if [[ -e "/usr/local/sbin/${stale}" ]]; then
    rm -f "/usr/local/sbin/${stale}"
    echo "Removed stale helper /usr/local/sbin/${stale}."
  fi
done
if [[ -f /etc/sudoers.d/vpnbot ]]; then
  rm -f /etc/sudoers.d/vpnbot
  echo "Removed stale sudoers /etc/sudoers.d/vpnbot."
fi
if [[ -f /etc/systemd/system/vpnbot-warp-split.service ]]; then
  systemctl disable --now vpnbot-warp-split.service 2>/dev/null || true
  rm -f /etc/systemd/system/vpnbot-warp-split.service
  systemctl daemon-reload
  echo "Removed stale unit vpnbot-warp-split.service (reinstalled as vpn-bot-warp-split.service)."
fi
if [[ -f /etc/systemd/system/danted.service.d/vpnbot-warp.conf ]]; then
  rm -f /etc/systemd/system/danted.service.d/vpnbot-warp.conf
  echo "Removed stale danted drop-in vpnbot-warp.conf."
fi

# /etc/vpn-bot/warp-split.list is deployment-specific — the operator creates it
# from deploy/warp-split.list.example (see runbook). Never overwrite the live file.
install -d -o root -g root -m 0755 /etc/vpn-bot

if [[ -f "${XRAY_CONFIG_PATH}" ]]; then
  chown nobody:"${BOT_GROUP}" "${XRAY_CONFIG_PATH}"
  chmod 0640 "${XRAY_CONFIG_PATH}"
fi

if [[ -f "${AWG_CONFIG_PATH}" ]]; then
  chown root:"${BOT_GROUP}" "${AWG_CONFIG_PATH}"
  chmod 0640 "${AWG_CONFIG_PATH}"
fi

if [[ -d "${MTPROTO_MANAGED_DIR}" ]]; then
  chown root:"${BOT_GROUP}" "${MTPROTO_MANAGED_DIR}"
  chmod 0750 "${MTPROTO_MANAGED_DIR}"
  find "${MTPROTO_MANAGED_DIR}" -maxdepth 1 -type f -name 'managed-secrets.json' -exec chown root:"${BOT_GROUP}" {} \; -exec chmod 0640 {} \;
  find "${MTPROTO_MANAGED_DIR}" -maxdepth 1 -type f -name 'mtproxy.env' -exec chown root:"${BOT_GROUP}" {} \; -exec chmod 0640 {} \;
fi

install_sudoers
visudo -cf "${SUDOERS_TARGET}"

cat <<EOF

sudo-helper non-root production preparation is installed.

Next manual steps:
- set PRIVILEGE_HELPERS_ENABLED=true and helper paths in ${ENV_FILE};
- run: python3 ${REPO_ROOT}/deploy/check-nonroot-helper-mode.py
- install deploy/vpn-bot.nonroot.example.service as the active unit if it is not already non-root (deploy/vpn-bot.service is the root+api default, not the non-root unit).

This script did not restart vpn-bot or replace the active systemd unit.
EOF
