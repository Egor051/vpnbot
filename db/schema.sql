-- Baseline TABLES + post-migration snapshot, hand-maintained.
--
-- This file serves two roles: (1) it is the version-1 BASELINE executed by
-- Database.bootstrap() on a fresh DB (the programmatic migrations in
-- db/database.py are NOT self-sufficient — they assume these baseline tables
-- exist); and (2) it must stay in sync with the state produced by all
-- migrations up to CURRENT_SCHEMA_VERSION. Keep every object below consistent
-- with db/database.py; tests/test_schema_drift.py enforces this parity.
--
-- TABLES AND SEED ROWS ONLY — indexes live in db/indexes.sql.
-- This file runs BEFORE the migrations, so on an existing database every
-- `CREATE TABLE IF NOT EXISTS` here is a no-op and the columns a later migration
-- adds are simply absent while this script executes. Any statement that
-- REFERENCES a column (an index, a trigger, a view) therefore cannot live here:
-- it would raise "no such column" on an old database before the migration that
-- adds the column ever runs. Column comments below still document the migration
-- each column mirrors, because CREATE TABLE only ever declares its own columns.
-- tests/test_schema_drift.py fails the build if a CREATE INDEX reappears here.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
  telegram_user_id INTEGER PRIMARY KEY,
  username TEXT,
  first_name TEXT,
  role TEXT NOT NULL CHECK(role IN ('SUPERADMIN','MODERATOR','APPROVED_USER','PENDING_USER','BLOCKED_USER')),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  blocked_at TEXT,
  trial_quota_reset_at TEXT DEFAULT NULL,
  note TEXT DEFAULT NULL,
  -- Per-user language override: NULL follows the global BOT_LANGUAGE default,
  -- otherwise 'ru'/'en'. Mirrors _migrate_v26.
  language TEXT DEFAULT NULL,
  -- Opt-out toggle for "key expires in N days" reminders (1 = receive).
  -- Mirrors _migrate_v26.
  expiry_notifications_enabled INTEGER NOT NULL DEFAULT 1
);

-- v41: superadmins who claimed the bot with the one-time deep link printed by
-- scripts/install.sh (services/superadmin_claim.py). The effective superadmins are
-- ADMIN_IDS ∪ this table (services/superadmins.py). Deliberately no foreign key to
-- users: this table is the authority, and the users row (role SUPERADMIN) follows
-- it — ensure_user restores the role on the next /start if that row is ever lost.
CREATE TABLE IF NOT EXISTS claimed_superadmins (
  telegram_user_id INTEGER PRIMARY KEY CHECK (telegram_user_id > 0),
  claimed_at TEXT NOT NULL
);

-- TOTP second factor of a superadmin (services/totp.py, migration v42). The secret
-- is stored only Fernet-encrypted with /etc/vpn-bot/totp.key; enabled = 0 is an
-- enrollment that has not been confirmed with a code yet. last_used_step is the
-- replay guard (a code of that time-step or an older one is refused);
-- failed_attempts/locked_until (unix seconds) the rate limit, kept here so a
-- restart does not lift a lockout.
CREATE TABLE IF NOT EXISTS totp_credentials (
  telegram_user_id INTEGER PRIMARY KEY REFERENCES users(telegram_user_id) ON DELETE CASCADE,
  secret_enc TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
  created_at TEXT NOT NULL,
  enabled_at TEXT,
  last_used_step INTEGER NOT NULL DEFAULT 0,
  failed_attempts INTEGER NOT NULL DEFAULT 0,
  locked_until INTEGER NOT NULL DEFAULT 0
);

-- One-time backup codes: only scrypt(code, salt) is stored; used_at is set when a
-- code is redeemed, and a redeemed code never matches again.
CREATE TABLE IF NOT EXISTS totp_backup_codes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  telegram_user_id INTEGER NOT NULL REFERENCES totp_credentials(telegram_user_id) ON DELETE CASCADE,
  salt_hex TEXT NOT NULL,
  hash_hex TEXT NOT NULL,
  created_at TEXT NOT NULL,
  used_at TEXT
);

-- Setup wizard runs (services/wizard.py, docs/wizard.md). active = 1 while a run
-- holds the global lock (planned/running/verifying) and NULL afterwards; the unique
-- index on it in indexes.sql makes "one active run" a database invariant, not a
-- convention. params_json is redacted before it is written.
CREATE TABLE IF NOT EXISTS wizard_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  mode TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('planned', 'running', 'verifying', 'succeeded', 'rolled_back', 'failed', 'cancelled')),
  phase TEXT NOT NULL DEFAULT 'plan' CHECK (phase IN ('plan', 'execute')),
  current_step TEXT NOT NULL DEFAULT '',
  params_json TEXT NOT NULL DEFAULT '{}',
  started_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
  origin TEXT NOT NULL DEFAULT 'manual' CHECK (origin IN ('manual', 'scheduled')),
  chat_id INTEGER,
  message_id INTEGER,
  log_path TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL DEFAULT '',
  plan_ready INTEGER NOT NULL DEFAULT 0 CHECK (plan_ready IN (0, 1)),
  active INTEGER CHECK (active IS NULL OR active = 1),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  finished_at TEXT,
  reported_at TEXT
);

CREATE TABLE IF NOT EXISTS access_requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  telegram_user_id INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE CASCADE,
  username TEXT,
  status TEXT NOT NULL CHECK(status IN ('pending','approved','rejected')),
  requested_at TEXT NOT NULL,
  -- decided_by intentionally has NO FK (legacy actor ids may predate the users
  -- table); orphans are validated at bootstrap by _validate_reference_integrity.
  decided_by INTEGER,
  decided_at TEXT,
  decision_note TEXT
);

