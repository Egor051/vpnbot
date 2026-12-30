# A prompt for an AI agent

🇷🇺 Russian version: [PROMPT.ru.md](PROMPT.ru.md)

Give the agent this whole folder. Fill in the first lines and copy the text below. The agent makes up what you leave empty.

```text
What the site is about:
Name:
Language of the site:
Style and colours:
Pages:
Schedule until: 2036-12-31

TASK
Make a static site in the folder mysite/ and its schedule of events in
mysite/_events/schedule.json. Read README.md first: it has the format of the schedule and of
the marks. template/ shows how the marks go into pages. Take only the technique from it: the
design, the texts, the structure of the pages and the events must be your own. Do not change
site_events.py. Fill in the empty lines above yourself and say at the end what you chose.

THE SITE
- Finished .html, .css, .js. No build, no server, no database.
- index.html at the top and 404.html are required. There must be a status page and a page of
  news or changes that show the events. 5-12 pages in all.
- No requests to other sites: fonts, scripts, pictures and styles are in the site's folder.
- Links between pages are relative, plain <a href>. The site reads without JavaScript.
- Comfortable on a phone and on a wide screen, in a light and in a dark theme.
- The name and the logo are made up or belong to the customer. Do not copy real companies,
  their texts or their look. Before choosing a name, check that it is not taken, if you can
  search.
- No fields for passwords or cards, no made-up reviews, customers, awards or certificates.
- No words like "demo", "template", "example" and no explanations of how the site is built.
- The pages do not contradict each other: the same features, plans and names of the parts.

EVENTS
- Show everything that depends on the date through ev: marks only: the current status,
  announcements, news, the archive, the year in the footer. Do not write "now", "recently",
  "soon", "last updated" or "in the last N days" in the HTML by hand.
- Every ev:each has an ev:empty with a proper text.
- Take the status of each part of the service from marks with component, so that it agrees
  with the announcement.
- The set of pages is constant: an event does not make a new address.

THE SCHEDULE
- Events from today to the date above, and 3-6 events of the past year, so that the archive is
  not empty. A guide: 2-4 news and 1-3 separate works a year.
- Different intervals, times, lengths and wordings. Use repeat only for one kind of regular
  work.
- Works: announce 3-14 days ahead, text in three variants (upcoming, active, past), 2-4 entries
  in updates within the time of the work. The outcome in past is neutral.
- News are short and concrete, about the features of the site or the service itself. A later
  one does not contradict an earlier one or the texts of the pages.
- Do not mention what cannot be known in advance: versions of other people's programs, prices,
  laws, people, companies, world events, vulnerability numbers. Do not promise "in a month".
- Every time has Z or an offset.

THE CHECK
1. python3 site_events.py check mysite
   Fix every error and every line "warning".
2. Build the site at five moments: today, before a work, during it, after it, and in the last
   year of the schedule. The command: python3 site_events.py build mysite --at TIME --out preview-N
   Open the pages and look at them, if you can. Check that the status, the announcements and
   the archive agree with each other and the dates do not contradict the text.
3. Make sure preview-N has no "ev:", no "{{" of the marks and no folder _events. Remove the
   preview-N folders.

THE RESULT
The folder mysite/, the output of the check, and a short list: what you chose yourself and what
a person should look at. Do not deploy anything yourself.
```
