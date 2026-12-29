# Mini app: the editor of subscription templates

Русская версия: [miniapp.ru.md](miniapp.ru.md).

**🛡 Админ-панель → 🧩 Протоколы и маршрутизация → 🔗 All-in-One → 🧩 Шаблоны → 🧩 Мини-апп**, superadmins
only.

The editor is a page inside Telegram: a list of keys to drag, the key and its servers chosen from menus («Choose…» — with ticks), the order of the keys,
placeholders at hand, a preview of the names and errors in place. It is a handy form for the very text that
«📝 Редактировать текстом» sends ([key-templates.md](key-templates.md#a-template-as-text)). The text and the
file always work, also while there is no page.

## What to do once

The page stands on GitHub Pages of this repository. Only the owner can switch Pages on:

1. Open **Settings → Pages** of the repository (the bot has the button «⚙️ Настройки Pages на GitHub»).
2. Choose **GitHub Actions** as the **Source**.

The rest goes by itself. The workflow `.github/workflows/pages.yml` runs when the page changes and every three
hours; **Actions → Mini app → Run workflow** publishes at once. While Pages are off it ends green and says what
to switch on. GitHub stops scheduled runs of a public repository after 60 days without activity; the published
page stays.

The bot checks the address by itself: every half an hour while there is no page, every 6 hours while there is
one. The address is in the code, nobody types it. «🧩 Редактор» on a template's card and «🧩 В редакторе» in
«➕ Новый шаблон» are there once

- the address answers over HTTPS with a valid certificate,
- the page there is this one (`miniapp.json`),
- it understands the version of the exchange the bot speaks.

Before it is opened the page is checked again when the last check is older than 10 minutes. What is wrong is
said on the screen «🧩 Мини-апп».

## How it works

1. «🧩 Редактор» puts the button «🧩 Открыть редактор» under the input field. It has to be the ordinary
   keyboard: Telegram lets a page answer the bot (`sendData`) only from there.
2. The page gets the template in its address behind the `#`. A browser does not send that part to the server,
   so it is not in the hosting's logs.
3. «Проверить и отправить» sends the template's text back. The bot reads it with the same reader as a text typed
   by hand and shows what changes, the names in the client and «✅ Сохранить». Nothing is saved before that.
   «🧩 Продолжить в редакторе» opens the page with what is on the screen.
4. The keyboard goes when the editor has answered, was closed or cancelled, or a text came instead.

A template that was changed while the editor was open is noticed by its version and said before the save. The bot
was restarted: the page's answer is still read, it names the template by its number.

### Telegram's limits

- A page can send up to 4096 bytes. It shows the size; when a template does not fit, copy the text with the
  button and send it to the bot as a `.txt` file.
- A very large template does not fit into an address: the bot offers editing as text at once.

### What the page gets

The template (its name, descriptions and keys), the names and labels of the relays, the placeholders, the
server's flag, and the code, the name, the base and the name in the client of each [own key type](key-types.md)
(not its settings). No tokens, no keys, no addresses of servers, no names of users. An IP address written into a label
or a placeholder is blanked.

The page loads nothing from elsewhere but Telegram's official script and sends nothing anywhere: its
Content-Security-Policy forbids it. The bot has no API it could write to.

## An own domain

Optional. The free address of GitHub Pages works by default. «🌐 Подключить свой домен» asks for the name only,
the hosting stays the same.

1. **The name.** A subdomain without any DNS record yet. The bot refuses one that it uses itself, or a relay, the
   certificate or the site on the server. A name in the VPN's own domain is allowed with a warning: it is public in
   the certificate logs and ties the mini app to the VPN.
2. **GitHub.** The only step by hand: paste the name into **Custom domain** and press **Save**. There first, then
   DNS: a name that already leads to GitHub Pages can be taken by somebody else's repository. The bot neither asks
   for nor keeps a GitHub token with administrator rights. After «✅ Готово» it checks that GitHub answers for the
   name. When it does not see that, you can check again or go on without the check.
3. **DNS.** The bot's Cloudflare token sees the zone: the bot shows the plan of a `CNAME` to `<owner>.github.io`
   without the proxy and creates it after the TOTP code (`dns_record`). It never changes somebody else's record. The
   zone is not seen: the bot shows the record to write and waits for it.
4. **The wait.** The bot looks at DNS, the certificate and the page: every minute for 10 minutes, every 5 minutes
   up to an hour, then every 15 minutes, up to a day. One message is updated in place. A restart of the bot does not
   end the wait.
5. **Done.** The bot moves to the new address by itself. **Enforce HTTPS** in the Pages settings is optional.

When a day was not enough the bot names what is missing and offers another day or the cancel.

The editor's button is hidden while the domain is being connected: GitHub may already send the free address to
the new one, which has no certificate yet.

### Disconnect

«↩️ Отключить свой домен», and «✖️ Отменить подключение» once there is a record, go the other way round: first the
bot deletes the record it created itself (after a confirmation and the TOTP code), then it gives the link to the
Pages settings, where the domain has to be removed. Then it waits for the free address to open and brings the
editor's button back. A record you made, or one that was changed since, is left alone.

## For the developer

- `miniapp/` is a page without a build or dependencies: `core.js` (the logic), `app.js` (the screen),
  `inflate.js`, `strings.js`. Tests: `node --test miniapp/tests/core.test.mjs`.
- `miniapp/tests/samples.json` is read by the page and by the bot (`tests/test_miniapp_state.py`): the names, the
  errors and the text have to agree.
- When the exchange (`services/miniapp_state.py`) changes, raise `PROTOCOL` there and in `core.js`, and keep in
  `miniapp.json` the numbers the page still understands. The page is published from `main`, the bot is updated
  later. So it speaks each of the numbers there: a bot with an older one is shown no new fields and is sent a text
  made of the words it knows.

  | Protocol | Versions of the bot | What it added |
  |---|---|---|
  | 1 | up to 3.9.0 | — |
  | 2 | after 3.9.0 | the order of the keys, «All servers», a list of servers |
  | 3 | after 3.9.0 | [the admin's own key types](key-types.md), `{type}` |
- The address and the domain's wizard: `services/miniapp.py`; the state is the key `miniapp` of `schema_meta`.