CREATE TABLE IF NOT EXISTS vpn_keys (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  owner_user_id INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE CASCADE,
  username TEXT,
  key_type TEXT NOT NULL CHECK(key_type IN ('xray','awg','hysteria2')),
  status TEXT NOT NULL CHECK(status IN ('pending_apply','active','suspended','apply_failed','pending_revoke','revoked','pending_delete','delete_failed','deleted','failed')),
  note TEXT,
  uuid TEXT,
  email_label TEXT,
  public_key TEXT,
  client_ip TEXT,
  payload_json TEXT NOT NULL,
  public_payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  revoked_at TEXT,
  expires_at TEXT DEFAULT NULL,
  expiry_notified_days TEXT DEFAULT NULL,
  -- VLESS transport: 'tcp' (vless-in) or 'http' (vless-xhttp-reality). Always
  -- 'tcp' for AWG keys and pre-XHTTP legacy rows. Mirrors _migrate_v23.
  transport TEXT NOT NULL DEFAULT 'tcp',
  -- XHTTP client transport profile: 'base' | 'multi' | 'antisib'. Meaningful only
  -- for http keys; 'base' for tcp/AWG keys and legacy rows. Mirrors _migrate_v28.
  xhttp_profile TEXT NOT NULL DEFAULT 'base',
  -- Per-key REALITY spiderX (spx) emitted into the VLESS client link. NULL means
  -- spx is not emitted (default, full backward compat). Client-side only: never
  -- written to the server inbound. Nullable by design. Mirrors _migrate_v31.
  spider_x TEXT,
  deleted_at TEXT,
  -- created_by/revoked_by/deleted_by intentionally have NO foreign key (unlike
  -- proxy_accesses): users are NEVER hard-deleted (only blocked via role), so
  -- these actor references cannot dangle in practice. owner_user_id keeps its
  -- ON DELETE CASCADE. If a hard-delete path for users is ever added, these
  -- columns must be handled (otherwise _validate_reference_integrity fails at
  -- the next bootstrap on created_by, which is validated as non-nullable).
  created_by INTEGER NOT NULL,
  revoked_by INTEGER,
  deleted_by INTEGER,
  -- All-in-one subscription bundle this key belongs to. NULL = standalone key
  -- (the default and every pre-v32 row). ON DELETE RESTRICT is deliberate: a
  -- bundle can never be deleted while a child key still points at it — PR-2's
  -- service must first revoke the backend credentials and clear/delete the
  -- children, and only then the bundle row. CASCADE would silently drop the
  -- children and leave orphaned Xray/hysteria credentials behind. Mirrors
  -- _migrate_v32.
  bundle_id INTEGER REFERENCES key_bundles(id) ON DELETE RESTRICT,
  -- Relay the key's client link points at. NULL = direct key (the default and
  -- every pre-v37 row); otherwise relays.name of that relay. An attribute of
  -- the key, NOT a key_type/transport: the key uses the same inbounds and the
  -- same email-label prefix as a direct one. No CHECK (like transport); the
  -- ^[a-z0-9][a-z0-9-]{0,31}$ format is validated in code on write. Mirrors
  -- _migrate_v37. Deliberately NOT a foreign key to relays(name): legacy rows
  -- with status 'deleted' keep the name forever, and a RESTRICT would make a
  -- relay undeletable because of them; integrity is the relay service's job.
  relay TEXT,
  -- The {rand} of the key's display name (key templates, v49): drawn once when the
  -- key is created (or by _migrate_v49 for an older one) and kept, so the name a
  -- client shows never changes between two fetches. Display only.
  name_rand TEXT,
  -- The key type of the admin's own (key_types.code) the key was issued with; NULL: a factory
  -- one. NOT a foreign key, like relay: a deleted key's row keeps the code forever, and the
  -- code of a deleted type is never given out again. Mirrors _migrate_v56.
  own_type TEXT,
  -- The reversible stop (docs/access-limits.md). suspend_reason: why the key is 'suspended'
  -- (models.enums.SuspendReason; no CHECK, like transport). suspended_at: when the backend confirmed
  -- that the key is closed; NULL on a suspended key means "not there yet", and the minute pass tries
  -- again. paused_at / paused_until: the pause of this very key; until NULL = until it is lifted.
  -- Mirrors _migrate_v57.
  suspend_reason TEXT,
  suspended_at TEXT,
  paused_at TEXT,
  paused_until TEXT
);

CREATE TABLE IF NOT EXISTS key_bundles (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE CASCADE,
  label TEXT NOT NULL UNIQUE,
  note TEXT,
  status TEXT NOT NULL CHECK(status IN ('active','pending_revoke','revoked','pending_delete','delete_failed','deleted')),
  -- Secret embedded in the subscription sub-URL. Stored in plain text on purpose,
  -- consistent with how the child keys' vless uuid / hy2 auth already live in this
  -- table, and because the "Config" button must be able to re-render the sub-URL
  -- later. UNIQUE so a token maps to exactly one bundle. Mirrors _migrate_v32.
  token TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  revoked_at TEXT,
  deleted_at TEXT,
  -- The number shown to the user as «All-in-One #N», reserved out of the vpn_keys
  -- id space so bundles and keys share ONE running count (see
  -- VpnKeyRepository.reserve_display_number). Without it `id` restarted at 1 and
  -- the first subscription read «#1» next to keys numbered «#176».
  -- Nullable only because ADD COLUMN cannot add a NOT NULL column without a
  -- constant default; _migrate_v33 backfills every existing row and the
  -- repository always writes it, so NULL never survives a bootstrap.
  display_no INTEGER,
  -- All-in-one variant: 'basic' (VLESS TCP + Hysteria2) or 'extended' (VLESS
  -- TCP, the three XHTTP profiles and Hysteria2). Every pre-v37 bundle is
  -- 'extended', which is exactly what it was. No CHECK (like transport):
  -- validated in code and by _validate_enum_values. Mirrors _migrate_v37.
  kind TEXT NOT NULL DEFAULT 'extended',
  -- The template the subscription was made from (bundle_templates, v49): its member
  -- names and order. A template in use cannot be deleted (RESTRICT). Every bundle
  -- created before v49 points at the template of its kind. Mirrors _migrate_v49.
  template_id INTEGER REFERENCES bundle_templates(id) ON DELETE RESTRICT,
  -- The routing rules of the subscription (docs/routing.md): 1 — its owner wants none;
  -- routing_stopped_at — when it was left without rules, by the owner or by a move to a
  -- template without them (unix seconds, 0: never). Mirrors _migrate_v54.
  routing_none INTEGER NOT NULL DEFAULT 0 CHECK (routing_none IN (0, 1)),
  routing_stopped_at INTEGER NOT NULL DEFAULT 0,
  -- The pause of the whole subscription (docs/access-limits.md). The bundle stays 'active': only its
  -- keys are suspended. Mirrors _migrate_v57.
  paused_at TEXT,
  paused_until TEXT
);

