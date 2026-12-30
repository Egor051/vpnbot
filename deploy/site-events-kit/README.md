# A site with events on a schedule

🇷🇺 Russian version: [README.ru.md](README.ru.md)

An ordinary static site where maintenance and news appear and go to the archive by themselves. The events are written once, for years ahead, in one file.

vpnbot updates the pages: you send it the archive once. A visitor gets finished HTML. The schedule and the future events are not on the site, and no JavaScript is needed for them. If the updates stop, the site goes on opening with the pages made last.

## What is inside

| Path | What it is |
|---|---|
| `template/` | a site to start from, with an example schedule until the end of 2036 |
| `site_events.py` | the script that checks and previews, the same one that works on the server. It needs only Python 3.10 or newer |
| `PROMPT.md` | a prompt for an AI agent that makes a site of your own |

## Quick start

1. Give an AI agent this whole folder and the text of `PROMPT.md`. Or do it by hand: copy `template/` to `mysite/` and edit it.
2. Check the site. The command runs the whole schedule through and finds mistakes that would show only years later:

   ```bash
   python3 site_events.py check mysite
   ```

3. See what the site looks like on any day, and open `preview/index.html`. The folder `preview` must not exist before the run:

   ```bash
   python3 site_events.py build mysite --at 2031-10-15T03:00Z --out preview
   ```

4. Pack the contents of `mysite/`, together with the folder `_events/`, into a zip or a tar.gz and send it to the bot: «🧙 Setup wizard → 🌐 Site → ⬆️ Upload an archive». The bot checks the schedule again, shows the plan and deploys the site after your confirmation. From then on it updates the pages itself.

Do not deploy the template as it is: everybody has the same one. Replace the name, the texts, the look and the schedule.

Changed the site or the schedule? Send the archive again in the same way.

## What the bot does

- Every 5 minutes it looks whether the pages are due and replaces only the ones that changed. It does not touch styles, pictures and pages without marks.
- Before it writes, it checks that the page on the site is the one it wrote last time. If a page was edited on the server, the schedule pauses and the edit stays. The bot sends a message. The button «▶️ Resume the schedule» makes the pages anew, without the edits.
- Each page is replaced as a whole: nobody sees one half written.
- With a mistake in the schedule the bot refuses the archive, and the live site stays as it was.
- An archive without the folder `_events/` is an ordinary site: it turns the schedule off. «↩️ Revert to the previous version» brings a version back together with its schedule.
- 60 days before the last event the bot reminds you to add to the schedule.

## The schedule: `_events/schedule.json`

```json
{
  "version": 1,
  "lang": "en",
  "utc_offset": "+03:00",
  "events": [
    {
      "id": "storage-2027",
      "kind": "maintenance",
      "title": "Storage upgrade",
      "text": {
        "upcoming": "Publishing will be paused.",
        "active": "Publishing is paused.",
        "past": "The work is finished."
      },
      "start": "2027-05-19T02:00Z",
      "end": "3h",
      "announce": "14d",
      "components": ["api"],
      "updates": [
        {"at": "0m", "text": "The work has started."},
        {"at": "160m", "text": "Publishing is available again."}
      ]
    }
  ]
}
```

At the top of the file, `lang` (`en` or `ru`) sets the language of months and weekdays, and `utc_offset` the time zone of the dates on the site.

| Field of an event | What it means |
|---|---|
| `id` | a unique name: lower-case Latin letters, digits, a hyphen |
| `kind` | the kind, by which a page picks events: `maintenance`, `news` or one of your own |
| `title` | the title |
| `text` | one string, or three variants: before, during and after. Optional |
| `start` | the start. A time always has `Z` (UTC) or an offset: `2027-05-19T05:00+03:00` |
| `end` | the end. Without it the event is past at once, which suits news |
| `announce` | when to show it in advance. Without it the event appears at `start` |
| `hide` | when to remove it altogether. Without it the event stays in the archive |
| `components` | what is affected |
| `updates` | the course of the work. Each entry appears at its own time |
| `fields` | fields of your own, for example `{"link": "docs.html"}` |
| `repeat` | a repetition, see below |

`end`, `announce`, `hide` and `at` take an exact time or a distance: `90m`, `3h`, `14d`. `announce` counts back from the start, `hide` forward from the end, `end` and `at` forward from the start.

A repetition, for example the second Tuesday of every third month:

```json
"start": "2026-12-08T03:00Z",
"repeat": {"every": "3 months", "until": "2036-12-31T00:00Z", "same_weekday": true}
```

`every` takes `10 days`, `2 weeks`, `3 months`, `1 year`. Without `same_weekday` the day of the month repeats. Months and years are counted by the clock `start` is written in, so `2027-03-01T00:30+03:00` repeats on the 1st, though in UTC it is the day before.

## The marks in the pages

The marks work in `.html`, `.htm` and `.xml`. They are HTML comments and never get into a finished page.

```html
<!--ev:each kind="maintenance" state="upcoming" limit="3"-->
  <h3>{{title}}</h3>
  <time datetime="{{start}}">{{start|%-d %B %Y, %H:%M}}</time>
  <p>{{text}}</p>
<!--ev:empty-->
  <p>No maintenance is planned.</p>
<!--ev:end-->
```

The code before `ev:empty` repeats for every event. The code after it is shown when there are no events.

| Attribute of `each` | What it does |
|---|---|
| `kind` | the kinds, separated by commas |
| `state` | `upcoming` (announced), `active` (going on), `past` (over); several are separated by commas |
| `component` | only the events that affect this component |
| `limit` | no more than this many events |
| `days` | past events of the last N days only |
| `order` | `asc` or `desc`. By default the newest first, and for `upcoming` the nearest first |

Substitutions: `{{title}}`, `{{text}}`, `{{state}}`, `{{id}}`, `{{kind}}`, `{{components}}`, `{{start}}`, `{{end}}`, `{{announce}}` and the names from `fields`. A time takes a format after `|`, made of `%d %-d %m %B %b %Y %H %M %A %a`.

Two more marks:

- `<!--ev:updates order="asc"-->{{at|%H:%M}} {{text}}<!--ev:end-->` inside `each`: the course of the work;
- `<!--ev:now format="%Y"--><!--ev:end-->`: the current year, for example in the footer.

## Rules

- **Do not publish `schedule.json`.** It holds the whole future of the site. Do not put it into an open repository and do not copy `mysite/` into the site's directory by hand: send the archive to the bot.
- **The set of pages is constant.** The contents change, the addresses do not.
- **Do not move past dates.** The past must stay as it was.
- **Do not write "now" and "in the last 90 days" by hand.** Such words belong inside marks only.
- **Write the outcome of the work neutrally.** It is written in advance, and life may go another way. If real customers use the site, enter only what is really planned, and edit the schedule when the plans change.

## Limits

Files: `.html .htm .css .js .mjs .xml .txt .svg .png .jpg .jpeg .gif .webp .avif .ico .bmp .woff .woff2 .ttf .otf .eot`. Up to 1000 files, 16 MiB each, 64 MiB together. An archive for vpnbot up to 20 MiB. Names of Latin letters, digits and `. _ ~ -`, without spaces and without a dot at the start. `schedule.json` up to 4 MiB. Up to 5000 events with their repetitions, but the whole check has to fit into 90 seconds on the server: if the bot says the schedule is too big, remove some events or put `limit` and `days` on the blocks with the archive.
