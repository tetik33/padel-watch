"""Padelzone on your iPhone (a-Shell): "Check all options" and "Urgent padel", like the Telegram bot.

    python3 padelzone_check.py setup                once: asks for your bot token and chat id
    python3 padelzone_check.py                      Check all options (full list, Mon-Thu, start 18:00-20:00)
    python3 padelzone_check.py urgent on            start the urgent search (next 3 days, any day, any time)
    python3 padelzone_check.py urgent on days=7 wd=1111000 from=18 to=20
                                                    ... next 7 days, Mon-Thu, latest start 20:00
    python3 padelzone_check.py urgent on days=14 wd=1111000 from=17:00 to=20:30
                                                    ... exact times are fine too
    python3 padelzone_check.py urgent               scheduled run: sends a message only when something NEW is free
    python3 padelzone_check.py urgent off           stop the urgent search
    python3 padelzone_check.py day 03.12            test: every court of one day, booked and free times

Urgent ends by itself after 48 hours and is quiet from 23:00 to 07:00.
The scheduled run also follows the Telegram bot: "🚨 Urgent padel" there switches this search on
with the same settings, "🛑 Stop urgent check" switches it off, Mute pauses it (see FOLLOW_TELEGRAM).
The token and chat id are stored in padelzone_secrets.json next to this file (never in this file).
Never upload or send padelzone_secrets.json to anyone.
"""
import datetime as dt
import html
import json
import time
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

import requests

# ================================================================================================
# YOUR SETTINGS
# ================================================================================================
# Bot token and chat id: run "python3 padelzone_check.py setup" once (saved in padelzone_secrets.json).

# "Check all options"
WEEKDAYS = {0, 1, 2, 3}                        # Mon=0 ... Sun=6  ->  Mon-Thu
START_TIMES = ["18:00", "18:30", "19:00", "19:30", "20:00"]
DURATION_MIN = 120                             # a court must be free this long
DAYS_AHEAD = 14                                # today + 14 days

# "Urgent padel" defaults (change them with: urgent on days=.. wd=.. from=.. to=..)
URGENT_DAYS = 3
URGENT_FIRST = "07:00"
URGENT_LAST = "21:30"
URGENT_MAX_HOURS = 48
QUIET_FROM, QUIET_TO = 23, 7                   # no urgent checks from 23:00 to 07:00

# Follow the Telegram bot's "Urgent padel" switch (a public file in your GitHub repo, no secrets in it)
FOLLOW_TELEGRAM = True
TELEGRAM_FLAG_URL = "https://raw.githubusercontent.com/tetik33/padel-watch/main/state/urgent_settings.txt"
# The topics (tabs) of the bot chat: the bot writes their numbers there. Without it, messages go to the normal chat.
TOPICS_URL = "https://raw.githubusercontent.com/tetik33/padel-watch/main/state/topics.json"

# name, postcode, Eversports booking page, facility, courts (indoor doubles only: outdoor and singles left out)
LOCATIONS = [
    ("Padelzone Sporthotel", "1030", "https://www.eversports.at/sb/padelzone-wien-or-vienna-sporthotel",
     84958, [116220, 116221, 116222, 116223, 116224]),
    ("Padelzone Floridsdorf", "1210", "https://www.eversports.at/sb/padelzone-wien-or-floridsdorf-powered-by-cupra",
     78472, [99442, 99443, 99444, 99445]),       # indoor 1-4 (98662-98665 = outdoor 1-3 + single, left out)
    ("Smash Leopoldau", "1210", "https://www.eversports.at/sb/smash-leopoldau",
     85725, [118096, 118097, 118098, 118099]),   # Platz 1-4 (opens 14.12.2026)
]
# New venues whose Eversports numbers are not known yet: the script finds the facility on the booking page and
# the courts from their bookings, and remembers them (padelzone_state.json). A court without any booking in
# the week is counted as free. Days before the opening are not checked.
AUTO = {}
# Clubs that open later: days before the opening are not checked (facility: first day)
OPENS = {85725: "2026-12-14"}                       # Smash Leopoldau
FAR_LOCATIONS = [  # farther away: listed at the end, never start an urgent message on their own
    ("Padelzone Wienerberg", "1100", "https://www.eversports.at/sb/padelzone-wien-or-candc-wienerberg",
     77636, [90282, 90283]),                                   # 91073 = single court
    ("Padelzone Hagenbrunn", "2102", "https://www.eversports.at/sb/padelzone-hagenbrunn-or-sport-koenig",
     78898, [100400, 100401, 100402, 100403, 100404, 100405, 100406]),   # 100407 = single court
    ("Padelzone Stockerau", "2000", "https://www.eversports.at/sb/padelzone-stockerau",
     85272, [117107, 117108, 117109, 117110]),
]
# Courts left out on purpose (outdoor, singles). Any OTHER court with bookings is reported once as "new":
# that is how Hagenbrunn Indoor 8-10 ("coming soon" today) will show up when they open.
LEFT_OUT = {78472: {98662, 98663, 98664, 98665}, 77636: {91073}, 78898: {100407}}
# Closing time per facility when it is not midnight (no 2h block may end after it)
CLOSES = {77636: "23:00"}                          # Wienerberg closes at 23:00
# ================================================================================================

FOLDER = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(FOLDER, "padelzone_state.json")
SECRETS_FILE = os.path.join(FOLDER, "padelzone_secrets.json")
NUMBERS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣"]
WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
USER_AGENT = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_6 like Mac OS X) AppleWebKit/605.1.15 "
              "(KHTML, like Gecko) Version/18.6 Mobile/15E148 Safari/604.1")
NOTHING = "nothing free for set booking conditions"
ALL = [(False,) + l for l in LOCATIONS] + [(True,) + l for l in FAR_LOCATIONS]


# ---- text helpers (Telegram HTML) -------------------------------------------------------------
def esc(text):
    return html.escape(str(text), quote=False)


def bold(text):
    return f"<b>{text}</b>"


def heading(text):
    return f"<b><u>{esc(text)}</u></b>"


def link(name, url):
    return f'<a href="{esc(url)}">{esc(name)}</a>'


def hm(minutes):
    return "24:00" if minutes >= 1440 else f"{minutes // 60:02d}:{minutes % 60:02d}"


def to_min(value):
    digits = str(value).replace(":", "").zfill(4)
    return int(digits[:2]) * 60 + int(digits[2:4])


def merge(spans):
    out = []
    for s, e in sorted(spans):
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out


def span_text(s, e):
    return f"{hm(s)}-{hm(e)}" + (f" ({(e - s) / 60:g}h free)" if e - s > DURATION_MIN else "")


def full_name(i):
    far, name, plz, url, *_ = ALL[i]
    return f"{name} ({plz})"