-- The routing profiles (docs/routing.md): which sites and addresses the client apps send past
-- the VPN. Mirrors _migrate_v54.
--   name     — the profile's "Name": the apps know it by that, so it never changes.
--   data     — the JSON of the apps, every field as it came, the unknown ones too.
--   v2raytun — the export of a real v2rayTun, '' = made from the rules.
CREATE TABLE IF NOT EXISTS routing_profiles (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  data TEXT NOT NULL,
  v2raytun TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  created_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL
);

-- Subscription templates (docs/key-templates.md). Mirrors _migrate_v49 + _migrate_v51 + _migrate_v54 +
-- _migrate_v55 + _migrate_v59.
--   slug       — 'basic' / 'extended' for the two seeded ones, NULL for the admin's own.
--   name       — equal to the slug while the admin has not named it: shown as
--                «Базовая» / "Basic" in the reader's language.
--   description, description_en — the text on the choice screen, Russian and English
--                ('' = the automatic one). **bold**, __italic__, [text](link), {protocols}.
--   builtin    — 0 since v51 (before it: a template that could not be changed). Unused.
--   kind       — the naming rule of a member without a name template, and whether
--                «👁 в базовых» applies ('basic'); stored on the bundle as before.
--   visibility — who may create a subscription from it: 'approved' users or 'admins'.
--   members    — JSON list, in serving order, of {"member", "route", "name"}:
--                member xray_tcp | xray_http_<base|multi|antisib> | hysteria2 | own:<code>;
--                route all (main and every relay «в подписках») | direct | relay:<name> |
--                relays (every such relay) | relays:<internal|external> |
--                servers:<direct,relay:<name>,…>;
--                name a name template, or null for the kind's rule.
--   routing_none, routing_profile_id — no routing rules, or another profile than the default
--                (docs/routing.md); routing_stopped_at — when «none» was chosen (unix seconds).
--   key_order  — how the keys on several servers stand: 'server' (all of one server, then
--                of the next) or 'protocol' (each member on all its servers in turn).
--   auto       — 1: Happ and INCY get configs with «⚡️ Авто» instead of links (docs/subscription.md).
CREATE TABLE IF NOT EXISTS bundle_templates (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  slug TEXT UNIQUE,
  name TEXT NOT NULL UNIQUE,
  description TEXT NOT NULL DEFAULT '',
  builtin INTEGER NOT NULL DEFAULT 0 CHECK (builtin IN (0, 1)),
  is_default INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0, 1)),
  visibility TEXT NOT NULL DEFAULT 'approved' CHECK (visibility IN ('approved', 'admins')),
  kind TEXT NOT NULL DEFAULT 'extended' CHECK (kind IN ('basic', 'extended')),
  members TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  created_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
  description_en TEXT NOT NULL DEFAULT '',
  routing_none INTEGER NOT NULL DEFAULT 0 CHECK (routing_none IN (0, 1)),
  routing_profile_id INTEGER REFERENCES routing_profiles(id) ON DELETE SET NULL,
  routing_stopped_at INTEGER NOT NULL DEFAULT 0,
  key_order TEXT NOT NULL DEFAULT 'server' CHECK (key_order IN ('server', 'protocol')),
  auto INTEGER NOT NULL DEFAULT 0 CHECK (auto IN (0, 1))
);

-- The admin's own key types (docs/key-types.md): a factory key type with settings of the
-- client's side, which live in the link only. Mirrors _migrate_v56.
--   code          — what a key (vpn_keys.own_type) and a template ('own:<code>') call it.
--                   Never changes, never given out again: a deleted type keeps its row.
--   base          — the factory key type under it; never changes.
--   settings      — JSON {"fingerprint": "safari", "xmux.maxConnections": 2, …}: only what is
--                   not «as usual» (services/key_types.SETTINGS).
--   name_template — the name of its keys in a client, NULL: by the style.
--   visibility    — who may issue a single key of it: 'approved' users or 'admins'.
CREATE TABLE IF NOT EXISTS key_types (
  code TEXT PRIMARY KEY NOT NULL,
  name TEXT NOT NULL,
  base TEXT NOT NULL CHECK (base IN ('xray_tcp', 'hysteria2', 'xray_http_base', 'xray_http_multi', 'xray_http_antisib')),
  settings TEXT NOT NULL DEFAULT '{}',
  name_template TEXT,
  visibility TEXT NOT NULL DEFAULT 'admins' CHECK (visibility IN ('approved', 'admins')),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  created_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
  deleted_at TEXT
);

