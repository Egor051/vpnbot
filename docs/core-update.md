# Updating Xray / Hysteria2

«🧙 Мастер настройки → ⬆️ Xray / Hysteria2» moves one core to **any** GitHub release, or back to a binary the
server kept. A downgrade and a prerelease are allowed, both with a warning. Every move is checked, tested with
the live config BEFORE the swap, swapped atomically, verified, and rolled back on a failure. Xray's geodata
has a button of its own.

🇷🇺 Russian version: [core-update.ru.md](core-update.ru.md)

## The screens

**«⬆️ Xray / Hysteria2»** shows:
- each core's installed version (`<binary> version`) and the version the bot pinned: 📌, or ⚠️ when the
  binary is another one;
- the settings;
- the buttons:
  - «Xray ›» / «Hysteria2 ›»;
  - «🌍 Обновить geodata Xray»;
  - «🗄 Хранить прежних: N» — how many replaced binaries the next update keeps: 1, 2, 3 (the default) or 5;
  - «🔔 / 🔕 Новые версии» — the notice, off by default.

**A core's screen** shows:
- the installed version;
- the **latest stable** release (⬆️ newer, ⬇️ older, ✅ installed);
- the **latest prerelease** (🧪), only when it is newer than the latest stable;
- the binaries **kept on the server**;
- the buttons: «⬆️ vX — стабильная», «🧪 vY — pre-release», «📜 Все версии» (the releases, 30 a page,
  newest first, each marked ⬆️ / ⬇️ / ✅ / 🧪), and «↩️ vZ — без скачивания» for each kept binary.

A version button asks for the TOTP code (`wizard_core`) and starts the run's plan. «✅ Применить» asks for the
code again.

**The /releases/latest trap.** GitHub's `/releases/latest` is the latest *non-prerelease*, and Xray marks many
fresh versions prerelease. The bot reads the release **list** instead (`adapters/github_releases.py`):
- the latest stable release is the highest stable tag in it (a second page is read when the first one holds
  only prereleases);
