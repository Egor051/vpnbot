#!/usr/bin/env bash
#
# Refresh the iptoasn IPv4->ASN database consumed by the anomaly detector
# (adapters/ip_asn.py). Downloads ip2asn-v4.tsv.gz, validates it, and atomically
# installs it at DEST. On ANY failure the existing database is left untouched.
#
# Runs unprivileged (as vpn-bot) from deploy/vpn-bot-ip2asn.timer, and is safe to
# run by hand for a one-off refresh. Behaviour is overridable via the IP2ASN_*
# environment variables below.
#
# DEST is where the bot reads the database: IP2ASN_DB_PATH, the variable
# adapters/ip_asn.py reads (the unit loads the bot's .env), unless IP2ASN_DEST
# overrides it for this script alone. The staging files live in DEST's directory
# so the install is a same-filesystem atomic rename; under the timer that
# directory must be inside the unit's ReadWritePaths (/opt/vpn-service/data).
set -euo pipefail

ME="update-ip2asn"

DEST="${IP2ASN_DEST:-${IP2ASN_DB_PATH:-${IP2ASN_DATA_DIR:-/opt/vpn-service/data}/ip2asn-v4.tsv}}"
DATA_DIR="${IP2ASN_DATA_DIR:-$(dirname -- "${DEST}")}"
URL="${IP2ASN_URL:-https://iptoasn.com/data/ip2asn-v4.tsv.gz}"
MIN_LINES="${IP2ASN_MIN_LINES:-100000}"
MIN_FREE_KB="${IP2ASN_MIN_FREE_KB:-51200}" # ~50 MiB headroom for .gz + .tsv
CURL_MAX_TIME="${IP2ASN_CURL_MAX_TIME:-180}"
# Upper bound for the download and for the decompressed table (the real dump is
# a few tens of MiB): a hostile or broken answer — a gzip bomb — cannot fill the
# filesystem the bot's database lives on.
MAX_BYTES="${IP2ASN_MAX_BYTES:-209715200}" # 200 MiB

if [[ ! "${MAX_BYTES}" =~ ^[0-9]+$ ]] || (( MAX_BYTES < 1 )); then
  echo "${ME}: IP2ASN_MAX_BYTES must be a positive number of bytes" >&2
  exit 1
fi

# ----------------------------------------------------------------- preconditions
command -v curl >/dev/null 2>&1 || { echo "${ME}: curl not found" >&2; exit 1; }
command -v gzip >/dev/null 2>&1 || { echo "${ME}: gzip not found" >&2; exit 1; }

if [[ ! -d "${DATA_DIR}" ]]; then
  echo "${ME}: data directory ${DATA_DIR} does not exist" >&2
  exit 1
fi
if [[ ! -w "${DATA_DIR}" ]]; then
  echo "${ME}: data directory ${DATA_DIR} is not writable" >&2
  exit 1
fi

avail_kb="$(df -Pk "${DATA_DIR}" | awk 'NR==2 {print $4}')"
if [[ -z "${avail_kb}" || "${avail_kb}" -lt "${MIN_FREE_KB}" ]]; then
  echo "${ME}: not enough free space in ${DATA_DIR} (need ${MIN_FREE_KB} KiB, have ${avail_kb:-0})" >&2
  exit 1
fi

# ------------------------------------------------------------- download (staged)
# Temp files live in DATA_DIR so the final install is a same-filesystem atomic
# rename. The trap removes them on any early exit, so a failed run never leaves a
# partial file behind and never touches the live database.
tmp_gz="$(mktemp "${DATA_DIR}/.ip2asn-v4.tsv.gz.XXXXXX")"
tmp_tsv="$(mktemp "${DATA_DIR}/.ip2asn-v4.tsv.XXXXXX")"
trap 'rm -f "${tmp_gz}" "${tmp_tsv}"' EXIT

echo "${ME}: downloading ${URL}"
# HTTPS only, redirects included: -L would otherwise follow a redirect to plain
# http, where the table could be swapped on the way.
if ! curl -fsSL --proto '=https' --proto-redir '=https' --tlsv1.2 \
  --max-time "${CURL_MAX_TIME}" --max-filesize "${MAX_BYTES}" -o "${tmp_gz}" "${URL}"; then
  echo "${ME}: download failed from ${URL}" >&2
  exit 1
fi

# Decompress at most MAX_BYTES + 1 bytes: one byte more than allowed is enough to
# know the table is too large, without writing the rest of it. head stopping
# early ends gzip with SIGPIPE, so the size is checked before gzip's status.
set +o pipefail
gzip -dc "${tmp_gz}" | head -c "$((MAX_BYTES + 1))" > "${tmp_tsv}"
pipe_status=("${PIPESTATUS[@]}")
set -o pipefail
tsv_bytes="$(wc -c < "${tmp_tsv}")"
if (( tsv_bytes > MAX_BYTES )); then
  echo "${ME}: decompressed table exceeds ${MAX_BYTES} bytes; refusing to install" >&2
  exit 1
fi
if (( pipe_status[0] != 0 || pipe_status[1] != 0 )); then
  echo "${ME}: gunzip failed (corrupt download?)" >&2
  exit 1
fi

# ------------------------------------------------------------------- validation
lines="$(wc -l < "${tmp_tsv}")"
if [[ "${lines}" -lt "${MIN_LINES}" ]]; then
  echo "${ME}: only ${lines} rows (< ${MIN_LINES}); refusing to install" >&2
  exit 1
fi

# A well-formed iptoasn row is TAB-separated with >=3 fields whose first two are
# IPv4 range endpoints. Confirm the first and last rows parse before installing.
_valid_row() {
  awk -F '\t' '
    function ipv4(s) { return s ~ /^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$/ }
    { if (NF >= 3 && ipv4($1) && ipv4($2)) { exit 0 } else { exit 1 } }
  ' <<< "$1"
}

first_row="$(head -n 1 "${tmp_tsv}")"
last_row="$(tail -n 1 "${tmp_tsv}")"
if ! _valid_row "${first_row}"; then
  echo "${ME}: first row does not parse: ${first_row}" >&2
  exit 1
fi
if ! _valid_row "${last_row}"; then
  echo "${ME}: last row does not parse: ${last_row}" >&2
  exit 1
fi

# -------------------------------------------------------------- install (atomic)
chmod 0644 "${tmp_tsv}"
# On disk before the rename: after a crash the name points at the whole new
# table or the old one, never at an empty file.
sync -- "${tmp_tsv}"
mv -f "${tmp_tsv}" "${DEST}" # atomic rename; the old database is replaced in place
sync -- "${DATA_DIR}" 2>/dev/null || true # the rename itself
trap 'rm -f "${tmp_gz}"' EXIT # tmp_tsv is now DEST; only the .gz remains
rm -f "${tmp_gz}"
trap - EXIT

echo "${ME}: installed ${lines} ranges to ${DEST}"
