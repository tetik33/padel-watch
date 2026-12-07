import datetime as dt
import html
import json
import os
import pathlib
import re
import sys
from zoneinfo import ZoneInfo

import shared as W

URL = W.get("sunset", "url", "https://sunsetpadel.at/events")   # settings: config.toml
SNAP = W.state_file("sunset_events.txt")
DETAILS = W.state_file("sunset_details.json")   # every event with date, time, place and spots
TZ = ZoneInfo("Europe/Vienna")


def set_output(name, value):
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as f:
        if "\n" in value:
            f.write(f"{name}<<EOF_{name.upper()}\n{value}\nEOF_{name.upper()}\n")
        else:
            f.write(f"{name}={value}\n")


def parse_events(text):
    """Returns {title: info} for the 'Upcoming Events' section, or None if the page looks wrong."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if len(lines) < 5 or "Upcoming Events" not in lines:
        return None
    start = lines.index("Upcoming Events")
    end = lines.index("Past Events", start) if "Past Events" in lines[start:] else len(lines)
    section = lines[start + 1:end]

    # Each event: title, date line, location, description, "N / M participants", price.
    date_idx = [
        i for i in range(1, len(section))
        if "(Austria)" in section[i] and " at " in section[i]
    ]
    events = {}
    for n, i in enumerate(date_idx):
        stop = date_idx[n + 1] - 1 if n + 1 < len(date_idx) else len(section)
        info = {
            "when": section[i].split(" (Austria)")[0].strip(),
            "where": "",
            "count": None,
            "cap": None,
            "price": "",
        }
        if i + 1 < stop and len(section[i + 1]) <= 60:
            info["where"] = section[i + 1]
        for j in range(i + 1, stop):
            m = re.search(r"(\d+)\s*/\s*(\d+)\s*participants", section[j])
            if m:
                info["count"], info["cap"] = int(m.group(1)), int(m.group(2))
                if j + 1 < stop and re.match(r"^[\d.,]+\s*€$", section[j + 1]):
                    info["price"] = section[j + 1]
                break
        events[section[i - 1]] = info
    return events


def load_old():
    """Previous snapshot: lines look like 'Title | 20 / 45'. None on the first run."""
    if not SNAP.exists():
        return None
    old = {}
    for l in SNAP.read_text(encoding="utf-8").splitlines():
        if not l.strip():
            continue
        t, _, rest = l.partition(" | ")
        m = re.match(r"(\d+) / (\d+)", rest)
        old[t] = (int(m.group(1)), int(m.group(2))) if m else None
    return old


MAX_EVENT_LINES = 40
# "full" (default): a spot alert only when a FULL event gets a free spot (someone left, or places were added).
# "any": an alert whenever the number of participants goes down (the old behaviour, many small alerts).
SPOT_ALERTS = W.get("sunset", "spot_alerts", "full")
EVERY_MIN = W.get("sunset", "every_min", 5)            # read the page at most this often
DOWN_EVERY_MIN = W.get("sunset", "down_every_min", 60)  # ... and only this often while it cannot be read
DOWN_AFTER = W.get("sunset", "down_after", 3)
LAST_FILE = W.state_file("sunset_last.txt")             # time of the last read
# The events page fills itself from this small data file (5.8 KB instead of 148 KB for the whole page,
# and 1 call on their server instead of 3). If it ever fails or looks different, the page is read as before.
DATA_URL = W.get("sunset", "data_url", "https://sunsetpadel.at/.netlify/functions/events")
HIDDEN = {"DRAFT", "ARCHIVED", "DELETED", "HIDDEN", "UNPUBLISHED"}


def _when(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        d = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)).astimezone(TZ)


def _price(value):
    if isinstance(value, bool) or value in (None, ""):
        return ""
    if isinstance(value, str) and re.fullmatch(r"\s*\d+(?:[.,]\d+)?\s*", value):   # "20" -> 20
        value = float(value.replace(",", "."))
    if isinstance(value, (int, float)):
        return (f"{value:g}" if float(value).is_integer() else f"{value:.2f}".replace(".", ",")) + " €"
    return str(value).strip()


def events_from_data(data, now=None):
    """{title: info} like parse_events, from the data file. None when it does not look like the events list."""
    now = (now or W.now_utc()).astimezone(TZ)
    items = data
    if isinstance(data, dict):
        items = next((v for k in ("events", "data", "items") if isinstance(v := data.get(k), list)), None)
    if not isinstance(items, list):
        return None
    good = [x for x in items if isinstance(x, dict) and isinstance(x.get("title"), str) and _when(x.get("date"))]
    if items and not good:
        return None                                   # entries without title or date: the format changed
    events = {}
    for x in sorted(good, key=lambda x: _when(x["date"])):
        start, end = _when(x["date"]), _when(x.get("endDate"))
        if start < now or str(x.get("status") or "").upper() in HIDDEN:
            continue
        pub = _when(x.get("publishAt"))
        if pub and pub > now:                         # not shown on the website yet
            continue
        count = (x.get("_count") or {}).get("participants") if isinstance(x.get("_count"), dict) else None
        cap = x.get("maxParticipants")
        where = x.get("location")
        if isinstance(where, dict):
            where = where.get("name") or ""
        events[x["title"].strip()] = {
            "when": f"{start:%A} {start.day} {start:%B} at {start:%H:%M}" + (f" - {end:%H:%M}" if end else ""),
            "where": str(where or "").strip()[:60],
            "count": count if isinstance(count, int) else None,
            "cap": cap if isinstance(cap, int) else None,
            "price": _price(x.get("price")),
        }
    return events


def read_data():
    """The events from the data file, or None (then the page is read with a browser as before)."""
    import urllib.request
    try:
        req = urllib.request.Request(DATA_URL, headers={"Accept": "application/json",
                                                        "User-Agent": "padel-watch (checks every 15 min)"})
        with urllib.request.urlopen(req, timeout=30) as r:
            events = events_from_data(json.loads(r.read().decode("utf-8")))
    except Exception as exc:  # noqa: BLE001
        print(f"Data file not readable ({type(exc).__name__}): reading the page instead.")
        return None
    if events is None:
        print("Data file looks different: reading the page instead.")
    return events


def read_gap(fails):
    """Minutes between two reads: longer while the site is down, so we do not add to its traffic."""
    return DOWN_EVERY_MIN if fails >= DOWN_AFTER else EVERY_MIN


def due(now, fails=0):
    """True when the last read is old enough (the workflow itself runs every 5 minutes)."""
    try:
        last = dt.datetime.fromisoformat(LAST_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return True
    return (now - last).total_seconds() >= read_gap(fails) * 60 - 30
CONDITIONS = ("new event · a full event gets a free spot" if SPOT_ALERTS != "any"
              else "new event · fewer participants than before")


def event_line(title, e):
    c, cap = e["count"], e["cap"]
    return f"{title} ({c} / {cap} participants)" if c is not None else title


def spot_change(old, count, cap):
    """The alert line for a freed spot, or None. old = (count, cap) from the last run."""
    if old is None or count is None or cap is None:
        return None
    oc, ocap = old
    if SPOT_ALERTS == "any":
        return f"🔻 {oc} -> {count} / {cap}" if count < oc else None
    if oc >= ocap and count < cap:                 # it was full, now there is room
        free = cap - count
        why = f"{ocap} -> {cap} places" if cap > ocap else f"{oc} -> {count} participants"
        return f"🟢 {free} spot{'s' if free > 1 else ''} free ({count} / {cap}, {why})"
    return None


def build_changes(events, old, now=None):
    """Returns (title, message) or None when nothing worth an alert changed.

    Layout: checking time and conditions, then the changes (new events,
    free spots in full events), then all other current events, then a data check.
    """
    now = now or dt.datetime.now(TZ)
    new_lines, spot_lines, changed = [], [], set()
    for t, e in events.items():
        if t not in old:
            new_lines.append("🆕 " + event_line(t, e))
            changed.add(t)
            continue
        line = spot_change(old[t], e["count"], e["cap"])
        if line:
            spot_lines.append(f"{t}: {line}")
            changed.add(t)
    if not new_lines and not spot_lines:
        return None

    others = [event_line(t, e) for t, e in events.items() if t not in changed]
    sections = ["\n".join([
        f"🕒 Execution time of the agent: {now:%d.%m.%Y %H:%M}",
        f"📋 Conditions for notification: {CONDITIONS}",
    ])]
    if new_lines:
        sections.append("\n".join(["🆕 NEW EVENTS SINCE LAST RUN", ""] + new_lines))
    if spot_lines:
        head = "🟢 FREE SPOTS IN FULL EVENTS" if SPOT_ALERTS != "any" else "🔻 PARTICIPANTS DOWN SINCE LAST RUN"
        sections.append("\n".join([head, ""] + spot_lines))
    if others:
        sections.append("\n".join(["♻️ OTHER CURRENT EVENTS (no change)", ""] + others))
    sections.append("\n".join([
        "🔎 EVENTS CHECKED",
        "",
        f"{len(events)} upcoming events read from sunsetpadel.at/events (last run: {len(old)})",
    ]))

    parts = []
    if new_lines:
        parts.append(f"{len(new_lines)} new event" + ("s" if len(new_lines) > 1 else ""))
    if spot_lines:
        parts.append(f"{len(spot_lines)} event" + ("s" if len(spot_lines) > 1 else "") + " with a free spot")
    title = "Sun Set Padel: " + ", ".join(parts)

    message = "\n\n".join(sections)
    lines = message.split("\n")
    if len(lines) > MAX_EVENT_LINES + 12:
        message = "\n".join(lines[:MAX_EVENT_LINES + 12]) + "\n..."
    return title, message


SENT_FILE = W.state_file("sunset_messages.json")    # alerts sent: removed when their day is over


def event_day(title, e, today):
    """The day of an event from its date line or title ('Ladies Night 03.12'), or None."""
    months = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
              "november", "december"]
    m = re.search(r"\b(\d{1,2})\s+(" + "|".join(months) + r")\b", (e.get("when") or "").lower())
    if m:                                         # "Saturday 5 December at 09:00 - …"
        try:
            d = dt.date(today.year, months.index(m.group(2)) + 1, int(m.group(1)))
            return d if d >= today - dt.timedelta(days=30) else d.replace(year=d.year + 1)
        except ValueError:
            pass
    for text in (e.get("when", ""), title):
        m = re.search(r"\b(\d{1,2})\.(\d{1,2})\.?(\d{4})?", text or "")
        if m:
            try:
                d = dt.date(int(m.group(3) or today.year), int(m.group(2)), int(m.group(1)))
                return d if m.group(3) or d >= today - dt.timedelta(days=30) else d.replace(year=d.year + 1)
            except ValueError:
                pass
    return None


WHEN_RE = re.compile(r"^\w+\s+(\d{1,2})\s+(\w+)\s+at\s+(\d{1,2}:\d{2})\s*-\s*(\d{1,2}:\d{2})$")


def when_line(t, e):
    """'📅 Sat 12.12 · <b>17:15–21:00</b>' (events over several days: as the page writes it)."""
    when = (e.get("when") or "").strip()
    m = WHEN_RE.match(when)
    day = event_day(t, e, dt.datetime.now(TZ).date())
    if m and day:
        return f"📅 {day:%a %d.%m} · <b>{m.group(3)}–{m.group(4)}</b>"
    return f"📅 {html.escape(when)}" if when else ""


def alert_text(kind, t, e, note="", updated=None):
    """The alert; at every check it is written again with the current number of players (silent edit)."""
    c, cap = e.get("count"), e.get("cap")
    people = f"👥 {c} / {cap} participants" + (" · 🔴 full" if c >= cap else "") if c is not None and cap else ""
    price = W.euro(e.get("price"))
    place = " · ".join(x for x in (html.escape(e.get("where") or ""), f"💶 {price}" if price else "") if x)
    body = ["🟩 <b>SUN SET · " + ("SPOT FREE" if kind == "spot" else "NEW EVENT") + "</b>",
            f'<b><a href="{html.escape(e.get("url") or URL)}">{html.escape(t)}</a></b>', when_line(t, e),
            f"📍 {place}" if place else "", people, note,
            f"<i>🔄 updated {updated:%H:%M}</i>" if updated else ""]
    return "\n".join(x for x in body if x)


def alert_items(events, old):
    """One short message per event that is new or got a free spot: [(label, html text, day, kind)]."""
    out, today = [], dt.datetime.now(TZ).date()
    for t, e in events.items():
        c, cap = e["count"], e["cap"]
        if t not in old:
            kind, note = "new", ""
        elif spot_change(old[t], c, cap):
            oc, ocap = old[t]
            kind, note = "spot", f"<i>it was full ({ocap} → {cap} places)</i>" if cap > ocap else "<i>it was full</i>"
        else:
            continue
        out.append((t, alert_text(kind, t, e, note), event_day(t, e, today), kind))
    return out


def update_counts(sent, events, now=None):
    """Alerts still shown: written again (silently) when the number of players changed since."""
    now = now or dt.datetime.now(TZ)
    keep = []
    for m in sent:
        e = events.get(m.get("label"))
        if m.get("marked"):                            # filled up: stays as one '⛔ full' line
            keep.append(m)
            continue
        if e and e.get("count") is not None and e.get("count") != m.get("count"):
            ok = W.edit(m["mid"], alert_text(m.get("kind", "new"), m["label"], e, updated=now),
                        buttons=[[("Book on sunsetpadel.at", e.get("url") or URL)]])
            if not ok:
                continue                               # the message is gone (deleted in Telegram)
            m["count"] = e["count"]
        keep.append(m)
    return keep


def event_over(e, day, now, was_full=False):
    """'full' / 'over' when the alert is not useful any more (full only counts when it had room at the alert)."""
    if not was_full and e.get("count") is not None and e.get("cap") and e["count"] >= e["cap"]:
        return "full"
    m = re.search(r"\bat\s+(\d{1,2}):(\d{2})", e.get("when") or "")
    if m and day == now.date().isoformat() and int(m.group(1)) * 60 + int(m.group(2)) <= now.hour * 60 + now.minute:
        return "over"
    return ""


def full_line(label, e):
    """'🟩 <s>Perfect Match</s> · Thu 17.12 · The Dome Stadlau · ⛔ full' (an alert whose event filled up)."""
    title = re.sub(r"\s+\d{1,2}\.\d{1,2}\.?$", "", label).strip() or label
    day = event_day(label, e, dt.datetime.now(TZ).date()) if e else None
    parts = [f"🟩 <s>{html.escape(title)}</s>", f"{day:%a %d.%m}" if day else "",
             html.escape((e or {}).get("where") or ""), "⛔ full"]
    return " · ".join(p for p in parts if p)


def tidy_sent(today, events=None, now=None):
    """Alerts that are not useful any more (event over, started, full or gone from the page): deleted
    (or shortened when Telegram no longer allows deleting)."""
    try:
        sent = json.loads(SENT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sent = []
    keep = []
    for m in sent if isinstance(sent, list) else []:
        why = "over" if m.get("day") and m["day"] < today.isoformat() else ""
        if not why and events:
            e = events.get(m.get("label"))
            why = "no longer listed" if e is None else event_over(e, m.get("day"), now or dt.datetime.now(TZ), m.get("was_full"))
        if why == "full":
            # Filled up: kept as one line (so you see what you missed and know it when a spot frees up);
            # it goes with the other alerts after about 2 days, or when the event is over.
            if not m.get("marked"):
                W.edit(m.get("mid"), full_line(m.get("label", "Sun Set event"), e), buttons=[])
                m["marked"] = True
            keep.append(m)
        elif why:
            W.retire(m.get("mid"), m.get("sent"), f"<s>{html.escape(m.get('label', 'Sun Set event'))}</s> · {why}")
        else:
            keep.append(m)
    return keep


def save_sent(sent):
    SENT_FILE.parent.mkdir(exist_ok=True)
    SENT_FILE.write_text(json.dumps(sent, indent=1) + "\n", encoding="utf-8")


def send_alert(title, text, url=None):
    """Sends one alert into the Live alerts topic, with a button to the events page.
    Returns its message id, True when Telegram is not set up (only printed), or None when it failed."""
    if not (os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID")):
        print("Telegram is not configured, alert only printed:\n" + text)
        return True
    return W.send(text[:4000], "alerts", buttons=[[("Book on sunsetpadel.at", url or URL)]])


LAST_TITLE = ""


def describe_page(text):
    """What the page showed, for the log, when no events were found (public text only)."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    low = text.lower()
    hint = next((name for key, name in (("just a moment", "a 'checking your browser' page (bot protection)"),
                                        ("cloudflare", "a Cloudflare page"), ("captcha", "a captcha"),
                                        ("access denied", "'access denied'"), ("403", "an error 403"),
                                        ("maintenance", "a maintenance page"), ("wartung", "a maintenance page"),
                                        ("upcoming events", "the events page, but without events"))
                 if key in low), None)
    return (f"page title: {LAST_TITLE!r} · {len(text)} characters · {len(lines)} lines"
            + (f" · looks like {hint}" if hint else "")
            + "\nfirst lines: " + " | ".join(lines[:12])[:600])