- the latest prerelease is the highest prerelease tag;
- drafts are never offered;
- tags of other forms are skipped (Hysteria2's other modules, a tag with a suffix).

Tags are Xray's `vX.Y.Z` and Hysteria2's `app/vX.Y.Z`. The API is used without a token (60 requests an hour), so
the bot caches each page for 10 minutes, at most 16 pages. A rate limit, an HTTP error or a dead network is
shown on the screen as GitHub's own words; the bot keeps running.

## A run (helper `vpn-bot-wizard-core`)

Parameters:
- `component`: `xray` | `hysteria2` | `geodata`;
- `version`: a tag, or empty for the latest stable release (`/releases/latest`; with no version the mode never
  goes down).

The service and the helper both refuse the other core's tag.

### plan

The plan lists the installed version, the pinned one, the chosen release and its changelog link. «Nothing to
do» when the chosen version is the installed one.

Warnings (⚠): a **downgrade** («what vA fixed or added after vB is lost») and a **prerelease**.

Refusals (⛔), before anything is downloaded:
- **A version too old for a feature the live config uses** ([below](#minimum-versions)).
- **A unit that would not give the new binary `CAP_NET_BIND_SERVICE`.**
  - A binary written by this wizard has no file capabilities, so the unit must grant the capability itself
    (`AmbientCapabilities`), unless it runs as root.
  - The units deploy.sh installs do grant it: Xray as `nobody`, Hysteria2 as `hysteria`. So no `setcap` is
    needed, for Xray or for Hysteria2.
  - A unit that cannot be read is a warning.

The file is then staged in `/var/lib/vpn-bot-wizard/core/<id>/` (root 0700) in one of two ways:
- **Downloaded**: the asset for this machine (`x86_64` / `aarch64`). Its sha256 must equal BOTH the release's own
  checksum file — Xray: `<asset>.dgst` (`SHA2-256=`), Hysteria2: `hashes.txt` — AND the asset `digest` GitHub's
  API reports (a missing digest is a warning). Both come from GitHub: they prove the file is the one GitHub
  publishes for the release, not that the release itself is honest — the plan says so. An asset URL outside
  `github.com/<repo>/releases/download/<tag>/` is refused.
- **Kept**: when the server kept a binary of that version, it is copied from there with **no download**. Its
  sha256 must be the one recorded when it was kept; a changed file is refused.

A download, a hash and a copy go 1 MiB at a time: no step holds a binary or a geodata file (up to 64 MiB
each) whole in memory. The helper's memory stays the same whatever the file's size. A refused plan, or a plan
with nothing to do, leaves nothing staged.

### apply

1. The staged file's sha256 is checked again: it must be the file the plan checked.
2. The new binary is written **next to** the old one (`/usr/local/bin/.<name>.wizard-<id>-…`, root 0755). It is
   on the same filesystem, so the swap is a rename.
3. The new binary is **tested before the swap**:
   - its `version` must be the planned one;
   - Xray: `<new> run -test -config <the live config>`;
   - Hysteria2 has no `-test`. So `<new> server` runs on a COPY of the live config whose every listener
     (`listen`, `trafficStats`, a masquerade's `listenHTTP(S)`) is moved to a free loopback port. It must say
     «server up and running» within a few seconds, and then it is stopped.

   If the test fails, **nothing changed**.
4. A baseline handshake of the NEW binary as a client runs against the server, which is still running.
5. The replaced binary is **kept**: `/var/lib/vpn-bot-wizard/core-archive/<component>/<sha256>` (root 0700), with
   its version, sha256, size and date in `core-archive.json` (0644, for the bot's screen). The newest «🗄
   Хранить» of them stay, and older ones are deleted. Xray is ~30 MiB and Hysteria2 ~20 MiB, so 3 of each is
   ~150 MiB. The binary is streamed, never read whole into memory.
6. The old binary is backed up (`/var/lib/vpn-bot-wizard/backups/<id>/`), and the new one is renamed over it
   (atomic).
7. The unit (`xray`, `hysteria-server.service`) is restarted. Every connection drops once.

A core's update **never touches Xray's geodata**. The unit files are never touched either: deploy.sh installs
them. `install-release.sh` is never used: it rewrites the unit, its drop-in and the geodata, and it takes
`/latest`.

### verify

- `<binary> version` is the new one.
- The unit is active, **and its main process runs that binary**: `/proc/<MainPID>/exe` is the binary's path,
  not «(deleted)», which would be the replaced one still running.
- The listener: `ss` TCP for Xray, UDP for Hysteria2.
- **Xray's API answers**: `xray api statssys --server=<the API's address>`, the address taken from the config's
  `api` section.
- `openssl s_client` through the REALITY port (Xray only: QUIC has no `s_client`).
- **The unit's journal since the restart**, read after a 10 s window, holds no `panic:`, fatal, «failed to
  start», «Main process exited», «Failed with result» or «Scheduled restart job». A client the server refused is
  routine and is not a failure. The journal is read from a second **before** `systemctl restart`, so a start that
  fails at once is seen. Lines before systemd's «Starting …» / «Started …» belong to the old process's stop and
  are skipped.
- **A handshake of the new binary as a client on loopback**:
  - Xray: a VLESS+REALITY client with `.env`'s `pbk` and `XRAY_SHORT_ID` and a client of the inbound (the same
    probe as [reality-rotation.md](reality-rotation.md));
  - Hysteria2: a client with a random password must reach the server and be refused at authentication (QUIC
    and TLS answered).

  A probe that passed before the swap and fails after it is red. One that did not pass before either is yellow:
  it proves nothing about the new binary.

Any red item → **rollback**: the backup is put back (the previous binary or geodata), and the unit is restarted.

No step changes the network (nor the SSH port, nor UFW), so there is no dead-man.

## Minimum versions

Some versions are too old for the live config. The table is `FEATURE_FLOORS` in the helper:

| Core | The live config uses | Needs |
|---|---|---|
| Xray | `"network": "raw"` / `rawSettings` (the TCP inbound) | v24.9.30 |
| Xray | REALITY's `target` (formerly `dest`) | v24.10.31 |
| Xray | an XHTTP inbound (`"network": "xhttp"`) | v24.10.31 |
| Xray | an XHTTP inbound, so the bot's XHTTP profiles (`packet-up` / `stream-one`, the `extra` block, xmux `hMaxReusableSecs` — `services/xray.py`) | v25.3.6 |
| Hysteria2 | `congestion.bbrProfile` (deploy/hysteria/config.yaml) | app/v2.8.0 |

Why a table and not just the config test:
- `xray run -test` refuses a transport it does not know.
- But an older binary **ignores** a field it does not know (the `extra` block, xmux) and runs degraded.

About the floors:
- They are conservative: either the release that introduced the name, or the oldest release the project
  documents its setup against.
- A version below a floor is refused in the plan: «⛔ vX would break …: it needs vY or newer».
- A config the helper cannot read is a warning, and the floors are then not checked.

## Xray's geodata («🌍 Обновить geodata Xray»)

A run of its own (`component=geodata`), never part of a core's update.
- **Source**: `geoip.dat` from `v2fly/geoip` and `geosite.dat` = `dlc.dat` from `v2fly/domain-list-community`. These
  are the upstreams Xray's own release zips bundle.
- **plan**: the latest release of each. Each file's sha256 must equal its `<file>.sha256sum` and GitHub's digest.
  «Nothing to do» when both files are the installed ones.
- **apply**: the INSTALLED xray loads the live config with the new files (`XRAY_LOCATION_ASSET` = the staging
  directory) BEFORE the swap. Then the old files are backed up, the new ones renamed over them, and xray
  restarted.
- **verify** and **rollback**: as for a core (the unit, the binary it runs, the listener, the API, `s_client`,
  the journal, the handshake).

## A restart of the bot

Every run is a wizard run in its own transient unit (`vpn-bot-wizard-<id>`). A restart of the bot loses
nothing: at start the wizard's monitor (services/wizard.py) finds the active run, reads where its status file
got to, carries on and delivers the report once.

## The pinned version, the self-check, the notice

After a run that succeeded the bot pins the version: `schema_meta` `core_versions` (a key of the existing
key/value table, so no schema migration), taken from the run's `core` event.

The self-check's item `core:<component>` is read-only. The latest stable release is cached for 12 h in
`/var/lib/vpn-bot-wizard/core-releases.json`.

| State | Item |
|---|---|
| the installed version is the latest stable one | 🟢 |
| GitHub unreachable | 🟢 with the reason — nothing is wrong, the update cannot be known |
| **an update is available** | 🟡 «an update is available: vX («⬆️ Xray / Hysteria2»)» — yellow, **never red** |
| the binary is not the pinned version (replaced outside the wizard, or a reinstall put the installer's version back) | 🟡 |

The **new-version notice** («🔔 Новые версии: уведомлять», off by default):
- the superadmins get ONE message about each new stable release of an installed core, with a button to its
  screen;
- it is checked every 6 hours from the wizard's loop;
- a prerelease is never announced, and a version is never announced twice
  (`schema_meta` `core_update_notice`);
- a version counts as announced only when at least one admin received the message. When Telegram is down, it is
  tried again at the next check.

`vpn-bot-protocol-install` installs its own pinned release (`XRAY_VERSION`, `HY2_VERSION`), and only where the core is
not installed: neither a deploy nor the installer replaces a binary that is there. After an uninstall and a reinstall,
or a restore on a new server, the version can differ from the one that was; the self-check then shows the mismatch
with the pin.

Audit (entity `wizard`): `core_version_pinned`, `core_update_settings`.

## Rolling back this feature

Redeploy the previous version. The old screen then offers only the latest stable release. The kept binaries
under `/var/lib/vpn-bot-wizard/core-archive/` stay until removed; they are only files.
