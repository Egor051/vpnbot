#!/usr/bin/env bash
# The first setup end to end on a real ubuntu-24.04 VM with systemd (CI job setup-e2e):
#
#   install.sh → /start claim_<code> → «🧭 Первичная настройка» driven through the mock Bot
#   API: the domain, the Cloudflare token (a mock Cloudflare API), the certificate (an
#   acme.sh home of a test CA, adopted), VLESS REALITY + Hysteria2 installed by the bot
#   (the real nginx, xray and hysteria — the pinned release files from the helper's release
#   cache), the firewall, TOTP skipped, the self-check — which must be green. Then keys, the full
#   backup, «✅ Включить подписку» and a subscription, all through the bot, and real clients through
#   them: xray, hysteria, and the apps that read a config of their own, mihomo and sing-box.
#
# The network is CLOSED for root while the setup runs (an iptables owner match: every
# packet root sends off loopback is rejected): nothing the bot or its helpers do may need
# it. What they need comes from fixtures prepared before (tests/e2e/setup_e2e_fixtures.py,
# apt-get --download-only).
#
# Run as root: sudo MOCK_PYTHON=<python with aiohttp> bash tests/e2e/run_setup_e2e.sh
set -Eeuo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
INSTALL_SH="${REPO_ROOT}/scripts/install.sh"
MOCK_PYTHON="${MOCK_PYTHON:?MOCK_PYTHON must point at a python with aiohttp}"
MOCK="http://127.0.0.1:8081"
CF="http://127.0.0.1:8082"
TOKEN="7000000001:AAE2e$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32)"
CF_TOKEN="cfE2E_$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32)"
DOMAIN="vpn.e2e.test"
PUBLIC_IP="203.0.113.10"
ZONE="e2e.test"
OPERATOR=424242
APP_DIR=/opt/vpn-service
WORK="$(mktemp -d)"
PIDS=()

# shellcheck source=tests/e2e/runner_proxy.sh
. "${REPO_ROOT}/tests/e2e/runner_proxy.sh"

step() { printf '\n=== %s\n' "$*"; }
fail() { printf 'E2E FAILURE: %s\n' "$*" >&2; exit 1; }

open_network() {
  iptables -D OUTPUT -m owner --uid-owner 0 ! -o lo -j REJECT 2>/dev/null || true
  ip6tables -D OUTPUT -m owner --uid-owner 0 ! -o lo -j REJECT 2>/dev/null || true
}
cleanup() {
  open_network
  for pid in "${PIDS[@]}"; do kill "$pid" 2>/dev/null || true; done
}
trap cleanup EXIT

[[ "${EUID}" -eq 0 ]] || fail "run as root"
[[ ! -e "$APP_DIR" ]] || fail "$APP_DIR already exists — this must run on a fresh VM"

export INSTALL_REPO="file://${REPO_ROOT}"
export INSTALL_REF
INSTALL_REF="$(git -C "$REPO_ROOT" rev-parse HEAD)"
export TELEGRAM_API_BASE="$MOCK"
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0='*'

wait_http() {
  local url="$1"
  for _ in $(seq 1 50); do curl -fsS --max-time 2 "$url" >/dev/null 2>&1 && return 0; sleep 0.2; done
  fail "$url did not come up"
}

# --------------------------------------------------------------------------- #
step "mocks: Bot API on ${MOCK}, Cloudflare API on ${CF}"
MOCK_BOT_TOKEN="$TOKEN" "$MOCK_PYTHON" "${REPO_ROOT}/tests/e2e/mock_telegram_api.py" --port 8081 >"${WORK}/tg.log" 2>&1 &
PIDS+=($!)
MOCK_CF_TOKEN="$CF_TOKEN" MOCK_CF_ZONE="$ZONE" "$MOCK_PYTHON" "${REPO_ROOT}/tests/e2e/mock_cloudflare_api.py" --port 8082 \
  >"${WORK}/cf.log" 2>&1 &
PIDS+=($!)
wait_http "${MOCK}/_control/health"
wait_http "${CF}/_control/health"