def short_name(i):
    return "{} {} ({})".format(NUMBERS[i], ALL[i][1].replace("Padelzone ", ""), ALL[i][2])


def weekday_text(days):
    days = sorted(days)
    if len(days) == 7:
        return "any day"
    names = [WEEKDAY_NAMES[i][:3] for i in days]
    if len(days) > 1 and days == list(range(days[0], days[-1] + 1)):
        return f"{names[0]}-{names[-1]}"
    return ", ".join(names)


def day_label(d):
    return f"{WEEKDAY_NAMES[d.weekday()][:3]} {d:%d.%m}"


# ---- reading Eversports -----------------------------------------------------------------------
def make_session():
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT, "Accept": "*/*",
                      "Accept-Language": "de-AT,de;q=0.9,en;q=0.8", "Referer": "https://www.eversports.at/"})
    try:
        s.get("https://www.eversports.at/", timeout=15)
    except Exception as exc:  # noqa: BLE001
        print(f"Homepage not loaded ({exc.__class__.__name__})")
    return s


FIELDS = set()   # field names Eversports sent (shown by the "day" test)
OTHER = {}       # facility -> {court id: [(date, start)]} bookings on courts the script does not check


def booked_week(session, facility, courts, start_date, every_court=False):
    """One request = one week (7 days from start_date). Returns ({(date_iso, court): [(start, end)]}, dates seen).
    every_court=True asks without a court list (the "day" test uses it to find courts that are not checked yet)."""
    params = ([("facilityId", facility)] + ([] if every_court else [("courts[]", c) for c in courts])
              + [("startDate", start_date.isoformat())])
    r = session.get("https://www.eversports.at/api/slot?" + urllib.parse.urlencode(params),
                    headers={"X-Requested-With": "XMLHttpRequest"}, timeout=15)
    if r.status_code != 200:
        raise RuntimeError(f"status {r.status_code}")
    raw = r.json().get("slots", [])
    slots = raw.get("slots", []) if isinstance(raw, dict) else raw if isinstance(raw, list) else []
    starts, ends, seen = {}, {}, set()
    for slot in slots:
        if isinstance(slot, dict):
            FIELDS.update(slot.keys())
        if isinstance(slot, dict) and {"date", "court", "start"} <= slot.keys():
            seen.add(slot["date"])
            if slot["court"] not in courts:
                OTHER.setdefault(facility, {}).setdefault(slot["court"], []).append((slot["date"], to_min(slot["start"])))
            if slot["court"] in courts or every_court:
                t = to_min(slot["start"])
                starts.setdefault((slot["date"], slot["court"]), []).append(t)
                if slot.get("end"):
                    end = to_min(slot["end"])
                    ends[(slot["date"], slot["court"], t)] = end if end > t else 1440
    booked = {}
    for key, times in starts.items():
        step = 30 if any(t % 60 for t in times) else 60          # 30-min grid if any booking starts at :30
        booked[key] = [(t, ends.get(key + (t,), t + step)) for t in times]
    return booked, seen


def booked_slots(session, facility, courts, start_date, days=DAYS_AHEAD, every_court=False):
    """{(date_iso, court): [(start, end), ...]} of the BOOKED times for all days asked.
    Eversports answers one week per request, so longer ranges are read week by week."""
    booked, seen, offset = {}, set(), 0
    while offset < days:
        week, week_seen = booked_week(session, facility, courts, start_date + dt.timedelta(days=offset), every_court)
        booked.update(week)
        seen |= week_seen
        offset += 7
    booked["_seen"] = seen
    return booked


def free_starts(booked, courts, days, starts, now, close=1440):
    """{(date, start): [court numbers free from start for DURATION_MIN]}"""
    out = {}
    seen = booked.get("_seen")
    last = max(seen) if seen else None
    for day in days:
        if seen is not None and day.isoformat() not in seen and (last is None or day.isoformat() > last):
            continue          # after the last day Eversports sent anything: maybe not bookable yet, so not read
        # (a day without any booking before that last day is simply all free)
        for s in starts:
            if day == now.date() and s <= now.hour * 60 + now.minute:
                continue                                           # already started today
            e = s + DURATION_MIN
            if e > close:
                continue                                           # would end after closing time
            free = [n for n, court in enumerate(courts, 1)
                    if all(e <= b0 or s >= b1 for b0, b1 in booked.get((day.isoformat(), court), []))]
            if free:
                out[(day, s)] = free
    return out


FACILITY_PATTERNS = [r'id="calendar-title"[^>]*?\sdata-id=[\'"](\d{4,7})', r'data-facility-uuid="[^"]*"\s+data-id=[\'"](\d{4,7})',
                     r'"facilityId"\s*:\s*"?(\d{4,7})', r'facilityId=(\d{4,7})', r'facilityId%22%3A%22?(\d{4,7})',
                     r'"facility"\s*:\s*\{[^{}]{0,200}?"id"\s*:\s*"?(\d{4,7})', r'data-facility-id="(\d{4,7})"',
                     r'facility[_-]?id\\?["\']?\s*[:=]\s*\\?["\']?(\d{4,7})', r'/facilit(?:y|ies)/(\d{4,7})\b',
                     r'facility&quot;:\{&quot;id&quot;:&quot;?(\d{4,7})', r'facilityId&quot;:&quot;?(\d{4,7})',
                     r'"__typename"\s*:\s*"Facility"\s*,\s*"id"\s*:\s*"?(\d{4,7})',
                     r'"id"\s*:\s*"?(\d{4,7})"?\s*,\s*"__typename"\s*:\s*"Facility"']


def auto_venue(session, url):
    """(facility, known court ids) of a new venue: the facility from its booking page (once), remembered."""
    state = load_state()
    saved = (state.get("venues") or {}).get(url) or {}
    facility = saved.get("facility")
    if not facility:
        r = session.get(url, timeout=20)
        for pat in FACILITY_PATTERNS:
            m = re.search(pat, r.text or "", re.I)
            if m:
                facility = int(m.group(1))
                break
        if not facility:
            raise RuntimeError("facility number not found on the booking page")
        state.setdefault("venues", {})[url] = {"facility": facility, "courts": []}
        save_state(state)
        print(f"  new venue: facility {facility}")
    return facility, list(saved.get("courts") or [])


def remember_courts(url, courts):
    state = load_state()
    v = state.setdefault("venues", {}).setdefault(url, {})
    if sorted(v.get("courts") or []) != sorted(courts):
        v["courts"] = sorted(courts)
        save_state(state)


def venue(session, i):
    """(facility, courts to check) of location i; for a new venue the known courts plus placeholders for the
    courts not seen yet (no booking at all = free)."""
    far, name, plz, url, facility, courts = ALL[i]
    if url not in AUTO:
        return facility, courts
    facility, known = auto_venue(session, url)
    return facility, known


