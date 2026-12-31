# REALITY rotation

«🧙 Мастер настройки → 🔑 Ротация REALITY» gives the server a new X25519 key, a new shared shortId,
or both — with a plan that says what breaks before anything changes.

🇷🇺 Russian version: [reality-rotation.ru.md](reality-rotation.ru.md)

## What can have a grace and what cannot

A REALITY client needs the server's **public key** (`pbk`) and **one of its shortIds** (`sid`).

| | Where | Grace |
|---|---|---|
| private key | `config.json` of Xray, `inbounds[*].streamSettings.realitySettings.privateKey` — **one per inbound** | **none**: the moment Xray restarts with a new key, every link that carries the old `pbk` stops |
| public key | `.env` `XRAY_REALITY_PUBLIC_KEY` (legacy alias `XRAY_PUBLIC_KEY`) | links render it from `.env` on every request: subscriptions follow once the bot and the subscription endpoint restart |
| shortIds | `config.json`, `realitySettings.shortIds` — **a list** | **yes**: the new shortId is added next to the old one; the old one goes at «🏁 Завершить переходный период» |
| a key's shortId | `vpn_keys.payload.short_id` of every key — written when the key is issued, **also** with `XRAY_MANAGE_SHORT_IDS=false` | the links and the subscriptions render it from there, so a new `XRAY_SHORT_ID` alone would change nothing: the bot moves the keys that store the old shared shortId to the new one |

A key that is stopped for now ([access-limits.md](access-limits.md)) is moved with the others: it returns with the
shortId it stores.

Keys with their own shortId (`XRAY_MANAGE_SHORT_IDS=true`, `short_id_managed`) keep it: only the shared
shortId rotates. `vless-xhttp-reality` has no REALITY of its own (it rides `vless-in`'s), so the HTTP keys
follow `vless-in`.

## The screen

The public key, the shared shortId, the grace (old → new, since), how many links were imported by hand
(standalone VLESS keys, direct and relay: they carry main's `pbk` and `sid`) and of how many users.

| Button | Run |
|---|---|
| 🔁 Ключ и shortId | `stage=rotate key=1 sid=1 grace=1` |
| 🔁 Только shortId (с переходным периодом) | `stage=rotate key=0 sid=1 grace=1` (not offered while a grace is open) |
| 🔁 Только ключ | `stage=rotate key=1 sid=0` |
| 🏁 Завершить переходный период | `stage=finish old_sid=<the old one>` |
| 📣 Разослать «обновите ключ» | the owners of the links imported by hand, one message each, a button per key |

Every button and «✅ Применить» ask for the TOTP code (`wizard_reality`; the broadcast — `reality_notice`).

## A run (helper `vpn-bot-wizard-reality`)

* **plan** — the facts (the public half of every inbound's private key — never the private key —, the
  shortIds, `.env`), refused when the inbounds do not share one key, when `XRAY_SHORT_ID` is not in every inbound's
  shortIds. A config whose key is not `.env`'s public key means that the links are broken already: a new
  key repairs that (the plan says so), only a rotation of the shortId alone is refused then. The new pair is
  generated on the host — 32 random bytes clamped as RFC 7748 says, the public
  half computed by the same pure-Python X25519 as `vpn-bot-protocol-install` (never `xray x25519 -i
  <private>`: the private key would be on an argv every local user reads in `/proc`). The new private key
  lives only in the plan artifact (`/var/lib/vpn-bot-wizard/<id>.reality-plan.json`, root 0600) and is
  scrubbed when the run ends. The bot's part: how many keys store the old shortId, how many links were
  imported by hand. **What breaks** is said plainly.
* **apply** — the host as the plan saw it (else nothing changes), a dead-man (30 min), `config.json` under
  the bot's `ConfigFileLock` (`xray run -test` on the new file first, then the restart), `.env` (comments and
  every other line kept), then the bot moves the keys' stored shortId (journaled first).
* **verify** — `config.json` and `.env` as planned, xray active and listening, `openssl s_client` through
  the REALITY port (a plain TLS client is handed to the target: its certificate must verify), and **a
  handshake of xray as a client on loopback**: a dokodemo-door on a free loopback port, a VLESS+REALITY
  outbound to `127.0.0.1:<port>` with the new `pbk` and `sid` (and, in the grace, the old `sid`) and a VLESS
  client of the inbound, then `s_client` through it. Green — the target answered, or the client's log says
  the handshake passed: the server's rules close `127.0.0.1` to the tunnel
  ([hysteria.md](hysteria.md#closed-networks-acl)). Red — the client says the server refused the REALITY
  handshake (`REALITY: received real certificate`); yellow — the probe could not prove it either way (no
  client in the inbound); only red fails the run. Then the bot checks no key
  stores the old shortId, and the bot and the subscription endpoint restart to read `.env`.
* **rollback** — `privateKey` and `shortIds` back (from the journal, Xray restarted), `.env` back; the bot
  puts the keys' shortId back when it sees the run end. The dead-man does the same if the run's unit dies.

After a success with a shortId and a grace the screen shows the grace; «📣 Разослать» is armed for every
link imported by hand that exists at the end of the run. `stage=finish` is refused while a key still stores
the old shortId; it removes the old shortId from `shortIds` and checks the handshake with the current one.

The SSH port and UFW are never touched. Audit (entity `wizard`): `reality_keys_moved`,
`reality_keys_restored`, `reality_rotated`, `reality_grace_finished`, `reality_notice_sent`.

## Also

«🚨 Компрометация» rotates REALITY with the same code — without a grace ([compromise.md](compromise.md)).
