# The decoy site from the bot

The decoy site is the static site nginx serves on `127.0.0.1:8443`. Xray's REALITY forwards
every TLS client that is not its own there (`realitySettings.target`), and Hysteria2's
masquerade proxies to the same listener (`deploy/hysteria/config.yaml`, `type: proxy`). A
probe therefore sees a real site on TCP and on UDP. **«🧙 Мастер настройки → 🌐 Сайт»**
replaces it with an archive sent to the bot, or puts the previous version back. Before this
change it was a hand-run script.

🇷🇺 Russian version: [site.ru.md](site.ru.md)

The nginx configuration and the certificate are only read, never written. nginx is not
reloaded: it reads the files on every request.

## The screen

SUPERADMIN only. The screen reads `vpn-bot-site status --json` and shows:

* **where the site is**: the docroot and the domain, the vhost's nginx file and its `server_name`;
* **the live version**: the sha256 of its tree (12 hex), when and by which run the bot
  deployed it (or *not deployed by the bot*, with the date of its newest file), pages,
  files and size. A tree that changed after the deploy is marked 🟡. This is expected
  when `deploy/vpn-bot-decoy-freshen.sh` advances the site's timestamps;
* **the kept versions** and which one «Откатить» brings back;
* **the schedule of events**: how many events, when the pages change next and for the last time, whether it runs
  or is paused, and why ([below](#events-by-a-schedule)). The screen never names an event;
* **spiderX**: whether `XRAY_SPIDER_X_POOL` names pages of the site (below);
* **Hysteria2**: whether its masquerade shows the same site.

Buttons:

| Button | What |
|---|---|
| **⬆️ Загрузить архив** | TOTP, then send the archive as a **document**. The bot stages it for root and starts a run of the wizard's `site` mode. The run's plan unpacks and checks the archive in isolation and shows what changes. **✅ Применить** (TOTP again) deploys it. |
| **↩️ Откатить на предыдущую** | The same run with the newest kept version instead of an archive. |
| **▶️ Вернуть расписание** | Only while the schedule is paused. The same run: the plan makes the pages anew from the stored schedule and shows whose edits are lost. |
| **⬇️ Шаблон сайта** | The kit of a site with events, `site-events.zip`: a template, the script that checks it, the format, a prompt for an AI agent. |
| **📄 Список страниц** | The pages of the live site (`/`, `/about.html`, `/blog/` for `blog/index.html`), 40 per screen; a path longer than 80 characters is shown cut («…»). |

Every run is in «📜 История» with its log. The audit log records `wizard_run_*` (entity
`wizard`) and `site_spider_x_relayout` (the keys the run re-laid).

## Where the site is

The docroot is not hard-coded. It is the `root` of the nginx vhost that listens on
`127.0.0.1:8443` (`/etc/nginx/conf.d/*.conf`, `/etc/nginx/sites-enabled/*`):

* `/var/www/selfsteal` on a host where the bot installed Xray
  ([protocol-install.md](protocol-install.md), `deploy/nginx/selfsteal.conf`);
* `/var/www/decoy` (or whatever its vhost names) on a host set up by hand. The
  protocol install keeps such a vhost.

The domain is the vhost's `server_name`, or `HYSTERIA2_SNI` when the vhost has none. It is
the SNI of every check. The helper refuses, and the screen says why, when:

* no vhost listens there, or which of several is the site cannot be told (below);
* the `root` is missing, more than one, has a variable, or is not a directory below
  `/var/www/`;
* the docroot is a symlink;
* the vhost expects the PROXY protocol (`listen … proxy_protocol`, Xray's `xver`): the
  checks on loopback could not reach it;
* the docroot's parent is not owned by root, or can be written by anyone else.

### Several vhosts on that address

Another vhost may listen on `127.0.0.1:8443` next to the site, for example an API of the same
domain in `api.conf`. Both stay as they are. The helper looks at `server` blocks, not at files,
and picks the site in this order:

1. the blocks with a `root` of their own (of the block or of its `location /`). A block without
   one is never the site;
2. of those, the one whose `server_name` has REALITY's SNI: `XRAY_SNI` of `.env` first, then
   `serverNames` of Xray's inbound (`vless-in`). An exact name comes before a wildcard one;
3. of those left, the one that is `default_server` on that address.

If that does not leave exactly one, nothing is changed: the screen lists every candidate with its
file, `server_name` and `root`. To settle it, leave REALITY's name in the `server_name` of the
site only. A single vhost is taken as it is. Vhosts on every address (`listen 8443`) count only
when none names `127.0.0.1:8443`: nginx asks them only then.

The screen shows the file, the `server_name` and the `root` of the vhost it picked, and so does the
plan. This rule stands in `vpn-bot-site` alone. The domain change and the protocol install ask it:
`vpn-bot-site vhost --json` (read-only).

## The archive

**zip** or **tar.gz**, told by the first bytes and not by the name, up to **20 MiB** (the
Bot API's download limit; the bot refuses a bigger document before downloading it). Root
unpacks it into `/var/lib/vpn-bot-site/work/<run>/` (root 0700). Nothing reaches the site
before **every** entry has passed these checks:

| Rule | Refused |
|---|---|
| regular files and directories only | a symlink, a hard link, a device, a FIFO, a sparse or an encrypted member |
| a relative path of plain names `[A-Za-z0-9_][A-Za-z0-9._~-]*` | an absolute path, `..`, `.`, a backslash, a NUL, a hidden name (`.htaccess`, `.git/`) |
| at most 12 levels, 512 characters | deeper or longer |
| static files only: `.html .htm .css .js .mjs .xml .txt .svg .png .jpg .jpeg .gif .webp .avif .ico .bmp .woff .woff2 .ttf .otf .eot` | anything else (`.php`, `.sh`, a file without an extension) |
| at most 1000 files, 16 MiB each, 64 MiB unpacked; at most 2000 entries (directories included) in a zip or a tar.gz | more. The bytes are counted while they are read, not taken from the headers, so a decompression bomb is cut off |
| each name once | a name twice, a file and a directory of the same name |
| in a folder `_events/` at the top of the site only `schedule.json`, up to 4 MiB ([the schedule](#events-by-a-schedule)) | any other file there; a `.json` anywhere else; marks `<!--ev:...-->` in an archive without a schedule |
| `index.html` at the top | missing |

One folder that holds everything (`site/index.html`, …) is unwrapped. `__MACOSX/`,
`.DS_Store` and `Thumbs.db` are skipped. Files are written 0644 and directories 0755,
`root:root`; the modes and owners in the archive are ignored.

The bot writes the document to `/run/vpn-bot/site/upload.bin` (its RuntimeDirectory, 0600).
The run's parameter `digest` is the first 16 hex of the document's sha256 (16, because a
longer hex string looks like a secret to `utils/redact.py`). The plan opens the directory
with `O_NOFOLLOW` and the file relative to it, also with `O_NOFOLLOW`. It takes the upload
only when its sha256 starts with the digest, copies it into the run's directory and removes
the bot's copy. After that, nothing reads what the bot can change. `HELPER_STAGING_ROOT`
therefore stays `/run/vpn-bot`, as it must for the xray staging.

## The run

The mode `site` (helper `scripts/wizard/vpn-bot-wizard-site`, root helper
`scripts/vpn-bot-site`, both `OUT_OF_REPO_HELPERS` required on main, `INSTALL_HELPERS`).
The parameters are `action` (`deploy` | `revert` | `resume`) and `digest`. It is dangerous: TOTP
before the plan and before apply. It follows the wizard's contract
([wizard.md](wizard.md)):

| Step | What |
|---|---|
| **plan** | First `vpn-bot-site recover`: an apply whose unit was killed is rolled back (the wizard's lock means an open journal belongs to no live run). Then the plan: the archive unpacked and checked, the **diff** (files `+` / `−` / `~`, pages before → after), the spiderX pool before → after and how many keys follow it, the kept versions (which one is dropped), how Hysteria2 sees the site. The plan also checks the self-steal **before** the change (nginx active, ALPN h2 and the domain's certificate, `GET /`). A broken certificate blocks the plan, because a failed verify would otherwise roll back a site that was not the problem. The plan's sha256 is recorded. |
| **apply** | The plan is computed again; another sha256 (the site, the archive or the pool changed) is refused and nothing changes. Then three journaled steps. **site_stage**: the new tree next to the docroot (`/var/www/.<name>.vpn-bot-site-<run>`). **site_swap**: one `renameat2(RENAME_EXCHANGE)` of the two directories, so nginx serves the old site or the new one and never half of each. A filesystem without it gets two renames, and the result says so. **site_env**: `XRAY_SPIDER_X_POOL` of `.env`, backed up first, owner and mode kept, every other line byte for byte. A failed step undoes every step. |
| **verify** | The docroot is the planned tree; nginx is active; ALPN h2 and the domain's certificate (`openssl s_client`, SNI = the domain); **`GET /` and every page answer 200 over HTTP/2** (`curl --resolve <domain>:8443:127.0.0.1`, one connection per 40 pages); the pool is the planned one. If all are green, **commit**: the replaced tree is kept (`/var/lib/vpn-bot-site/releases/<UTC>-<sha12>/`, the last **5**) and `state.json` records what is live. When the pool changed, `vpn-bot-subscription` and the bot restart to read it (`--no-block` for the bot: the new process reports the run). |
| **rollback** | The journal backwards: the old tree back in place, `.env` and `state.json` as they were. This covers a failed verify and a failed commit. |

No step touches the network, nginx's configuration or the certificate, so no dead-man is
armed. A step that overruns is killed by the runner and rolled back.

**Kept versions.** A deploy keeps the tree it replaced as *previous*. «Откатить» brings back
the newest *previous* one and keeps the reverted tree as *rolled back*, so a second
«Откатить» goes one version further back, never forth. A hand-made site is kept like any
other: the first deploy on a production host keeps the site that was there, with its
symlinks, modes and owners.

## Events by a schedule

An archive with `_events/schedule.json` at its top and marks `<!--ev:...-->` in its pages is a site that
changes by itself: maintenance and news appear, go on and end at their time, for years ahead. An archive
without a folder `_events/` goes through exactly as before. The format of the schedule and of the marks, and how to
work with them, are in the kit: [README.md](../deploy/site-events-kit/README.md), the button «⬇️ Шаблон сайта».

* **What a visitor can see.** nginx only ever serves finished HTML. The schedule, the marks and the future
  events never reach the docroot. The source (the pages with marks and the schedule) is kept apart, root 0700.
* **The plan** checks the whole schedule and makes the pages of every moment they change at: a mistake of five
  years ahead stops the deploy today. The plan shows the number of events, the next and the last change, and the
  warnings. The moment of the render is fixed in the plan, so an event that starts between the plan and apply
  breaks nothing. The plan's sha256 covers the sha256 of the schedule and of the source.
* **Deploy and revert.** The source changes together with the tree, under the same journal, and goes back with
  it on any failure. An ordinary archive turns the schedule off. «Откатить» brings a version back together with
  its schedule, and the next update takes the pages to the present. The versions kept before schedules existed
  have no source and come back as ordinary ones.
* **The update.** `vpn-bot-site-events.timer` runs `vpn-bot-site events-tick --json` every 5 minutes. Until the
  time of the next change comes, a run reads one small file and exits. Then the pages are made in a temporary
  directory next to the site, every live page is compared with what the bot wrote, and only the ones that differ
  are replaced, each by one rename, with the mode and owner they had. The set of pages stays the same, so `.env`,
  the spiderX pool, nginx and the bot are not involved. An update waits while any run of the wizard
  goes on (a deploy, a backup, a restore), a journal is open or a plan younger than 35 minutes waits for its
  confirmation.
* **The pause.** A page somebody else changed, a page that is gone or became a symlink stops the updates, and
  the edit stays. So does a site nginx serves from another directory now, or a damaged source. A run of the
  `site` mode with `action=resume` ends the pause (an ordinary plan with the diff, because it overwrites the
  edits), and so does a new archive.
* **The notices to the superadmins** (`services/site_events.py`): one when the schedule paused and one 60 days before
  its last change. The bot reads `state.json` every 5 minutes and keeps what it told in `schema_meta`
  (`site_events_told`), so a restart repeats nothing. An edited page is noticed when its update is due; the screen
  shows the pause at once.
* **The clock.** When the server's time is more than an hour behind the last update, the update refuses and
  changes nothing.

`deploy/vpn-bot-decoy-freshen.sh` with a `DECOY_FRESHEN_HOOK` that edits pages with marks pauses the schedule:
use one or the other. With `masquerade.type: file`, Hysteria2's own copy shows the events only after the same
mirroring.

The engine is `scripts/vpn-bot-site-events` (it checks and makes the pages and never writes to the docroot);
`vpn-bot-site` runs it. The same file is in the kit as `site_events.py`: there is no second engine. The check has 90 seconds and 200 MiB of memory: a schedule or pages too big for that are refused with this reason.

## spiderX follows the site

REALITY's spiderX is the path a client's "spider" asks the real site for. A path the site
does not have would answer 404, a tell of its own. While `XRAY_SPIDER_X_POOL` is **in use**
(not empty), a deploy sets it to the **pages of the new site**: `/`, every `*.html`, and
`dir/` for `dir/index.html`, at most 64, safe characters only. A path the new site no longer
has leaves the pool. **An empty pool stays empty**: spx off is the operator's choice, and a
deploy does not turn it on. A pool that already names exactly the new site's pages is not
rewritten.

After a run that succeeded, the bot (the database's only writer) gives every xray key whose
**stored** `vpn_keys.spider_x` is no longer in the pool the pick a fresh key would get
(`utils.spider_x.pick_spider_x`: the SHA-256 of its UUID over the new pool). A key whose
value is still in the pool keeps it, and its link does not change. The report says how many
keys moved. The plan already counts them: the helper reads the database read-only
(`mode=ro`). The rotation of subscription children (`XRAY_SPIDER_X_ROTATION_HOURS`) is
computed from the pool when a link is rendered, so it follows with the restart.

The every-start backfill is **not** this step. It fills a NULL `spider_x` only and never
overwrites an assigned value (`tests/test_schema_upgrade_row_fidelity.py`). The re-layout is
an explicit consequence of a site run. Changing `XRAY_SPIDER_X_POOL` by hand still re-lays
nothing.

## Hysteria2

With the shipped `masquerade.type: proxy` to `https://127.0.0.1:8443`, Hysteria2 shows the
same site, and there is nothing to mirror. A host on `type: file` reads its own copy: the plan
warns that the new site reaches it only through `deploy/vpn-bot-decoy-freshen.sh` (its cron
mirrors the docroot).

## Files

| Path | What |
|---|---|
| `/usr/local/sbin/vpn-bot-site` | The root helper: `status`, `vhost`, `plan deploy\|revert\|resume`, `apply`, `verify`, `commit`, `rollback`, `recover`, `events-tick` |
| `/usr/local/sbin/vpn-bot-site-events` | The engine of the schedule: `check`, `build`, `render` |
| `/etc/systemd/system/vpn-bot-site-events.{service,timer}` | The pages' update every 5 minutes, main only |
| `/usr/local/sbin/vpn-bot-wizard-site` | The wizard's mode helper |
| `/var/lib/vpn-bot-site/state.json` | 0644: what is live (tree, archive, when, which run) and what is kept |
| `/var/lib/vpn-bot-site/journal.json` | 0600: the last apply, step by step |
| `/var/lib/vpn-bot-site/releases/<id>/` | 0700: the kept trees |
| `/var/lib/vpn-bot-site/sources/<id>/` | 0700: the sources of the versions with a schedule, the live one and the kept ones |
| `/var/lib/vpn-bot-site/work/<run>/` | 0700: the run's archive, its unpacked tree, the plan, the `.env` backup. Removed at the end of the run; a cancelled plan's directory goes with the next plan |
| `/run/vpn-bot/site/upload.bin` | the bot's copy of the document until the plan takes it |
| `/var/log/vpn-bot-site.log` | the helper's log (redacted) |

`deploy.sh` (`MANAGED_HOST_FILES`, main) and `install.sh` install and enable the timer's units. There is no
other host configuration file. The sudoers example grants the bot exactly `/usr/local/sbin/vpn-bot-site status --json`; every change
goes through `vpn-bot-wizard launch`.

## Tests

`tests/test_site_helper.py` (the root helper on a fake host: the choice between several vhosts,
every evil archive refused with
nothing changed, deploy / keep / revert, every failed step and a failed verify or commit
rolled back, with and without `RENAME_EXCHANGE`, the pool following the site),
`tests/test_wizard_site_mode.py` (the mode through the launcher) and
`tests/test_site_bot.py` (the screen, the upload, the re-layout, also on a database
upgraded from the newest production snapshot). There is no network: `curl`, `openssl` and
`systemctl` are stubs (`tests/site_fakes.py`). The schedule: `tests/test_site_events_helper.py` (the engine) and
`tests/test_site_events_host.py` (deploy, revert, updates and the pause on the same fake host, ten years of
updates of the template), `tests/test_site_events_bot.py` (the screen, the buttons, the kit, the notices).
