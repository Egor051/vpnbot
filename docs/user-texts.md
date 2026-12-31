# Texts for the users

What the owner of the bot says to the users — the rules, the greeting, the support contact, the answers to requests,
the notifications, the FAQ — is kept in the database as texts of their own, in Russian and in English apart.

🇷🇺 Русская версия: [user-texts.ru.md](user-texts.ru.md)

**An update keeps your texts by itself, there is nothing to press.** It writes everything the bot said before it to the
database, and the users see the same screens. Only a new installation shows the neutral placeholders. A placeholder is
also where a text begins that the bot did not say before: in a working bot those are the messages about the end of a term,
the traffic, a pause, the return of an access and a new term ([access-limits.md](access-limits.md#what-the-person-sees)).

## Changing a text

«Admin panel → 📢 Broadcasts → ✏️ Bot texts». Only a superadmin sees the section.

At the top it says how many texts are still placeholders, with a button that opens just those. Below are the five
groups. In a list ✏️ is your text, 📄 a placeholder, 🙈 a hidden one, ⚙️ an automatic answer.

The card of a text says where it is seen and how it looks now in both languages:

- **🇷🇺 / 🇬🇧 Change** — the bot sends the current text to be copied, the list of substitutions and the limit. Send the new
  one: the bot shows the whole screen as a user will see it, and only then offers to save;
- **👁 As a user sees it** — the same screen without a change;
- **🙈 Hide / 👁 Show** — where the screen still makes sense without the text;
- **↩️ Previous text** — brings back the text there was before the last change. A second press undoes the first. When you
  changed the languages one by one, there are two buttons;
- **📄 Back to the placeholder** — asks first, your text stays as the previous one. For the answer to a question it is
  called «↩️ Back to the automatic one».

A new text is seen at once, nothing has to be restarted.

The bot does not save a text that would break its screen: one that is too long, has an unknown substitution, lacks a
required one, or with which the whole screen does not fit one message with the longest values. When another admin has
changed the text meanwhile, the bot says so and writes nothing.

Every change is in «📜 Action logs»: which text, in which language and what was done, without the text itself.

The text about maintenance you type when you switch it on comes before the standard one of this section.

## What is shown

For every text, in this order:

1. your text in the reader's language;
2. your text in the other language: a rule in a foreign language is better than none;
3. the placeholder of the catalogue: a short phrase without rules, contacts, promises and names of apps.

Some of the texts can be hidden. A screen without them has no empty places. What makes up a whole message cannot be
hidden, there would be nothing to send.

## Which texts can be changed

| Group | Texts |
|---|---|
| 🏠 Main menu | the greeting, the usage rules, the warning about the reboot, the end of the menu |
| 🔑 Keys and subscriptions | the rule about devices, the hint about a note, the choice of the connection, the descriptions of the three XHTTP profiles, the hints under the keys of Xray, AWG and Hysteria2 and under a subscription, the warning about the link, what the circles mean, the routing rules |
| 🚪 Access and requests | the answers to /start, a request and its decision, the trial key, the block |
| 🔔 Notifications | a key's term ends soon; it is over and the key is switched off, or revoked at once; the traffic is running out; it has run out; the access is paused; the access is back; the term has changed; the four texts about maintenance |
| ❓ FAQ | the apps, the advice on Hysteria2, the answer and the question about devices, logs and notes, the support contact and the response time; the whole answer to any question |

The rest — buttons, statuses, errors, the questions of the steps, the cards of keys and everything the admins see — is
not configurable. The descriptions of the kinds of subscriptions are changed in the templates
([key-templates.md](key-templates.md)).

## The FAQ

An answer is put together from pieces for the protocols that are on: a user reads nothing about a protocol that is
off. Your texts are such pieces too.

The answer to a question can also be written as a whole, up to 3500 characters. Then that one is shown, and **it does
not change by itself when you switch protocols on and off**. The question itself still leaves the list together with
its protocol. A question can be hidden too.

## Marks and substitutions

`**bold**`, `__italic__`, `[words](https://address)`. HTML is not executed: the user sees it as text. A pop-up and a
button are plain text, up to 200 and up to 64 characters.

The bot replaces the words in braces by itself: `{name}`, `{when}`, `{hours}`, `{minutes}`, `{type}`, `{id}`, `{days}`,
`{noun}`, `{banner}`, `{protocols}`, `{quota}`, `{reason}`, `{what}`, `{terms}`. Every text has a list of its own. A
value that was put in is not read again: a name like `{rules}` or `**x**` stays a name.

## How it is stored

Schema v58, two tables in `vpn.db`:

- `user_texts` — the slot, the language, the text, the one before it, when and by whom it was changed. An empty `text`
  means the placeholder;
- `user_text_flags` — what is hidden.

They are in the database, so the full backup, the backup of a deploy and a restore have them
([backup-restore.md](backup-restore.md)). The backup of an older version (schema 57 and below) goes through the same
migration on a restore and gets the texts its users read then.

The former texts are in `db/legacy_user_texts.py`. The file stays for good: the migration reads it, also when an old
backup is restored.

The bot reads the texts into memory once, at its start. A damaged row goes to the log and its placeholder is shown.

## For developers

The list of the slots is `SLOTS` in `services/user_texts.py`. Only `user_text()` shows them. A new text in which the
owner speaks to the users is made a slot ([CONTRIBUTING.md](../CONTRIBUTING.md)).