# --------------------------------------------------------------------------- #
step "fixtures (network still open): release cache, the acme.sh home of a test CA, the apps, /etc/hosts, .debs"
python3 "${REPO_ROOT}/tests/e2e/setup_e2e_fixtures.py" releases
python3 "${REPO_ROOT}/tests/e2e/setup_e2e_fixtures.py" acme
python3 "${REPO_ROOT}/tests/e2e/setup_e2e_fixtures.py" apps
# The domain's A record takes main's PUBLIC address first — XRAY_PUBLIC_HOST, else the address
# the internet sees — and the interface address only when neither is known (audit Z05-006).
# Mocked here, whatever the runner's interface holds: XRAY_PUBLIC_HOST is a documentation
# address (set after install.sh, below), the egress probe cannot leave (root's network is
# closed) and the name resolves to loopback, which is neither — so the DNS step writes the
# record at the mock Cloudflare API, and it must be PUBLIC_IP. The interface fallback is
# covered on mocks in tests/test_first_setup.py.
python3 "${REPO_ROOT}/tests/e2e/setup_e2e_fixtures.py" hosts 127.0.0.1
apt-get update -q >/dev/null
# A fresh VPS has no nginx; the runner image ships one (disabled, its default site on :80).
# Purged, so the bot installs it as on a VPS: from the .debs downloaded here, network closed,
# policy-rc.d holding it, its default site off (the helper's real path, not "already there").
mapfile -t preinstalled < <(dpkg-query -W -f='${db:Status-Abbrev} ${Package}\n' 'nginx*' 'libnginx-mod*' 2>/dev/null \
  | awk '$1 ~ /^[ih]i/ {print $2}')
