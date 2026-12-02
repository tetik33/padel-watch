# Padel Watch

A free system that watches padel websites, Meetup and WhatsApp groups and sends a Telegram message when
something useful shows up. Everything is controlled with the Telegram bot's buttons.

## What is checked

| What | How often | Program |
|---|---|---|
| Sun Set events (sunsetpadel.at/events): new events, a free spot in a full event | every 15 min, not 00-07 (hourly while the site is down) | `sunset_events.py` |
| PadelBlast (Vienna Padel Community) and Zii Padel: registration open, a free spot in a full event | every 15 min, not 00-07 (inside the Sun Set run) | `community_events.py` |
| Padel-Austria tournaments (Wien, Starter, open) | hourly, not 00-07 + button | `tournaments.py` |
| Free 2-hour courts at Padeldome and other clubs | "Plan next week" + urgent search | `free_courts.py` |
| Meetup padel events (group calendar + e-mails) | every 5 min, in Google | `backup/meetup_google_script.gs` |
| WhatsApp "players wanted" posts (text, photo captions, edits) | live, on the Wispbyte server | `backup/whatsapp_server/` |
| Padelzone courts (Eversports): "check" and urgent search | on your iPhone (a-Shell + Shortcuts) | `backup/padelzone/` |

## The bot chat: five topics

With "Threaded Mode" switched on for the bot (BotFather Mini App → My bots → padelcheck → Bot Settings →
Threads Settings), the bot creates five topics by itself and every program posts into its own one:

| Topic | What comes there | Sound |
|---|---|---|
| Live alerts | Sun Set, PadelBlast, Zii Padel (new / registration open, free spot in a full event), Meetup, WhatsApp | yes |
| Plan my week | "Plan next week": Mon–Thu, start 18–20, 2 weeks, one line per evening (GitHub + iPhone) | yes |
| Urgent | quick choices, ONE live board per source (edited at every check), a short ping per NEW court | ping only |
| Tournaments | Padel-Austria tournaments | yes |
| Status & problems | the three pinned messages, problem notes, reminders, Mute menu | problems only |

Old messages tidy up by themselves (Telegram lets a bot delete only for 48 hours; older ones are shortened to one grey line):

| Message | Goes away when |
|---|---|
| overview, lists, summaries, help | a newer one of the same kind arrives |
| "new free court" ping | the court is booked or its start time has passed |
| WhatsApp game | the poster writes "voll", 1 hour after the game started, or the day is over; a post with no day or time after 24 hours |
| Sun Set, PadelBlast, Zii | the event is full (if it had room at the alert), cancelled, started, gone from the page or over |
| Tournament alert | none of its tournaments is open any more (closed, full or over) |

**🧹 Fresh start:** type `reset` in the chat and confirm. All five topics are deleted with everything in them
(whole topics have no 48-hour limit), made again empty, and the pinned messages come back. The Wispbyte server and
the iPhone find the new topics by themselves. "Clear history" in Telegram does not do this: it only clears your side.
After the fresh start the Plan, the tournaments list, all community events and the WhatsApp summary are shown once
(type `fill` to do that at any time). The iPhone's Padelzone plan: run its shortcut once.
Topics off (`[telegram] topics = false`, or Threaded Mode off): everything stays in the one chat, as before.

## The three pinned messages in Telegram

- **status** – a table in three groups (Courts · Events · Tournaments): each check, how long ago it ran and what
  it found; ⚠️ where something needs a look. Live alerts of Sun Set, PadelBlast and Zii are written again
  (silently) at every check with the current number of players.
- the **help** text after /start shrinks to one line after 10 minutes (`[bot] help_minutes`). It is never deleted:
  the bottom buttons belong to it. No other message carries the buttons, so removing old answers never hides them.
- **⏳ after a button tap** a waiting message shows what happens (got it · check started · clubs 3 of 8 🟩🟩🟩⬜…),
  and disappears when the answer is there. No progress for a while: "⚠️ looks stuck"; an error: "❌ did not work",
  both with 🔄 Try again.
- **renewals** always has ✅ WhatsApp opened and ✅ Logged in to Wispbyte: press them right after doing it (+14 days).
- **renewals** – what must be renewed when (GitHub token, Wispbyte login, WhatsApp on the spare phone),
  with links. Press ✅ after renewing; reminders come at 09:00 and disappear when you press ✅.
- **problems** – everything that is broken right now, in plain words with what to do. A new problem also
  sends one notification (held from 23:00 to 07:00) that disappears when the problem is solved.
  Two kinds are shown only here, without a notification, and disappear by themselves:
  🧪 **Tests failed** after an upload, and 🧩 **Update** – files from different updates (see `versions.txt`).

## Files

| File / folder | What it is |
|---|---|
| `sunset_events.py`, `tournaments.py`, `free_courts.py` | the three website checkers |
| `telegram_bot.py` | the Telegram bot: buttons, pinned messages, urgent search, mute, WhatsApp summary |
| `shared.py` | helpers used by all programs (settings, saving, Telegram, plain-English errors) |
| `config.toml` | **all settings** – edit it here on GitHub (pencil icon) |
| `versions.txt` | a stamp per code file, written with every update: the bot compares it with the files on GitHub, Wispbyte and the iPhone and shows a file that was not uploaded |
| `state/` | the bot's memory, written automatically – never edit or delete |
| `tests/` | safety checks, run after every upload ("Tests" in the Actions tab) |
| `backup/` | copies of code that runs elsewhere (Google script, Wispbyte server, iPhone script) – GitHub does not run it, only tests it |
| `.github/workflows/` | the automations: `sunset_events.yml`, `tournaments.yml`, `free_courts.yml`, `telegram_bot.yml`, `tests.yml` |

