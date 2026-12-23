-- Seed data for the v49 snapshot (hand-written; loaded by the upgrade harness right
-- after v49.sql). The production shape before relays had roles (v50): he2 is THE hub,
-- ru1 stands in Russia (its name), «Москва» too (its flag), a relay is reached through
-- the hub, and two relays say nothing about where they stand. v50 gives a role only
-- where the data says it (tests/test_relay_roles_schema.py).
INSERT INTO users (telegram_user_id, username, first_name, role, created_at, updated_at)
VALUES
  (4901, 'owner', 'Owner', 'SUPERADMIN', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');

INSERT INTO relays (id, name, label, host, source_ips, enabled, in_subscriptions, note, created_at, updated_at,
                    created_by, updated_by, basic_visible, role, via_hub)
VALUES
  (1, 'he2', 'HE2', 'he2.example.net', '203.0.113.9/32', 1, 0, 'the hub',
   '2026-10-01T00:00:00+00:00', '2026-10-01T00:00:00+00:00', 4901, 4901, 1, 'hub', 0),
  (2, 'ru1', 'relay', 'relay.example.net', '198.51.100.7/32', 1, 1, NULL,
   '2026-08-01T00:00:00+00:00', '2026-08-01T00:00:00+00:00', 4901, 4901, 1, 'edge', 0),
  (3, 'msk', '🇷🇺 Москва', 'msk.example.net', '198.51.100.8/32', 1, 1, NULL,
   '2026-08-01T00:00:00+00:00', '2026-08-01T00:00:00+00:00', 4901, 4901, 1, 'edge', 0),
  (4, 'far', 'Far', 'far.example.net', '198.51.100.9/32', 0, 1, NULL,
   '2026-08-01T00:00:00+00:00', '2026-08-01T00:00:00+00:00', 4901, 4901, 1, 'edge', 1),
  (5, 'he3', 'HE3', 'he3.example.net', '198.51.100.10/32', 1, 1, NULL,
   '2026-08-01T00:00:00+00:00', '2026-08-01T00:00:00+00:00', 4901, 4901, 1, 'edge', 0),
  (6, 'rubin', 'Rubin', 'rubin.example.net', '198.51.100.11/32', 1, 1, NULL,
   '2026-08-01T00:00:00+00:00', '2026-08-01T00:00:00+00:00', 4901, 4901, 1, 'edge', 0);