LINKS = []     # [(text, href)] of the page, filled by read_page


def event_link(title, links=None):
    """The event's own page (a link whose text contains the title), else the events page."""
    t = title.lower().strip()
    found = [h for text, h in (LINKS if links is None else links)
             if h and t and t in (text or "").lower() and h.split("#")[0].rstrip("/") != URL.rstrip("/")
             and h.startswith("http")]
    found.sort(key=lambda h: ("event" not in h.lower(), len(h)))
    return found[0] if found else URL


def read_page():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = W.launch_browser(p)
        try:
            page = browser.new_page()
            # Skip images, fonts and videos: we only need the text, and this
            # keeps the load on the website small.
            page.route(
                "**/*",
                lambda route: route.abort()
                if route.request.resource_type in ("image", "font", "media")
                else route.continue_(),
            )
            # A connection or certificate hiccup on the website's side is retried once after 20 seconds.
            # Certificate errors are never ignored: a page with a wrong certificate is not read.
            for attempt in (1, 2):
                try:
                    page.goto(URL, wait_until="networkidle")
                    break
                except Exception as exc:  # noqa: BLE001
                    if attempt == 2 or "net::ERR_" not in str(exc):
                        raise
                    print(f"Website did not load ({str(exc).splitlines()[0][:90]}), trying again in 20 s.")
                    page.wait_for_timeout(20000)
            # The events are filled in a moment after the page itself: wait until they are there
            # (at most 20 seconds), instead of a fixed 3 seconds.
            try:
                page.wait_for_function("document.body && /participants/i.test(document.body.innerText)",
                                       timeout=20000)
            except Exception:  # noqa: BLE001
                print("No 'participants' text after 20 s.")
            page.wait_for_timeout(1000)
            text = page.inner_text("body")
            try:                                   # every link on the page: each event's own page, if it has one
                LINKS[:] = page.eval_on_selector_all(
                    "a[href]", "els => els.map(e => [(e.innerText || '').slice(0, 300), e.href])")
            except Exception:  # noqa: BLE001
                LINKS[:] = []
            global LAST_TITLE
            LAST_TITLE = page.title()
            return text
        finally:
            browser.close()