-- L4 relays — ONE table for every relay, whoever set it up (docs/relay.md).
-- Mirrors _migrate_v38 + _migrate_v44 + _migrate_v45 + _migrate_v46 + _migrate_v47.
--   name    — immutable slug, the value keys carry in vpn_keys.relay (no FK, see
--             vpn_keys.relay above). Never reused for a different relay while any
--             key row still names it — enforced by services.relays.
--   label   — the relay's marker in a key's display name; editable.
--   host    — PUBLIC DNS name or IPv4 the relay's links point at; editable, takes
--             effect on the next rendered link (links are built on the fly). Never
--             the SSH address the bot manages it through (ssh_host below).
--   source_ips — normalized comma-separated IPv4/CIDR list, never empty: the
--             relay's egress addresses, excluded from anomaly-detection IPs.
--   enabled — 0: links of its keys are refused, it is not offered anywhere.
-- What is handed out through it — subscriptions, single keys, protocols — is its row of
-- server_policies (below).
-- How the relay is MANAGED (its agent, vpn-relay-agent) is a property of the
-- relay, not a separate entity: «the relay has an agent» = ssh_host IS NOT NULL,
-- and then every agent column below is set (services.relays writes them all at
-- once and clears them all at once). A relay set up by hand has them all NULL.
--   ssh_host, ssh_port — where the agent answers (root@ssh_host:ssh_port, the
--             bot's key only); host_key — pinned at the first contact (TOFU,
--             "<type> <base64>"); target_host, tcp_ports, udp_ports — what the
--             relay forwards (the main server's DNS name, comma-separated ports);
--             agent_version, agent_paired_at; agent_status_json / agent_status_at
--             — the last `status` answer and when it came.
--   via_hub — 1: the bot always manages this relay's agent through an external relay
--             (SSH to it with the jump key, then on — docs/relay.md «Managing the
--             RU relays»); 0: directly, except while the DNS names point at a spare,
--             when every relay that is not external is managed so. Mirrors _migrate_v47.
--   location — 'internal' (in Russia) / 'external' (abroad); NULL: not said yet. The
--             only role a relay has: which external one is the spare in use is
--             schema_meta failover_spare (_migrate_v53).
CREATE TABLE IF NOT EXISTS relays (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  label TEXT NOT NULL UNIQUE DEFAULT 'relay',
  host TEXT NOT NULL,
  source_ips TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1,
  note TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  created_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
  updated_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
  ssh_host TEXT,
  ssh_port INTEGER CHECK (ssh_port IS NULL OR ssh_port BETWEEN 1 AND 65535),
  host_key TEXT,
  target_host TEXT,
  tcp_ports TEXT,
  udp_ports TEXT,
  agent_version TEXT,
  agent_paired_at TEXT,
  agent_status_json TEXT,
  agent_status_at TEXT,
  via_hub INTEGER NOT NULL DEFAULT 0,
  location TEXT CHECK (location IS NULL OR location IN ('internal', 'external'))
);

-- What the bot hands out through each server: one row per server (docs/servers.md,
-- models.dto.ServerPolicy). Written by services/servers.py only; the subscription endpoint
-- reads it per request. Mirrors _migrate_v52.
--   server_id     — 0: the main server, else relays.id (AUTOINCREMENT: never used twice);
--   subs          — 'on': subscriptions get and serve its keys; 'kept': no new ones, the
--                   keys they already have are served; 'off': none of its keys is served;
--   singles       — who may issue a single key through it;
--   protocols_off — of vless, xhttp, hysteria2, through commas: not issued, not served;
--   closed        — what the closing covers ('' — it is open): the rows above stay as they
--                   were for the day it is opened; closed_at — when;
--   notified_at   — the owners of the single keys the closing revoked were told.
CREATE TABLE IF NOT EXISTS server_policies (
  server_id INTEGER PRIMARY KEY,
  subs TEXT NOT NULL DEFAULT 'on' CHECK (subs IN ('on', 'kept', 'off')),
  singles TEXT NOT NULL DEFAULT 'approved' CHECK (singles IN ('approved', 'admins', 'nobody')),
  protocols_off TEXT NOT NULL DEFAULT '',
  closed TEXT NOT NULL DEFAULT '' CHECK (closed IN ('', 'all', 'subs', 'singles')),
  closed_at TEXT,
  notified_at TEXT
);
INSERT OR IGNORE INTO server_policies (server_id) VALUES (0);

-- The templates whose subscriptions have the server's keys but do not serve them.
CREATE TABLE IF NOT EXISTS server_hidden_templates (
  server_id INTEGER NOT NULL,
  template_id INTEGER NOT NULL REFERENCES bundle_templates(id) ON DELETE CASCADE,
  PRIMARY KEY (server_id, template_id)
);

-- The DNS names the bot points at an INTERNAL relay (docs/failover.md) and moves to
-- another one when it dies. Written through the DNS service (services/relay_failover.py).
-- Mirrors _migrate_v50.
--   kind          — 'proxy': the name every SOCKS5 link carries; 'host': an internal
--                   relay's own public name, listed only once the bot moved it.
--   home_relay_id — whose name it is ('host') or where the admin put it ('proxy');
--   relay_id      — the relay it points at now: another one while its home is dead.
--   ipv4 / applied_at — what the last successful write put in the record, when;
--   last_error    — the last write's failure (cleared by the next success).
CREATE TABLE IF NOT EXISTS relay_names (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL CHECK (kind IN ('proxy', 'host')),
  home_relay_id INTEGER REFERENCES relays(id) ON DELETE SET NULL,
  relay_id INTEGER REFERENCES relays(id) ON DELETE SET NULL,
  ipv4 TEXT,
  applied_at TEXT,
  last_error TEXT,
  created_at TEXT NOT NULL,
  created_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL
);

-- The DNS failover set of the fallback mode (services/fallback.py, docs/relay.md
-- «Режим фолбэка»): the names whose A record the bot switches between the main
-- server's IPv4 ('normal') and a spare external relay's ('failover') through the DNS API.
-- Mirrors _migrate_v46. The relays' own upstream (the origin name) is NEVER here.
--   applied      — what the last successful write put in the record; NULL: the bot
--                  never wrote it. applied_ipv4 / applied_at — that address, when.
--   last_error   — the last write's failure (cleared by the next success): a
--                  partial switch is visible per name and a repeat finishes it.
CREATE TABLE IF NOT EXISTS failover_names (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  applied TEXT CHECK (applied IS NULL OR applied IN ('normal', 'failover')),
  applied_ipv4 TEXT,
  applied_at TEXT,
  last_error TEXT,
  created_at TEXT NOT NULL,
  created_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL
);

-- The DNS records the bot OWNS (services/dns.py, docs/certificate.md «DNS-записи»):
-- ONE list for every A record the bot keeps pointing somewhere — the origin name, every
-- relay's upstream, among them. Written only
-- through the DNS service, always proxied=false; a name that is not here is never
-- deleted by the bot. The failover set (failover_names above) is not ownership: those
-- names belong to the server's own domain, the bot only switches their address.
-- Mirrors _migrate_v48.
--   purpose  — 'fallback_origin': the relays' upstream, always the main server's IPv4;
--              'host': a name of this server (the protocols' and the domain's work).
--   content  — the address the bot last wrote (or found right); NULL: not read yet.
--   zone_id / record_id — Cloudflare's ids at the last write (a cache, re-read on use).
--   adopted  — 1: the record existed before the bot took it over (the v48 backfill, or
--              an upsert onto a record already there): the bot rewrites it, but a
--              delete leaves the record at Cloudflare and only drops the ownership.
CREATE TABLE IF NOT EXISTS dns_records (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  type TEXT NOT NULL DEFAULT 'A' CHECK (type IN ('A')),
  purpose TEXT NOT NULL CHECK (purpose IN ('fallback_origin', 'host')),
  content TEXT,
  zone_id TEXT,
  record_id TEXT,
  adopted INTEGER NOT NULL DEFAULT 0 CHECK (adopted IN (0, 1)),
  last_error TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  created_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
  UNIQUE (name, type)
);

-- Issued pairing codes (services/relays.py, docs/relay.md). Temporary rows:
-- ``token`` is the one-time token the bot sends in `hello`; it is cleared as soon
-- as the pairing ends (completed / cancelled / expired), so only a live code keeps
-- one. Mirrors _migrate_v43 + _migrate_v44.
--   kind — 'new': completing it creates the relay ``name`` whose links point at
--          ``relay_host`` (NULL only on a pre-v44 row: the SSH address then, as
--          before); 'attach': it connects an agent to the EXISTING relay
--          ``relay_id`` and changes nothing else about it.
--   relay_id — 'attach': the relay to connect, from the start; 'new': the relay
--          created, once completed.
CREATE TABLE IF NOT EXISTS relay_pairings (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  token TEXT NOT NULL DEFAULT '',
  target_host TEXT NOT NULL,
  tcp_ports TEXT NOT NULL,
  udp_ports TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('pending', 'completed', 'cancelled', 'expired')),
  expires_at INTEGER NOT NULL,
  created_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
  created_at TEXT NOT NULL,
  relay_id INTEGER REFERENCES relays(id) ON DELETE SET NULL,
  completed_at TEXT,
  kind TEXT NOT NULL DEFAULT 'new' CHECK (kind IN ('new', 'attach')),
  relay_host TEXT
);

