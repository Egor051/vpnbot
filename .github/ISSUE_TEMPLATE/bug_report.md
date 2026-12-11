---
name: Bug report
about: Report a reproducible problem in the VPN Telegram bot
title: "[BUG] "
labels: bug, triage
assignees: ""
---

## Security Notice

Do not paste Telegram tokens, private keys, `.env` files, full VPN configs, SQLite database dumps, server credentials, or unredacted logs. Replace sensitive values with placeholders.

## Description

<!-- What is broken? -->

## Steps to Reproduce

1.
2.
3.

## Expected Behavior

<!-- What should happen? -->

## Actual Behavior

<!-- What happens instead? -->

## Affected Area

- [ ] Telegram bot UI/handlers
- [ ] Admin panel
- [ ] Access approval
- [ ] Xray integration
- [ ] AmneziaWG integration
- [ ] Hysteria2 integration
- [ ] SOCKS5/MTProto proxy
- [ ] WARP outbound-IP masking
- [ ] L4 relay / relay agent
- [ ] Subscription endpoint
- [ ] Setup wizard / root helpers
- [ ] TLS certificate / Cloudflare DNS / decoy site
- [ ] Backup/restore/rollback
- [ ] SQLite/database/migrations
- [ ] Stats/traffic accounting
- [ ] Install/deploy scripts, systemd
- [ ] CI/dependencies/tests
- [ ] Logging/audit
- [ ] Documentation

## Logs

<!-- Paste only redacted logs. Do not include tokens, keys, configs, DB rows, or server credentials. -->

```text

```

## Environment

- OS and version:
- Python version:
- Bot version (the release tag, or the commit of `main`):
- Node role (main / relay):
- Relevant protocol/component: (Xray / AWG / Hysteria2 / SOCKS5 / MTProto / WARP / other)
- Deployment path:
- Running under systemd: yes/no
- Xray version, if relevant:
- AmneziaWG/WireGuard version, if relevant:
- SQLite database path changed from default: yes/no

## Additional Context

<!-- Add screenshots or notes only if they do not expose secrets. -->