def main():
    W.prepare_state()
    until = W.muted("sunset")
    if until:   # muted from the Telegram menu: nothing is checked or saved, so you get the news after the mute
        print(f"Muted until {until.astimezone(TZ):%a %d.%m. %H:%M} Vienna time. Nothing checked.")
        set_output("changed", "false")
        return
    W.drop_old_alerts(SENT_FILE)        # every 5 minutes, also at night: alerts go after about 2 days
    now = W.now_utc()
    h = W.health_read("sunset")
    fails = h["fails"] if h else 0
    if os.environ.get("SUNSET_READ_GAP") == "1" and W.night_pause(now):     # set only in the workflow
        print("Night pause (00:00-07:00): Sun Set is not read now, to spare their site.")
        set_output("changed", "false")
        return
    if os.environ.get("SUNSET_READ_GAP") == "1" and not due(now, fails):
        print(f"Read less than {read_gap(fails)} min ago" + (" (site down: hourly)" if fails >= DOWN_AFTER else "")
              + ". Nothing checked this time.")
        set_output("changed", "false")
        return
    LAST_FILE.parent.mkdir(exist_ok=True)
    LAST_FILE.write_text(now.isoformat(timespec="seconds") + "\n", encoding="utf-8")
    events = read_data()
    if events is not None:
        print(f"Read from the data file: {len(events)} upcoming events.")
    else:
        try:
            text = read_page()
        except Exception as exc:  # noqa: BLE001
            W.health_report("sunset", False, f"{type(exc).__name__}: {str(exc)[:80]}")
            raise
        events = parse_events(text)
    if events is None:
        # Fail loudly (a failed run is marked in the status message) if the page looks broken.
        print("Page looks empty or changed, the script may need a fix.")
        print("What the page showed -> " + describe_page(text))
        W.health_report("sunset", False, "no events found on the page")
        sys.exit(2)
    W.health_report("sunset", True)
    for t, e in events.items():
        e["url"] = event_link(t)
    print(f"Own event links found: {sum(1 for e in events.values() if e['url'] != URL)} of {len(events)}")

    old = load_old()
    if W.back_from_vacation("sunset"):
        old = None                     # back from vacation: only remember what is there, no weeks of old news
    out = []
    for t, e in events.items():
        out.append(f"{t} | {e['count']} / {e['cap']}" if e["count"] is not None else f"{t} | ?")

    def save_snapshot():
        SNAP.parent.mkdir(exist_ok=True)
        SNAP.write_text("\n".join(out) + "\n", encoding="utf-8")
        # the full details, for the "🎾 Community events" list of the bot
        today = dt.datetime.now(TZ).date()
        details = {t: {**e, "day": (event_day(t, e, today) or dt.date.min).isoformat()} for t, e in events.items()}
        DETAILS.write_text(json.dumps(details, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")

    if old is None:
        save_snapshot()
        print("First run: baseline saved, no alert.")
        set_output("changed", "false")
        return

    sent = update_counts(tidy_sent(dt.datetime.now(TZ).date(), events), events)
    result = build_changes(events, old)
    if result:
        title, message = result
        print(title)
        print(message)
        # The new list is saved only AFTER Telegram took the alerts: if sending fails, the next run tries again.
        for label, text, day, kind in alert_items(events, old):
            mid = send_alert(label, text, (events.get(label) or {}).get("url"))
            if not mid:
                save_sent(sent)
                set_output("changed", "false")
                print("Telegram did not take the alert. The old list is kept, so the next run sends it again.")
                sys.exit(3)
            if mid is not True:
                e = events.get(label) or {}
                sent.append({"mid": mid, "day": day.isoformat() if day else "", "label": label,
                             "kind": kind, "count": e.get("count"),
                             "was_full": bool(e.get("count") is not None and e.get("cap") and e["count"] >= e["cap"]),
                             "sent": W.now_utc().isoformat(timespec="seconds")})
        set_output("changed", "true")
    else:
        print("No changes worth an alert. Events listed:", len(events))
        set_output("changed", "false")
    save_sent(sent)
    save_snapshot()


if __name__ == "__main__":
    W.run_main("Sun Set events", main)   # a crash is explained in plain words on GitHub