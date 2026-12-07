"""Watches the Padel-Austria tournaments calendar (https://padel-austria.at/tournaments).

Keeps only events that match ALL of:
  - Bundesland: Wien
  - Level:      Starter
  - Wettbewerb: Offener Bewerb (Herren is excluded)
Only tournaments with OPEN registration that are NOT full are reported (registered < capacity;
the number in brackets is the waiting list). Mon-Fri only from 18:00; weekends and public holidays any time.
Sends a Telegram message for new such tournaments and when a tournament becomes open / gets a free spot.
MODE=report (button "Padel Austria events") sends the whole list of matching events now.
"""
import datetime as dt
import html
import json
import os
import pathlib
import re
import sys
import time

import free_courts as courts
import shared as W
from free_courts import BQ_OFF, BQ_ON, IT_OFF, IT_ON, TZ, WEEKDAY_NAMES, bold, heading, link, notify

URL = "https://padel-austria.at/tournaments"
MAX_PAGES = W.get("tournaments", "max_pages", 12)
STATE = W.state_file("tournaments.txt")
STATE_HEADER = "# v2"

STATES = set(W.get("tournaments", "states", ["Wien"]))        # settings: config.toml
LEVELS = set(W.get("tournaments", "levels", ["Starter"]))
KINDS = set(W.get("tournaments", "kinds", ["Offener Bewerb"]))
EVENING_FROM = W.minutes(W.get("tournaments", "evening_from", "18:00"), 18 * 60)   # Mon-Fri: only from this time
CONDITION_LINES = [
    f"📍 Region: {', '.join(sorted(STATES))}  ·  🎚 Level: {', '.join(sorted(LEVELS))}  ·  🏁 Type: {', '.join(sorted(KINDS))}",
    "🔓 Only open registrations that are not full",
    f"🕕 Mon-Fri: start from {EVENING_FROM // 60:02d}:{EVENING_FROM % 60:02d}  ·  🌴 weekends and public holidays: any time",
]

CAT = re.compile(r"^(Offener Bewerb|Herren|Damen|Mixed|Jugend)\s*-\s*([A-Za-zÄÖÜäöüß]+)$")
DATE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")
TIME = re.compile(r"\d{1,2}:\d{2}\s*[-–]\s*\d{1,2}:\d{2}")
SLOTS = re.compile(r"^(\d+)\s*/\s*(\d+)(?:\s*\((\d+)\))?$")
UUID_HREF = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


ALL_STATES = {"Wien", "Niederösterreich", "Oberösterreich", "Steiermark", "Tirol", "Kärnten",
              "Salzburg", "Vorarlberg", "Burgenland"}
MONTH = re.compile(r"^(Januar|Februar|März|April|Mai|Juni|Juli|August|September|Oktober|November|Dezember)\s+\d{4}$")


def split_lines(text):
    # Cells may be separated by newlines, tabs or several spaces: treat all of them as line breaks.
    return [x.strip() for l in text.splitlines() for x in re.split(r"\t+| {2,}", l) if x.strip()]


def card_status(block):
    """The registration button text: the line right after the spots (e.g. 'Anmeldung geschlossen')."""
    for j, l in enumerate(block):
        if SLOTS.match(l):
            for cand in block[j + 1:j + 3]:
                if (len(cand) <= 40 and not MONTH.match(cand) and not CAT.match(cand)
                        and not DATE.search(cand) and not TIME.search(cand)
                        and not re.match(r"^(‹|›|«|»|Zurück|Weiter|\d+$)", cand)):
                    return cand
            break
    return next((l for l in block if "anmeld" in l.lower()), "")


