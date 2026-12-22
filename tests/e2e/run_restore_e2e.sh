#!/usr/bin/env bash
# The move to a new server end to end on a CLEAN ubuntu-24.04 VM (CI job restore-e2e):
#
#   the input (E2E_FULL_BACKUP_IN — the setup-e2e job's artifact, another runner): a full backup
#   of a server after its first setup with two keys issued, its key, the keys' links and rows, the
#   configs' sha256, the Cloudflare token of the mock and the e2e CA / fake acme.sh its certificate
#   comes from (tests/e2e/setup_e2e_fixtures.py);
#   here: install.sh with another token of the SAME bot → /start claim_<code> → «💾 Бэкап и
#   восстановление → ♻️ Восстановить из бэкапа» driven through the mock Bot API: the file, its key
#   (the message deleted), the plan, «✅ Применить» → the restore (the bot stopped, the files, the
#   database migrated, VLESS REALITY + Hysteria2 installed by the bot from the helper's release
#   cache with the RESTORED configs, started, the self-check) → the IP change it starts.
#
# Then: the users' keys (the database rows) and their links — rendered again by the bot — are the
# source's BYTE FOR BYTE, the configs too, the units active, the self-check without a red item, no
# secret in a log. The network is CLOSED for root while the bot works (as in run_setup_e2e.sh).
#
# Run as root: sudo MOCK_PYTHON=<python with aiohttp> E2E_FULL_BACKUP_IN=<dir> bash tests/e2e/run_restore_e2e.sh
set -Eeuo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
INSTALL_SH="${REPO_ROOT}/scripts/install.sh"
MOCK_PYTHON="${MOCK_PYTHON:?MOCK_PYTHON must point at a python with aiohttp}"
IN="${E2E_FULL_BACKUP_IN:?E2E_FULL_BACKUP_IN must be the artifact directory of the setup-e2e job}"
MOCK="http://127.0.0.1:8081"
CF="http://127.0.0.1:8082"
# Another token of the SAME bot (the mock's bot id is 7000000001): a restore keeps this host's token.
TOKEN="7000000001:AAE2e$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32)"
CF_TOKEN="$(cat "$IN/cf_token")"
KEY="$(cat "$IN/key")"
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
for f in backup.enc key cf_token links.json vpn_keys.json configs.sha256 e2e-acme.tar.gz; do
  [[ -s "$IN/$f" ]] || fail "the input has no $f"
done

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
step "mocks: Bot API on ${MOCK} (another token of the same bot), Cloudflare API on ${CF} (the backup's token)"
MOCK_BOT_TOKEN="$TOKEN" "$MOCK_PYTHON" "${REPO_ROOT}/tests/e2e/mock_telegram_api.py" --port 8081 >"${WORK}/tg.log" 2>&1 &
PIDS+=($!)
MOCK_CF_TOKEN="$CF_TOKEN" MOCK_CF_ZONE="$ZONE" "$MOCK_PYTHON" "${REPO_ROOT}/tests/e2e/mock_cloudflare_api.py" --port 8082 \
  >"${WORK}/cf.log" 2>&1 &
PIDS+=($!)
wait_http "${MOCK}/_control/health"
wait_http "${CF}/_control/health"

# --------------------------------------------------------------------------- #
step "fixtures (network still open): the release cache, the e2e CA and fake acme.sh of the source, /etc/hosts, .debs"
python3 "${REPO_ROOT}/tests/e2e/setup_e2e_fixtures.py" releases
tar -C / -xzf "$IN/e2e-acme.tar.gz"
update-ca-certificates >/dev/null
HOST_IP="$(ip -4 -o addr show scope global | awk '{print $4}' | cut -d/ -f1 | head -n1)"
[[ -n "$HOST_IP" ]] || fail "no global IPv4 on this VM"
python3 "${REPO_ROOT}/tests/e2e/setup_e2e_fixtures.py" hosts "$HOST_IP"
apt-get update -q >/dev/null
mapfile -t preinstalled < <(dpkg-query -W -f='${db:Status-Abbrev} ${Package}\n' 'nginx*' 'libnginx-mod*' 2>/dev/null \
  | awk '$1 ~ /^[ih]i/ {print $2}')