def scan_auto(session, i, days, starts, now, span):
    far, name, plz, url, _, _ = ALL[i]
    facility, known = venue(session, i)
    booked = booked_slots(session, facility, known, now.date(), span, every_court=True)
    ids = sorted(set(known) | {c for k in booked if k != "_seen" for c in [k[1]]})
    remember_courts(url, ids)
    courts = ids + [f"?{n}" for n in range(AUTO[url]["courts"] - len(ids))]
    opens = dt.date.fromisoformat(AUTO[url]["opens"])
    return free_starts(booked, courts, [d for d in days if d >= opens], starts, now, to_min(CLOSES.get(facility, "24:00")))


def scan(days, starts, now, session=None):
    """[(index, free_starts or None, error or None)] for all locations."""
    session = session or make_session()
    results = []
    for i, (far, name, plz, url, facility, courts) in enumerate(ALL):
        print(f"Checking {name}...")
        try:
            span = (max(days) - now.date()).days + 1 if days else 1
            if url in AUTO:
                results.append((i, scan_auto(session, i, days, starts, now, span), None))
                continue
            open_days = [d for d in days if d.isoformat() >= OPENS.get(facility, "")]
            results.append((i, free_starts(booked_slots(session, facility, courts, now.date(), span), courts, open_days,
                                           starts, now, to_min(CLOSES.get(facility, "24:00"))), None))
        except Exception as exc:  # noqa: BLE001
            print(f"  could not check: {exc}")
            results.append((i, None, str(exc) if "status" in str(exc) else exc.__class__.__name__))
    return results


# ---- message parts (same layout as the Padeldome reports) ------------------------------------
def court_spans(free):
    """free starts of one location and day -> [(courts text, start, end)] e.g. ('Court 2 / 5', 1080, 1320)"""
    per_court = {}
    for s, courts in free:
        for c in courts:
            per_court.setdefault(c, []).append((s, s + DURATION_MIN))
    groups = {}
    for c, spans in per_court.items():
        for s, e in merge(spans):
            groups.setdefault((s, e), []).append(c)
    return sorted(((f"Court {' / '.join(str(c) for c in sorted(cs))}", s, e) for (s, e), cs in groups.items()),
                  key=lambda x: (x[1], x[0]))


def by_location_day(found):
    out = {}
    for (day, s), courts in found.items():
        out.setdefault(day, []).append((s, courts))
    return out


def new_courts(state=None):
    """Lines about courts with bookings that the script does not check yet (each court id is reported once)."""
    out, known = [], set((state or {}).get("new_courts", []))
    for i, (far, name, plz, url, facility, courts) in enumerate(ALL):
        if url in AUTO:
            continue                                   # a new venue takes all its courts by itself
        ids = sorted(c for c in OTHER.get(facility, {}) if c not in LEFT_OUT.get(facility, set()) and c not in courts)
        fresh = [c for c in ids if f"{facility}:{c}" not in known]
        if fresh:
            out.append(f"🆕 {link(short_name(i), url)} · Eversports shows bookings on court id(s) "
                       f"{', '.join(map(str, fresh))}, which are not checked yet (new courts open?). "
                       "Send this line to Claude to add them.")
            known |= {f"{facility}:{c}" for c in fresh}
    if state is not None:
        state["new_courts"] = sorted(known)
    return out


def far_section(results, new=frozenset()):
    lines = []
    for i, found, err in results:
        if not ALL[i][0] or not found:
            continue
        ranges = {}
        for day, free in sorted(by_location_day(found).items()):
            for s, e in merge([(s, s + DURATION_MIN) for s, _ in free]):
                is_new = any((i, day, st) in new for st, _ in free if s <= st < e)
                ranges.setdefault((s, e), []).append(("🆕 " if is_new else "") + day_label(day))
        lines += ([""] if lines else []) + [link(short_name(i), ALL[i][3])]
        lines += [f"{span_text(s, e)} · " + " · ".join(d) for (s, e), d in sorted(ranges.items())]
    return [heading("OTHER LOCATIONS FREE RIGHT NOW (farther away)"), ""] + lines if lines else []