def parse_cards(text, anchors=()):
    """Page text -> list of event dicts. Every card contains one date line; the order of the
    other cells (venue, state, level, spots, status) does not matter."""
    lines = split_lines(text)
    dates = [i for i, l in enumerate(lines) if DATE.search(l) and not CAT.match(l)]
    starts = []
    for d in dates:
        prev = lines[d - 1] if d >= 1 else ""
        if d >= 2 and any(prev.endswith(f" - {st}") for st in ALL_STATES):
            starts.append((d - 2, d, prev))    # title, "Venue - State", date
        else:
            starts.append((d - 1, d, ""))      # title, date
    cards = []
    for n, (t, d, locline) in enumerate(starts):
        if t < 0:
            continue
        end = starts[n + 1][0] if n + 1 < len(starts) else len(lines)
        block = [l for l in lines[d:end] if not MONTH.match(l)]
        cat = next((CAT.match(l) for l in block if CAT.match(l)), None)
        sm = next((SLOTS.match(l) for l in block if SLOTS.match(l)), None)
        venue, state = "", None
        for st in ALL_STATES:                   # "PADELDOME Süßenbrunn - Wien"
            if locline.endswith(f" - {st}"):
                venue, state = locline[: -len(f" - {st}")].strip(), st
        if state is None:                       # state as a cell of its own
            state = next((l for l in block if l in ALL_STATES), None)
        status = card_status(block)
        if not (cat and sm and state):
            continue
        dd, mm, yy = map(int, DATE.search(lines[d]).groups())
        tm = next((TIME.search(x).group(0) for x in block[:3] if TIME.search(x)), "")
        skip = {cat.group(0), state, status}
        if not venue:
            venue = next((l for l in block[1:] if l not in skip and not SLOTS.match(l)
                          and not TIME.search(l) and not DATE.search(l)), "")
        cards.append({
            "title": lines[t],
            "date": dt.date(yy, mm, dd).isoformat(),
            "time": re.sub(r"\s*[-–]\s*", "-", tm),
            "venue": venue,
            "kind": cat.group(1),
            "level": cat.group(2),
            "state": state,
            "taken": int(sm.group(1)),
            "cap": int(sm.group(2)),
            "wait": int(sm.group(3) or 0),
            "status": status,
            "url": URL,
        })
    attach_links(cards, anchors)
    return cards


def attach_links(cards, anchors):
    """anchors: [(href, text)] of the page. Give every card the link of ITS tournament."""
    anchors = [(h, t) for h, t in anchors if UUID_HREF.search(h)]
    unique = list(dict.fromkeys(h for h, _ in anchors))
    if cards and len(unique) == len(cards):          # one link per card, same order
        for c, h in zip(cards, unique):
            c["url"] = h
        return
    # otherwise match by title; equal titles are matched in page order
    by_title = {}
    for h, t in anchors:
        for line in split_lines(t):
            seen = by_title.setdefault(line, [])
            if h not in seen:
                seen.append(h)
    used = {}
    for c in cards:
        hs = by_title.get(c["title"], [])
        i = used.get(c["title"], 0)
        if i < len(hs):
            c["url"] = hs[i]
            used[c["title"]] = i + 1


def matches(c):
    return c["state"] in STATES and c["level"] in LEVELS and c["kind"] in KINDS


def has_free(c):
    return c["taken"] < c["cap"]


def registration_open(c):
    """Open unless the button says it is closed (wording of open registrations varies)."""
    return not any(w in c["status"].lower() for w in ("geschlossen", "beendet", "abgelaufen"))


def easter(year):
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = (h + l - 7 * m + 114) % 31 + 1
    return dt.date(year, month, day)


def holiday_name(d):
    """Austrian public holiday (Feiertag) of this date, or None."""
    fixed = {(1, 1): "Neujahr", (1, 6): "Heilige Drei Könige", (5, 1): "Staatsfeiertag",
             (8, 15): "Mariä Himmelfahrt", (10, 26): "Nationalfeiertag", (11, 1): "Allerheiligen",
             (12, 8): "Mariä Empfängnis", (12, 25): "Christtag", (12, 26): "Stefanitag"}
    if (d.month, d.day) in fixed:
        return fixed[(d.month, d.day)]
    e = easter(d.year)
    moving = {1: "Ostermontag", 39: "Christi Himmelfahrt", 50: "Pfingstmontag", 60: "Fronleichnam"}
    delta = (d - e).days
    return moving.get(delta)


def start_minutes(c):
    m = re.match(r"(\d{1,2}):(\d{2})", c["time"])
    return int(m.group(1)) * 60 + int(m.group(2)) if m else 0


def day_ok(c):
    """Mon-Fri only from 18:00; weekends and public holidays any time."""
    d = dt.date.fromisoformat(c["date"])
    if d.weekday() >= 5 or holiday_name(d):
        return True
    return start_minutes(c) >= EVENING_FROM


def wanted(c):
    """Open registration, not full, and at a time that suits you."""
    return registration_open(c) and has_free(c) and day_ok(c)


def key_of(c):
    return "|".join(x.replace("|", "/") for x in (c["date"], c["time"], c["title"], c["venue"]))


