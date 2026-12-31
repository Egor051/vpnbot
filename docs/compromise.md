# Compromise

«🧙 Мастер настройки → 🚨 Компрометация»: tick what may have leaked; ONE run rotates all of it; ONE
broadcast afterwards tells every affected user what to import again.

🇷🇺 Russian version: [compromise.ru.md](compromise.ru.md)

## The checkboxes

| Category | What rotates | Where the secret lives | Who must re-import |
|---|---|---|---|
| Hysteria2 passwords | a new secret per ACTIVE or suspended Hysteria2 key ([it returns](access-limits.md) with the new one); as many live sessions as were online at the change are ended ([how](hysteria.md#an-open-session-after-a-revoke)) | `vpn_keys.payload.secret` — `hy2_auth` reads the live database: the old one stops at the next handshake | the owners of standalone Hysteria2 keys (direct and relay); a subscription's children follow on its next refresh |
| SOCKS5 passwords | a new password per ACTIVE or suspended SOCKS5 access | the Linux user's password (`vpn-bot-socks5-user set-password`, stdin — never an argv) and `proxy_accesses.payload` (the link) | every SOCKS5 user |
| subscription tokens | a new token per ACTIVE subscription | `key_bundles.token` | every subscription owner: the old sub-URL dies |
| REALITY | a new X25519 key AND a new shared shortId — **without a grace** (a leaked shortId must stop at once) | `config.json` / `.env` / the keys' stored shortId ([reality-rotation.md](reality-rotation.md)) | the owners of standalone VLESS keys (direct and relay) |
| TOTP key and claim | the TOTP key file re-encrypted; a leftover claim file removed | `/etc/vpn-bot/totp.key` (Fernet), `totp_credentials.secret_enc`; `/etc/vpn-bot/claim.json` | nobody: the superadmins' codes stay |
| the rescue bot | switched off, its token and the superadmins' TOTP secrets deleted from the server ([rescue-bot.md](rescue-bot.md)); not undone by a rollback | `/etc/vpn-bot/rescue/` | nobody. Revoke the token at @BotFather (`/revoke`) and connect the bot again. Relays that [watch the main server](rescue-bot.md#when-the-server-itself-is-off) lose it at their next status |

The screen shows, for what is ticked, **«затронет N пользователей»** — the users who will get the
message — and the counts per category. The ticked set travels in the buttons' callback data (a bit mask):
the screen keeps no state, a restart of the bot changes nothing.

«▶️ Составить план» and «✅ Применить» ask for the TOTP code (`wizard_compromise`); the broadcast —
`compromise_notice`.

### What the TOTP part does and does not cover

The TOTP secrets are stored encrypted with a Fernet key in `/etc/vpn-bot/totp.key`. Re-encryption makes an
OLD copy of the key file useless against a NEW copy of the database. If the database leaked **together with**
the key file, the TOTP secret itself is known: disable and enable TOTP again after the run (the plan says so).

The claim code (the first superadmin's one-time deep link) is not a secret to re-encrypt: only its sha256 is
stored, it is consumed by the claim, and while any superadmin exists the claim is completely inert (the file
is not even opened). The run removes a leftover `/etc/vpn-bot/claim.json` (and `.claim.json.consumed-*`).

## A run (helper `vpn-bot-wizard-compromise`)

* **plan** — the host's part (the REALITY plan of `vpn-bot-wizard-reality` with `grace=0`; whether a TOTP key
  file and a claim file exist) and the bot's preview: what rotates, what breaks, «affects N user(s)».
* **apply**, in this order:
  1. **REALITY** — a dead-man, `config.json` and `.env`, the restart, and the REALITY check (listener,
     `s_client`, the handshake of xray as a client on loopback) right away: once it passes, a later failure
     keeps a REALITY that works instead of putting the leaked key back.
  2. **TOTP** — the key file becomes «new key, old key» (the bot reads every line: MultiFernet — the first
     encrypts, every one decrypts), the bot re-encrypts every stored secret with the new key
     (`MultiFernet.rotate`), then the file holds the new key alone. The file keeps its owner and mode (the
     bot's user, 0600); it is replaced atomically. Then the claim file.
  3. **The bot's secrets** — Hysteria2, subscriptions, SOCKS5, and the keys' stored shortId for REALITY.
     Each item is atomic; a failed item is reported, the rest stays rotated. Who must re-import what is
     recorded as it goes.
* **verify** — REALITY again, the key file holds the new key alone, the bot decrypts every TOTP secret; then
  the bot and the subscription endpoint restart to read `.env`.
* **rollback** — REALITY goes back **only** when it never passed its check (else it stays and the readers of
  `.env` restart); the TOTP key file keeps BOTH keys when the bot did not finish (every secret still decrypts
  — run the compromise with TOTP again to drop the old one); the bot's rotations are **not** undone (an undo
  would bring the leaked secrets back); the removed claim file is not put back (it is inert).

## The one broadcast

After the run the report and the screen offer **«📣 Разослать новые ссылки (N)»**: one message per affected
user — what changed for them (Hysteria2 keys, VLESS keys, subscriptions, the SOCKS5 proxy) and a button per
link (`key:open:<id>`, `bundle:open:<id>`, the proxy). Sent once: the notice is spent.

The SSH port and UFW are never touched. Nothing secret is typed into the chat in this mode. Audit:
`compromise_rotated`, `compromise_notice_sent`, `hysteria2_secret_rotated`, `socks5_password_rotated`,
`totp_reencrypted`, `reality_keys_moved`.
