# Security Policy

## Supported Versions

| Version | Supported |
|---|---|
| The latest release — what `scripts/install.sh` installs and what a relay deploys | ✅ |
| `main` — what `scripts/redeploy.sh` deploys to the main server | ✅ |
| Any older release | ❌ — update first (the setup wizard's update, or `scripts/redeploy.sh`) |

Fixes land on `main` and ship in the next release; older releases get no backports.

## Sensitive Data

Do not publish secrets, live configuration, or operational data in public issues, pull requests, screenshots, logs, or examples.

Never disclose:

- Telegram bot tokens.
- `.env` files or copied `.env` values.
- Private keys or preshared keys.
- Xray Reality private/public key pairs if they belong to an active server.
- AmneziaWG private keys.
- Full VPN client configs.
- SQLite databases or database dumps.
- Server IP addresses together with SSH, panel, hosting, or other credentials.
- Admin IDs together with working bot tokens.

## Reporting a Vulnerability

If a vulnerability exposes secrets, live VPN configs, access control bypasses, database contents, or server credentials, do not open a public issue with details.

Use responsible disclosure:

1. Report it privately: on the repository's **Security** tab, use **Report a vulnerability**
   ([direct link](https://github.com/Egor051/vpnbot/security/advisories/new)). The button is
   there only while GitHub's private vulnerability reporting is switched on for the repository;
   if it is not offered, use another private channel to the maintainer you already know, or the
   fallback below.
2. Share the minimal technical description needed to confirm the issue.
3. Redact tokens, keys, client configs, database rows, server IPs, and user identifiers.
4. Provide safe reproduction steps using placeholders or a local test setup.
5. Wait for confirmation before publishing details.

If no private channel is available, open a minimal public issue asking for a private security contact. Do not include exploit details, secrets, logs, or real configs in that issue.

### Response expectations

This is a small self-hosted project maintained on a best-effort basis. Expect an
initial acknowledgment within **7 days** and a triage/status update within
**30 days**. Issues that expose secrets, allow access-control bypass, or leak
database contents are prioritized over other reports. Please allow time for a fix
before any public disclosure.

## Scope

Security-sensitive areas include:

- Telegram authentication and admin checks, the first superadmin's claim link and the TOTP
  second factor.
- User ownership checks for VPN keys and stats.
- Access approval and user blocking flows.
- Xray config mutation and service reload.
- AmneziaWG config mutation and runtime peer changes.
- Hysteria2, its handshake-auth endpoint (`hy2_auth/`), and the SOCKS5 (Dante) and MTProto
  proxy credentials.
- The subscription endpoint (`subscription_server/`) and its per-bundle tokens.
- L4 relays: pairing, the relay agent and the commands it accepts.
- The root helpers (`deploy/helpers/`, `scripts/vpn-bot-*`, the setup wizard's modes) and the
  sudoers rules that reach them; the WARP helpers and the routing they change.
- The TLS certificate, the bot's Cloudflare API token and the DNS records it owns.
- The decoy site upload (an archive unpacked on the server).
- SQLite database migrations and storage.
- Audit logging and secret masking.
- systemd deployment permissions, `scripts/install.sh` and `scripts/redeploy.sh` →
  `scripts/deploy.sh`.
- Full backups, restore and rollback, of the database and of the VPN configs.
- The supply chain: hash-pinned dependencies (`constraints*-hashed.txt`), the CI workflows and
  the release workflow that publishes what `install.sh` installs.

## Operational Guidance

- Keep `.env`, SQLite databases, logs, backups, and generated VPN configs outside Git.
- Rotate any token or key that was committed, logged, shared, or pasted into an issue.
- Review logs before attaching them to reports.
- Prefer synthetic test configs when demonstrating bugs.
- Treat bot admins, server credentials, VPN configs, and database files as sensitive production data.