def debug_dump(page, text):
    """Page 1 had no events: show what the browser really got (public page, no secrets)."""
    lines = split_lines(text)
    date_idx = [i for i, l in enumerate(lines) if DATE.search(l)]
    print("---- DEBUG v2: title:", page.title(), "| text length:", len(text),
          "| lines:", len(lines), "| lines with a dd.mm.yyyy date:", len(date_idx))
    if date_idx:
        lo = max(0, date_idx[0] - 4)
        print(f"-- lines {lo}..{lo + 45} (around the first date)")
        for i in range(lo, min(len(lines), lo + 45)):
            print(f"{i:03d}: {lines[i][:140]}")
    else:
        print("-- no date found. Last 50 lines:")
        for i in range(max(0, len(lines) - 50), len(lines)):
            print(f"{i:03d}: {lines[i][:140]}")
        print("-- cards present in the HTML? 'Anmeldung' count:",
              page.content().count("Anmeldung"), "| html length:", len(page.content()))
    print("---- END DEBUG")


def fetch_all(page):
    cards, hrefs = [], []
    for n in range(1, MAX_PAGES + 1):
        page.goto(f"{URL}?page={n}", wait_until="networkidle")
        page.wait_for_timeout(1500)
        text = page.inner_text("body")
        links = page.eval_on_selector_all("a[href]", "els => els.map(e => [e.href, e.innerText])")
        got = parse_cards(text, links)
        if not got and n == 1:
            page.wait_for_timeout(8000)          # the list may load late: look once more
            text = page.inner_text("body")
            links = page.eval_on_selector_all("a[href]", "els => els.map(e => [e.href, e.innerText])")
            got = parse_cards(text, links)
        print(f"Page {n}: {len(got)} events")
        PROGRESS.step(None, None, "", f"🔎 page {n} read · {len(cards) + len(got)} tournaments so far", force=n == 1)
        if not got:
            if n == 1:
                debug_dump(page, text)
            break
        cards += got
        time.sleep(1)
    return cards


PROGRESS = W.Progress("TOURNAMENTS", "padel_events")


def load_state():
    if not STATE.exists():
        return None
    lines = STATE.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].strip() != STATE_HEADER:
        return None
    out = {}
    for l in lines[1:]:
        k, sep, flag = l.rpartition("|")
        if sep and k:
            out[k] = flag == "1"
    return out


def save_state(cards):
    out = [STATE_HEADER] + [f"{key_of(c)}|{1 if wanted(c) else 0}" for c in cards]
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text("\n".join(out) + "\n", encoding="utf-8")


e = html.escape
RULES = (f"<i>🔎 your rules: {e(', '.join(sorted(STATES)))} · {e(', '.join(sorted(LEVELS)))} · "
         f"{e(', '.join(sorted(KINDS)))} · Mon–Fri from {EVENING_FROM // 60:02d}:{EVENING_FROM % 60:02d}, "
         f"weekends and holidays any time</i>")
WD = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def a(url, text):
    return f'<a href="{e(url or URL)}">{e(text)}</a>'


def people(c):
    """The numbers as the site writes them: '15 / 16 players · waiting list 1' (+ '🔴 full')."""
    out = f"{c['taken']} / {c['cap']} players"
    if c.get("wait"):
        out += f" · waiting list {c['wait']}"
    return out + (" · 🔴 full" if c["taken"] >= c["cap"] else "")


def time_text(c):
    return e(c.get("time", "").replace("-", "–"))


def alert_text(c, kind):
    """One tournament, same look as the other event alerts."""
    d = dt.date.fromisoformat(c["date"])
    head = "NEW TOURNAMENT" if kind == "new" else "SPOT FREE"
    lines = [f"🏆 <b>PADEL-AUSTRIA · {head}</b>", f"<b>{a(c['url'], c['title'])}</b>",
             f"📅 {WD[d.weekday()]} {d:%d.%m}" + (f" · <b>{time_text(c)}</b>" if c.get("time") else "")]
    if c.get("venue"):
        lines.append(f"📍 {a(c['url'], c['venue'])}")
    lines += [f"👥 {people(c)}", f"🎯 <i>{e(c['level'])} · {e(c['kind'])}</i>", "", RULES]
    return "\n".join(lines)


