#!/usr/bin/env bash
#
# The deploy host's interfaces and ports on a CI runner, before pytest: the jobs `tests` and
# `phase1-rss` of .github/workflows/ci.yml. Run it from the checkout, with the python that has
# the project's dependencies on PATH; it needs sudo. Never on a host you care about.
#
# scripts/deploy.sh Phase 1 runs the suite on the real host. A test that passes only because a
# runner has no tunnel, or because nothing listens on 127.0.0.1:<port> there, is green in CI and
# red in a deploy. Here it fails before the merge.

set -euo pipefail

LOG="${RUNNER_TEMP:?RUNNER_TEMP is not set: this is for a CI runner}/host-like-ports.log"
READY="${RUNNER_TEMP}/host-like-ports.ready"

# 1. The tunnel (out-warp) and client (awg0) netdevs. A dummy netdev gives the helpers a live
#    /sys/class/net/<iface>/statistics with flat counters, exactly like an idle tunnel: the
#    presence of that tree is what turns on their host-only fast paths.
for iface in out-warp awg0; do
  sudo ip link add "$iface" type dummy
  sudo ip link set "$iface" up
  test -r "/sys/class/net/${iface}/statistics/rx_bytes"
done

# 2. The ports. On the host hysteria-server answers QUIC on 443/udp, and xray, hy2_auth, the
#    subscription endpoint, the stats APIs and sshd hold their TCP ports. tests/host_like_ports.py
#    holds them, answering QUIC as quic-go does. The network guard of tests/conftest.py refuses
#    anything past loopback, so no test can follow that answer out to a real host.
# shellcheck disable=SC2024  # the log is the runner user's own file, only the ports need root
sudo nohup "$(command -v python)" tests/host_like_ports.py --ready-file "$READY" >"$LOG" 2>&1 &
for _ in $(seq 100); do
  test -s "$READY" && break
  sleep 0.1
done
if ! test -s "$READY"; then
  cat "$LOG"
  exit 1
fi
cat "$READY"

# The relay health probe's control step now gets the answer it gets on the host.
python -c 'import asyncio, sys; from services.relay_health import quic_probe; sys.exit(0 if asyncio.run(quic_probe("127.0.0.1", 443)) else 1)'