def secrets():
    try:
        with open(SECRETS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return str(data.get("token", "")).strip(), str(data.get("chat", "")).strip()
    except (OSError, ValueError):
        return "", ""


def server_settings():
    """Optional: the WhatsApp server's address and key, so the bot's status can show the iPhone's last check."""
    try:
        with open(SECRETS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return str(data.get("server", "")).strip().rstrip("/"), str(data.get("server_key", "")).strip()
    except (OSError, ValueError):
        return "", ""


def setup_server():
    print("Status of the iPhone in the bot. Paste the values and press Enter.")
    url = input("Wispbyte address (like the GitHub secret WISPBYTE_URL, http://…:port): ").strip().rstrip("/")
    key = input("Key (API_KEY in secrets.json on Wispbyte): ").strip()
    if not url.startswith("http") or len(key) < 24:
        print("That does not look right: the address starts with http, the key has at least 24 characters. Nothing saved.")
        return
    try:
        with open(SECRETS_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data.update(server=url, server_key=key)
    with open(SECRETS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f)
    print("Saved. Testing…")
    print("✅ The server got it." if ping_server("setup") else "❌ The server did not answer (check address and key).")


def ping_server(kind):
    """After each run: 'the iPhone checked at …' to the WhatsApp server (shown in the bot's status)."""
    url, key = server_settings()
    if not url or not key:
        return False
    import hashlib, hmac, pathlib
    ts = str(int(time.time()))
    sig = hmac.new(key.encode(), f"{ts}\n/iphone".encode(), hashlib.sha256).hexdigest()
    v = hashlib.sha256(pathlib.Path(__file__).read_bytes().replace(b"\r", b"")).hexdigest()[:8]   # which file runs here
    req = urllib.request.Request(f"{url}/iphone?kind={kind}&v={v}", headers={"x-ts": ts, "x-sig": sig, "User-Agent": "padelzone"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def setup():
    print("Padelzone setup. Paste the values and press Enter (nothing is shown anywhere else).")
    token = input("Bot token (from BotFather): ").strip()
    chat = input("Your chat id: ").strip()
    if ":" not in token or not chat.lstrip("-").isdigit():
        print("That does not look right: the token contains ':' and the chat id is a number. Nothing saved.")
        return
    try:                                   # keep the server settings of 'setup server'
        with open(SECRETS_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data.update(token=token, chat=chat)
    with open(SECRETS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f)
    print("Saved. Sending a test message...")
    send_telegram("🎾 Padelzone check is set up on your iPhone.")


def tg_call(method, **params):
    """Calls Telegram. Returns (result, error text). A topic that does not work: the normal chat instead."""
    TOKEN, CHAT = secrets()
    if not TOKEN or not CHAT:
        return None, "not set up"
    name = params.pop("_topic", None)
    params = {k: v for k, v in params.items() if v is not None}
    for _ in range(3):
        data = urllib.parse.urlencode({"chat_id": CHAT, **params}).encode("utf-8")
        try:
            with urllib.request.urlopen(urllib.request.Request(f"https://api.telegram.org/bot{TOKEN}/{method}",
                                                               data=data), timeout=15) as r:
                return json.loads(r.read().decode("utf-8")).get("result"), ""
        except urllib.error.HTTPError as exc:  # Telegram's answer says why (it never contains the token)
            try:
                reason = json.loads(exc.read().decode("utf-8")).get("description", "")
            except Exception:  # noqa: BLE001
                reason = ""
            if "message_thread_id" in params and ("thread" in reason.lower() or "topic" in reason.lower()):
                old = params.pop("message_thread_id")
                TOPICS_STALE.append(1)              # the topics were made new (fresh start): read their numbers now
                new = topic_id(name) if name else None
                if new and str(new) != str(old):
                    params["message_thread_id"] = new    # the same topic under its new number
                continue                            # (if there is none: the normal chat)
            return None, f"{exc.code} {reason}"
        except Exception as exc:  # noqa: BLE001  (never print the URL: it contains the token)
            return None, exc.__class__.__name__
    return None, "topic"


TOPICS_STALE = []


def topic_id(name, state=None):
    """Number of a topic of the bot chat (read from GitHub at most every 6 hours), or None."""
    state = state if state is not None else load_state()
    cache = state.get("topics") or {}
    try:
        fresh = (dt.datetime.now() - dt.datetime.fromisoformat(cache.get("at", ""))).total_seconds() < 6 * 3600 \
            and not TOPICS_STALE
    except ValueError:
        fresh = False
    if not fresh:
        try:
            r = requests.get(TOPICS_URL, headers={"Cache-Control": "no-cache"}, timeout=10)
            ids = r.json() if r.status_code == 200 else {}
            cache = {"at": dt.datetime.now().isoformat(timespec="seconds"),
                     "ids": {k: v for k, v in ids.items() if str(v).isdigit()} if isinstance(ids, dict) else {}}
            state["topics"] = cache
            save_state(state)
            TOPICS_STALE.clear()
        except Exception:  # noqa: BLE001
            pass
    return (cache.get("ids") or {}).get(name)


def keyboard(buttons):
    return json.dumps({"inline_keyboard": [[{"text": t, ("url" if str(v).startswith("http") else "callback_data"): v}
                                            for t, v in row] for row in buttons]})


def send_telegram(text, topic=None, buttons=None, silent=False):
    """Sends a message. Returns its message id when Telegram took it, False when not
    (the caller then keeps its state and tries again)."""
    if len(text) > 4000:                                           # Telegram's limit is 4096 characters
        text = text[:3990].rsplit("\n", 1)[0] + "\n…"                # whole lines only, so no tag is cut
    TOKEN, CHAT = secrets()
    if not TOKEN or not CHAT:
        print('Telegram not set up (run: python3 padelzone_check.py setup) — the message:\n\n' + text)
        return False
    res, err = tg_call("sendMessage", text=text, parse_mode="HTML", disable_web_page_preview="true",
                       message_thread_id=topic_id(topic) if topic else None, _topic=topic,
                       disable_notification="true" if silent else None,
                       reply_markup=keyboard(buttons) if buttons else None)
    if res:
        print("✅ Sent to Telegram")
        return res.get("message_id") or True
    print(f"❌ Telegram refused the message: {err}")
    code = err.split(" ")[0]
    hints = {"401": "The bot token is wrong or was revoked: run setup again with the NEW token from BotFather.",
             "404": "The bot token is wrong or was revoked: run setup again with the NEW token from BotFather.",
             "403": "The bot cannot write to you: open your bot in Telegram and press Start (or unblock it).",
             "400": "Check the chat id in setup (your own id, not the bot's number before the ':')."}
    if "parse entities" in err:
        print("The message layout was refused. Send this line to Claude.")
    elif code.isdigit():
        print(hints.get(code, "Send this line to Claude."))
    else:
        print("Check the internet connection.")
    return False


def edit_telegram(mid, text, buttons=None):
    """True when the message was changed (or nothing changed), False when it is gone."""
    res, err = tg_call("editMessageText", message_id=mid, text=text[:4000], parse_mode="HTML",
                       disable_web_page_preview="true",
                       reply_markup=keyboard(buttons) if buttons is not None else None)
    return bool(res) or "not modified" in err


def retire(mid, sent_iso, short_text):
    """Deleted when Telegram still allows it (48 hours), else shortened."""
    try:
        young = (dt.datetime.now() - dt.datetime.fromisoformat(sent_iso)).total_seconds() < 47 * 3600
    except (TypeError, ValueError):
        young = False
    if young and tg_call("deleteMessage", message_id=mid)[0]:
        return
    edit_telegram(mid, short_text, buttons=[])


# ---- the layout (same as the GitHub messages): one line per day, courts in brackets -------------
def sh(m):
    """1140 -> '19', 1230 -> '20:30'"""
    h, mi = divmod(int(m), 60)
    return f"{h}" if mi == 0 else f"{h}:{mi:02d}"


def club(i):
    return ALL[i][1].replace("Padelzone ", "")


def pc(i):
    return f" ({ALL[i][2]})" if ALL[i][2] else ""


# ---- layout of 2026-11-29: one line per free time window, start-end in bold, club with postcode
def day_clubs(results, d, far=False):
    """Clubs free on day d (main ones, or the further away ones), by first free time: [(i, free, spans)]."""
    out = []
    for i, found, err in results:
        if bool(ALL[i][0]) != far or not found:
            continue
        free = by_location_day(found).get(d)
        if free:
            out.append((i, free, court_spans(free)))
    return sorted(out, key=lambda x: (min(s for _, s, _ in x[2]), x[0]))


def summary_line(i, d, free, new=frozenset()):
    """Urgent: '🎾 Sporthotel (1030)  19–23  🆕' (🚗 for the further away clubs)."""
    times = " · ".join(f"{sh(a)}–{sh(b)}" for a, b in merge([(st, st + DURATION_MIN) for st, _ in free]))
    mark = "  🆕" if any((i, d, st) in new for st, _ in free) else ""
    return f"{'🚗' if ALL[i][0] else '🎾'} {link(club(i), ALL[i][3])}{esc(pc(i))}  <b>{times}</b>{mark}"


def club_block(i, d, free, spans, new=frozenset()):
    """🎾 Sporthotel (1030)        <- link to the booking page
          • 19–23 · Court 2, 5"""
    out = [f"{'🚗' if ALL[i][0] else '🎾'} <b>{link(club(i), ALL[i][3])}</b>{esc(pc(i))}"]
    for courts, s, e in sorted(spans, key=lambda x: (x[1], x[0])):
        mark = "  🆕" if any((i, d, st) in new for st, _ in free if s <= st < e) else ""
        out.append(f"      • <b>{sh(s)}–{sh(e)}</b> · {esc(courts.replace(' / ', ', '))}{mark}")
    return out


def further_lines(results, today, short_days):
    """'Other further away locations': one block per club (the name is the link), every day that fits."""
    out = []
    for i, found, err in results:
        if not ALL[i][0] or not found:
            continue
        bits = []
        for d, free in sorted(by_location_day(found).items()):
            if short_days:
                when = "today" if d == today else "tomorrow" if d == today + dt.timedelta(days=1) else WEEKDAY_NAMES[d.weekday()][:3]
            else:
                when = day_label(d)
            bits.append(f"{when} " + ", ".join(f"{sh(a)}–{sh(b)}" for a, b in merge([(st, st + DURATION_MIN) for st, _ in free])))
        out += [f"• <b>{link(club(i), ALL[i][3])}</b>{esc(pc(i))}", "      " + " · ".join(bits)]
    return (["", "🚗 <b>Other further away locations:</b>"] + out) if out else []


def week_ref(today):
    """On Saturday and Sunday 'this week' means the coming Monday to Sunday."""
    return today + dt.timedelta(days=7 - today.weekday()) if today.weekday() >= 5 else today


def footer(results, now=None):
    bad = [club(i) for i, found, err in results if err]
    when = f"checked {now:%H:%M} · " if now else ""
    return f"⚠️ <i>{when}not read: {esc(', '.join(bad))}</i>" if bad else f"✅ <i>{when}all {len(results)} clubs read</i>"


def fit_lines(lines):
    """Telegram allows 4096 characters. When the list is too long, every club keeps its link where it first
    appears, then as many further links as fit (earliest days first); only then lines go from the end."""
    text = "\n".join(lines)
    if len(text) > 3900:
        a = re.compile(r'<a href="([^"]*)">([^<]*)</a>')
        spots = [(n, m) for n, l in enumerate(lines) for m in a.finditer(l)]
        bare = sum(len(m.group(0)) - len(m.group(2)) for _, m in spots)       # what all links cost
        budget = 3900 - (len(text) - bare)
        keep, seen = set(), set()
        for first_only in (True, False):                                      # 1) one per club, 2) the rest
            for n, m in spots:
                cost = len(m.group(0)) - len(m.group(2))
                if (n, m.start()) in keep or (first_only and m.group(1) in seen) or cost > budget:
                    continue
                keep.add((n, m.start())); seen.add(m.group(1)); budget -= cost
        lines = [a.sub(lambda m, n=n: m.group(0) if (n, m.start()) in keep else m.group(2), l)
                 for n, l in enumerate(lines)]
        text = "\n".join(lines)
    while len(text) > 3900 and len(lines) > 4:
        lines = lines[:-3] + ["…and more (list too long)", lines[-1]]
        text = "\n".join(lines)
    return text


def fold_later(lines):
    """The days under LATER go into a folded block (Telegram shows 'show more'): this week and next week stay
    in view. One list entry, so shortening the message never cuts it in half."""
    head = next((i for i, l in enumerate(lines) if "📍 LATER" in l), None)
    body = lines[head + 1:] if head is not None else []
    while body and not body[0].strip():
        body = body[1:]
    if not body:
        return lines
    return lines[:head + 1] + ["<blockquote expandable>" + "\n".join(body) + "</blockquote>"]


# ---- 1) Check all options ----------------------------------------------------------------------
def check_all(now=None, session=None):
    now = now or dt.datetime.now()
    today = now.date()
    days = [today + dt.timedelta(days=i) for i in range(DAYS_AHEAD + 1)
            if (today + dt.timedelta(days=i)).weekday() in WEEKDAYS]
    results = scan(days, [to_min(t) for t in START_TIMES], now, session)
    weeks = (DAYS_AHEAD + 1) // 7
    lines = ["🗓 <b>PLAN MY WEEK · PADELZONE</b> <i>(iPhone)</i>",
             f"<i>{weekday_text(WEEKDAYS)} · start {sh(to_min(START_TIMES[0]))}–{sh(to_min(START_TIMES[-1]))} · "
             f"{weeks} week{'s' if weeks != 1 else ''}</i>"]
    section, ref = None, week_ref(today)
    for d in days:
        week = (d.isocalendar()[1] - ref.isocalendar()[1]) % 53
        name = "THIS WEEK" if week == 0 else "NEXT WEEK" if week == 1 else "LATER"
        if name != section:
            section = name
            lines += ["", f"<b>━━━━ 📍 {name} ━━━━</b>"]
        label = f"📅 <b><u>{day_label(d)}</u></b>"
        clubs, far = day_clubs(results, d), day_clubs(results, d, far=True)
        if not clubs and not far:
            lines += ["", f"{label}  ⚪️ <i>nothing free</i>"]
            continue
        lines += ["", label]
        if not clubs:
            lines.append("   ⚪️ <i>nothing free nearby</i>")
        for i, free, spans in clubs + far:
            lines += club_block(i, d, free, spans)

    lines = fold_later(lines)
    state = load_state()
    extra = new_courts(state)
    lines += ["", footer(results, now)] + extra
    text = fit_lines(lines)
    mid = send_telegram(text, "week")
    if mid:
        old = state.get("overview") or {}
        if old.get("mid"):
            retire(old["mid"], old.get("sent"), "↑ replaced by a newer overview")
        state = load_state()
        if extra:
            new_courts(state)
        if mid is not True:
            state["overview"] = {"mid": mid, "sent": now.isoformat(timespec="seconds")}
        save_state(state)
    return text


def parse_day(text, today):
    """'03.12', '3.12.2026', '2026-12-03' or 'today'/'tomorrow' -> date"""
    text = text.strip().lower()
    if text in ("today", "heute"):
        return today
    if text in ("tomorrow", "morgen"):
        return today + dt.timedelta(days=1)
    if "-" in text:
        return dt.date.fromisoformat(text)
    parts = [int(p) for p in text.strip(".").split(".")]
    year = parts[2] if len(parts) > 2 else today.year
    d = dt.date(year if year > 100 else 2000 + year, parts[1], parts[0])
    if len(parts) == 2 and d < today:
        d = dt.date(d.year + 1, d.month, d.day)
    return d


def day_report(arg, now=None, session=None):
    """Every court of one day: what Eversports says is booked, and the free gaps (07:00-24:00)."""
    now = now or dt.datetime.now()
    try:
        day = parse_day(arg, now.date())
    except (ValueError, IndexError):
        print(f'Unknown day "{arg}". Use for example: day 03.12')
        return None
    session = session or make_session()
    lines = [f"🔍 Padelzone test · {WEEKDAY_NAMES[day.weekday()]} {day:%d.%m.%Y}", "",
             f"🕒 {now:%d.%m.%Y %H:%M} · booked = what Eversports sends · free = gaps from 07:00 to closing time "
             f"(✅ = at least {DURATION_MIN / 60:g}h)", ""]
    for i, (far, name, plz, url, facility, courts) in enumerate(ALL):
        print(f"Checking {name}...")
        lines.append(bold(link(short_name(i), url)))
        try:
            if url in AUTO:
                facility, courts = venue(session, i)
                every, seen = booked_week(session, facility, courts, day, every_court=True)
                courts = sorted(set(courts) | {c for (_, c) in every})
                lines.append(f"<i>new venue · facility {facility} · courts seen: {len(courts)} of {AUTO[url]['courts']}"
                             f" · opens {AUTO[url]['opens']}</i>")
            booked, seen = booked_week(session, facility, courts, day, url in AUTO) if url in AUTO else booked_week(session, facility, courts, day)
        except Exception as exc:  # noqa: BLE001
            lines += [f"⚠️ could not check ({esc(exc)})", ""]
            continue
        try:                                             # all courts of the club, to find new ones
            every, _ = booked_week(session, facility, courts, day, every_court=True)
        except Exception:  # noqa: BLE001
            every = {}
        if day.isoformat() not in seen and not any(d > day.isoformat() for d in seen):
            lines += ["⚠️ Eversports sent nothing for this day or later in the week (maybe not bookable yet)", ""]
            continue
        for n, court in enumerate(courts, 1):
            busy = merge(booked.get((day.isoformat(), court), []))
            gaps, t = [], 7 * 60
            for b0, b1 in busy:
                if b0 > t:
                    gaps.append((t, b0))
                t = max(t, b1)
            close = to_min(CLOSES.get(facility, "24:00"))
            if t < close:
                gaps.append((t, close))
            busy_text = ", ".join(f"{hm(a)}-{hm(b)}" for a, b in busy) or "nothing"
            free_text = ", ".join(("✅ " if b - a >= DURATION_MIN else "") + f"{hm(a)}-{hm(b)}" for a, b in gaps) or "nothing"
            lines.append(f"Court {n}: booked {busy_text} · free {free_text}")
        others = sorted({c for (d, c) in every if d == day.isoformat() and c not in courts})
        for c in others:
            busy = ", ".join(f"{hm(a)}-{hm(b)}" for a, b in merge(every[(day.isoformat(), c)]))
            tag = "left out (outdoor/single)" if c in LEFT_OUT.get(facility, set()) else "🆕 not checked"
            lines.append(f"Court id {c}: booked {busy} · {tag}")
        lines.append("")
    lines.append("Fields from Eversports: " + esc(", ".join(sorted(FIELDS)) or "none"))
    text = "\n".join(lines).strip()
    send_telegram(text)
    print(text)
    return text


# ---- 2) Urgent padel ---------------------------------------------------------------------------
def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(data):
    try:                                  # the venues found during this run (new venues) are always kept
        with open(STATE_FILE, encoding="utf-8") as f:
            disk = json.load(f).get("venues") or {}
    except (OSError, ValueError, AttributeError):
        disk = {}
    if disk:
        venues = dict(disk)
        for url, v in (data.get("venues") or {}).items():
            venues[url] = {"facility": v.get("facility") or (disk.get(url) or {}).get("facility"),
                           "courts": sorted(set(v.get("courts") or []) | set((disk.get(url) or {}).get("courts") or []))}
        data["venues"] = venues
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)


def parse_hour(val):
    """'18' -> 1080 · '20:30' -> 1230 · None when it is not a time between 00:00 and 23:30"""
    h, _, m = str(val).partition(":")
    h, m = int(h), int(m or 0)
    if not (0 <= h <= 23 and m in (0, 30)):
        raise ValueError(val)
    return h * 60 + m


def urgent_settings(args):
    """days=7 wd=1111000 from=18 to=20:30  (a plain to=21 means the last start is 21:30, like the bot)"""
    cfg = {"days": URGENT_DAYS, "wd": "1111111", "from": None, "to": None}
    for a in args:
        key, _, val = a.partition("=")
        try:
            if key == "days":
                cfg["days"] = max(1, min(int(val), DAYS_AHEAD))
            elif key == "wd" and len(val) == 7 and set(val) <= {"0", "1"} and "1" in val:
                cfg["wd"] = val
            elif key in ("from", "to"):
                minutes = parse_hour(val)
                if key == "to" and ":" not in val and minutes >= 21 * 60:
                    minutes += 30                                  # "to=21" = last start 21:30
                cfg[key] = minutes
        except ValueError:
            pass
    if cfg["from"] is not None and cfg["to"] is not None and cfg["to"] < cfg["from"]:
        cfg["from"] = cfg["to"] = None
    return cfg


def urgent_starts(cfg):
    first = cfg["from"] if cfg["from"] is not None else to_min(URGENT_FIRST)
    last = cfg["to"] if cfg["to"] is not None else to_min(URGENT_LAST)
    return list(range(first, last + 1, 30))


def urgent_conditions(cfg):
    starts = urgent_starts(cfg)
    when = f"start {hm(starts[0])}-{hm(starts[-1])}" if (cfg["from"] is not None or cfg["to"] is not None) else "any time"
    wd = {i for i, c in enumerate(cfg["wd"]) if c == "1"}
    return f"Next {cfg['days']} days · {weekday_text(wd)} · {DURATION_MIN / 60:g}h block · {when}"


def board_text(results, days, new, cfg, now, since):
    today = now.date()
    ends = since + dt.timedelta(hours=URGENT_MAX_HOURS)
    nxt = now + dt.timedelta(minutes=30)
    lines = ["🚨 <b>URGENT · PADELZONE</b> <i>(iPhone)</i>", f"<i>{esc(urgent_conditions(cfg))}</i>",
             f"⏱ <i>updated {now:%H:%M} · next check ~{nxt:%H:%M} · ON until {WEEKDAY_NAMES[ends.weekday()][:3]} {ends:%H:%M}</i>",
             "<i>times = when a court is free · start up to 2 h before the end · 🚗 = further away</i>"]
    for d in days:
        diff = (d - today).days
        dot = ["🔴", "🟠", "🟡"][min(max(diff, 0), 2)]
        label = ("TODAY · " if diff == 0 else "TOMORROW · " if diff == 1 else "") + day_label(d)
        lines += ["", f"{dot} <b><u>{label}</u></b>"]
        clubs = day_clubs(results, d) + day_clubs(results, d, far=True)
        if not clubs:
            lines.append("   ⚪️ <i>nothing free</i>")
        for i, free, spans in clubs:
            lines.append(summary_line(i, d, free, new))
    lines += ["", footer(results)]
    return fit_lines(lines)


def finish_board(state, reason):
    """The urgent search ended: the board says so, the 'new court' messages are removed."""
    b = state.pop("board", None) or {}
    if b.get("mid"):                       # the board goes away (only the newest urgent message stays)
        retire(b["mid"], b.get("sent"), f"🚨 <b>URGENT · PADELZONE</b> <i>(iPhone)</i>\n🛑 {esc(reason)}")
    for p in b.get("pings", []):
        retire(p["mid"], p.get("sent"), f"<s>{esc(p.get('label', 'free court'))}</s> · search ended")


def urgent_body(results, days, new):
    """One block per main location, one line per day (like the bot's urgent message)."""
    lines = []
    for i, found, err in results:
        if ALL[i][0]:
            continue
        if lines:
            lines.append("")
        if err:
            lines.append(f"⚠️ {bold(link(short_name(i), ALL[i][3]))}: could not check ({esc(err)})")
            continue
        per_day = by_location_day(found or {})
        if not per_day:
            lines.append(f"❌ {bold(link(short_name(i), ALL[i][3]))}: {NOTHING}")
            continue
        lines.append(f"✅ {bold(link(short_name(i), ALL[i][3]))}")
        for day in days:
            free = per_day.get(day)
            if not free:
                lines.append(f"{day_label(day)}: –")
                continue
            parts = []
            for s, e in merge([(s, s + DURATION_MIN) for s, _ in free]):
                is_new = any((i, day, st) in new for st, _ in free if s <= st < e)
                parts.append(f"{'🆕 ' if is_new else ''}{hm(s)}-{hm(e)}")
            peak = max(len(c) for _, c in free)
            lines.append(f"{day_label(day)}: " + " · ".join(parts) + (f" · up to {peak} courts" if peak > 1 else ""))
    return lines


def telegram_flag():
    """The bot's urgent switch: None = could not read it, {"on": False} = off,
    {"on": True, "key": ..., "since": local time, "opts": [...], "pause": local time or None} = on."""
    try:
        r = requests.get(TELEGRAM_FLAG_URL, headers={"Cache-Control": "no-cache"}, timeout=15)
    except requests.RequestException as exc:
        print(f"Could not read the Telegram switch ({type(exc).__name__}).")
        return None
    if r.status_code == 404:
        return {"on": False}
    if r.status_code != 200:
        print(f"Could not read the Telegram switch (status {r.status_code}).")
        return None
    words = r.text.split()
    if not words or words[0].lower() != "on":
        return {"on": False}

    def local(text):
        t = dt.datetime.fromisoformat(text)
        return t.astimezone().replace(tzinfo=None) if t.tzinfo else t

    flag = {"on": True, "key": None, "since": None, "opts": [], "pause": None}
    for w in words[1:]:
        try:
            if w.startswith("pause="):
                flag["pause"] = local(w[6:])
            elif w in ("evenings", "main") or w.split("=")[0] in ("days", "wd", "from", "to"):
                flag["opts"].append(w)
            elif flag["since"] is None:
                flag["since"], flag["key"] = local(w), w
        except ValueError:
            pass
    if flag["key"] is None:
        return None                      # unreadable "on" line: change nothing
    return flag


def telegram_cfg(opts):
    """The bot's words -> the same settings here (a plain to=21 means last start 21:30, like the bot)."""
    words = [w for w in opts if "=" in w]
    if "evenings" in opts and not any(w.startswith("from=") for w in words):
        words.append("from=17")
    return urgent_settings(words)


def follow_telegram(now):
    """Copies the bot's urgent switch to this phone. Returns "start" when a new Telegram search
    was just taken over, "pause" while the bot has it muted, otherwise None."""
    if not FOLLOW_TELEGRAM:
        return None
    flag = telegram_flag()
    if flag is None:
        return None
    state = load_state()
    u = state.get("urgent")
    if not flag["on"]:
        state["telegram_seen"] = "off"
        if u and u.get("source") == "telegram":
            state.pop("urgent", None)
            state.pop("reported", None)
            finish_board(state, "🛑 Urgent search stopped (from Telegram).")
            save_state(state)
        else:
            save_state(state)
        return None
    if state.get("telegram_seen") != flag["key"]:
        # a new "Urgent padel" from Telegram: it replaces whatever runs here
        state["telegram_seen"] = flag["key"]
        state["urgent"] = {"since": flag["since"].isoformat(timespec="seconds"),
                           "cfg": telegram_cfg(flag["opts"]), "source": "telegram"}
        state["reported"] = []
        save_state(state)
        return "start"
    if u and u.get("source") == "telegram":
        cfg = telegram_cfg(flag["opts"])
        if cfg != u.get("cfg"):                       # settings changed in Telegram: take them over
            u["cfg"] = cfg
            save_state(state)
        if flag["pause"] and flag["pause"] > now:
            return "pause"
    return None


def urgent_run(now=None, session=None, started=False):
    now = now or dt.datetime.now()
    if not started:
        follow = follow_telegram(now)
        if follow == "pause":
            print("Urgent search is paused (Mute in Telegram).")
            return None
        started = follow == "start"
    state = load_state()
    u = state.get("urgent")
    if not u:
        print("Urgent search is off.")
        return None
    since = dt.datetime.fromisoformat(u["since"])
    if now - since > dt.timedelta(hours=URGENT_MAX_HOURS):
        state.pop("urgent", None)
        state.pop("reported", None)
        finish_board(state, f"🛑 Urgent search ended after {URGENT_MAX_HOURS} hours.")
        save_state(state)
        return None
    if not started and (now.hour >= QUIET_FROM or now.hour < QUIET_TO):
        print("Quiet hours: no check.")
        return None
    cfg = u["cfg"]
    wd = {i for i, c in enumerate(cfg["wd"]) if c == "1"}
    days = [now.date() + dt.timedelta(days=i) for i in range(cfg["days"]) if (now.date() + dt.timedelta(days=i)).weekday() in wd]
    if not days:
        print("None of the next days matches the chosen weekdays.")
        return None
    results = scan(days, urgent_starts(cfg), now, session)
    current = {(i, d, s) for i, found, err in results if found for (d, s) in found}
    old = {(k[0], dt.date.fromisoformat(k[1]), k[2]) for k in state.get("reported", [])}
    # days a location could not be read keep their old state (no false "new" alerts)
    unread = {i for i, found, err in results if err}
    current |= {k for k in old if k[0] in unread}
    new = current - old
    near_new = {k for k in new if not ALL[k[0]][0]}
    reported = sorted([k[0], k[1].isoformat(), k[2]] for k in current)
    since_txt = u["since"]
    board = state.get("board") or {}
    if board.get("since") != since_txt:
        board = {"since": since_txt, "pings": []}
    text = board_text(results, days, set() if started else new, cfg, now, since)
    if not (board.get("mid") and edit_telegram(board["mid"], text, [])):
        mid = send_telegram(text, "urgent", silent=True)
        if not mid:
            print("Not sent: the free courts stay 'new' and are sent at the next run.")
            return text
        board.update({"mid": mid if mid is not True else None, "sent": now.isoformat(timespec="seconds")})
    # "new court" messages: removed when that court is gone, one new message for each NEW free court
    keep = []
    for p in board.get("pings", []):
        i, day, s0 = p["key"].split("|")
        i, s0 = int(i), int(s0)
        still = any(s <= s0 < e for found in [dict((r[0], r[1]) for r in results).get(i) or {}]
                    for _, s, e in court_spans(by_location_day(found).get(dt.date.fromisoformat(day), [])))
        started = day < now.date().isoformat() or (day == now.date().isoformat() and s0 <= now.hour * 60 + now.minute)
        if still and not started:
            keep.append(p)
        else:
            retire(p["mid"], p.get("sent"), f"<s>{esc(p.get('label', 'free court'))}</s> · gone")
    failed = False
    if not started:
        known = {p["key"] for p in keep}
        for i, found, err in results:
            if ALL[i][0] or not found:
                continue
            for d, free in sorted(by_location_day(found).items()):
                for courts, s, e in court_spans(free):
                    key = f"{i}|{d.isoformat()}|{s}"
                    if key in known or not any((i, d, st) in near_new for st, _ in free if s <= st < e):
                        continue
                    when = "today" if d == now.date() else "tomorrow" if d == now.date() + dt.timedelta(days=1) else day_label(d)
                    label = f"{club(i)} · {when} {sh(s)}–{sh(e)}"
                    big = f"{club(i)}{pc(i)} · {when.upper() if when in ('today', 'tomorrow') else when} {sh(s)}–{sh(e)}"
                    mid = send_telegram(f"🆕🎾 <b>NEW FREE COURT</b>\n<b>{esc(big)}</b>\n"
                                        f"{esc(courts.replace(' / ', ', '))} · Padelzone", "urgent",
                                        buttons=[[(f"📲 Book {club(i)}", ALL[i][3])]])
                    if mid:
                        if mid is not True:
                            keep.append({"mid": mid, "key": key, "label": label,
                                         "sent": now.isoformat(timespec="seconds")})
                    else:
                        failed = True
    board["pings"] = keep
    state["board"] = board
    if failed:
        print("Not sent: the free courts stay 'new' and are sent at the next run.")
    else:
        state["reported"] = reported
    save_state(state)
    print(f"Live board updated ({len(current)} windows, {len(near_new)} new).")
    return text


def urgent_on(args, now=None, session=None):
    now = now or dt.datetime.now()
    state = load_state()
    state["urgent"] = {"since": now.isoformat(timespec="seconds"), "cfg": urgent_settings(args)}
    state["reported"] = []
    save_state(state)
    return urgent_run(now, session, started=True)


def urgent_off():
    state = load_state()
    was_on = "urgent" in state
    state.pop("urgent", None)
    state.pop("reported", None)
    finish_board(state, "🛑 Urgent search stopped.")
    save_state(state)
    print("Padelzone urgent search stopped." if was_on else "Padelzone urgent search was already off.")


def find_report(session=None):
    """'find': how Eversports writes the numbers of a club and its courts, on Sporthotel (where we know them:
    facility 84958, court 116220) and on the new venue's page. Only short pieces of the page are shown."""
    session = session or make_session()
    lines = ["🔍 Eversports test 2", ""]
    pages = [(ALL[0][3], [str(ALL[0][5][0]), "Court 1"])] + [(ALL[2][3], ["Platz 1", "court", "Sperre"])]
    for url, needles in pages:
        try:
            r = session.get(url, timeout=20)
            text = r.text or ""
        except Exception as exc:  # noqa: BLE001
            lines += [f"{url}: could not open ({exc.__class__.__name__})", ""]
            continue
        lines.append(f"<b>{url.rsplit('/', 1)[-1]}</b> · {len(text)} characters")
        for needle in needles:
            spots = [m.start() for m in re.finditer(re.escape(needle), text, re.I)][:3]
            lines.append(f"“{needle}”: {len([m for m in re.finditer(re.escape(needle), text, re.I)])}×")
            for at in spots:
                piece = re.sub(r"\s+", " ", text[max(0, at - 90): at + 70])
                lines.append("  … " + esc(piece) + " …")
        lines.append("")
    # where the calendar gets its courts from (a few addresses the Eversports calendar is known to use)
    fac = 85725
    for addr in (f"https://www.eversports.at/api/booking/calendar/update?facilityId={fac}&date=2026-12-14&sport=padel",
                 f"https://www.eversports.at/api/booking/calendar/update?facilityId={fac}&date=2026-12-14&sportId=978",
                 f"https://www.eversports.at/api/courts?facilityId={fac}",
                 f"https://www.eversports.at/api/slot?facilityId={fac}&startDate=2026-12-07"):
        try:
            r = session.get(addr, headers={"X-Requested-With": "XMLHttpRequest"}, timeout=20)
            body = r.text or ""
            ids = sorted(set(re.findall(r'data-court(?:-id)?=["\']?(\d{5,7})', body) + re.findall(r'"court"\s*:\s*"?(\d{5,7})', body)))
            lines.append(f"<b>{esc(addr.split('/api/')[1][:60])}</b> · status {r.status_code} · {len(body)} chars · court ids: {', '.join(ids[:8]) or 'none'}")
            lines.append("  … " + esc(re.sub(r"\s+", " ", body[:260])) + " …")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"{esc(addr.split('/api/')[1][:60])}: {exc.__class__.__name__}")
    text = "\n".join(lines)
    print(re.sub("<[^>]+>", "", text))
    send_telegram(text[:3900])
    return text


if __name__ == "__main__":
    args = [a.lower() for a in sys.argv[1:]]
    if args[:2] == ["setup", "server"]:
        setup_server()
    elif args[:1] == ["setup"]:
        setup()
    elif args[:2] == ["urgent", "on"]:
        urgent_on(args[2:])
    elif args[:2] == ["urgent", "off"]:
        urgent_off()
    elif args[:1] == ["urgent"]:
        urgent_run()
        ping_server("urgent")
    elif args[:1] == ["find"]:
        find_report()
    elif args[:1] == ["day"]:
        day_report(args[1] if len(args) > 1 else "today")
    else:
        check_all()
        ping_server("check")