def entry(c):
    """One tournament in the list: 🏆 time · title / 👥 / 📍 / 🎯"""
    lines = ["🏆 " + (f"<b>{time_text(c)}</b> · " if c.get("time") else "") + a(c["url"], c["title"]),
             f"👥 {people(c)}"]
    if c.get("venue"):
        lines.append(f"📍 {a(c['url'], c['venue'])}")
    lines.append(f"🎯 <i>{e(c['level'])} · {e(c['kind'])}</i>")
    return "\n".join(lines)


MAX_MESSAGE = 3600      # Telegram allows 4096 characters; long lists are sent in several messages


FOLD_AFTER_DAYS = 14     # tournaments further away are folded ('show more' in Telegram)


def fold_later(blocks, ordered, now):
    """Blocks of tournaments more than FOLD_AFTER_DAYS away go into folded parts, each small enough for one
    message (so a long list never cuts a fold in half)."""
    limit = (now.date() if hasattr(now, "date") else now) + dt.timedelta(days=FOLD_AFTER_DAYS)
    near = [b for b, c in zip(blocks, ordered) if dt.date.fromisoformat(c["date"]) <= limit]
    far = blocks[len(near):] if len(blocks) == len(ordered) else []
    if not far:
        return blocks
    folds, cur = [], ""
    for b in far:
        if cur and len(cur) + len(b) > MAX_MESSAGE - 400:
            folds.append(cur)
            cur = ""
        cur += b + "\n"
    folds.append(cur)
    head = f"\n<i>📆 more than {FOLD_AFTER_DAYS} days away · tap to open</i>"
    return near + [head + "\n<blockquote expandable>" + f.strip("\n") + "</blockquote>" for f in folds]


def list_messages(good, total, now, head=None):
    """🏆 TOURNAMENTS · OPEN FOR YOU: one 📅 header per day, then the tournaments. -> [message texts]"""
    head = head or [f"🏆 <b>TOURNAMENTS · OPEN FOR YOU</b>",
                    f"<i>{len(good)} of {total} {e(', '.join(sorted(STATES)))} tournaments match your rules · "
                    f"checked {now:%H:%M}</i>"]
    blocks, last = [], None
    for c in sorted(good, key=lambda x: (x["date"], x["time"])):
        part = ""
        if c["date"] != last:
            d = dt.date.fromisoformat(c["date"])
            hol = holiday_name(d)
            tag = f"  <i>🎉 {e(hol)}</i>" if hol else ("  <i>🌴 weekend</i>" if d.weekday() >= 5 else "")
            part = f"\n📅 <b><u>{WD[d.weekday()]} {d:%d.%m}</u></b>{tag}\n"
            last = c["date"]
        blocks.append((part or "\n") + entry(c))
    if not good:
        blocks = ["\n⚪️ <i>no tournament matches your rules right now</i>"]
    blocks = fold_later(blocks, sorted(good, key=lambda x: (x["date"], x["time"])), now)
    msgs, cur = [], "\n".join(head)
    for b in blocks + ["\n" + RULES]:
        if len(cur) + len(b) > MAX_MESSAGE:
            msgs.append(cur)
            cur = "🏆 <i>(continued)</i>"
        cur += "\n" + b
    msgs.append(cur)
    return msgs


def build(cards, old, forced, now):
    """cards: all tournaments of your region / level / type.
    Returns {"alerts": [(key, text, url)], "list": [texts] or None}."""
    good = [c for c in cards if wanted(c)]
    first = old is None
    alerts = []
    if not first:
        for c in good:
            k = key_of(c)
            if k not in old:
                alerts.append((k, alert_text(c, "new"), c["url"]))
            elif not old[k]:
                alerts.append((k, alert_text(c, "spot"), c["url"]))
    if len(alerts) > MAX_SINGLE:            # many at once (e.g. a new season): one combined message instead
        keys = {k for k, _, _ in alerts}
        n = len(keys)
        head = [f"🏆 <b>PADEL-AUSTRIA · {n} NEW OR FREE TOURNAMENTS</b>", f"<i>checked {now:%H:%M}</i>"]
        texts = list_messages([c for c in good if key_of(c) in keys], len(cards), now, head)
        alerts = [(sorted(keys), t, URL) for t in texts]
    return {"alerts": alerts, "list": list_messages(good, len(cards), now) if (first or forced) else None}


MAX_SINGLE = 3      # up to this many new tournaments: one alert each; more: one combined message