## Secrets (Settings → Secrets and variables → Actions)

`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `WISPBYTE_URL` (`http://<server address>:<port>`), `WISPBYTE_KEY`,
`MEETUP_EVENTS_URL`. Only with the optional encryption (below): `WISPBYTE_URL` = `https://…` and `WISPBYTE_FINGERPRINT`.

### Where the bot token lives (when you make a new one in BotFather, change it in ALL five places)

| # | Place | Name there |
|---|---|---|
| 1 | GitHub → Settings → Secrets and variables → Actions | `TELEGRAM_BOT_TOKEN` |
| 2 | Wispbyte → Files → `.env` | `TELEGRAM_TOKEN` and `TELEGRAM_BOT_TOKEN` |
| 3 | Wispbyte → Files → `secrets.json` | `TELEGRAM_TOKEN` (then press Restart) |
| 4 | iPhone → a-Shell → `padelzone/padelzone_secrets.json` | `token` (or run `python3 padelzone_check.py setup`) |
| 5 | script.google.com → Meetup project → Project settings → Script properties | `TELEGRAM_BOT_TOKEN` |

A place that still has the old token: Wispbyte shows in the problems message ("Telegram refuses its messages"),
the iPhone and Meetup show as "late" there.

**This repository is public.** Never write a token, key, chat id, server address or invite link into a
file here. They belong in the secrets above, in the Google script's Script properties, or on the server.

## Starting the automations (cron-job.org)

| Job | Workflow file | Schedule |
|---|---|---|
| Telegram bot | `telegram_bot.yml` | every minute |
| Sun Set events (also PadelBlast and Zii) | `sunset_events.yml` | every 5 minutes (the sites themselves are read every 15, not at night) |

URL: `https://api.github.com/repos/<user>/padel-watch/actions/workflows/<workflow file>/dispatches`,
method POST, body `{"ref":"main"}`, header `Authorization: Bearer <GitHub token>`.
Tournaments run hourly by themselves; court checks are started by the bot.
GitHub also starts the bot every 15 minutes by itself (backup). If cron-job.org stops (for example because the
GitHub token expired), the bot keeps working slowly and the pinned "problems" message says so.

## WhatsApp server (Wispbyte) – files on the server only

| File | What it is |
|---|---|
| `index.js`, `core.js`, `package.json` | the program (copies in `backup/whatsapp_server/`) |
| `secrets.json` (or host settings) | `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID`, `API_KEY` (= GitHub secret `WISPBYTE_KEY`), `PORT` |
| `tls_key.pem`, `tls_cert.pem` | only with `"HTTPS": true`: made at the first start – keep `tls_key.pem` private, never delete it |
| `group_links.json` | `{"<group id>@g.us": "https://chat.whatsapp.com/…", "<group name>": "…"}` |
| `settings.json` (optional) | `quiet_from`/`quiet_to` (Vienna hours, posts collected into one morning message), `weekdays`, `include_words`, `exclude_words`, `dedupe_similarity`, `weekday_from` (Mon–Fri only games starting at this hour or later, default 17) |
| `auth_info/`, `backup/` | the WhatsApp login and its daily copies – keep private |

WhatsApp alerts go into the "Live alerts" topic (the server reads the topic numbers from `state/topics.json`
here, no setting needed) and disappear when their game day is over (or 48 hours after they came).

Optional encryption: put `"HTTPS": true` into `secrets.json` and restart. The console then shows
`Fingerprint for the GitHub secret WISPBYTE_FINGERPRINT: AB:CD:…`; put that line into the GitHub secret
`WISPBYTE_FINGERPRINT` and change `WISPBYTE_URL` to `https://…`. Without it everything works over http as before.

If WhatsApp logs the bridge out: delete `auth_info`, restart, scan the QR code with the spare phone.
Log in to Wispbyte at least every 14 days, or the free server stops (the renewals message reminds you).

## Meetup (Google Apps Script)

Runs in Google, not here. Setup steps are at the top of `backup/meetup_google_script.gs`.
Add your Meetup groups to `GROUPS` in the script (the part after `meetup.com/`).
Run `sendAllPadelEventsNow` in the script to get all upcoming padel events at once.

## Padelzone on the iPhone (a-Shell)

Eversports does not allow automatic reading from GitHub, so `backup/padelzone/padelzone_check.py` runs on your iPhone
in the app a-Shell (folder "padelzone"), started by Shortcuts. Your bot token and chat id are in
`padelzone_secrets.json` next to it on the phone (made by `python3 padelzone_check.py setup`) – never upload that file.

| Shortcut | Command |
|---|---|
| Padelzone check | `python3 padelzone_check.py` – Mon–Thu, starts 18:00–20:00, next 14 days |
| Padelzone urgent ON | `python3 padelzone_check.py urgent on days=14 wd=1111000 from=17:00 to=20:30` (or your choice) |
| Padelzone urgent OFF | `python3 padelzone_check.py urgent off` |
| Padelzone urgent run | `python3 padelzone_check.py urgent` – started by the timers (every 30 min, 07:00–22:00) |
| (test) | `python3 padelzone_check.py day 03.12` – every court of one day, booked and free |

The urgent search also follows the Telegram buttons ("Urgent padel", "Stop urgent check", Mute) by reading
`state/urgent_settings.txt` from this repository. New courts with bookings (for example Hagenbrunn Indoor 8–10 when
they open) are reported once in the "check" message, so they can be added.