if ((${#preinstalled[@]})); then
  echo "purging the image's ${preinstalled[*]}"
  DEBIAN_FRONTEND=noninteractive apt-get purge -y -q "${preinstalled[@]}" >/dev/null
fi
DEBIAN_FRONTEND=noninteractive apt-get install -y -q --download-only --no-install-recommends nginx >/dev/null
ls /var/cache/apt/archives/nginx*.deb >/dev/null || fail "no nginx .deb in the apt cache"
command -v ufw >/dev/null || DEBIAN_FRONTEND=noninteractive apt-get install -y -q ufw >/dev/null

# --------------------------------------------------------------------------- #
step "install.sh on the clean host"
printf '1\n%s\n' "$TOKEN" | bash "$INSTALL_SH" >"${WORK}/install.out" 2>"${WORK}/install.err" \
  || { cat "${WORK}/install.err"; fail "install.sh failed"; }
link="$(grep -oE 'https://t\.me/vpnbot_ci_bot\?start=claim_[A-Za-z0-9_-]+' "${WORK}/install.out" | head -n1)"
code="${link##*start=claim_}"
[[ -n "$code" ]] || fail "no claim link"
for helper in vpn-bot-wizard-restore vpn-bot-wizard-snapshot vpn-bot-wizard-backup vpn-bot-protocol-install; do
  [[ -x "/usr/local/sbin/${helper}" ]] || fail "install.sh did not install ${helper}"
done
grep -q '^OFFSITE_BACKUP_ENCRYPTION_KEY=.\+' "$APP_DIR/.env" && fail "a fresh install has an offsite key?"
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
step "claim, then «💾 Бэкап и восстановление → ♻️ Восстановить из бэкапа»"
curl -fsS --max-time 5 -H 'Content-Type: application/json' \
  -d "{\"user_id\": ${OPERATOR}, \"text\": \"/start claim_${code}\"}" "${MOCK}/_control/inject" >/dev/null
for _ in $(seq 1 60); do
  python3 - "$OPERATOR" <<'PY' && break
import sqlite3, sys
conn = sqlite3.connect("file:/opt/vpn-service/data/vpn.db?mode=ro", uri=True)
sys.exit(0 if conn.execute("SELECT 1 FROM claimed_superadmins WHERE telegram_user_id = ?", (int(sys.argv[1]),)).fetchone() else 1)
PY
  sleep 1
done
python3 "${REPO_ROOT}/tests/e2e/drive_backup.py" restore "$OPERATOR" "$IN/backup.enc" "$KEY" | tee "${WORK}/restore.out" \
  || fail "the restore did not succeed"

# --------------------------------------------------------------------------- #
step "the host after the restore"
for unit in vpn-bot xray nginx hysteria-server vpnbot-hy2-auth; do
  [[ "$(systemctl is-active "${unit}.service")" == active ]] || fail "${unit} is not active"
done
[[ ! -e /etc/vpn-bot/claim.json ]] || fail "the claim is still open"
grep -q "^BOT_TOKEN=${TOKEN}$" "$APP_DIR/.env" || fail "this host's token was not kept"
grep -q "^OFFSITE_BACKUP_ENCRYPTION_KEY=${KEY}$" "$APP_DIR/.env" || fail "the backup's .env is not in place"
sha256sum -c "$IN/configs.sha256" || fail "a protocol's config is not the source's byte for byte"
python3 "${REPO_ROOT}/tests/e2e/drive_backup.py" dump-keys >"${WORK}/vpn_keys.json"
diff -u "$IN/vpn_keys.json" "${WORK}/vpn_keys.json" || fail "the keys are not the source's byte for byte"
mapfile -t ids < <(python3 -c 'import json,sys; print("\n".join(json.load(open(sys.argv[1]))))' "$IN/links.json")
python3 "${REPO_ROOT}/tests/e2e/drive_backup.py" links "$OPERATOR" "${ids[@]}" | tee "${WORK}/links.out" \
  || fail "the keys' links could not be shown"
python3 - "$IN/links.json" "${WORK}/links.out" <<'PY' || fail "the links are not the source's byte for byte"
import json, sys
want = json.load(open(sys.argv[1]))
got = json.loads(next(line for line in open(sys.argv[2]) if line.startswith("RESULT "))[7:])
assert got == want, {k: (want.get(k), got.get(k)) for k in set(want) | set(got) if want.get(k) != got.get(k)}
print(f"{len(got)} link(s) byte for byte the same")
PY
python3 - <<'PY' || fail "the restore's self-check was not green"
import sqlite3
conn = sqlite3.connect("file:/opt/vpn-service/data/vpn.db?mode=ro", uri=True)
row = conn.execute("SELECT state, summary FROM wizard_runs WHERE mode = 'restore' ORDER BY id DESC LIMIT 1").fetchone()
print("restore:", row)
assert row is not None and row[0] == "succeeded" and "red=0" in row[1], row
PY
for secret in "$TOKEN" "$CF_TOKEN" "$code" "$KEY"; do
  for f in /var/log/vpn-bot-install.* "$APP_DIR"/logs/bot.log* /var/log/vpn-bot-wizard/*.log /var/log/vpn-bot-protocol-install.log; do
    [[ -f "$f" ]] || continue
    if grep -qF -- "$secret" "$f"; then fail "a secret reached ${f}"; fi
  done
done
step "E2E OK"