def run(page=None, all_cards=None, now=None):
    now = now or dt.datetime.now(TZ)
    all_cards = all_cards if all_cards is not None else fetch_all(page)
    forced = os.environ.get("MODE", "").strip().lower() == "report"
    if not all_cards:
        print("Page looks empty or changed, the script may need a fix.")
        W.health_report("events", False, "no tournaments found on page 1", threshold=1 if forced else 2)
        sys.exit(2)
    W.health_report("events", True)
    cards = [c for c in all_cards if matches(c)]
    print(f"{len(all_cards)} events read, {len(cards)} match region/level/type.")
    from collections import Counter
    print("Registration texts seen:", dict(Counter(c["status"] or "(none)" for c in cards)))
    print(f"{sum(1 for c in cards if wanted(c))} pass all rules (open, not full, time).")
    old = load_state()
    if W.back_from_vacation("events"):
        old = None                     # back from vacation: only remember what is there, no weeks of old news
    good = {key_of(c) for c in cards if wanted(c)}
    sent = tidy_sent(load_json(SENT, []), good, now)
    msg = build(cards, old, forced, now)
    for key, text, url in msg["alerts"]:             # one alert per tournament; removed when it is closed / full / over
        mid = W.send(text, "tournaments", buttons=[[("Open booking page", url)]])
        if not mid:
            print("Telegram did not take the alert: the old state is kept, the next run sends it again.")
            sys.exit(3)
        keys = key if isinstance(key, list) else [key]
        sent.append({"mids": [mid], "keys": keys, "sent": W.now_utc().isoformat(timespec="seconds"),
                     "label": next((c["title"] for c in cards if key_of(c) == keys[0]), "tournament")
                     + (f" (+{len(keys) - 1})" if len(keys) > 1 else "")})
        time.sleep(1)
    if msg["list"]:
        mids = []
        for i, text in enumerate(msg["list"]):
            buttons = [[("🔄 Refresh", "t:list"), ("Open Padel-Austria", URL)]] if i == len(msg["list"]) - 1 else None
            mids.append(W.send(text, "tournaments", buttons=buttons, silent=True))
            time.sleep(1)
        mids = [m for m in mids if m]
        if not mids:
            print("Telegram did not take the list.")
            sys.exit(3)
        W.keep_last("tournaments_list", mids, file="state/last_tournaments.json")   # replaces the previous list
    SENT.write_text(json.dumps(sent, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    save_state(cards)


SENT = W.state_file("tournaments_sent.json")


def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def tidy_sent(sent, good, now):
    """Tournament alerts whose tournaments are all closed, full or over: deleted (or shortened after 48 h)."""
    keep = []
    for m in sent if isinstance(sent, list) else []:
        if any(k in good for k in m.get("keys", [])):
            keep.append(m)
            continue
        for mid in m.get("mids", []):
            W.retire(mid, m.get("sent"), f"<s>{html.escape(m.get('label', 'tournament'))}</s> · closed, full or over")
    return keep


def main():
    W.prepare_state()
    forced = os.environ.get("MODE", "").strip().lower() == "report"
    W.drop_old_alerts(SENT)             # hourly, also at night: alerts go after about 2 days (the 🏆 list stays)
    until = W.muted("events")
    if until and not forced:     # muted from the Telegram menu: the button still works, the hourly check waits
        print(f"Muted until {until.astimezone(TZ):%a %d.%m. %H:%M} Vienna time. Nothing checked, nothing saved.")
        return
    if not forced and W.night_pause():   # the 🏆 Refresh button still works at night
        print("Night pause (00:00-07:00): Padel-Austria is not read now, to spare their site.")
        return
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = W.launch_browser(p)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        # No page.route() here: it would switch off the browser cache, and their 400 KB code would be downloaded
        # again for every page of the list. Images are switched off in W.launch_browser.
        W.skip_extras(page)
        try:
            run(page)
        except Exception as exc:  # noqa: BLE001
            W.health_report("events", False, f"{type(exc).__name__}: {str(exc)[:80]}", threshold=1 if forced else 2)
            PROGRESS.fail(type(exc).__name__)
            raise
        except SystemExit as exc:
            if exc.code not in (0, None):
                PROGRESS.fail("the check stopped")
            else:
                PROGRESS.finish()
            raise
        else:
            PROGRESS.finish()                    # the list is there: the waiting message goes
        finally:
            browser.close()


if __name__ == "__main__":
    W.run_main("Padel-Austria tournaments", main)   # a crash is explained in plain words on GitHub