CREATE TABLE IF NOT EXISTS trial_key_requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  telegram_user_id INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE CASCADE,
  -- hysteria2 joined the list in _migrate_v36. The trial wizard has offered a
  -- Hysteria2 button since the protocol shipped, and the approval path in
  -- services/trial_access.py has always known how to provision one — only this
  -- CHECK did not, so tapping the button raised IntegrityError on INSERT.
  key_type TEXT NOT NULL CHECK(key_type IN ('xray','awg','hysteria2')),
  status TEXT NOT NULL CHECK(status IN ('pending','approved','rejected')),
  key_id INTEGER REFERENCES vpn_keys(id) ON DELETE SET NULL,
  requested_at TEXT NOT NULL,
  decided_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
  decided_at TEXT
);

CREATE TABLE IF NOT EXISTS proxy_entries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  proxy_type TEXT NOT NULL CHECK(proxy_type IN ('socks5','socks4','http','https')),
  host TEXT NOT NULL,
  port INTEGER NOT NULL,
  login TEXT,
  password TEXT,
  note TEXT,
  status TEXT NOT NULL CHECK(status IN ('active','disabled')),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS proxy_accesses (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  owner_user_id INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE CASCADE,
  username TEXT,
  access_type TEXT NOT NULL CHECK(access_type IN ('socks5','mtproto')),
  status TEXT NOT NULL CHECK(status IN (
    'pending_apply','active','suspended','apply_failed','pending_revoke','revoked','revoke_failed','inactive',
    'pending_delete','delete_failed','deleted'
  )),
  secret_fingerprint TEXT,
  apply_generation INTEGER NOT NULL DEFAULT 0,
  payload_json TEXT NOT NULL,
  public_payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  activated_at TEXT,
  last_apply_at TEXT,
  last_shown_at TEXT,
  revoked_at TEXT,
  deleted_at TEXT,
  created_by INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE RESTRICT,
  revoked_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
  deleted_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
  reason TEXT,
  error TEXT,
  -- The reversible stop, as in vpn_keys. Mirrors _migrate_v57.
  suspend_reason TEXT,
  suspended_at TEXT
);