if ((${#preinstalled[@]})); then
  echo "purging the image's ${preinstalled[*]}"
  DEBIAN_FRONTEND=noninteractive apt-get purge -y -q "${preinstalled[@]}" >/dev/null
fi
DEBIAN_FRONTEND=noninteractive apt-get install -y -q --download-only --no-install-recommends nginx >/dev/null
ls /var/cache/apt/archives/nginx*.deb >/dev/null || fail "no nginx .deb in the apt cache"
# The setup's firewall step needs ufw (on the image as on a VPS; installed when missing).
command -v ufw >/dev/null || DEBIAN_FRONTEND=noninteractive apt-get install -y -q ufw >/dev/null

# --------------------------------------------------------------------------- #
step "install.sh"
printf '1\n%s\n' "$TOKEN" | bash "$INSTALL_SH" >"${WORK}/install.out" 2>"${WORK}/install.err" \
  || { cat "${WORK}/install.err"; fail "install.sh failed"; }
link="$(grep -oE 'https://t\.me/vpnbot_ci_bot\?start=claim_[A-Za-z0-9_-]+' "${WORK}/install.out" | head -n1)"
code="${link##*start=claim_}"
[[ -n "$code" ]] || fail "no claim link"
# What the root helpers will trust: the checkout's owner, modes and ACLs as install.sh left them.
umask
stat -c '%U:%G %a %n' / /opt "$APP_DIR" "$APP_DIR/deploy" "$APP_DIR/deploy/nginx" "$APP_DIR/deploy/nginx/selfsteal.conf" \
  "$APP_DIR/deploy/site/default/index.html" || true
if command -v getfacl >/dev/null; then getfacl -p /opt "$APP_DIR" "$APP_DIR/deploy/nginx/selfsteal.conf" 2>/dev/null || true; fi
for helper in vpn-bot-protocol-install vpn-bot-wizard-protocol vpn-bot-ufw-apply vpn-bot-cert; do
  [[ -x "/usr/local/sbin/${helper}" ]] || fail "install.sh did not install ${helper}"
done
# The bot talks to the mock Cloudflare API (loopback http only — config/settings.py).
printf 'CLOUDFLARE_API_BASE=%s/client/v4\n' "$CF" >>"$APP_DIR/.env"
# Main's public address, known before the setup (in place: the protocol install rewrites the line).
grep -q '^XRAY_PUBLIC_HOST=' "$APP_DIR/.env" || fail ".env has no XRAY_PUBLIC_HOST line"
sed -i "s/^XRAY_PUBLIC_HOST=.*/XRAY_PUBLIC_HOST=${PUBLIC_IP}/" "$APP_DIR/.env"
# The restore job's input (E2E_FULL_BACKUP_OUT, CI job setup-e2e): the offsite key, so «📥 Скачать
# полный бэкап» can encrypt; no schedule (the run is pressed, never started by the loop).
KEY=""
if [[ -n "${E2E_FULL_BACKUP_OUT:-}" ]]; then
  KEY="$("$MOCK_PYTHON" -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
  printf 'OFFSITE_BACKUP_ENCRYPTION_KEY=%s\nOFFSITE_BACKUP_INTERVAL=0\n' "$KEY" >>"$APP_DIR/.env"
fi
systemctl restart vpn-bot.service
sleep 5

# --------------------------------------------------------------------------- #
step "the runner image's own failed units (not this host's — reset, so the self-check judges the setup's)"
systemctl --failed --plain --no-legend --no-pager || true
systemctl reset-failed || true

# --------------------------------------------------------------------------- #
step "the runner's own outbound proxy off port 443 (tests/e2e/runner_proxy.sh)"
runner_proxy_aside "${WORK}/resolved.conf.d" \
  || fail "the runner's own ${RUNNER_PROXY_UNIT} could not be put aside"

# --------------------------------------------------------------------------- #
step "the network is closed for root from here on"
iptables -A OUTPUT -m owner --uid-owner 0 ! -o lo -j REJECT
ip6tables -A OUTPUT -m owner --uid-owner 0 ! -o lo -j REJECT 2>/dev/null || true
if curl -fsS --max-time 5 https://github.com >/dev/null 2>&1; then fail "root still reaches the network"; fi

# --------------------------------------------------------------------------- #
step "claim, then «🧭 Первичная настройка» (offered: no protocol on the host)"
curl -fsS --max-time 5 -H 'Content-Type: application/json' \
  -d "{\"user_id\": ${OPERATOR}, \"text\": \"/start claim_${code}\"}" "${MOCK}/_control/inject" >/dev/null
python3 "${REPO_ROOT}/tests/e2e/drive_setup.py" "$OPERATOR" "$DOMAIN" "$CF_TOKEN" | tee "${WORK}/drive.out" \
  || fail "the first setup did not succeed"

# --------------------------------------------------------------------------- #
step "the host after the setup"
for unit in vpn-bot xray nginx hysteria-server vpnbot-hy2-auth; do
  [[ "$(systemctl is-active "${unit}.service")" == active ]] || fail "${unit} is not active"
done
ss -Hltn | grep -q '127.0.0.1:8443' || fail "the self-steal does not listen"
ss -Hlun | grep -qE '(\*|0\.0\.0\.0|\[::\]):443\b' || fail "hysteria does not listen on UDP 443"
grep -q "^XRAY_SNI=${DOMAIN}$" "$APP_DIR/.env" || fail "XRAY_SNI is not the domain"
grep -q '^HYSTERIA2_ENABLED=true$' "$APP_DIR/.env" || fail "HYSTERIA2_ENABLED is not true"
[[ "$(stat -c '%U %a' /usr/local/etc/xray/config.json)" == "nobody 640" ]] || fail "config.json owner/mode"
openssl s_client -connect 127.0.0.1:8443 -servername "$DOMAIN" -alpn h2 -verify_hostname "$DOMAIN" \
  -verify_return_error </dev/null 2>&1 | grep -q '^ALPN protocol: h2' || fail "the self-steal does not serve h2"
records="$(curl -fsS "${CF}/_control/records")"
# Exactly the domain's A record, on the public address (not the interface's); the token
# check's TXT probe left nothing.
DOMAIN="$DOMAIN" PUBLIC_IP="$PUBLIC_IP" python3 -c '
import json, os, sys
records = json.loads(sys.argv[1])
want = [{"type": "A", "name": os.environ["DOMAIN"], "content": os.environ["PUBLIC_IP"]}]
got = [{k: r.get(k) for k in ("type", "name", "content")} for r in records]
sys.exit(0 if got == want else f"records at Cloudflare: {got}, expected {want}")
' "$records" || fail "the A record is not the public address alone: ${records}"
python3 - <<'PY' || fail "the self-check was not green"
import sqlite3
conn = sqlite3.connect("file:/opt/vpn-service/data/vpn.db?mode=ro", uri=True)
row = conn.execute("SELECT state, summary FROM wizard_runs WHERE mode = 'selfcheck' ORDER BY id DESC LIMIT 1").fetchone()
print("self-check:", row)
assert row is not None and row[0] == "succeeded" and "red=0" in row[1], row
PY
# --------------------------------------------------------------------------- #
step "two keys through the bot's dialog"
python3 "${REPO_ROOT}/tests/e2e/drive_backup.py" issue "$OPERATOR" | tee "${WORK}/issue.out" \
  || fail "the keys were not issued"
grep '^RESULT ' "${WORK}/issue.out" | cut -d' ' -f2- >"${WORK}/links.json"
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert len(d) == 2, d' "${WORK}/links.json" \
  || fail "not two links"
if [[ -n "${E2E_FULL_BACKUP_OUT:-}" ]]; then
  step "«💾 → 📥 Скачать полный бэкап» (the restore job's input)"
  OUT="$E2E_FULL_BACKUP_OUT"
  mkdir -p "$OUT"
  cp "${WORK}/links.json" "$OUT/links.json"
  python3 "${REPO_ROOT}/tests/e2e/drive_backup.py" backup "$OPERATOR" "$OUT/backup.enc" || fail "no full backup"
  python3 "${REPO_ROOT}/tests/e2e/drive_backup.py" dump-keys >"$OUT/vpn_keys.json"
  sha256sum /usr/local/etc/xray/config.json /etc/hysteria/config.yaml >"$OUT/configs.sha256"
  printf '%s' "$KEY" >"$OUT/key"
  printf '%s' "$CF_TOKEN" >"$OUT/cf_token"
  # The e2e CA and the fake acme.sh the restored /root/.acme.sh calls (tests/e2e/setup_e2e_fixtures.py).
  tar -C / -czf "$OUT/e2e-acme.tar.gz" var/lib/vpn-bot-e2e-acme usr/local/share/ca-certificates/vpnbot-e2e-ca.crt
  [[ "$(head -c 7 "$OUT/backup.enc")" == "gAAAAAB" ]] || fail "the backup is not a Fernet token"
  ! grep -qa 'BOT_TOKEN' "$OUT/backup.enc" || fail "the backup carries plaintext"
  chmod -R a+rX "$OUT"
  ls -l "$OUT"
fi
# --------------------------------------------------------------------------- #
# After the backup: the traffic of these clients must not get into the restore job's input.
step "through those keys: the internet, not the server itself (real xray and hysteria clients)"
E2E_LOOPBACK_NAMES="$DOMAIN" python3 "${REPO_ROOT}/tests/e2e/check_closed_networks.py" "${WORK}/links.json" \
  || fail "the closed networks are not closed"
step "with every fingerprint the bot offers, a key connects"
python3 "${REPO_ROOT}/tests/e2e/check_fingerprints.py" "${WORK}/links.json" || fail "a fingerprint is refused"
# --------------------------------------------------------------------------- #
step "the firewall confirmed, «🔗 All-in-One → ✅ Включить подписку», and a subscription with every kind of key"
python3 "${REPO_ROOT}/tests/e2e/drive_backup.py" subscription "$OPERATOR" | tee "${WORK}/subscription.out" \
  || fail "no subscription"
[[ "$(systemctl is-active vpn-bot-subscription.service)" == active ]] || fail "vpn-bot-subscription is not active"
# --------------------------------------------------------------------------- #
step "the subscription in the apps that read a config of their own (real mihomo, sing-box and xray)"
python3 "${REPO_ROOT}/tests/e2e/check_apps.py" "$(sed -n 's/^RESULT //p' "${WORK}/subscription.out")" \
  || fail "the subscription does not work in an app"
for secret in "$TOKEN" "$CF_TOKEN" "$code" ${KEY:+"$KEY"}; do
  for f in /var/log/vpn-bot-install.* "$APP_DIR"/logs/bot.log* /var/log/vpn-bot-wizard/*.log /var/log/vpn-bot-protocol-install.log; do
    [[ -f "$f" ]] || continue
    if grep -qF -- "$secret" "$f"; then fail "a secret reached ${f}"; fi
  done
done
step "E2E OK"
