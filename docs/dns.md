# DNS records from the bot

**English** · [Русский](dns.ru.md)

«🔐 Сертификат и DNS» → **«🌐 DNS-записи»** (SUPERADMIN only): the zones the bot's Cloudflare token
sees, their records page by page, and a change of one record at a time, all from the chat. Nothing
needs a terminal or Cloudflare's dashboard.

## The token

It is the bot's **one** Cloudflare token ([certificate.md](certificate.md#the-cloudflare-token-one-per-bot)):
the same file (`/etc/vpn-bot/dns_failover/cloudflare_token`, 0600), entered on the same screen («🔑
Токен Cloudflare»). The message with it is deleted the moment it is read, and the token is checked
before it is stored:

- `GET /user/tokens/verify`: the token is active;
- **«Zone · Zone · Read»**: the zone is found by its name;
- **«Zone · DNS · Edit»**: its records are read, and a TXT probe is created and deleted.

A missing permission is refused with its name. The token screen lists **every zone the token
sees**, not only the domain's. Replacing and deleting the token work as before.

## Zones → records → a record

- **Zones**: the token's zones, 10 a page.
- **Records**: a zone's records by name, 10 a page (◀️ ▶️). The marks:
  - 🤖 — the bot's own record (see [below](#the-bots-own-records));
  - 🔗 — clients or relays reach the server through it;
  - 🔒 — a type the bot does not edit.
- **A record**: its type, name, content, TTL, proxy, who owns it and what depends on it. The buttons:
  - «✏️ Имя», «✏️ Значение», «⏱ TTL» (seconds, `5m`, `1h`, `1d` or `auto`);
  - «☁️ proxy» (A / AAAA / CNAME only; a proxied record's TTL is Cloudflare's «Auto»);
  - «🗑 Удалить».
- **«➕ Добавить запись»**: the type (A, AAAA, CNAME, TXT, MX), then the name, then the content:
  - the name: `@` is the zone itself, `www` is www.<zone>, or a full name;
  - an MX content is `10 mail.example.net`.

The bot writes **A, AAAA, CNAME, TXT and MX**; every other type (SRV, CAA, NS, …) is shown
read-only. A record's type does not change (delete it and create a new one). The content is checked
before anything is sent:

- A: an IPv4 address; AAAA: an IPv6 address, written in its short form;
- CNAME and MX: a host name, never the record's own name;
- TXT: up to 2048 characters, no line breaks.

A Cloudflare ID (32 hex characters) never goes into a button. The page's IDs live in the admin's
FSM data, so a screen older than 30 minutes asks to be opened again.

## A change: plan → «✅ Применить» → verify → rollback

Every change is a **plan** first. It shows the record before and after, whose it is, and what
depends on it; nothing is written yet. «✅ Применить» is behind TOTP (`dns_record`); the plan
waits through the code, and «▶️ Продолжить» applies that same plan. The button carries the plan's
id: only the plan shown last can be applied, and an older confirmation says the screen is stale.
Then `services/dns.py`:

1. reads the record again and **refuses** if it changed at Cloudflare since the plan;
2. refuses a record the bot owns unless its warning was acknowledged (see below);
3. writes it, then **reads it back**: verify. A TXT in quotes, or a host name with a trailing dot or
   in capitals, counts as the same;
4. if the read-back does not match, **rolls back**: a created record is deleted, an updated one gets
   its old fields back;
5. writes the audit (`dns_record_admin_create` / `_update` / `_delete`). It holds the before and the
   after, whether it was verified or rolled back, the owners and the dependents. A TXT content is cut
   to 200 characters, and the audit redacts secrets.

A DNS write is one API call made by the bot itself, like the move of the names to a spare server. There is no detached
unit and nothing to resume after a restart: a plan not yet applied is simply dropped.

## The bot's own records

The **database** says which records are the bot's, never a guess from a name
(`services/dns_impact.py`):

- `dns_records`:
  - the server's domain of the first setup (`host`);
  - the relays' origin (`fallback_origin`);
