BEGIN TRANSACTION;
CREATE TABLE access_requests (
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
CREATE TABLE announcement_batches (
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
CREATE TABLE announcement_deliveries (
  announcement_id INTEGER NOT NULL REFERENCES announcement_batches(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE CASCADE,
  status TEXT NOT NULL CHECK(status IN ('pending','sent','failed','skipped')),
  error_text TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (announcement_id, user_id)
);
CREATE TABLE audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  actor_user_id INTEGER,
  action TEXT NOT NULL,
  entity_type TEXT NOT NULL,
  entity_id TEXT,
  details_json TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE bundle_templates (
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
  routing_stopped_at INTEGER NOT NULL DEFAULT 0
);
INSERT INTO "bundle_templates" VALUES(1,'basic','basic','',0,0,'approved','basic','[{"member":"xray_tcp","route":"direct","name":null},{"member":"hysteria2","route":"direct","name":null},{"member":"xray_tcp","route":"relays","name":null},{"member":"hysteria2","route":"relays","name":null}]','2026-12-19T00:00:00+00:00','2026-12-19T00:00:00+00:00',NULL,'',0,NULL,0);
INSERT INTO "bundle_templates" VALUES(2,'extended','extended','',0,1,'approved','extended','[{"member":"xray_tcp","route":"direct","name":null},{"member":"hysteria2","route":"direct","name":null},{"member":"xray_http_base","route":"direct","name":null},{"member":"xray_http_multi","route":"direct","name":null},{"member":"xray_http_antisib","route":"direct","name":null},{"member":"xray_tcp","route":"relays","name":null},{"member":"hysteria2","route":"relays","name":null},{"member":"xray_http_base","route":"relays","name":null},{"member":"xray_http_multi","route":"relays","name":null},{"member":"xray_http_antisib","route":"relays","name":null}]','2026-12-19T00:00:00+00:00','2026-12-19T00:00:00+00:00',NULL,'',0,NULL,0);
INSERT INTO "bundle_templates" VALUES(3,NULL,'Семья','',0,0,'approved','extended','[{"member":"hysteria2","route":"relays","name":"{relay}{city} {proto} {n}"},{"member":"xray_tcp","route":"direct","name":"{flag} {city} {rand}"},{"member":"xray_http_multi","route":"relay:ru2","name":"{profile}{mark} {label}"},{"member":"xray_http_antisib","route":"direct","name":null},{"member":"xray_tcp","route":"relays","name":null},{"member":"xray_http_base","route":"direct","name":"{route} {rand:9}"}]','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',1,'',0,NULL,0);
INSERT INTO "bundle_templates" VALUES(4,NULL,'Копия','',0,0,'approved','basic','[{"member":"xray_tcp","route":"direct","name":null},{"member":"hysteria2","route":"direct","name":null},{"member":"xray_tcp","route":"relays","name":null},{"member":"hysteria2","route":"relays","name":null}]','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',1,'',0,NULL,0);
INSERT INTO "bundle_templates" VALUES(5,NULL,'Меньше','',0,0,'approved','extended','[{"member":"hysteria2","route":"direct","name":null},{"member":"xray_http_multi","route":"relays","name":"М{n}"}]','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',1,'',0,NULL,0);
INSERT INTO "bundle_templates" VALUES(6,NULL,'Личный №62','',0,0,'admins','basic','[{"member":"xray_tcp","route":"direct","name":null},{"member":"hysteria2","route":"direct","name":null},{"member":"xray_tcp","route":"relay:ru1","name":null},{"member":"hysteria2","route":"relay:ru1","name":null},{"member":"xray_tcp","route":"relay:ru2","name":null},{"member":"hysteria2","route":"relay:ru2","name":null}]','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',1,'',0,NULL,0);
CREATE TABLE claimed_superadmins (
  telegram_user_id INTEGER PRIMARY KEY CHECK (telegram_user_id > 0),
  claimed_at TEXT NOT NULL
);
CREATE TABLE deleted_key_traffic_archive (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key_id INTEGER NOT NULL,
  owner_user_id INTEGER NOT NULL,
  key_type TEXT NOT NULL,
  downloaded_bytes INTEGER NOT NULL DEFAULT 0,
  uploaded_bytes INTEGER NOT NULL DEFAULT 0,
  deleted_at TEXT NOT NULL
);
CREATE TABLE dns_records (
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
CREATE TABLE failover_names (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  applied TEXT CHECK (applied IS NULL OR applied IN ('normal', 'failover')),
  applied_ipv4 TEXT,
  applied_at TEXT,
  last_error TEXT,
  created_at TEXT NOT NULL,
  created_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL
);
CREATE TABLE key_bundles (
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
  routing_stopped_at INTEGER NOT NULL DEFAULT 0
);
INSERT INTO "key_bundles" VALUES(1,100,'bundle_00001','семья','active','1JyZUz61xSDA-kWdoN1p8zK9037PvdzjtD4hNcPzuF0','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,1,'extended',2,0,0);
INSERT INTO "key_bundles" VALUES(2,100,'bundle_00011','семья','active','KioGumhJgOWFLzIy_K7F3oPYxgk0poXaPwAfW7h2lgA','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,7,'basic',1,0,0);
INSERT INTO "key_bundles" VALUES(3,100,'bundle_00021','семья','active','VdCbXrWXNY2flo6FBWjL36tz9XoPLZPwO1tO0yzqtXA','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,14,'extended',2,0,0);
INSERT INTO "key_bundles" VALUES(4,100,'bundle_00049','семья','active','SldBIjhBRVz57Fy2maQLFX_PUwe_P1-FB1iJs_Ulwfg','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,30,'extended',3,0,0);
INSERT INTO "key_bundles" VALUES(5,100,'bundle_00064','семья','active','k0WWRfzzSSYmb7gi_Dim88i-M_uRHVtUMkbfxiuPR1s','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,39,'basic',4,0,0);
INSERT INTO "key_bundles" VALUES(6,100,'bundle_00074','семья','active','Tu-GY04Lp1Ry8J4qhS1--aPLZTTvtIjSvkTi6THorsU','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,46,'extended',5,0,0);
INSERT INTO "key_bundles" VALUES(7,100,'bundle_00102','семья','active','mKUmk0Z3KlrrwrEzwXDJftpN2R9I0BHsVJGWJO3qT-w','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,62,'basic',6,0,0);
CREATE TABLE maintenance_settings (
  id         INTEGER PRIMARY KEY DEFAULT 1,
  enabled    INTEGER NOT NULL DEFAULT 0,
  message    TEXT,
  started_at INTEGER NOT NULL DEFAULT 0,
  started_by INTEGER,
  updated_at INTEGER NOT NULL DEFAULT 0
);
INSERT INTO "maintenance_settings" VALUES(1,0,NULL,0,NULL,0);
CREATE TABLE protocol_modules (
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
INSERT INTO "protocol_modules" VALUES('xray',1,NULL,NULL,NULL,NULL,NULL);
INSERT INTO "protocol_modules" VALUES('awg',1,NULL,NULL,NULL,NULL,NULL);
INSERT INTO "protocol_modules" VALUES('socks5',1,NULL,NULL,NULL,NULL,NULL);
INSERT INTO "protocol_modules" VALUES('mtproto',1,NULL,NULL,NULL,NULL,NULL);
INSERT INTO "protocol_modules" VALUES('hysteria2',1,NULL,NULL,NULL,NULL,NULL);
CREATE TABLE proxy_accesses (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  owner_user_id INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE CASCADE,
  username TEXT,
  access_type TEXT NOT NULL CHECK(access_type IN ('socks5','mtproto')),
  status TEXT NOT NULL CHECK(status IN (
    'pending_apply','active','apply_failed','pending_revoke','revoked','revoke_failed','inactive',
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
  error TEXT
);
CREATE TABLE proxy_entries (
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
CREATE TABLE relay_names (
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
CREATE TABLE relay_pairings (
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
CREATE TABLE relays (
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
INSERT INTO "relays" VALUES(1,'ru1','ru1','relay1.example.net','198.51.100.7',1,NULL,'2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',1,1,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,0,NULL);
INSERT INTO "relays" VALUES(2,'ru2','ru2','relay2.example.net','198.51.100.8',1,NULL,'2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',1,1,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,0,NULL);
CREATE TABLE routing_profiles (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  data TEXT NOT NULL,
  v2raytun TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  created_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL
);
INSERT INTO "routing_profiles" VALUES(1,'RU без VPN','{"Name":"RU без VPN","GlobalProxy":"true","RouteOrder":"block-direct-proxy","DomainStrategy":"IPIfNonMatch","DirectSites":["geosite:category-ru","geosite:private","geosite:category-ntp","domain:2gis.com"],"DirectIp":["geoip:ru","geoip:private"],"ProxySites":[],"ProxyIp":[],"BlockSites":[],"BlockIp":[],"RemoteDNSType":"DoH","RemoteDNSDomain":"https://cloudflare-dns.com/dns-query","RemoteDNSIP":"1.1.1.1","DomesticDNSType":"DoU","DomesticDNSDomain":"https://dns.google/dns-query","DomesticDNSIP":"77.88.8.8","DnsHosts":{"cloudflare-dns.com":"1.1.1.1"},"FakeDNS":"true","Geoipurl":"https://github.com/Loyalsoldier/v2ray-rules-dat/releases/latest/download/geoip.dat","Geositeurl":"https://github.com/Loyalsoldier/v2ray-rules-dat/releases/latest/download/geosite.dat"}','','2026-12-19T00:00:00+00:00','2026-12-19T00:00:00+00:00',NULL);
CREATE TABLE schema_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
INSERT INTO "schema_meta" VALUES('schema_version','54');
INSERT INTO "schema_meta" VALUES('key_name_placeholders','[{"name": "city", "per_server": {"ru1": "Москва"}, "value": "Амстердам"}]');
INSERT INTO "schema_meta" VALUES('key_single_types','{"hysteria2": {"name": null, "visibility": "approved"}, "xray_http_antisib": {"name": null, "visibility": "approved"}, "xray_http_base": {"name": null, "visibility": "approved"}, "xray_http_multi": {"name": "{city} {proto}·{profile} {rand:4}", "visibility": "approved"}, "xray_tcp": {"name": null, "visibility": "approved"}}');
CREATE TABLE server_hidden_templates (
  server_id INTEGER NOT NULL,
  template_id INTEGER NOT NULL REFERENCES bundle_templates(id) ON DELETE CASCADE,
  PRIMARY KEY (server_id, template_id)
);
CREATE TABLE server_policies (
  server_id INTEGER PRIMARY KEY,
  subs TEXT NOT NULL DEFAULT 'on' CHECK (subs IN ('on', 'kept', 'off')),
  singles TEXT NOT NULL DEFAULT 'approved' CHECK (singles IN ('approved', 'admins', 'nobody')),
  protocols_off TEXT NOT NULL DEFAULT '',
  closed TEXT NOT NULL DEFAULT '' CHECK (closed IN ('', 'all', 'subs', 'singles')),
  closed_at TEXT,
  notified_at TEXT
);
INSERT INTO "server_policies" VALUES(0,'on','approved','','',NULL,NULL);
INSERT INTO "server_policies" VALUES(1,'on','approved','','',NULL,NULL);
INSERT INTO "server_policies" VALUES(2,'on','approved','','',NULL,NULL);
CREATE TABLE server_status_settings (
  id               INTEGER PRIMARY KEY DEFAULT 1,
  detailed_enabled INTEGER NOT NULL DEFAULT 0,
  updated_at       INTEGER NOT NULL DEFAULT 0
);
INSERT INTO "server_status_settings" VALUES(1,0,0);
CREATE TABLE totp_backup_codes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  telegram_user_id INTEGER NOT NULL REFERENCES totp_credentials(telegram_user_id) ON DELETE CASCADE,
  salt_hex TEXT NOT NULL,
  hash_hex TEXT NOT NULL,
  created_at TEXT NOT NULL,
  used_at TEXT
);
CREATE TABLE totp_credentials (
  telegram_user_id INTEGER PRIMARY KEY REFERENCES users(telegram_user_id) ON DELETE CASCADE,
  secret_enc TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
  created_at TEXT NOT NULL,
  enabled_at TEXT,
  last_used_step INTEGER NOT NULL DEFAULT 0,
  failed_attempts INTEGER NOT NULL DEFAULT 0,
  locked_until INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE traffic_hourly (
  hour_utc INTEGER NOT NULL,
  key_id INTEGER NOT NULL,
  protocol TEXT NOT NULL,
  downloaded_bytes INTEGER NOT NULL DEFAULT 0,
  uploaded_bytes INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (hour_utc, key_id, protocol)
);
CREATE TABLE trial_key_requests (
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
CREATE TABLE users (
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
INSERT INTO "users" VALUES(1,'user1','User','APPROVED_USER','now','now',NULL,NULL,NULL,NULL,1);
INSERT INTO "users" VALUES(100,'user100','User','APPROVED_USER','now','now',NULL,NULL,NULL,NULL,1);
CREATE TABLE vpn_key_traffic_stats (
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
CREATE TABLE vpn_keys (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  owner_user_id INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE CASCADE,
  username TEXT,
  key_type TEXT NOT NULL CHECK(key_type IN ('xray','awg','hysteria2')),
  status TEXT NOT NULL CHECK(status IN ('pending_apply','active','apply_failed','pending_revoke','revoked','pending_delete','delete_failed','deleted','failed')),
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
  name_rand TEXT
);
INSERT INTO "vpn_keys" VALUES(2,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000002','xray_tcp_00003',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000002","email_label":"xray_tcp_00003","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":"firefox","transport":"tcp","xhttp_profile":"base","spider_x":"/v2/feed"}','{"email_label":"xray_tcp_00003","short_id":"abcd","display_name":"VLESS (TCP) #xray_tcp_00003","link":"vless://00000000-0000-4000-8000-000000000002@vpn.example.com:443?type=tcp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2Fv2%2Ffeed#xray_tcp_00003_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'tcp','base','/v2/feed',NULL,1,NULL,NULL,1,NULL,'a99c9037b7a3');
INSERT INTO "vpn_keys" VALUES(3,100,'user100','hysteria2','active','семья',NULL,'hy2_0000000000000004',NULL,NULL,'{"secret":"33839ac72519740f66c7b501daf3a8ebd80b1a22032f611c","email_label":"hy2_0000000000000004"}','{"email_label":"hy2_0000000000000004"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'tcp','base',NULL,NULL,1,NULL,NULL,1,NULL,'539531b6c71c');
INSERT INTO "vpn_keys" VALUES(4,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000005','xray_http_base_00006',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000005","email_label":"xray_http_base_00006","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"base","spider_x":"/static/app.js"}','{"email_label":"xray_http_base_00006","short_id":"abcd","display_name":"VLESS (HTTP) #xray_http_base_00006","link":"vless://00000000-0000-4000-8000-000000000005@vpn.example.com:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=stream-one&spx=%2Fstatic%2Fapp.js#xray_http_base_00006_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'http','base','/static/app.js',NULL,1,NULL,NULL,1,NULL,'b73738c0e80c');
INSERT INTO "vpn_keys" VALUES(5,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000007','xray_http_multi_00008',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000007","email_label":"xray_http_multi_00008","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"multi","spider_x":"/v2/feed"}','{"email_label":"xray_http_multi_00008","short_id":"abcd","display_name":"VLESS (HTTP) · 🔀 Мультиподключение #xray_http_multi_00008","link":"vless://00000000-0000-4000-8000-000000000007@vpn.example.com:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=packet-up&extra=%7B%22scMaxEachPostBytes%22%3A%22800000-1000000%22%2C%22scMinPostsIntervalMs%22%3A%2230-50%22%2C%22xmux%22%3A%7B%22maxConnections%22%3A2%2C%22cMaxReuseTimes%22%3A%2264-128%22%2C%22hMaxReusableSecs%22%3A%22180-300%22%7D%7D&spx=%2Fv2%2Ffeed#xray_http_multi_00008_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'http','multi','/v2/feed',NULL,1,NULL,NULL,1,NULL,'1c001ade11bb');
INSERT INTO "vpn_keys" VALUES(6,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000009','xray_http_antisib_00010',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000009","email_label":"xray_http_antisib_00010","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"antisib","spider_x":"/blog/"}','{"email_label":"xray_http_antisib_00010","short_id":"abcd","display_name":"VLESS (HTTP) · 🛡 Антисибирский #xray_http_antisib_00010","link":"vless://00000000-0000-4000-8000-000000000009@vpn.example.com:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=stream-one&extra=%7B%22xmux%22%3A%7B%22maxConnections%22%3A1%2C%22cMaxReuseTimes%22%3A%2264-128%22%7D%7D&spx=%2Fblog%2F#xray_http_antisib_00010_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'http','antisib','/blog/',NULL,1,NULL,NULL,1,NULL,'1665d95e9596');
INSERT INTO "vpn_keys" VALUES(8,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000012','xray_tcp_00013',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000012","email_label":"xray_tcp_00013","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":"firefox","transport":"tcp","xhttp_profile":"base","spider_x":"/api"}','{"email_label":"xray_tcp_00013","short_id":"abcd","display_name":"VLESS (TCP) #xray_tcp_00013","link":"vless://00000000-0000-4000-8000-000000000012@vpn.example.com:443?type=tcp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2Fapi#xray_tcp_00013_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'tcp','base','/api',NULL,1,NULL,NULL,2,NULL,'a4abf4191f92');
INSERT INTO "vpn_keys" VALUES(9,100,'user100','hysteria2','active','семья',NULL,'hy2_000000000000000e',NULL,NULL,'{"secret":"a2a686bbef7b8bdacd42879da97131e559e84c06a12d46f8","email_label":"hy2_000000000000000e"}','{"email_label":"hy2_000000000000000e"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'tcp','base',NULL,NULL,1,NULL,NULL,2,NULL,'e36e2d0a4d86');
INSERT INTO "vpn_keys" VALUES(10,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000015','xray_tcp_00016',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000015","email_label":"xray_tcp_00016","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":"firefox","transport":"tcp","xhttp_profile":"base","spider_x":"/static/app.js"}','{"email_label":"xray_tcp_00016","short_id":"abcd","display_name":"VLESS (TCP) · через relay #xray_tcp_00016","link":"vless://00000000-0000-4000-8000-000000000015@relay1.example.net:443?type=tcp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2Fstatic%2Fapp.js#xray_tcp_00016_ru1%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'tcp','base','/static/app.js',NULL,1,NULL,NULL,2,'ru1','77a597e2ce86');
INSERT INTO "vpn_keys" VALUES(11,100,'user100','hysteria2','active','семья',NULL,'hy2_0000000000000011',NULL,NULL,'{"secret":"583682c7bbc34c27581eee5b6dacf372cbee35cfb8b4486b","email_label":"hy2_0000000000000011"}','{"email_label":"hy2_0000000000000011"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'tcp','base',NULL,NULL,1,NULL,NULL,2,'ru1','239689a3594f');
INSERT INTO "vpn_keys" VALUES(12,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000018','xray_tcp_00019',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000018","email_label":"xray_tcp_00019","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":"firefox","transport":"tcp","xhttp_profile":"base","spider_x":"/v2/feed"}','{"email_label":"xray_tcp_00019","short_id":"abcd","display_name":"VLESS (TCP) · через relay #xray_tcp_00019","link":"vless://00000000-0000-4000-8000-000000000018@relay2.example.net:443?type=tcp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2Fv2%2Ffeed#xray_tcp_00019_ru2%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'tcp','base','/v2/feed',NULL,1,NULL,NULL,2,'ru2','a58d23c797c4');
INSERT INTO "vpn_keys" VALUES(13,100,'user100','hysteria2','active','семья',NULL,'hy2_0000000000000014',NULL,NULL,'{"secret":"5fe521774e82482633aa1dfd28470b2b8cf401c546788032","email_label":"hy2_0000000000000014"}','{"email_label":"hy2_0000000000000014"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'tcp','base',NULL,NULL,1,NULL,NULL,2,'ru2','6c71499b1bd5');
INSERT INTO "vpn_keys" VALUES(15,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000022','xray_tcp_00023',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000022","email_label":"xray_tcp_00023","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":"firefox","transport":"tcp","xhttp_profile":"base","spider_x":"/blog/"}','{"email_label":"xray_tcp_00023","short_id":"abcd","display_name":"VLESS (TCP) #xray_tcp_00023","link":"vless://00000000-0000-4000-8000-000000000022@vpn.example.com:443?type=tcp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2Fblog%2F#xray_tcp_00023_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'tcp','base','/blog/',NULL,1,NULL,NULL,3,NULL,'e4ac2ef361ae');
INSERT INTO "vpn_keys" VALUES(16,100,'user100','hysteria2','active','семья',NULL,'hy2_0000000000000018',NULL,NULL,'{"secret":"5e712b34cea129503cb0148e89a479a5d03484f7582c69f9","email_label":"hy2_0000000000000018"}','{"email_label":"hy2_0000000000000018"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'tcp','base',NULL,NULL,1,NULL,NULL,3,NULL,'a1937a42b1f2');
INSERT INTO "vpn_keys" VALUES(17,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000025','xray_http_base_00026',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000025","email_label":"xray_http_base_00026","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"base","spider_x":"/v2/feed"}','{"email_label":"xray_http_base_00026","short_id":"abcd","display_name":"VLESS (HTTP) #xray_http_base_00026","link":"vless://00000000-0000-4000-8000-000000000025@vpn.example.com:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=stream-one&spx=%2Fv2%2Ffeed#xray_http_base_00026_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'http','base','/v2/feed',NULL,1,NULL,NULL,3,NULL,'5e4463b9a4da');
INSERT INTO "vpn_keys" VALUES(18,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000027','xray_http_multi_00028',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000027","email_label":"xray_http_multi_00028","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"multi","spider_x":"/"}','{"email_label":"xray_http_multi_00028","short_id":"abcd","display_name":"VLESS (HTTP) · 🔀 Мультиподключение #xray_http_multi_00028","link":"vless://00000000-0000-4000-8000-000000000027@vpn.example.com:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=packet-up&extra=%7B%22scMaxEachPostBytes%22%3A%22800000-1000000%22%2C%22scMinPostsIntervalMs%22%3A%2230-50%22%2C%22xmux%22%3A%7B%22maxConnections%22%3A2%2C%22cMaxReuseTimes%22%3A%2264-128%22%2C%22hMaxReusableSecs%22%3A%22180-300%22%7D%7D&spx=%2F#xray_http_multi_00028_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'http','multi','/',NULL,1,NULL,NULL,3,NULL,'69980a953c72');
INSERT INTO "vpn_keys" VALUES(19,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000029','xray_http_antisib_00030',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000029","email_label":"xray_http_antisib_00030","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"antisib","spider_x":"/api"}','{"email_label":"xray_http_antisib_00030","short_id":"abcd","display_name":"VLESS (HTTP) · 🛡 Антисибирский #xray_http_antisib_00030","link":"vless://00000000-0000-4000-8000-000000000029@vpn.example.com:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=stream-one&extra=%7B%22xmux%22%3A%7B%22maxConnections%22%3A1%2C%22cMaxReuseTimes%22%3A%2264-128%22%7D%7D&spx=%2Fapi#xray_http_antisib_00030_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'http','antisib','/api',NULL,1,NULL,NULL,3,NULL,'56c7d81bf18d');
INSERT INTO "vpn_keys" VALUES(20,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000031','xray_tcp_00032',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000031","email_label":"xray_tcp_00032","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":"firefox","transport":"tcp","xhttp_profile":"base","spider_x":"/"}','{"email_label":"xray_tcp_00032","short_id":"abcd","display_name":"VLESS (TCP) · через relay #xray_tcp_00032","link":"vless://00000000-0000-4000-8000-000000000031@relay1.example.net:443?type=tcp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2F#xray_tcp_00032_ru1%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'tcp','base','/',NULL,1,NULL,NULL,3,'ru1','dcf95dfb8844');
INSERT INTO "vpn_keys" VALUES(21,100,'user100','hysteria2','active','семья',NULL,'hy2_0000000000000021',NULL,NULL,'{"secret":"5a4411b262f78ec65930a91aa4faee0fa0f75c2ad0ffa181","email_label":"hy2_0000000000000021"}','{"email_label":"hy2_0000000000000021"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'tcp','base',NULL,NULL,1,NULL,NULL,3,'ru1','68a4b9a2c930');
INSERT INTO "vpn_keys" VALUES(22,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000034','xray_http_base_00035',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000034","email_label":"xray_http_base_00035","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"base","spider_x":"/blog/"}','{"email_label":"xray_http_base_00035","short_id":"abcd","display_name":"VLESS (HTTP) · через relay #xray_http_base_00035","link":"vless://00000000-0000-4000-8000-000000000034@relay1.example.net:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=stream-one&spx=%2Fblog%2F#xray_http_base_00035_ru1%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'http','base','/blog/',NULL,1,NULL,NULL,3,'ru1','b4bb4d80bc06');
INSERT INTO "vpn_keys" VALUES(23,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000036','xray_http_multi_00037',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000036","email_label":"xray_http_multi_00037","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"multi","spider_x":"/static/app.js"}','{"email_label":"xray_http_multi_00037","short_id":"abcd","display_name":"VLESS (HTTP) · 🔀 Мультиподключение · через relay #xray_http_multi_00037","link":"vless://00000000-0000-4000-8000-000000000036@relay1.example.net:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=packet-up&extra=%7B%22scMaxEachPostBytes%22%3A%22800000-1000000%22%2C%22scMinPostsIntervalMs%22%3A%2230-50%22%2C%22xmux%22%3A%7B%22maxConnections%22%3A2%2C%22cMaxReuseTimes%22%3A%2264-128%22%2C%22hMaxReusableSecs%22%3A%22180-300%22%7D%7D&spx=%2Fstatic%2Fapp.js#xray_http_multi_00037_ru1%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'http','multi','/static/app.js',NULL,1,NULL,NULL,3,'ru1','0b0e79d5d676');
INSERT INTO "vpn_keys" VALUES(24,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000038','xray_http_antisib_00039',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000038","email_label":"xray_http_antisib_00039","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"antisib","spider_x":"/api"}','{"email_label":"xray_http_antisib_00039","short_id":"abcd","display_name":"VLESS (HTTP) · 🛡 Антисибирский · через relay #xray_http_antisib_00039","link":"vless://00000000-0000-4000-8000-000000000038@relay1.example.net:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=stream-one&extra=%7B%22xmux%22%3A%7B%22maxConnections%22%3A1%2C%22cMaxReuseTimes%22%3A%2264-128%22%7D%7D&spx=%2Fapi#xray_http_antisib_00039_ru1%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'http','antisib','/api',NULL,1,NULL,NULL,3,'ru1','3c0b81689f03');
INSERT INTO "vpn_keys" VALUES(25,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000040','xray_tcp_00041',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000040","email_label":"xray_tcp_00041","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":"firefox","transport":"tcp","xhttp_profile":"base","spider_x":"/v2/feed"}','{"email_label":"xray_tcp_00041","short_id":"abcd","display_name":"VLESS (TCP) · через relay #xray_tcp_00041","link":"vless://00000000-0000-4000-8000-000000000040@relay2.example.net:443?type=tcp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2Fv2%2Ffeed#xray_tcp_00041_ru2%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'tcp','base','/v2/feed',NULL,1,NULL,NULL,3,'ru2','71d0321c431f');
INSERT INTO "vpn_keys" VALUES(26,100,'user100','hysteria2','active','семья',NULL,'hy2_000000000000002a',NULL,NULL,'{"secret":"5a7c6b905c91dde57037845ec11a2b3e80bca4a5bfba422b","email_label":"hy2_000000000000002a"}','{"email_label":"hy2_000000000000002a"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'tcp','base',NULL,NULL,1,NULL,NULL,3,'ru2','520d2a3490e6');
INSERT INTO "vpn_keys" VALUES(27,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000043','xray_http_base_00044',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000043","email_label":"xray_http_base_00044","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"base","spider_x":"/blog/"}','{"email_label":"xray_http_base_00044","short_id":"abcd","display_name":"VLESS (HTTP) · через relay #xray_http_base_00044","link":"vless://00000000-0000-4000-8000-000000000043@relay2.example.net:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=stream-one&spx=%2Fblog%2F#xray_http_base_00044_ru2%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'http','base','/blog/',NULL,1,NULL,NULL,3,'ru2','8fe5adf47c74');
INSERT INTO "vpn_keys" VALUES(28,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000045','xray_http_multi_00046',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000045","email_label":"xray_http_multi_00046","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"multi","spider_x":"/static/app.js"}','{"email_label":"xray_http_multi_00046","short_id":"abcd","display_name":"VLESS (HTTP) · 🔀 Мультиподключение · через relay #xray_http_multi_00046","link":"vless://00000000-0000-4000-8000-000000000045@relay2.example.net:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=packet-up&extra=%7B%22scMaxEachPostBytes%22%3A%22800000-1000000%22%2C%22scMinPostsIntervalMs%22%3A%2230-50%22%2C%22xmux%22%3A%7B%22maxConnections%22%3A2%2C%22cMaxReuseTimes%22%3A%2264-128%22%2C%22hMaxReusableSecs%22%3A%22180-300%22%7D%7D&spx=%2Fstatic%2Fapp.js#xray_http_multi_00046_ru2%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'http','multi','/static/app.js',NULL,1,NULL,NULL,3,'ru2','47fb3e96889f');
INSERT INTO "vpn_keys" VALUES(29,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000047','xray_http_antisib_00048',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000047","email_label":"xray_http_antisib_00048","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"antisib","spider_x":"/"}','{"email_label":"xray_http_antisib_00048","short_id":"abcd","display_name":"VLESS (HTTP) · 🛡 Антисибирский · через relay #xray_http_antisib_00048","link":"vless://00000000-0000-4000-8000-000000000047@relay2.example.net:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=stream-one&extra=%7B%22xmux%22%3A%7B%22maxConnections%22%3A1%2C%22cMaxReuseTimes%22%3A%2264-128%22%7D%7D&spx=%2F#xray_http_antisib_00048_ru2%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'http','antisib','/',NULL,1,NULL,NULL,3,'ru2','8ca9898580fb');
INSERT INTO "vpn_keys" VALUES(31,100,'user100','hysteria2','active','семья',NULL,'hy2_0000000000000032',NULL,NULL,'{"secret":"d394f15c0eaa250cdecfa92da2204612de929247ec6826b9","email_label":"hy2_0000000000000032"}','{"email_label":"hy2_0000000000000032"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'tcp','base',NULL,NULL,1,NULL,NULL,4,'ru1','9350646ebbaa');
INSERT INTO "vpn_keys" VALUES(32,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000051','xray_tcp_00052',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000051","email_label":"xray_tcp_00052","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":"firefox","transport":"tcp","xhttp_profile":"base","spider_x":"/api"}','{"email_label":"xray_tcp_00052","short_id":"abcd","display_name":"VLESS (TCP) · через relay #xray_tcp_00052","link":"vless://00000000-0000-4000-8000-000000000051@relay1.example.net:443?type=tcp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2Fapi#xray_tcp_00052_ru1%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'tcp','base','/api',NULL,1,NULL,NULL,4,'ru1','6ed014fe174c');
INSERT INTO "vpn_keys" VALUES(33,100,'user100','hysteria2','active','семья',NULL,'hy2_0000000000000035',NULL,NULL,'{"secret":"0b76c509110cca8249bcd90100a3e815d57936500947985f","email_label":"hy2_0000000000000035"}','{"email_label":"hy2_0000000000000035"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'tcp','base',NULL,NULL,1,NULL,NULL,4,'ru2','97d4ea55c67e');
INSERT INTO "vpn_keys" VALUES(34,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000054','xray_tcp_00055',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000054","email_label":"xray_tcp_00055","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":"firefox","transport":"tcp","xhttp_profile":"base","spider_x":"/api"}','{"email_label":"xray_tcp_00055","short_id":"abcd","display_name":"VLESS (TCP) · через relay #xray_tcp_00055","link":"vless://00000000-0000-4000-8000-000000000054@relay2.example.net:443?type=tcp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2Fapi#xray_tcp_00055_ru2%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'tcp','base','/api',NULL,1,NULL,NULL,4,'ru2','0fd7ca3a0541');
INSERT INTO "vpn_keys" VALUES(35,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000056','xray_tcp_00057',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000056","email_label":"xray_tcp_00057","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":"firefox","transport":"tcp","xhttp_profile":"base","spider_x":"/api"}','{"email_label":"xray_tcp_00057","short_id":"abcd","display_name":"VLESS (TCP) #xray_tcp_00057","link":"vless://00000000-0000-4000-8000-000000000056@vpn.example.com:443?type=tcp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2Fapi#xray_tcp_00057_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'tcp','base','/api',NULL,1,NULL,NULL,4,NULL,'cd31431f3834');
INSERT INTO "vpn_keys" VALUES(36,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000058','xray_http_multi_00059',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000058","email_label":"xray_http_multi_00059","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"multi","spider_x":"/"}','{"email_label":"xray_http_multi_00059","short_id":"abcd","display_name":"VLESS (HTTP) · 🔀 Мультиподключение · через relay #xray_http_multi_00059","link":"vless://00000000-0000-4000-8000-000000000058@relay2.example.net:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=packet-up&extra=%7B%22scMaxEachPostBytes%22%3A%22800000-1000000%22%2C%22scMinPostsIntervalMs%22%3A%2230-50%22%2C%22xmux%22%3A%7B%22maxConnections%22%3A2%2C%22cMaxReuseTimes%22%3A%2264-128%22%2C%22hMaxReusableSecs%22%3A%22180-300%22%7D%7D&spx=%2F#xray_http_multi_00059_ru2%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'http','multi','/',NULL,1,NULL,NULL,4,'ru2','366cabbcd030');
INSERT INTO "vpn_keys" VALUES(37,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000060','xray_http_antisib_00061',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000060","email_label":"xray_http_antisib_00061","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"antisib","spider_x":"/api"}','{"email_label":"xray_http_antisib_00061","short_id":"abcd","display_name":"VLESS (HTTP) · 🛡 Антисибирский #xray_http_antisib_00061","link":"vless://00000000-0000-4000-8000-000000000060@vpn.example.com:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=stream-one&extra=%7B%22xmux%22%3A%7B%22maxConnections%22%3A1%2C%22cMaxReuseTimes%22%3A%2264-128%22%7D%7D&spx=%2Fapi#xray_http_antisib_00061_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'http','antisib','/api',NULL,1,NULL,NULL,4,NULL,'661e553fb792');
INSERT INTO "vpn_keys" VALUES(38,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000062','xray_http_base_00063',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000062","email_label":"xray_http_base_00063","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"base","spider_x":"/static/app.js"}','{"email_label":"xray_http_base_00063","short_id":"abcd","display_name":"VLESS (HTTP) #xray_http_base_00063","link":"vless://00000000-0000-4000-8000-000000000062@vpn.example.com:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=stream-one&spx=%2Fstatic%2Fapp.js#xray_http_base_00063_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'http','base','/static/app.js',NULL,1,NULL,NULL,4,NULL,'16d1ba1934de');
INSERT INTO "vpn_keys" VALUES(40,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000065','xray_tcp_00066',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000065","email_label":"xray_tcp_00066","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":"firefox","transport":"tcp","xhttp_profile":"base","spider_x":"/"}','{"email_label":"xray_tcp_00066","short_id":"abcd","display_name":"VLESS (TCP) #xray_tcp_00066","link":"vless://00000000-0000-4000-8000-000000000065@vpn.example.com:443?type=tcp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2F#xray_tcp_00066_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'tcp','base','/',NULL,1,NULL,NULL,5,NULL,'c884dc417a83');
INSERT INTO "vpn_keys" VALUES(41,100,'user100','hysteria2','active','семья',NULL,'hy2_0000000000000043',NULL,NULL,'{"secret":"24a268ffff73686d7e101ceb2baf6976edef06d78b74cb65","email_label":"hy2_0000000000000043"}','{"email_label":"hy2_0000000000000043"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'tcp','base',NULL,NULL,1,NULL,NULL,5,NULL,'4bf33c9c8461');
INSERT INTO "vpn_keys" VALUES(42,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000068','xray_tcp_00069',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000068","email_label":"xray_tcp_00069","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":"firefox","transport":"tcp","xhttp_profile":"base","spider_x":"/static/app.js"}','{"email_label":"xray_tcp_00069","short_id":"abcd","display_name":"VLESS (TCP) · через relay #xray_tcp_00069","link":"vless://00000000-0000-4000-8000-000000000068@relay1.example.net:443?type=tcp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2Fstatic%2Fapp.js#xray_tcp_00069_ru1%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'tcp','base','/static/app.js',NULL,1,NULL,NULL,5,'ru1','3bb78076919f');
INSERT INTO "vpn_keys" VALUES(43,100,'user100','hysteria2','active','семья',NULL,'hy2_0000000000000046',NULL,NULL,'{"secret":"ec5953f23d08b7e9826d5bff3d4c6286ed15f6cb676cada2","email_label":"hy2_0000000000000046"}','{"email_label":"hy2_0000000000000046"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'tcp','base',NULL,NULL,1,NULL,NULL,5,'ru1','62366899c91e');
INSERT INTO "vpn_keys" VALUES(44,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000071','xray_tcp_00072',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000071","email_label":"xray_tcp_00072","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":"firefox","transport":"tcp","xhttp_profile":"base","spider_x":"/"}','{"email_label":"xray_tcp_00072","short_id":"abcd","display_name":"VLESS (TCP) · через relay #xray_tcp_00072","link":"vless://00000000-0000-4000-8000-000000000071@relay2.example.net:443?type=tcp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2F#xray_tcp_00072_ru2%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'tcp','base','/',NULL,1,NULL,NULL,5,'ru2','e0c8a0828271');
INSERT INTO "vpn_keys" VALUES(45,100,'user100','hysteria2','active','семья',NULL,'hy2_0000000000000049',NULL,NULL,'{"secret":"e871c55c2f89ff97c8568cbe5ba10a5e5598a7472935b0b3","email_label":"hy2_0000000000000049"}','{"email_label":"hy2_0000000000000049"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'tcp','base',NULL,NULL,1,NULL,NULL,5,'ru2','8a26fa2d0ad3');
INSERT INTO "vpn_keys" VALUES(47,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000075','xray_tcp_00076',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000075","email_label":"xray_tcp_00076","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":"firefox","transport":"tcp","xhttp_profile":"base","spider_x":"/static/app.js"}','{"email_label":"xray_tcp_00076","short_id":"abcd","display_name":"VLESS (TCP) #xray_tcp_00076","link":"vless://00000000-0000-4000-8000-000000000075@vpn.example.com:443?type=tcp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2Fstatic%2Fapp.js#xray_tcp_00076_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'tcp','base','/static/app.js',NULL,1,NULL,NULL,6,NULL,'e81f0ddbb833');
INSERT INTO "vpn_keys" VALUES(48,100,'user100','hysteria2','active','семья',NULL,'hy2_000000000000004d',NULL,NULL,'{"secret":"38b0c40d6237eb5ac01e16eecc71178aaa419a9e32f1583c","email_label":"hy2_000000000000004d"}','{"email_label":"hy2_000000000000004d"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'tcp','base',NULL,NULL,1,NULL,NULL,6,NULL,'3095fa9e4d97');
INSERT INTO "vpn_keys" VALUES(49,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000078','xray_http_base_00079',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000078","email_label":"xray_http_base_00079","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"base","spider_x":"/api"}','{"email_label":"xray_http_base_00079","short_id":"abcd","display_name":"VLESS (HTTP) #xray_http_base_00079","link":"vless://00000000-0000-4000-8000-000000000078@vpn.example.com:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=stream-one&spx=%2Fapi#xray_http_base_00079_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'http','base','/api',NULL,1,NULL,NULL,6,NULL,'7948e36e5c4b');
INSERT INTO "vpn_keys" VALUES(50,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000080','xray_http_multi_00081',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000080","email_label":"xray_http_multi_00081","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"multi","spider_x":"/static/app.js"}','{"email_label":"xray_http_multi_00081","short_id":"abcd","display_name":"VLESS (HTTP) · 🔀 Мультиподключение #xray_http_multi_00081","link":"vless://00000000-0000-4000-8000-000000000080@vpn.example.com:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=packet-up&extra=%7B%22scMaxEachPostBytes%22%3A%22800000-1000000%22%2C%22scMinPostsIntervalMs%22%3A%2230-50%22%2C%22xmux%22%3A%7B%22maxConnections%22%3A2%2C%22cMaxReuseTimes%22%3A%2264-128%22%2C%22hMaxReusableSecs%22%3A%22180-300%22%7D%7D&spx=%2Fstatic%2Fapp.js#xray_http_multi_00081_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'http','multi','/static/app.js',NULL,1,NULL,NULL,6,NULL,'83f0758ac48b');
INSERT INTO "vpn_keys" VALUES(51,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000082','xray_http_antisib_00083',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000082","email_label":"xray_http_antisib_00083","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"antisib","spider_x":"/v2/feed"}','{"email_label":"xray_http_antisib_00083","short_id":"abcd","display_name":"VLESS (HTTP) · 🛡 Антисибирский #xray_http_antisib_00083","link":"vless://00000000-0000-4000-8000-000000000082@vpn.example.com:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=stream-one&extra=%7B%22xmux%22%3A%7B%22maxConnections%22%3A1%2C%22cMaxReuseTimes%22%3A%2264-128%22%7D%7D&spx=%2Fv2%2Ffeed#xray_http_antisib_00083_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'http','antisib','/v2/feed',NULL,1,NULL,NULL,6,NULL,'e6cbad3e2cd0');
INSERT INTO "vpn_keys" VALUES(52,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000084','xray_tcp_00085',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000084","email_label":"xray_tcp_00085","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":"firefox","transport":"tcp","xhttp_profile":"base","spider_x":"/blog/"}','{"email_label":"xray_tcp_00085","short_id":"abcd","display_name":"VLESS (TCP) · через relay #xray_tcp_00085","link":"vless://00000000-0000-4000-8000-000000000084@relay1.example.net:443?type=tcp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2Fblog%2F#xray_tcp_00085_ru1%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'tcp','base','/blog/',NULL,1,NULL,NULL,6,'ru1','974aeee8e948');
INSERT INTO "vpn_keys" VALUES(53,100,'user100','hysteria2','active','семья',NULL,'hy2_0000000000000056',NULL,NULL,'{"secret":"d7ec4e81dfe3eadf62230dca4bafacf9c1bc64f2244c97fa","email_label":"hy2_0000000000000056"}','{"email_label":"hy2_0000000000000056"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'tcp','base',NULL,NULL,1,NULL,NULL,6,'ru1','2f39b15df134');
INSERT INTO "vpn_keys" VALUES(54,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000087','xray_http_base_00088',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000087","email_label":"xray_http_base_00088","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"base","spider_x":"/api"}','{"email_label":"xray_http_base_00088","short_id":"abcd","display_name":"VLESS (HTTP) · через relay #xray_http_base_00088","link":"vless://00000000-0000-4000-8000-000000000087@relay1.example.net:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=stream-one&spx=%2Fapi#xray_http_base_00088_ru1%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'http','base','/api',NULL,1,NULL,NULL,6,'ru1','b40536308290');
INSERT INTO "vpn_keys" VALUES(55,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000089','xray_http_multi_00090',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000089","email_label":"xray_http_multi_00090","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"multi","spider_x":"/blog/"}','{"email_label":"xray_http_multi_00090","short_id":"abcd","display_name":"VLESS (HTTP) · 🔀 Мультиподключение · через relay #xray_http_multi_00090","link":"vless://00000000-0000-4000-8000-000000000089@relay1.example.net:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=packet-up&extra=%7B%22scMaxEachPostBytes%22%3A%22800000-1000000%22%2C%22scMinPostsIntervalMs%22%3A%2230-50%22%2C%22xmux%22%3A%7B%22maxConnections%22%3A2%2C%22cMaxReuseTimes%22%3A%2264-128%22%2C%22hMaxReusableSecs%22%3A%22180-300%22%7D%7D&spx=%2Fblog%2F#xray_http_multi_00090_ru1%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'http','multi','/blog/',NULL,1,NULL,NULL,6,'ru1','a5a7d08265eb');
INSERT INTO "vpn_keys" VALUES(56,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000091','xray_http_antisib_00092',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000091","email_label":"xray_http_antisib_00092","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"antisib","spider_x":"/static/app.js"}','{"email_label":"xray_http_antisib_00092","short_id":"abcd","display_name":"VLESS (HTTP) · 🛡 Антисибирский · через relay #xray_http_antisib_00092","link":"vless://00000000-0000-4000-8000-000000000091@relay1.example.net:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=stream-one&extra=%7B%22xmux%22%3A%7B%22maxConnections%22%3A1%2C%22cMaxReuseTimes%22%3A%2264-128%22%7D%7D&spx=%2Fstatic%2Fapp.js#xray_http_antisib_00092_ru1%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'http','antisib','/static/app.js',NULL,1,NULL,NULL,6,'ru1','1791e11fffab');
INSERT INTO "vpn_keys" VALUES(57,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000093','xray_tcp_00094',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000093","email_label":"xray_tcp_00094","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":"firefox","transport":"tcp","xhttp_profile":"base","spider_x":"/static/app.js"}','{"email_label":"xray_tcp_00094","short_id":"abcd","display_name":"VLESS (TCP) · через relay #xray_tcp_00094","link":"vless://00000000-0000-4000-8000-000000000093@relay2.example.net:443?type=tcp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2Fstatic%2Fapp.js#xray_tcp_00094_ru2%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'tcp','base','/static/app.js',NULL,1,NULL,NULL,6,'ru2','66d298118946');
INSERT INTO "vpn_keys" VALUES(58,100,'user100','hysteria2','active','семья',NULL,'hy2_000000000000005f',NULL,NULL,'{"secret":"2cdac2e897e3ac46cba44003fede3fe0e2f454e6f167f3dd","email_label":"hy2_000000000000005f"}','{"email_label":"hy2_000000000000005f"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'tcp','base',NULL,NULL,1,NULL,NULL,6,'ru2','8c649cad3d7c');
INSERT INTO "vpn_keys" VALUES(59,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000096','xray_http_base_00097',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000096","email_label":"xray_http_base_00097","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"base","spider_x":"/static/app.js"}','{"email_label":"xray_http_base_00097","short_id":"abcd","display_name":"VLESS (HTTP) · через relay #xray_http_base_00097","link":"vless://00000000-0000-4000-8000-000000000096@relay2.example.net:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=stream-one&spx=%2Fstatic%2Fapp.js#xray_http_base_00097_ru2%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'http','base','/static/app.js',NULL,1,NULL,NULL,6,'ru2','c178b6463fcf');
INSERT INTO "vpn_keys" VALUES(60,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000098','xray_http_multi_00099',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000098","email_label":"xray_http_multi_00099","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"multi","spider_x":"/"}','{"email_label":"xray_http_multi_00099","short_id":"abcd","display_name":"VLESS (HTTP) · 🔀 Мультиподключение · через relay #xray_http_multi_00099","link":"vless://00000000-0000-4000-8000-000000000098@relay2.example.net:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=packet-up&extra=%7B%22scMaxEachPostBytes%22%3A%22800000-1000000%22%2C%22scMinPostsIntervalMs%22%3A%2230-50%22%2C%22xmux%22%3A%7B%22maxConnections%22%3A2%2C%22cMaxReuseTimes%22%3A%2264-128%22%2C%22hMaxReusableSecs%22%3A%22180-300%22%7D%7D&spx=%2F#xray_http_multi_00099_ru2%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'http','multi','/',NULL,1,NULL,NULL,6,'ru2','b94c9ef688e4');
INSERT INTO "vpn_keys" VALUES(61,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000100','xray_http_antisib_00101',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000100","email_label":"xray_http_antisib_00101","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"antisib","spider_x":"/v2/feed"}','{"email_label":"xray_http_antisib_00101","short_id":"abcd","display_name":"VLESS (HTTP) · 🛡 Антисибирский · через relay #xray_http_antisib_00101","link":"vless://00000000-0000-4000-8000-000000000100@relay2.example.net:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=stream-one&extra=%7B%22xmux%22%3A%7B%22maxConnections%22%3A1%2C%22cMaxReuseTimes%22%3A%2264-128%22%7D%7D&spx=%2Fv2%2Ffeed#xray_http_antisib_00101_ru2%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'http','antisib','/v2/feed',NULL,1,NULL,NULL,6,'ru2','4e7e176f9c9c');
INSERT INTO "vpn_keys" VALUES(63,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000103','xray_tcp_00104',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000103","email_label":"xray_tcp_00104","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":"firefox","transport":"tcp","xhttp_profile":"base","spider_x":"/api"}','{"email_label":"xray_tcp_00104","short_id":"abcd","display_name":"VLESS (TCP) #xray_tcp_00104","link":"vless://00000000-0000-4000-8000-000000000103@vpn.example.com:443?type=tcp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2Fapi#xray_tcp_00104_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'tcp','base','/api',NULL,1,NULL,NULL,7,NULL,'c77ef259300a');
INSERT INTO "vpn_keys" VALUES(64,100,'user100','hysteria2','active','семья',NULL,'hy2_0000000000000069',NULL,NULL,'{"secret":"eb2fa90f75f8ce673938df7af64c0b5816c0d7d3572630aa","email_label":"hy2_0000000000000069"}','{"email_label":"hy2_0000000000000069"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'tcp','base',NULL,NULL,1,NULL,NULL,7,NULL,'461818657778');
INSERT INTO "vpn_keys" VALUES(65,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000106','xray_tcp_00107',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000106","email_label":"xray_tcp_00107","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":"firefox","transport":"tcp","xhttp_profile":"base","spider_x":"/static/app.js"}','{"email_label":"xray_tcp_00107","short_id":"abcd","display_name":"VLESS (TCP) · через relay #xray_tcp_00107","link":"vless://00000000-0000-4000-8000-000000000106@relay1.example.net:443?type=tcp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2Fstatic%2Fapp.js#xray_tcp_00107_ru1%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'tcp','base','/static/app.js',NULL,1,NULL,NULL,7,'ru1','59ab26410d4c');
INSERT INTO "vpn_keys" VALUES(66,100,'user100','hysteria2','active','семья',NULL,'hy2_000000000000006c',NULL,NULL,'{"secret":"68b4d962b891ad6f94419b6e89fc2644df949b165a11db6f","email_label":"hy2_000000000000006c"}','{"email_label":"hy2_000000000000006c"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'tcp','base',NULL,NULL,1,NULL,NULL,7,'ru1','9552fa8aade6');
INSERT INTO "vpn_keys" VALUES(67,100,'user100','xray','active','семья','00000000-0000-4000-8000-000000000109','xray_tcp_00110',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000109","email_label":"xray_tcp_00110","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":"firefox","transport":"tcp","xhttp_profile":"base","spider_x":"/"}','{"email_label":"xray_tcp_00110","short_id":"abcd","display_name":"VLESS (TCP) · через relay #xray_tcp_00110","link":"vless://00000000-0000-4000-8000-000000000109@relay2.example.net:443?type=tcp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2F#xray_tcp_00110_ru2%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'tcp','base','/',NULL,1,NULL,NULL,7,'ru2','d3d875ead0c2');
INSERT INTO "vpn_keys" VALUES(68,100,'user100','hysteria2','active','семья',NULL,'hy2_000000000000006f',NULL,NULL,'{"secret":"97668f4054c329bc30de7e411779a70caf35ebab222e3feb","email_label":"hy2_000000000000006f"}','{"email_label":"hy2_000000000000006f"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,'2030-01-01T00:00:00+00:00',NULL,'tcp','base',NULL,NULL,1,NULL,NULL,7,'ru2','fdd012515d25');
INSERT INTO "vpn_keys" VALUES(69,100,'user100','xray','active',NULL,'00000000-0000-4000-8000-000000000112','xray_tcp_00113',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000112","email_label":"xray_tcp_00113","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":null,"transport":"tcp","xhttp_profile":"base","spider_x":"/"}','{"email_label":"xray_tcp_00113","short_id":"abcd","display_name":"VLESS (TCP) #xray_tcp_00113","link":"vless://00000000-0000-4000-8000-000000000112@vpn.example.com:443?type=tcp&security=reality&encryption=none&pbk=public&fp=chrome&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2F#xray_tcp_00113_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'tcp','base','/',NULL,1,NULL,NULL,NULL,NULL,'76a402e75219');
INSERT INTO "vpn_keys" VALUES(70,100,'user100','xray','active',NULL,'00000000-0000-4000-8000-000000000114','xray_tcp_00115',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000114","email_label":"xray_tcp_00115","short_id":"abcd","short_id_managed":false,"flow":"xtls-rprx-vision","fingerprint":"edge","transport":"tcp","xhttp_profile":"base","spider_x":"/static/app.js"}','{"email_label":"xray_tcp_00115","short_id":"abcd","display_name":"VLESS (TCP) · через relay #xray_tcp_00115","link":"vless://00000000-0000-4000-8000-000000000114@relay1.example.net:443?type=tcp&security=reality&encryption=none&pbk=public&fp=edge&sni=example.com&sid=abcd&flow=xtls-rprx-vision&spx=%2Fstatic%2Fapp.js#xray_tcp_00115_ru1%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'tcp','base','/static/app.js',NULL,1,NULL,NULL,NULL,'ru1','daa1ef1205e1');
INSERT INTO "vpn_keys" VALUES(71,100,'user100','xray','active',NULL,'00000000-0000-4000-8000-000000000116','xray_http_base_00117',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000116","email_label":"xray_http_base_00117","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"base","spider_x":"/"}','{"email_label":"xray_http_base_00117","short_id":"abcd","display_name":"VLESS (HTTP) #xray_http_base_00117","link":"vless://00000000-0000-4000-8000-000000000116@vpn.example.com:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=stream-one&spx=%2F#xray_http_base_00117_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'http','base','/',NULL,1,NULL,NULL,NULL,NULL,'c86b5e244773');
INSERT INTO "vpn_keys" VALUES(72,100,'user100','xray','active',NULL,'00000000-0000-4000-8000-000000000118','xray_http_multi_00119',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000118","email_label":"xray_http_multi_00119","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"multi","spider_x":"/api"}','{"email_label":"xray_http_multi_00119","short_id":"abcd","display_name":"VLESS (HTTP) · 🔀 Мультиподключение #xray_http_multi_00119","link":"vless://00000000-0000-4000-8000-000000000118@vpn.example.com:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=packet-up&extra=%7B%22scMaxEachPostBytes%22%3A%22800000-1000000%22%2C%22scMinPostsIntervalMs%22%3A%2230-50%22%2C%22xmux%22%3A%7B%22maxConnections%22%3A2%2C%22cMaxReuseTimes%22%3A%2264-128%22%2C%22hMaxReusableSecs%22%3A%22180-300%22%7D%7D&spx=%2Fapi#xray_http_multi_00119_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'http','multi','/api',NULL,1,NULL,NULL,NULL,NULL,'41168d7a9ca4');
INSERT INTO "vpn_keys" VALUES(73,100,'user100','xray','active',NULL,'00000000-0000-4000-8000-000000000120','xray_http_antisib_00121',NULL,NULL,'{"uuid":"00000000-0000-4000-8000-000000000120","email_label":"xray_http_antisib_00121","short_id":"abcd","short_id_managed":false,"flow":"","fingerprint":"firefox","transport":"http","xhttp_profile":"antisib","spider_x":"/api"}','{"email_label":"xray_http_antisib_00121","short_id":"abcd","display_name":"VLESS (HTTP) · 🛡 Антисибирский #xray_http_antisib_00121","link":"vless://00000000-0000-4000-8000-000000000120@vpn.example.com:443?type=xhttp&security=reality&encryption=none&pbk=public&fp=firefox&sni=example.com&sid=abcd&path=%2Fv1%2Fmessages%2Fstream&mode=stream-one&extra=%7B%22xmux%22%3A%7B%22maxConnections%22%3A1%2C%22cMaxReuseTimes%22%3A%2264-128%22%7D%7D&spx=%2Fapi#xray_http_antisib_00121_%F0%9F%87%AB%F0%9F%87%AE"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'http','antisib','/api',NULL,1,NULL,NULL,NULL,NULL,'85050594875e');
INSERT INTO "vpn_keys" VALUES(74,100,'user100','hysteria2','active',NULL,NULL,'hy2_000000000000007a',NULL,NULL,'{"secret":"d6f4339a340c05605e44ac3d2aee5b568b9b9dca5bf80a7e","email_label":"hy2_000000000000007a"}','{"email_label":"hy2_000000000000007a"}','2026-12-29T14:43:58+00:00','2026-12-29T14:43:58+00:00',NULL,NULL,NULL,'tcp','base',NULL,NULL,1,NULL,NULL,NULL,NULL,'4f6db3628318');
CREATE TABLE warp_settings (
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
INSERT INTO "warp_settings" VALUES(1,0,'/etc/amnezia/out-warp.conf','out-warp',0,0,0,0,0,0,0,0,0,0);
CREATE TABLE warp_split_baseline (
  scope       TEXT PRIMARY KEY,   -- source slug, or 'list' for the merged result
  addresses   INTEGER NOT NULL DEFAULT 0,
  prefixes    INTEGER NOT NULL DEFAULT 0,
  list_hash   TEXT,               -- set for scope='list' only
  applied_ts  INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE warp_split_exclusions (
  prefix     TEXT PRIMARY KEY,
  created_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE warp_split_pending (
  id          INTEGER PRIMARY KEY CHECK (id = 1),
  ts          INTEGER NOT NULL DEFAULT 0,
  list_hash   TEXT    NOT NULL,
  list_text   TEXT    NOT NULL,
  reason      TEXT    NOT NULL DEFAULT '',
  deltas_json TEXT    NOT NULL DEFAULT '{}'
);
CREATE TABLE warp_split_prefixes (
  origin   TEXT    NOT NULL,
  prefix   TEXT    NOT NULL,
  added_at INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (origin, prefix)
);
CREATE TABLE warp_split_runs (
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
CREATE TABLE warp_split_sources (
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
INSERT INTO "warp_split_sources" VALUES(1,'telegram-cidr','Telegram','https://core.telegram.org/resources/cidr.txt','cidr_text','add',NULL,1,1,21600,0,0,NULL,NULL,NULL,0,NULL,0);
INSERT INTO "warp_split_sources" VALUES(2,'google-goog','Google (all announced ranges)','https://www.gstatic.com/ipranges/goog.json','google_json','add',NULL,0,1,21600,0,0,NULL,NULL,NULL,0,NULL,0);
INSERT INTO "warp_split_sources" VALUES(3,'google-cloud','Google Cloud (GCP customer ranges)','https://www.gstatic.com/ipranges/cloud.json','google_json','subtract','google-goog',0,0,21600,0,0,NULL,NULL,NULL,0,NULL,0);
CREATE TABLE wizard_runs (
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
CREATE INDEX idx_vpn_keys_owner_type_status ON vpn_keys(owner_user_id, key_type, status);
CREATE INDEX idx_vpn_key_traffic_stats_success ON vpn_key_traffic_stats(last_success_at);
CREATE UNIQUE INDEX idx_access_requests_one_pending
                ON access_requests(telegram_user_id)
                WHERE status = 'pending'
                ;
CREATE INDEX idx_access_requests_pending_created
                ON access_requests(status, requested_at)
                ;
CREATE INDEX idx_vpn_keys_status_type
                ON vpn_keys(status, key_type)
                ;
CREATE UNIQUE INDEX idx_vpn_keys_client_ip_reserved
                ON vpn_keys(client_ip)
                WHERE client_ip IS NOT NULL
                  AND key_type = 'awg'
                  AND status IN ('pending_apply','active','apply_failed','pending_revoke','pending_delete','delete_failed')
                ;
CREATE INDEX idx_announcement_batches_status ON announcement_batches(status, updated_at);
CREATE INDEX idx_announcement_deliveries_status ON announcement_deliveries(announcement_id, status, user_id);
CREATE INDEX idx_proxy_accesses_owner ON proxy_accesses(owner_user_id);
CREATE INDEX idx_proxy_accesses_owner_type_status ON proxy_accesses(owner_user_id, access_type, status);
CREATE INDEX idx_proxy_accesses_status_type ON proxy_accesses(status, access_type);
CREATE INDEX idx_proxy_accesses_login ON proxy_accesses(json_extract(payload_json, '$.login')) WHERE access_type = 'socks5';
CREATE INDEX idx_proxy_accesses_mtproto_fingerprint ON proxy_accesses(secret_fingerprint) WHERE access_type = 'mtproto' AND secret_fingerprint IS NOT NULL;
CREATE UNIQUE INDEX idx_proxy_accesses_one_live_per_user_type
            ON proxy_accesses(owner_user_id, access_type)
            WHERE status IN ('pending_apply','active','pending_revoke')
            ;
CREATE INDEX idx_users_active_role ON users(role) WHERE blocked_at IS NULL;
CREATE INDEX idx_vpn_keys_short_id ON vpn_keys(json_extract(payload_json, '$.short_id')) WHERE key_type = 'xray' AND json_valid(payload_json) AND json_extract(payload_json, '$.short_id') IS NOT NULL;
CREATE INDEX idx_vpn_keys_expires_at ON vpn_keys(expires_at) WHERE expires_at IS NOT NULL AND status = 'active';
CREATE INDEX idx_trial_requests_user ON trial_key_requests(telegram_user_id, status);
CREATE UNIQUE INDEX idx_trial_requests_one_pending
            ON trial_key_requests(telegram_user_id)
            WHERE status = 'pending'
            ;
CREATE INDEX idx_deleted_key_traffic_archive_type ON deleted_key_traffic_archive(key_type, downloaded_bytes, uploaded_bytes);
CREATE INDEX idx_deleted_key_traffic_archive_owner ON deleted_key_traffic_archive(owner_user_id, downloaded_bytes, uploaded_bytes);
CREATE INDEX idx_key_bundles_user_id ON key_bundles(user_id);
CREATE INDEX idx_key_bundles_status ON key_bundles(status);
CREATE INDEX idx_vpn_keys_bundle_id ON vpn_keys(bundle_id) WHERE bundle_id IS NOT NULL;
CREATE UNIQUE INDEX idx_key_bundles_display_no ON key_bundles(display_no);
CREATE INDEX idx_users_role ON users(role);
CREATE INDEX idx_access_requests_user_status ON access_requests(telegram_user_id, status);
CREATE INDEX idx_vpn_keys_owner ON vpn_keys(owner_user_id);
CREATE INDEX idx_vpn_keys_type_status ON vpn_keys(key_type, status);
CREATE UNIQUE INDEX idx_vpn_keys_uuid ON vpn_keys(uuid) WHERE uuid IS NOT NULL;
CREATE UNIQUE INDEX idx_vpn_keys_email_label ON vpn_keys(email_label) WHERE email_label IS NOT NULL;
CREATE UNIQUE INDEX idx_vpn_keys_public_key ON vpn_keys(public_key) WHERE public_key IS NOT NULL;
CREATE INDEX idx_vpn_keys_relay ON vpn_keys(relay) WHERE relay IS NOT NULL;
CREATE INDEX idx_audit_log_created_at ON audit_log(created_at);
CREATE INDEX idx_audit_log_entity ON audit_log(entity_type, entity_id, created_at);
CREATE INDEX idx_traffic_hourly_hour ON traffic_hourly(hour_utc, downloaded_bytes, uploaded_bytes);
CREATE INDEX idx_announcement_batches_scheduled ON announcement_batches(scheduled_at) WHERE status = 'scheduled' AND scheduled_at IS NOT NULL;
CREATE UNIQUE INDEX idx_wizard_runs_one_active ON wizard_runs(active);
CREATE INDEX idx_wizard_runs_created ON wizard_runs(created_at);
CREATE INDEX idx_totp_backup_codes_user ON totp_backup_codes(telegram_user_id, used_at);
CREATE INDEX idx_relay_pairings_state ON relay_pairings(state, expires_at);
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('warp_split_sources',6);
INSERT INTO "sqlite_sequence" VALUES('dns_records',0);
INSERT INTO "sqlite_sequence" VALUES('bundle_templates',6);
INSERT INTO "sqlite_sequence" VALUES('routing_profiles',1);
INSERT INTO "sqlite_sequence" VALUES('vpn_keys',74);
INSERT INTO "sqlite_sequence" VALUES('key_bundles',7);
INSERT INTO "sqlite_sequence" VALUES('relays',2);
INSERT INTO "sqlite_sequence" VALUES('vpn_keys',12);
INSERT INTO "sqlite_sequence" VALUES('vpn_keys',18);
INSERT INTO "sqlite_sequence" VALUES('vpn_keys',33);
INSERT INTO "sqlite_sequence" VALUES('vpn_keys',41);
INSERT INTO "sqlite_sequence" VALUES('vpn_keys',47);
INSERT INTO "sqlite_sequence" VALUES('vpn_keys',62);
COMMIT;