-- The limits of a person (docs/access-limits.md). No row: no limits. Mirrors _migrate_v57.
--   quota_bytes       — the traffic allowed in one period, both directions together; NULL: no quota.
--   quota_period      — when the count starts anew, in the bot's time zone (services/quota_period.py).
--   period_started_at — the start of the period the count belongs to, as it was in the bot's time zone,
--                       offset included: the next period goes by its date.
--   used_*_bytes      — counted by the traffic pollers, in the transaction that writes traffic_hourly:
--                       a deleted key takes nothing back.
--   warned_percent    — the highest warning already sent in this period.
--   paused_at / paused_until — the pause of the person; until NULL = until it is lifted.
--   device_limit      — NULL: the common one, 0: no limit.
CREATE TABLE IF NOT EXISTS user_limits (
  user_id INTEGER PRIMARY KEY REFERENCES users(telegram_user_id) ON DELETE CASCADE,
  quota_bytes INTEGER CHECK (quota_bytes IS NULL OR quota_bytes > 0),
  quota_period TEXT NOT NULL DEFAULT 'never' CHECK (quota_period IN ('never', 'day', 'week', 'month', 'days30')),
  period_started_at TEXT,
  used_down_bytes INTEGER NOT NULL DEFAULT 0,
  used_up_bytes INTEGER NOT NULL DEFAULT 0,
  warned_percent INTEGER NOT NULL DEFAULT 0,
  paused_at TEXT,
  paused_until TEXT,
  device_limit INTEGER CHECK (device_limit IS NULL OR device_limit >= 0),
  updated_at TEXT NOT NULL,
  updated_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  actor_user_id INTEGER,
  action TEXT NOT NULL,
  entity_type TEXT NOT NULL,
  entity_id TEXT,
  details_json TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS vpn_key_traffic_stats (
  key_id INTEGER PRIMARY KEY,
  downloaded_bytes INTEGER NOT NULL DEFAULT 0,
  uploaded_bytes INTEGER NOT NULL DEFAULT 0,
  last_raw_downloaded_bytes INTEGER,
  last_raw_uploaded_bytes INTEGER,
  last_success_at TEXT,
  last_attempt_at TEXT,
  available INTEGER NOT NULL DEFAULT 0,
  unavailable_reason TEXT,
  source TEXT,
  FOREIGN KEY(key_id) REFERENCES vpn_keys(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS deleted_key_traffic_archive (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key_id INTEGER NOT NULL,
  owner_user_id INTEGER NOT NULL,
  key_type TEXT NOT NULL,
  downloaded_bytes INTEGER NOT NULL DEFAULT 0,
  uploaded_bytes INTEGER NOT NULL DEFAULT 0,
  deleted_at TEXT NOT NULL
);

-- Hourly traffic buckets for the dashboard's 1/7/30/90/180/365-day windows.
-- Mirrors _migrate_v39.
--   hour_utc — unix_time // 3600 of the poll that observed the traffic.
--   key_id   — vpn_keys.id, deliberately WITHOUT a foreign key: deleting a key
--              keeps its buckets, so the windows include deleted keys.
--   downloaded_bytes / uploaded_bytes — the exact delta the poller added to
--              vpn_key_traffic_stats during that hour, in the same transaction.
--   owner_user_id — whose traffic it is: the key's owner when it was counted. No foreign key
--              either; NULL: an hour of before v57 whose key is nowhere any more. Mirrors _migrate_v57.
-- Pruned after 400 days by the traffic pollers (TrafficStatsService).
CREATE TABLE IF NOT EXISTS traffic_hourly (
  hour_utc INTEGER NOT NULL,
  key_id INTEGER NOT NULL,
  protocol TEXT NOT NULL,
  downloaded_bytes INTEGER NOT NULL DEFAULT 0,
  uploaded_bytes INTEGER NOT NULL DEFAULT 0,
  owner_user_id INTEGER,
  PRIMARY KEY (hour_utc, key_id, protocol)
);

CREATE TABLE IF NOT EXISTS announcement_batches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  actor_user_id INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE RESTRICT,
  from_chat_id INTEGER NOT NULL,
  message_id INTEGER NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('pending','sending','completed','failed','cancelled','scheduled')),
  total_count INTEGER NOT NULL DEFAULT 0,
  success_count INTEGER NOT NULL DEFAULT 0,
  failed_count INTEGER NOT NULL DEFAULT 0,
  skipped_count INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  completed_at TEXT,
  scheduled_at TEXT,
  -- Segmentation filter (roles/protocols/transports as JSON) for targeted
  -- broadcasts; NULL means an unsegmented "send to all" batch. Mirrors _migrate_v27.
  recipient_filter_json TEXT
);

CREATE TABLE IF NOT EXISTS announcement_deliveries (
  announcement_id INTEGER NOT NULL REFERENCES announcement_batches(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE CASCADE,
  status TEXT NOT NULL CHECK(status IN ('pending','sent','failed','skipped')),
  error_text TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (announcement_id, user_id)
);

CREATE TABLE IF NOT EXISTS protocol_modules (
    name        TEXT PRIMARY KEY,
    enabled     INTEGER NOT NULL DEFAULT 1,
    disabled_at TEXT,
    disabled_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
    -- v40: removed from the HOST (deploy/helpers/vpn-bot-protocol-uninstall), not
    -- just switched off. For the UI and the audit trail only: the marker file
    -- /etc/vpn-bot/uninstalled/<name> is the source of truth, reconciled at boot.
    uninstalled_at   TEXT,
    uninstalled_by   INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
    uninstall_backup TEXT
);
INSERT OR IGNORE INTO protocol_modules (name, enabled) VALUES ('xray', 1);
INSERT OR IGNORE INTO protocol_modules (name, enabled) VALUES ('awg', 1);
INSERT OR IGNORE INTO protocol_modules (name, enabled) VALUES ('socks5', 1);
INSERT OR IGNORE INTO protocol_modules (name, enabled) VALUES ('mtproto', 1);
INSERT OR IGNORE INTO protocol_modules (name, enabled) VALUES ('hysteria2', 1);

CREATE TABLE IF NOT EXISTS warp_settings (
  id              INTEGER PRIMARY KEY DEFAULT 1,
  enabled         INTEGER NOT NULL DEFAULT 0,
  config_path     TEXT    NOT NULL DEFAULT '/etc/amnezia/out-warp.conf',
  interface_name  TEXT    NOT NULL DEFAULT 'out-warp',
  routes_count    INTEGER NOT NULL DEFAULT 0,
  tunnel_up       INTEGER NOT NULL DEFAULT 0,
  routes_active   INTEGER NOT NULL DEFAULT 0,
  fail_streak     INTEGER NOT NULL DEFAULT 0,
  success_streak  INTEGER NOT NULL DEFAULT 0,
  last_handshake  INTEGER NOT NULL DEFAULT 0,
  last_check_ts   INTEGER NOT NULL DEFAULT 0,
  kill_switch     INTEGER NOT NULL DEFAULT 0,
  config_installed INTEGER NOT NULL DEFAULT 0,
  updated_at      INTEGER NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO warp_settings (id) VALUES (1);

-- WARP selective-split prefix feeds. Mirrors _migrate_v34.
--
-- The routed list itself lives in /etc/vpn-bot/warp-split.list (root-owned,
-- written only by vpn-bot-warp-split-apply). These tables are the INPUT side:
-- where prefixes come from and which ones the operator has vetoed. The file
-- remains the single source of truth for what is actually routed.
CREATE TABLE IF NOT EXISTS warp_split_sources (
  id                   INTEGER PRIMARY KEY AUTOINCREMENT,
  slug                 TEXT    NOT NULL UNIQUE,
  title                TEXT    NOT NULL,
  url                  TEXT    NOT NULL,
  kind                 TEXT    NOT NULL CHECK(kind IN ('cidr_text','google_json')),
  -- 'add' contributes prefixes to the union; 'subtract' removes them. A subtract
  -- source with scope_slug set applies to that one source's contribution only;
  -- with scope_slug NULL it applies to the whole merged set.
  mode                 TEXT    NOT NULL DEFAULT 'add' CHECK(mode IN ('add','subtract')),
  scope_slug           TEXT,
  -- enabled = "fetch it and use it in the computation"; include_in_list = "its
  -- prefixes may reach the routed list". They are separate because a subtract
  -- operand must be downloaded without ever being routed. include_in_list is
  -- meaningless for mode='subtract' and is ignored there.
  enabled              INTEGER NOT NULL DEFAULT 0,
  include_in_list      INTEGER NOT NULL DEFAULT 1,
  refresh_interval_sec INTEGER NOT NULL DEFAULT 21600,
  last_attempt_ts      INTEGER NOT NULL DEFAULT 0,
  last_success_ts      INTEGER NOT NULL DEFAULT 0,
  last_etag            TEXT,
  last_modified        TEXT,
  last_status          TEXT,
  prefix_count         INTEGER NOT NULL DEFAULT 0,
  last_error           TEXT,
  -- Consecutive failed fetches. Any success (including a 304) resets it, so the
  -- alert threshold means "this feed has been dead N runs running" rather than
  -- "this feed has failed N times ever".
  fail_streak          INTEGER NOT NULL DEFAULT 0,
  -- Defence in depth for two of the three recursion rules the service also
  -- enforces with a readable message (warp.split_merge.validate_source_relations):
  -- a scope only means something for a subtract source, and no source may
  -- subtract from itself. The third rule (no chains) needs a lookup, so it lives
  -- in the service alone.
  CHECK (mode = 'subtract' OR scope_slug IS NULL),
  CHECK (scope_slug IS NULL OR scope_slug <> slug)
);

-- What each origin currently contributes. origin is 'manual' for hand-typed
-- prefixes, or a warp_split_sources.slug for feed-derived ones. Feed rows are
-- rewritten wholesale after each successful refresh, so this table always
-- describes the last known contribution of every origin — which is what lets the
-- panel label a routed prefix without re-parsing a 112 KB feed document.
CREATE TABLE IF NOT EXISTS warp_split_prefixes (
  origin   TEXT    NOT NULL,
  prefix   TEXT    NOT NULL,
  added_at INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (origin, prefix)
);

-- Prefixes the operator subtracted from a feed by hand. Deleting a feed prefix
-- outright would be pointless — the next refresh brings it straight back — so the
-- panel's trash button records an exclusion instead. Applied at the same step as
-- a global subtract source.
CREATE TABLE IF NOT EXISTS warp_split_exclusions (
  prefix     TEXT PRIMARY KEY,
  created_at INTEGER NOT NULL DEFAULT 0
);

-- Seed sources. Telegram is enabled because it is small, stable, and exactly the
-- set a split tunnel wants. Both Google rows ship DISABLED: goog.json on its own
-- routes every GCP customer range through the tunnel, and cloud.json only means
-- anything once goog.json is on — so turning them on is a deliberate two-step act
-- that the panel walks the operator through.
--
-- INSERT … SELECT … WHERE NOT EXISTS rather than INSERT OR IGNORE: this file runs
-- on EVERY bootstrap, and in an AUTOINCREMENT table an ignored INSERT still
-- advances sqlite_sequence — three ids burnt and one write on every bot start.
-- The guarded form allocates nothing when the row is already there, so a restart
-- with nothing to change leaves vpn.db byte-for-byte as it was.
INSERT INTO warp_split_sources (slug, title, url, kind, mode, scope_slug, enabled, include_in_list)
SELECT 'telegram-cidr', 'Telegram', 'https://core.telegram.org/resources/cidr.txt', 'cidr_text', 'add', NULL, 1, 1
WHERE NOT EXISTS (SELECT 1 FROM warp_split_sources WHERE slug = 'telegram-cidr');
INSERT INTO warp_split_sources (slug, title, url, kind, mode, scope_slug, enabled, include_in_list)
SELECT 'google-goog', 'Google (all announced ranges)', 'https://www.gstatic.com/ipranges/goog.json', 'google_json', 'add', NULL, 0, 1
WHERE NOT EXISTS (SELECT 1 FROM warp_split_sources WHERE slug = 'google-goog');
INSERT INTO warp_split_sources (slug, title, url, kind, mode, scope_slug, enabled, include_in_list)
SELECT 'google-cloud', 'Google Cloud (GCP customer ranges)', 'https://www.gstatic.com/ipranges/cloud.json', 'google_json', 'subtract', 'google-goog', 0, 0
WHERE NOT EXISTS (SELECT 1 FROM warp_split_sources WHERE slug = 'google-cloud');

-- Address coverage of the last state that was actually APPLIED, one row per
-- source plus one for the merged list (scope = 'list'). This is the comparison
-- point for the unattended-refresh guards: a feed that loses 5% of its coverage
-- on each of four runs is caught on the fourth, because it is still being
-- measured against the state a human last accepted. The counts are addresses,
-- not prefixes, because collapse changes the prefix count without changing a
-- single routed address (108 → 106 on this host, zero coverage difference).
--
-- Written ONLY when an apply actually happened. A rejected candidate must not
-- move it, or the ratchet degrades into "compare against last time", which is
-- exactly the guard being avoided.
CREATE TABLE IF NOT EXISTS warp_split_baseline (
  scope       TEXT PRIMARY KEY,   -- source slug, or 'list' for the merged result
  addresses   INTEGER NOT NULL DEFAULT 0,
  prefixes    INTEGER NOT NULL DEFAULT 0,
  list_hash   TEXT,               -- set for scope='list' only
  applied_ts  INTEGER NOT NULL DEFAULT 0
);

-- The single candidate awaiting an admin's decision. One row by construction
-- (CHECK id = 1): a queue of pending routing policies is a queue of chances to
-- apply the wrong one, so a newer candidate replaces the older outright and the
-- admin always decides about the current state of the world.
--
-- list_text is stored so the card can show the full list without recomputing,
-- and list_hash so that pressing "Apply" on a card the world has moved past is
-- detected rather than obeyed.
CREATE TABLE IF NOT EXISTS warp_split_pending (
  id          INTEGER PRIMARY KEY CHECK (id = 1),
  ts          INTEGER NOT NULL DEFAULT 0,
  list_hash   TEXT    NOT NULL,
  list_text   TEXT    NOT NULL,
  reason      TEXT    NOT NULL DEFAULT '',
  deltas_json TEXT    NOT NULL DEFAULT '{}'
);

-- One row per unattended run, whatever the outcome. This is the evidence base
-- for the decision the whole feature exists to support: after a fortnight in
-- review mode, "were all the changes safe?" must be answerable from data rather
-- than from memory. Trimmed to the most recent 200 rows by the same run that
-- writes them.
CREATE TABLE IF NOT EXISTS warp_split_runs (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  ts           INTEGER NOT NULL DEFAULT 0,
  mode         TEXT    NOT NULL,
  -- applied | queued | nochange | rejected | failed. 'nochange' means the host
  -- was not touched: either there was no delta, or the confirmation streak has
  -- not been reached yet.
  decision     TEXT    NOT NULL,
  reason       TEXT    NOT NULL DEFAULT '',
  list_hash    TEXT    NOT NULL DEFAULT '',
  sources_json TEXT    NOT NULL DEFAULT '[]',
  metrics_json TEXT    NOT NULL DEFAULT '{}'
);

-- What the owner of the bot says to its users (docs/user-texts.md): one row per text and language.
--   slot     — services/user_texts.SLOTS: a key of the catalogue, or 'faq:<topic>', a whole FAQ answer.
--   text     — with the marks of services/template_text.py, never HTML; NULL: none of the owner's own,
--              the placeholder of the catalogue is shown (the answer put together by itself for 'faq:').
--   previous — the owner's text before the last change.
-- Filled by _migrate_v58 for a bot that had users; a new one starts empty.
CREATE TABLE IF NOT EXISTS user_texts (
  slot TEXT NOT NULL,
  language TEXT NOT NULL CHECK (language IN ('ru', 'en')),
  text TEXT,
  previous TEXT,
  updated_at TEXT NOT NULL,
  updated_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
  PRIMARY KEY (slot, language)
);

-- hidden: the text is not shown at all, in either language, whoever wrote it.
CREATE TABLE IF NOT EXISTS user_text_flags (
  slot TEXT PRIMARY KEY NOT NULL,
  hidden INTEGER NOT NULL DEFAULT 0 CHECK (hidden IN (0, 1))
);

CREATE TABLE IF NOT EXISTS server_status_settings (
  id               INTEGER PRIMARY KEY DEFAULT 1,
  detailed_enabled INTEGER NOT NULL DEFAULT 0,
  updated_at       INTEGER NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO server_status_settings (id) VALUES (1);

CREATE TABLE IF NOT EXISTS maintenance_settings (
  id         INTEGER PRIMARY KEY DEFAULT 1,
  enabled    INTEGER NOT NULL DEFAULT 0,
  message    TEXT,
  started_at INTEGER NOT NULL DEFAULT 0,
  started_by INTEGER,
  updated_at INTEGER NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO maintenance_settings (id) VALUES (1);