- `failover_names`: the names «🛡 Отказоустойчивость» moves to a spare server ([failover.md](failover.md#the-dns-names));
- `relay_names`: the names the bot keeps on an internal relay — the proxies' name, and a dead relay's
  own name moved to a live one ([failover.md](failover.md)).

Only their **A** records are the bot's: it writes nothing else there, so a TXT of the same name is
not its.

Changing or deleting one first shows a separate **«⚠️ Это сломает …»** step. It says what breaks:
the bot rewrites the record on its next switch or IP change, or refuses to if the record then points
somewhere it does not know. «⚠️ Понимаю, продолжить» leads to the plan, and its button is «⚠️
Применить — понимаю, что это сломает». A new record on such a name (a second A on the domain) shows
the same warning in its plan.

The service refuses the write without that acknowledgement (`dns_err_owned_needs_ack`), whatever
button sent it. After a verified change of the address, the ownership row takes the new address, so
the bot's next write of the name still goes through. After a delete or a rename, the row keeps a
note (`last_error`): the next IP change writes the record again. All of this applies only to the bot's
own record (its saved id). Another A record of the same name never takes the ownership: otherwise
`delete_a` (for example, in a domain change) would delete at Cloudflare a record the bot never created.

## What depends on a record

Before any change of an A / AAAA / CNAME record, the plan lists what reaches the server through the
name:

| Shown | From |
|---|---|
| the server's address in Xray keys | `XRAY_PUBLIC_HOST` |
| the server's address in Hysteria2 keys, its SNI and certificate | `HYSTERIA2_HOST`, `HYSTERIA2_SNI` |
| the subscription links | `HYSTERIA2_SNI` (else `HYSTERIA2_HOST`) while `SUBSCRIPTION_PUBLIC_PORT` is set |
| the SOCKS5 proxy's address | `SOCKS5_HOST` (SOCKS5 on) |
| the AmneziaWG address in client configs | `AWG_ENDPOINT_HOST` |
| relay «X»: the keys through it | the relay's host |
| relay «X»: its agent's upstream | the agent's `target_host` |
| relay «X»: the bot's SSH to it | the agent's `ssh_host` |

## Cloudflare's errors, its rate limit, the network

- A refusal is shown with Cloudflare's own `code: message` (`dns_err_api`), in the message itself,
  not a 200-character alert.
- **HTTP 429** (Cloudflare allows 1200 requests per 5 minutes) is waited out:
  - `Retry-After` when Cloudflare sends it, else 1, 2, 4 s;
  - each pause at most 20 s, at most 4 requests in all;
  - then the 429's own text.
- A network failure (no route, a timeout, a reset) is the same kind of error on the screen; the bot
  keeps running. The client's answers are capped at 1 MiB.
- The token is only ever in the `Authorization` header. It is registered with `utils/redact` when it
  is read, so a Cloudflare error that echoes it, a log line and the audit all show `***`
  (tests/test_dns_editor.py).

## One way to Cloudflare: the service API

`services/dns.py` (`DnsService`) is the only layer over `adapters/cloudflare_dns.py`:

| Call | What |
|---|---|
| `zones(page)` / `list_records(zone_id, page)` | one page of the zones / of a zone's records |
| `records(name, rtype)` | the records of one name (its zone found and cached) |
| `get(zone_id, record_id)` | one record (`NotFound` when it is gone) |
| `plan_create` / `plan_update` / `plan_delete` → `apply(plan, ack_owned=)` | the admin's write, as above |
| `write_a` / `upsert_a` / `delete_a` | the A records of the bot's own names (proxied=false, TTL 60) |
| `remove_record(zone_id, record_id)` | the bot undoing its own journalled write (the domain change) |
| `token_status()`, `zone(name)`, `set_token` / `delete_token` | the token |

All of these go through it:

- «🛡 Отказоустойчивость» (its token, the zone check, the preflight's reads, the writes of the names it moves);
- the IP change and the domain change (their reads of a name's A records, and the domain change's
  rollback);
- the certificate and the first setup;
- the own domain of the mini app: one `CNAME`, the same plan → verify → rollback ([miniapp.md](miniapp.md)).

None of them holds a Cloudflare client of its own any more.

## Rolling back

The editor is new code only; no setting, unit or migration comes with it. Redeploying the previous
version removes the screen, and records changed through it stay as they are at Cloudflare.
