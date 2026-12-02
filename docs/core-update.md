# Updating Xray / Hysteria2

«🧙 Мастер настройки → ⬆️ Xray / Hysteria2» moves one core to its latest GitHub release — checked,
tested with the live config BEFORE the swap, swapped atomically, verified, rolled back on a failure.

🇷🇺 Russian version: [core-update.ru.md](core-update.ru.md)

## The screen

Each core: the installed version (`<binary> version`) and the version the bot pinned (📌 — or ⚠️ when the
binary is another one), «⬆️ Обновить Xray» / «⬆️ Обновить Hysteria2» for an installed core. The button and
«✅ Применить» ask for the TOTP code (`wizard_core`).

## A run (helper `vpn-bot-wizard-core`, parameter `component` = `xray` | `hysteria2`)

* **plan** — the installed version, the pinned one, the **latest release** (`/repos/<repo>/releases/latest`:
  no drafts, no prereleases) and **its changelog link**. Nothing to do when the installed version is the
  latest (or newer — the mode never goes down). Otherwise the asset for this machine (`x86_64` / `aarch64`)
  is **downloaded** into `/var/lib/vpn-bot-wizard/core/<id>/` (root 0700) and its sha256 must equal BOTH the
  release's own checksum file — Xray: `<asset>.dgst` (`SHA2-256=`), Hysteria2: `hashes.txt` — AND the
  asset `digest` GitHub's API reports (a missing digest is a warning). Both come from GitHub: they prove the
  file is the one GitHub publishes for the release, not that the release itself is honest — the plan says
  so. An asset URL outside `github.com/<repo>/releases/download/<tag>/` is refused.
* **apply**
  1. the staged file's sha256 again (it must be the file the plan checked);
  2. the new binary written **next to** the old one (`/usr/local/bin/.<name>.wizard-<id>-…`, root 0755 — the
     same filesystem, so the swap is a rename) and **tested before the swap**: its `version` must be the
     planned one, and — Xray: `<new> run -test -config <the live config>`; Hysteria2 has no `-test`, so
     `<new> server` runs on a COPY of the live config whose every listener (`listen`, `trafficStats`, a
     masquerade's `listenHTTP(S)`) is moved to a free loopback port, and must say «server up and running»
     within a few seconds (then it is stopped). Refused: **nothing changed**;
  3. a baseline handshake of the NEW binary as a client against the server still running (below);
  4. the old binary (and Xray's `geoip.dat` / `geosite.dat`) backed up
     (`/var/lib/vpn-bot-wizard/backups/<id>/`), the new files renamed over the old ones (atomic);
  5. the unit (`xray`, `hysteria-server.service`) restarted — every connection drops once.
* **verify** — `<binary> version` is the new one, the unit is active, its listener (`ss`: TCP for Xray, UDP
  for Hysteria2), `openssl s_client` through the REALITY port (Xray; QUIC has no `s_client`), and **a
  handshake of the new binary as a client on loopback** — Xray: a VLESS+REALITY client with `.env`'s `pbk`
  and `XRAY_SHORT_ID` and a client of the inbound (the same probe as [reality-rotation.md](reality-rotation.md));
  Hysteria2: a client with a random password must reach the server and be refused at authentication (QUIC and
  TLS answered). A probe that passed before the swap and fails after it is red; one that did not pass before
  either is yellow (it proves nothing about the new binary).
* **rollback** — the backup put back (the previous binary, Xray's geo files), the unit restarted.

No step changes the network (nor the SSH port, nor UFW): no dead-man.

## The pinned version and the self-check

After a run that succeeded the bot pins the version — `schema_meta` `core_versions` (a key of the existing
key/value table: no schema migration), from the run's `core` event. The self-check's item `core:<component>`
(read-only; the latest release cached for 12 h in `/var/lib/vpn-bot-wizard/core-releases.json`):

| State | Item |
|---|---|
| the installed version is the latest | 🟢 |
| GitHub unreachable | 🟢 with the reason — nothing is wrong, the update cannot be known |
| **an update is available** | 🟡 «an update is available: vX («⬆️ Xray / Hysteria2»)» — yellow, **never red** |
| the binary is not the pinned version (replaced outside the wizard, or a reinstall put the installer's version back) | 🟡 |

`vpn-bot-protocol-install` still installs its own pinned release (`XRAY_VERSION`, `HY2_VERSION`): a reinstall or
a restore may put an older binary back — the self-check then shows the mismatch with the pin.

Audit: `core_version_pinned` (entity `wizard`).
