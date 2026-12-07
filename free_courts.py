"""Watches free padel courts at several Padeldome locations and sends a Telegram message.

A 2-hour window is reported when it starts at one of START_TIMES, on
Monday-Thursday within the next 14 days, and is free at one location either
on a single court or on several courts directly after each other
(e.g. Platz 1 18:00-19:00 + Platz 2 19:00-20:00).
You get a message only when such a window is NEWLY free.
"""
import datetime as dt
import html
import json
import os
import pathlib
import re
import sys
import time
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

# ---- Settings: they live in config.toml (the values below are only the fallback) --------
import shared as W

BASE = "https://www.padeldome.wien/reservierung"
_D_LOC = [  # id from the link ?c=..., name shown in the notification, postcode (= district)
    {"id": "5175", "name": "The Dome Stadlau", "postcode": "1220"},
    {"id": "2665", "name": "Padeldome Erdberg", "postcode": "1030"},
    {"id": "2667", "name": "Padeldome Süßenbrunn", "postcode": "1220"},
    {"id": "3216", "name": "Padeldome Alte Donau", "postcode": "1210"},
]
_D_FAR = [  # alternative locations: shown at the end, never start an alert on their own
    {"id": "2668", "name": "Padeldome Alterlaa", "postcode": "1230"},
    {"id": "3660", "name": "Racketworld", "postcode": "1160",
     "site": "https://www.racketworld.wien/reservierung", "date_param": "t"},
    {"id": "4797", "name": "Europahalle", "postcode": "1230",
     "site": "https://reservierung.europahalle.at/reservierung", "date_param": "d"},
    {"id": "4858", "name": "Playpadel Gänserndorf", "postcode": "2230",
     "site": "https://playpadel.tennisplatz.info/reservierung", "date_param": "dt"},
]
# Padelzone is booked on Eversports, which blocks automatic reading (Cloudflare check).
# These are only shown as links at the end of urgent messages, to be opened by hand.
_D_PADELZONE = [
    {"name": "Padelzone Vienna Sporthotel (1030)", "url": "https://www.eversports.at/sb/padelzone-wien-or-vienna-sporthotel"},
    {"name": "Padelzone Floridsdorf (1210)", "url": "https://www.eversports.at/sb/padelzone-wien-or-floridsdorf-powered-by-cupra"},
    {"name": "Padelzone C&C Wienerberg (1100)", "url": "https://www.eversports.at/sb/padelzone-wien-or-candc-wienerberg"},
    {"name": "Padelzone Hagenbrunn (2102) · Sport König", "url": "https://www.eversports.at/sb/padelzone-hagenbrunn-or-sport-koenig"},
    {"name": "Padelzone Stockerau (2000)", "url": "https://www.eversports.at/sb/padelzone-stockerau"},
]
_loc = W.table("courts", "locations", ("id", "name"), _D_LOC)
_far = W.table("courts", "far_locations", ("id", "name"), _D_FAR)
LOCATIONS = [(r["id"], r["name"]) for r in _loc]
FAR_LOCATIONS = [(r["id"], r["name"]) for r in _far]
PADELZONE_LINKS = [(r["name"], r["url"]) for r in W.table("courts", "padelzone", ("name", "url"), _D_PADELZONE)]
# Locations on another website: (reservation page, name of the date parameter in the link)
OTHER_SITES = {r["id"]: (r["site"], ("d", "t") if r["date_param"] == "dt" else r["date_param"])
               for r in _far if isinstance(r.get("site"), str) and isinstance(r.get("date_param"), str)}
POSTCODES = {r["id"]: r["postcode"] for r in _loc + _far if isinstance(r.get("postcode"), str)}
DAYS_AHEAD = W.get("courts", "days_ahead", 15)               # today + 14 days
BOOK_AHEAD_DAYS = W.get("courts", "book_ahead_days", 14)     # the club allows booking only 14 days before the start
WEEKDAYS = W.weekday_set(W.get("courts", "weekdays", ["Mon", "Tue", "Wed", "Thu"]), {0, 1, 2, 3})
START_TIMES = W.get("courts", "start_times", ["18:00", "18:30", "19:00", "19:30", "20:00"])
DURATION_MIN = W.get("courts", "duration_min", 120)          # a court must be free for this long
MAX_WINDOWS = W.get("courts", "max_windows", 25)             # max windows listed in one notification
MIN_SLOTS_READ = W.get("courts", "min_slots_read", 12)       # a day with this many slots on the page counts as read
URGENT_DAYS = W.get("urgent", "days", 3)                     # urgent mode: today and the next 2 days, any weekday
URGENT_FIRST = W.get("urgent", "first", "07:00")             # urgent mode: every half-hour start in between
URGENT_LAST = W.get("urgent", "last", "21:30")
SNAP = W.state_file("free_courts.txt")
URGENT_SNAP = W.state_file("urgent_reported.txt")
URGENT_FLAG = W.state_file("urgent_settings.txt")   # "on <time>" while urgent mode is switched on
# --------------------------------------------------------------------------

TZ = ZoneInfo("Europe/Vienna")
STATE_HEADER = "# v3"


def page_url(loc, ts):
    """Link to one day of a location (the day is given as the timestamp of 08:00 Vienna time)."""
    base, params = OTHER_SITES.get(loc, (BASE, "d"))
    params = (params,) if isinstance(params, str) else params
    return f"{base}?c={loc}" + "".join(f"&{p}={ts}" for p in params)


def click_url(loc):
    base, _ = OTHER_SITES.get(loc, (BASE, "d"))
    return f"{base}?c={loc}"


def urgent_mode():
    return os.environ.get("MODE", "").strip().lower() == "urgent"


def active_weekdays():
    return urgent_cfg()["weekdays"] if urgent_mode() else WEEKDAYS


def urgent_words():
    try:
        return URGENT_FLAG.read_text(encoding="utf-8").split()
    except OSError:
        return []


def still_urgent():
    """Is the urgent search still on right now? (It may have been stopped while this check was reading the
    clubs: then no board is posted, otherwise a board would come back after 🛑 Stop.)"""
    import subprocess
    try:
        branch = os.environ.get("GITHUB_REF_NAME", "main")
        subprocess.run(["git", "fetch", "-q", "origin", branch], check=True, timeout=60, capture_output=True)
        text = subprocess.run(["git", "show", f"FETCH_HEAD:{URGENT_FLAG.as_posix()}"], check=True, timeout=30,
                              capture_output=True, text=True).stdout
    except Exception:  # noqa: BLE001
        return True                       # cannot tell: carry on as before
    words = text.split()
    return bool(words) and words[0].lower() == "on" and words[1:2] == urgent_words()[1:2]


def urgent_opts():
    """Filters stored in urgent.txt after the start time: 'evenings' and/or 'main'."""
    return {w for w in urgent_words() if w in ("evenings", "main")}


def urgent_cfg():
    """Settings from the urgent menu, stored in urgent.txt as words: days=7 wd=1111000 from=18 to=20.
    Missing or broken words fall back to the old urgent behaviour (3 days, any weekday, any time)."""
    cfg = {"days": URGENT_DAYS, "weekdays": set(range(7)), "first": None, "last": None}
    for w in urgent_words():
        key, _, val = w.partition("=")
        try:
            if key == "days":
                cfg["days"] = max(1, min(int(val), DAYS_AHEAD))
            elif key == "wd" and len(val) == 7 and set(val) <= {"0", "1"} and "1" in val:
                cfg["weekdays"] = {i for i, c in enumerate(val) if c == "1"}
            elif key in ("from", "to"):
                h, _, m = val.partition(":")
                mins = int(h) * 60 + (int(m) if m else (30 if key == "to" and int(h) >= 21 else 0))
                if 0 <= int(h) <= 23 and 0 <= mins < 24 * 60:      # "to=21" means the last start 21:30
                    cfg["first" if key == "from" else "last"] = mins
        except ValueError:
            pass
    if cfg["first"] is not None and cfg["last"] is not None and cfg["last"] < cfg["first"]:
        cfg["first"] = cfg["last"] = None
    return cfg


def urgent_days():
    return urgent_cfg()["days"]


def active_starts():
    """Start times to look for: your evening rules, or every half hour in urgent mode."""
    if not urgent_mode():
        return START_TIMES
    cfg = urgent_cfg()
    t = cfg["first"] if cfg["first"] is not None else minutes("17:00" if "evenings" in urgent_opts() else URGENT_FIRST)
    last = cfg["last"] if cfg["last"] is not None else minutes(URGENT_LAST)
    out = []
    while t <= last:
        out.append(f"{t // 60:02d}:{t % 60:02d}")
        t += 30
    return out


def urgent_is_on():
    try:
        return URGENT_FLAG.read_text(encoding="utf-8").strip().lower().startswith("on")
    except OSError:
        return False

JS = """
() => {
  const norm = (el) => el.textContent.replace(/\\s+/g, " ").trim();
  const labelY = (text) => {
    const el = [...document.querySelectorAll("span")].find(
      (e) => e.children.length === 0 && norm(e) === text
    );
    return el ? el.getBoundingClientRect().y : null;
  };
  const y8 = labelY("08:00");
  const y18 = labelY("18:00");
  const pxPerMin = y8 !== null && y18 !== null ? (y18 - y8) / 600 : null;

  const courts = [...document.querySelectorAll("div.court[data-cid]")];
  const order = [];
  courts.forEach((c) => {
    if (!order.includes(c.dataset.cid)) order.push(c.dataset.cid);
  });
  const heads = [...document.querySelectorAll(".day-head .day-courts .court")]
    .map((e) => norm(e))
    .filter((t) => t);
  const names = {};
  order.forEach((cid, i) => {
    names[cid] = heads[i] || ("Platz " + (i + 1));
  });

  const slots = [];
  courts.forEach((court) => {
    court.querySelectorAll(":scope > .slot").forEach((s) => {
      const r = s.getBoundingClientRect();
      const res = s.classList.contains("res");
      const free = s.classList.contains("av") && !res;
      slots.push([court.dataset.cid, Number(s.dataset.begin), r.height, free, res]);
    });
  });
  return { pxPerMin: pxPerMin, names: names, slots: slots };
}
"""


def merge(intervals, tol=120):
    out = []
    for s, e in sorted(intervals):
        if out and s <= out[-1][1] + tol:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out


def covers(merged, s, e, tol=120):
    return any(a <= s + tol and b >= e - tol for a, b in merged)


WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
                 "Saturday", "Sunday"]


def hhmm_of(ts):
    return dt.datetime.fromtimestamp(ts, TZ).strftime("%H:%M")


def half_hour(ts):
    """Round a timestamp to the nearest :00 / :30 (page pixels are not exact)."""
    return round(ts / 1800) * 1800


def tiles(slots, s, e, tol=120):
    """True when bookable slots follow each other exactly from s to e.

    A court's slots are fixed blocks (1 hour, starting at :00 on some courts and at :30 on
    others), so a booking can only start where a slot starts.
    """
    t = s
    while t < e - tol:
        nxt = next((b for a, b in slots if abs(a - t) <= tol and b > t + tol), None)
        if nxt is None:
            return False
        t = nxt
    return True


def chain(courts_, order, s, e, tol=120):
    """Cover [s, e] with slots of several courts, one slot after the other, fewest changes.

    courts_: {cid: [(slot_start, slot_end), ...]}. Returns [(cid, from_ts, to_ts)] or None.
    """
    t, prev, segs = s, None, []
    while t < e - tol:
        cands = [(cid, b) for cid, sl in courts_.items() for a, b in sl
                 if abs(a - t) <= tol and b > t + tol]
        if not cands or len(segs) >= 8:
            return None
        cid, b = max(cands, key=lambda c: (c[0] == prev, -order.get(c[0], 999)))
        segs.append((cid, t, min(b, e)))
        t, prev = b, cid
    return segs


def find_windows(free, names, targets):
    """free: {(cid, date): [(start_ts, end_ts), ...]}.

    Returns {(date_iso, 'HH:MM'): 'Platz 3, 19:30-21:30'} for one location.
    """
    by_date = {}
    for (cid, date), intervals in free.items():
        if date in targets:
            by_date.setdefault(date, {})[cid] = sorted(intervals)
    order = {cid: i for i, cid in enumerate(names)}

    def nm(cid):
        return names.get(cid, f"Court {cid}")

    out = {}
    for date, courts_ in by_date.items():
        for hhmm in active_starts():
            h, m = map(int, hhmm.split(":"))
            s = int(dt.datetime.combine(date, dt.time(h, m), TZ).timestamp())
            e = s + DURATION_MIN * 60
            end_txt = hhmm_of(e)
            singles = sorted(
                (c for c, sl in courts_.items() if tiles(sl, s, e)),
                key=lambda c: order.get(c, 999),
            )
            if singles:
                shown = " / ".join(nm(c) for c in singles[:4])
                if len(singles) > 4:
                    shown += f" / +{len(singles) - 4} more"
                out[(date.isoformat(), hhmm)] = f"{shown} · {hhmm}-{end_txt}"
                continue
            segs = chain(courts_, order, s, e)
            if segs:
                parts = []
                for i, (cid, a, b) in enumerate(segs):
                    a_txt = hhmm if i == 0 else hhmm_of(half_hour(a))
                    b_txt = end_txt if i == len(segs) - 1 else hhmm_of(half_hour(b))
                    parts.append(f"{nm(cid)} {a_txt}-{b_txt}")
                out[(date.isoformat(), hhmm)] = " + ".join(parts)
    return out


def ingest(data, free, names, seen_dates, seen_slots, stats=None, only_date=None):
    """Add one page's slots to the collected data. Returns (total, free) counts."""
    ppm = data["pxPerMin"] or (25 / 30)
    n_total = n_free = 0
    for cid, name in data["names"].items():
        names.setdefault(cid, name)
    for cid, begin, height, is_free, is_res in data["slots"]:
        if begin <= 0 or (cid, begin) in seen_slots:
            continue
        date = dt.datetime.fromtimestamp(begin, TZ).date()
        if only_date is not None and date != only_date:
            continue  # other days on the page are not fully loaded: ignore them
        seen_slots.add((cid, begin))
        seen_dates.add(date)
        n_total += 1
        if stats is not None:
            row = stats.setdefault(date, [0, 0, 0, 0])
            # slots, free, free at 18:00-21:59, evening slots that are free or booked
            row[0] += 1
            evening = 18 <= dt.datetime.fromtimestamp(begin, TZ).hour <= 21
            if is_free:
                row[1] += 1
                if evening:
                    row[2] += 1
            if evening and (is_free or is_res):
                row[3] += 1
        if is_free:
            n_free += 1
            length = max(1800, round(height / ppm * 60 / 1800) * 1800)  # 3600 for 1-hour slots
            free.setdefault((cid, date), []).append((begin, begin + length))
    return n_total, n_free


NUMBERS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣"]


BOLD_ON, BOLD_OFF = "\x02", "\x03"   # markers, turned into Telegram HTML
UL_ON, UL_OFF = "\x04", "\x05"       # underline (Telegram only)
IT_ON, IT_OFF = "\x11", "\x12"       # italic (Telegram only)
BQ_ON, BQ_OFF = "\x13", "\x14"       # quote block (Telegram only)
SL_A, SL_B, SL_C = "\x0e", "\x0f", "\x10"   # soft link: tappable name in Telegram
LINK_A, LINK_B, LINK_C = "\x06", "\x07", "\x08"   # link: LINK_A url LINK_B name LINK_C
ALT_HEADER = "OTHER LOCATIONS FREE RIGHT NOW (farther away)"
NOTHING = "nothing free for set booking conditions"


def bold(text):
    return f"{BOLD_ON}{text}{BOLD_OFF}"


def heading(text):
    """Section heading: bold and underlined in Telegram, Telegram only."""
    return f"{BOLD_ON}{UL_ON}{text}{UL_OFF}{BOLD_OFF}"


def underline(text):
    return f"{UL_ON}{text}{UL_OFF}"


def link(name, url):
    return f"{LINK_A}{url}{LINK_B}{name}{LINK_C}"


def slink(name, url):
    return f"{SL_A}{url}{SL_B}{name}{SL_C}"


def plain(text):
    text = re.sub(f"{SL_A}(.*?){SL_B}(.*?){SL_C}", r"\2", text)
    # plain text: "Name: https://..." (Telegram still makes the address tappable)
    text = re.sub(f"{LINK_A}(.*?){LINK_B}(.*?){LINK_C}", r"\2: \1", text)
    for m in (BOLD_ON, BOLD_OFF, UL_ON, UL_OFF, IT_ON, IT_OFF, BQ_ON, BQ_OFF):
        text = text.replace(m, "")
    return text


def telegram_html(text):
    out = html.escape(text, quote=False)
    out = re.sub(f"[{LINK_A}{SL_A}](.*?)[{LINK_B}{SL_B}](.*?)[{LINK_C}{SL_C}]",
                 lambda m: f'<a href="{m.group(1).replace(chr(34), "%22")}">{m.group(2)}</a>', out)
    for mark, tag in ((BOLD_ON, "<b>"), (BOLD_OFF, "</b>"), (UL_ON, "<u>"), (UL_OFF, "</u>"),
                      (IT_ON, "<i>"), (IT_OFF, "</i>"), (BQ_ON, "<blockquote>"), (BQ_OFF, "</blockquote>")):
        out = out.replace(mark, tag)
    return out


def is_far(loc):
    return loc in {l for l, _ in FAR_LOCATIONS}


def loc_name(loc):
    """'Padeldome Süßenbrunn (1220)'"""
    name = dict(LOCATIONS).get(loc) or dict(FAR_LOCATIONS).get(loc, loc)
    plz = POSTCODES.get(loc)
    return f"{name} ({plz})" if plz else name


def loc_label(loc):
    """'3️⃣ Padeldome Süßenbrunn (1220)' - the number is the position in LOCATIONS."""
    ids = [l for l, _ in LOCATIONS + FAR_LOCATIONS]
    if loc in ids:
        idx = ids.index(loc)
        return f"{NUMBERS[idx] if idx < len(NUMBERS) else '•'} {loc_name(loc)}"
    return f"• {loc_name(loc)}"


def minutes(hhmm):
    h, m = map(int, hhmm.split(":"))
    return h * 60 + m


def short_courts(courts):
    """'Platz 8 / Platz 5 / Platz 6' -> 'Platz 8 / 5 / 6'."""
    parts = courts.split(" / ")
    return " / ".join([parts[0]] + [p[6:] if p.startswith("Platz ") else p for p in parts[1:]])


def compress_day(rows):
    """rows: [(start 'HH:MM', text)] of one location and day -> [(sort_key, line_text)].

    Windows with the same courts that follow each other (18:00, 18:30, 19:00 ...) become
    one line: 'Platz 8 / 5 · 18:00-22:00 (4h free)'. Chains over several courts stay as they are.
    """
    out, singles = [], {}
    for hhmm, text in sorted(rows):
        if " + " in text or " · " not in text:
            out.append((hhmm, text))
            continue
        courts, _, rng = text.rpartition(" · ")
        singles.setdefault(courts, []).append((hhmm, rng.partition("-")[2]))
    for courts, lst in singles.items():
        runs, run = [], [lst[0]]
        for item in lst[1:]:
            if minutes(item[0]) <= minutes(run[-1][1]):
                run.append(item)
            else:
                runs.append(run)
                run = [item]
        runs.append(run)
        for run in runs:
            first, last_end = run[0][0], run[-1][1]
            line = f"{short_courts(courts)} · {first}-{last_end}"
            if len(run) > 1:
                line += f" ({(minutes(last_end) - minutes(first)) / 60:g}h free)"
            out.append((first, line))
    return sorted(out)


EVENING_FROM = 17 * 60


def short_label(loc):
    """'3️⃣ Süßenbrunn (1220)' (without the word Padeldome)."""
    return loc_label(loc).replace("Padeldome ", "")


def court_count(courts):
    """'Platz 8 / 5 / 6 / 7 / +2 more' -> 6"""
    n = 0
    for part in courts.split(" / "):
        m = re.match(r"\+(\d+)", part)
        n += int(m.group(1)) if m else 1
    return n


def block_info(first, line):
    """Reads one compressed line back into numbers (start, end, courts, text)."""
    times = re.findall(r"\d\d:\d\d", line)
    if " + " in line or " · " not in line:       # chain over several courts
        return {"start": times[0] if times else first, "end": times[-1] if times else first,
                "courts": None, "n": 1, "text": line}
    courts, _, rng = line.rpartition(" · ")
    a, b = re.match(r"(\d\d:\d\d)-(\d\d:\d\d)", rng).groups()
    return {"start": a, "end": b, "courts": courts, "n": court_count(courts), "text": line}


def hours_of(b):
    return (minutes(b["end"]) - minutes(b["start"])) / 60


def suggestion(b):
    """What to book: the first court of the block, e.g. 'Platz 8 12:30-15:30 (3h)'."""
    if b["courts"] is None:
        return b["text"]
    return f"{b['courts'].split(' / ')[0]} {b['start']}-{b['end']} ({hours_of(b):g}h)"


def describe_summary(items, prefix=""):
    """Urgent mode: per day and location ONE line with all free time ranges plus a booking tip.

    Wednesday 18-11-2026
    3️⃣ Süßenbrunn (1220) · 08:00-17:30 · up to 4 courts
       💡 Platz 8 11:30-17:30 (6h)
       🌙 Platz 7 18:30-21:30 (3h)
    """
    order = {loc: i for i, (loc, _) in enumerate(LOCATIONS)}
    grouped = {}
    for (loc, date, hhmm), text in items.items():
        if not is_far(loc):
            grouped.setdefault((date, loc), []).append((hhmm, text))
    lines, current_day, count, extra = [], None, 0, 0
    for (date, loc) in sorted(grouped, key=lambda k: (k[0], order.get(k[1], 99))):
        if count >= MAX_WINDOWS:
            extra += 1
            continue
        blocks = [block_info(f, t) for f, t in compress_day(grouped[(date, loc)])]
        spans = []
        for st, en in sorted((minutes(b["start"]), minutes(b["end"])) for b in blocks):
            if spans and st <= spans[-1][1]:
                spans[-1][1] = max(spans[-1][1], en)
            else:
                spans.append([st, en])
        span_txt = " · ".join(f"{a // 60:02d}:{a % 60:02d}-{b // 60:02d}:{b % 60:02d}" for a, b in spans)
        peak = max(b["n"] for b in blocks)
        if date != current_day:
            current_day = date
            d = dt.date.fromisoformat(date)
            if lines:
                lines.append("")
            lines.append(bold(f"{WEEKDAY_NAMES[d.weekday()]} {d:%d-%m-%Y}"))
        head = f"{prefix}{short_label(loc)} · {span_txt}"
        if peak > 1:
            head += f" · up to {peak} courts"
        lines.append(head)
        best = max(blocks, key=lambda b: (hours_of(b), b["courts"] is not None, -minutes(b["start"])))
        lines.append(f"   💡 {suggestion(best)}")
        evening = [b for b in blocks if minutes(b["start"]) >= EVENING_FROM]
        if evening:
            best_ev = max(evening, key=lambda b: (hours_of(b), b["courts"] is not None, -minutes(b["start"])))
            if best_ev is not best:
                lines.append(f"   🌙 {suggestion(best_ev)}")
        count += 1
    if extra:
        lines.append("")
        lines.append(f"... and {extra} more")
    return lines


def describe_urgent(near_cur, new_keys, report):
    """Urgent mode body: one block per location, one line per day with the bookable ranges.

    3️⃣ Süßenbrunn (1220)
    Wed 18.11: 08:00-17:30 · 🆕 18:30-21:30 · up to 4 courts
    """
    days = sorted({d for rows in report.values() for d, *_ in rows})
    grouped = {}
    for (loc, date, hhmm), text in near_cur.items():
        grouped.setdefault((loc, date), []).append((hhmm, text))
    new_by = {}
    for (loc, date, hhmm) in new_keys:
        new_by.setdefault((loc, date), []).append(minutes(hhmm))
    lines = []
    for loc, _ in LOCATIONS:
        if report.get(loc) is None:
            continue
        day_lines = []
        for d in days:
            iso = d.isoformat()
            rows = grouped.get((loc, iso))
            label = f"{WEEKDAY_NAMES[d.weekday()][:3]} {d:%d.%m}"
            if not rows:
                day_lines.append(f"{label}: –")
                continue
            blocks = [block_info(f, t) for f, t in compress_day(rows)]
            spans = []
            for st, en in sorted((minutes(b["start"]), minutes(b["end"])) for b in blocks):
                if spans and st <= spans[-1][1]:
                    spans[-1][1] = max(spans[-1][1], en)
                else:
                    spans.append([st, en])
            fresh = new_by.get((loc, iso), [])
            parts = []
            for a, b in spans:
                is_new = any(a <= m < b for m in fresh)
                parts.append(f"{'🆕 ' if is_new else ''}{a // 60:02d}:{a % 60:02d}-{b // 60:02d}:{b % 60:02d}")
            text = f"{label}: " + " · ".join(parts)
            peak = max(b["n"] for b in blocks)
            if peak > 1:
                text += f" · up to {peak} courts"
            day_lines.append(text)
        if lines:
            lines.append("")
        if all(l.endswith(": –") for l in day_lines):
            lines.append(f"❌ {bold(slink(short_label(loc), click_url(loc)))}: {NOTHING}")
        else:
            first_day = min(d for (l, d) in grouped if l == loc)
            lines.append(f"✅ {bold(slink(short_label(loc), day_url(loc, first_day)))}")
            lines.extend(day_lines)
    return lines


def padelzone_block():
    return "\n".join([heading("PADELZONE · NOT CHECKED AUTOMATICALLY (open to check)"), ""]
                     + [f"🔗 {link(name, url)}" for name, url in PADELZONE_LINKS])


def checked_lines_urgent(report):
    days = sorted({d for rows in report.values() for d, *_ in rows})
    bad = [f"{short_label(loc).split(' ', 1)[1]} {d:%d.%m}"
           for loc, rows in report.items() for d, slots, n, ok in rows if not ok and not n]
    span = f"{days[0]:%d.%m}-{days[-1]:%d.%m}" if len(days) > 1 else f"{days[0]:%d.%m}"
    head = heading(f"CHECKED LOCATIONS {span} · next {urgent_days()} days")
    if bad:
        return [head, "", "⚠️ not read: " + ", ".join(bad)]
    return [head, "", f"✅ all {len(report)} locations read"]


def describe(items, prefix=""):
    """Main locations: {(loc, date_iso, hhmm): text} -> lines grouped by day, e.g.

    Tuesday 17-11-2026  (the date line is bold in Telegram)
    2️⃣ Padeldome Erdberg · Platz 2 · 18:00-20:00
    """
    if urgent_mode():
        return describe_summary(items, prefix)
    order = {loc: i for i, (loc, _) in enumerate(LOCATIONS)}
    grouped = {}
    for (loc, date, hhmm), text in items.items():
        if is_far(loc):
            continue
        grouped.setdefault((date, loc), []).append((hhmm, text))
    lines, current_day, count, extra = [], None, 0, 0
    for (date, loc) in sorted(grouped, key=lambda k: (k[0], order.get(k[1], 99))):
        for _, text in compress_day(grouped[(date, loc)]):
            if count >= MAX_WINDOWS:
                extra += 1
                continue
            if date != current_day:
                current_day = date
                d = dt.date.fromisoformat(date)
                if lines:
                    lines.append("")
                lines.append(bold(f"{WEEKDAY_NAMES[d.weekday()]} {d:%d-%m-%Y}"))
            lines.append(f"{prefix}{slink(loc_label(loc), day_url(loc, date))} · {text}")
            count += 1
    if extra:
        lines.append("")
        lines.append(f"... and {extra} more")
    return lines


def describe_far(items, new=(), report=None):
    """Alternative locations: per location one line per time range, with the days after it.

    🆕 Europahalle (1230)
    20:00-22:00 · Thu 19.11 · Mon 23.11
    Alterlaa (1230) · nothing free
    """
    by_loc = {}
    for (loc, date, hhmm) in items:
        if is_far(loc):
            by_loc.setdefault(loc, {}).setdefault(date, []).append(minutes(hhmm))
    new_set = {(k[0], k[1], minutes(k[2])) for k in new}
    lines, nothing = [], []
    for loc, _ in FAR_LOCATIONS:
        days = by_loc.get(loc)
        name = short_label(loc)
        if not days:
            continue
        ranges, all_new = {}, bool(new_set)
        for date in sorted(days):
            spans = []
            for st in sorted(days[date]):
                en = st + DURATION_MIN
                if spans and st <= spans[-1][1]:
                    spans[-1][1] = max(spans[-1][1], en)
                else:
                    spans.append([st, en])
            d = dt.date.fromisoformat(date)
            for a_, b_ in spans:
                is_new = any((loc, date, m) in new_set for m in days[date] if a_ <= m < b_)
                all_new = all_new and is_new
                ranges.setdefault((a_, b_), []).append(
                    (f"{WEEKDAY_NAMES[d.weekday()][:3]} {d:%d.%m}", is_new))
        if lines:
            lines.append("")
        lines.append(f"{'🆕 ' if all_new else ''}{slink(name, day_url(loc, min(days)))}")
        for (a_, b_), day_list in sorted(ranges.items()):
            rng = f"{a_ // 60:02d}:{a_ % 60:02d}-{b_ // 60:02d}:{b_ % 60:02d}"
            if b_ - a_ > DURATION_MIN:
                rng += f" ({(b_ - a_) / 60:g}h free)"
            lines.append(f"{rng} · " + " · ".join(
                f"{'🆕 ' if (n and not all_new) else ''}{lbl}" for lbl, n in day_list))
    if nothing:
        if lines:
            lines.append("")
        lines.extend(nothing)
    return lines


def weekday_text(days):
    days = sorted(days)
    if len(days) == 7:
        return "any day"
    names = [WEEKDAY_NAMES[i][:3] for i in days]
    if len(days) > 1 and days == list(range(days[0], days[-1] + 1)):
        return f"{names[0]}-{names[-1]}"
    return ", ".join(names)


def conditions_text():
    if urgent_mode():
        opts = urgent_opts()
        cfg = urgent_cfg()
        starts = active_starts()
        if cfg["first"] is not None or cfg["last"] is not None:
            when = f"start {starts[0]}-{starts[-1]}"
        else:
            when = "from 17:00" if "evenings" in opts else "any time"
        where = " · main 4 only" if "main" in opts else ""
        return (f"Next {cfg['days']} days · {weekday_text(cfg['weekdays'])} · "
                f"{DURATION_MIN / 60:g}h block · {when}{where}")
    days = sorted(WEEKDAYS)
    names = [WEEKDAY_NAMES[i][:3] for i in days]
    contiguous = days == list(range(days[0], days[-1] + 1))
    day_txt = f"{names[0]}-{names[-1]}" if contiguous and len(names) > 1 else ", ".join(names)
    hours = DURATION_MIN / 60
    hours_txt = f"{hours:g}h"
    return f"{day_txt} · {hours_txt} window · start {START_TIMES[0]}-{START_TIMES[-1]}"


def header_lines(now):
    return [f"🕒 Execution time of the agent: {now:%d.%m.%Y %H:%M}",
            f"📋 Conditions for booking: {conditions_text()}"]


def coverage_footer(report, now):
    """Short overview of what was checked: one line per location."""
    days = sorted({d for rows in report.values() for d, *_ in rows})
    wd = sorted(WEEKDAYS)
    names = [WEEKDAY_NAMES[i][:3] for i in wd]
    day_txt = f"{names[0]}-{names[-1]}" if wd == list(range(wd[0], wd[-1] + 1)) and len(wd) > 1 else ", ".join(names)
    lines = [heading(f"CHECKED LOCATIONS {days[0]:%d.%m}-{days[-1]:%d.%m} · {day_txt} only"), ""]
    later = set()

    def status(rows):
        free = [f"{d:%d.%m}" for d, slots, n, ok in rows if n]
        bad = []
        for d, slots, n, ok in rows:
            if n or ok:
                continue
            if bookable(d.isoformat(), START_TIMES[-1], now):
                bad.append(f"{d:%d.%m}")
            else:
                later.add(d)
        return free, bad

    for loc, name in LOCATIONS + FAR_LOCATIONS:
        rows = report.get(loc)
        if rows is None:
            continue
        free, bad = status(rows)
        short = slink(short_label(loc), click_url(loc))
        mark = ""
        if bad:
            lines.append(f"⚠️ {mark}{short} · not read: " + ", ".join(bad))
        elif free:
            first_iso = min(d for d, slots, n, ok in rows if n).isoformat()
            short = slink(short_label(loc), day_url(loc, first_iso))
            lines.append(f"✅ {mark}{short} · free on " + ", ".join(free) + " (see above)")
        else:
            lines.append(f"❌ {mark}{short} · {NOTHING}")
    if later:
        lines.append("⏳ " + ", ".join(f"{d:%d.%m}" for d in sorted(later))
                     + " · not bookable yet (opens 14 days before each start)")
    return lines


def make_title(show, first_run):
    # Count places per day (a 4h block is one option, not five windows).
    n = len({(k[0], k[1]) for k in show})
    if urgent_mode():
        if first_run:
            return "Urgent watch started"
        return "URGENT: free padel court" if n == 1 else f"URGENT: {n} free padel options"
    if first_run:
        return "Court watcher started"
    return "Free padel court" if n == 1 else f"{n} free padel options"


def day_url(loc, date_iso):
    ts = int(dt.datetime.combine(dt.date.fromisoformat(date_iso), dt.time(8, 0), TZ).timestamp())
    return page_url(loc, ts)


def free_buttons(current):
    """One button per location with something free: opens that location on its earliest free day."""
    first = {}
    for (loc, date, _hhmm) in current:
        if loc not in first or date < first[loc]:
            first[loc] = date
    out = []
    for loc, _ in LOCATIONS + FAR_LOCATIONS:
        if loc in first:
            d = dt.date.fromisoformat(first[loc])
            out.append((f"{short_label(loc)} · {WEEKDAY_NAMES[d.weekday()][:3]} {d:%d.%m}",
                        day_url(loc, first[loc])))
    return out


def send_telegram(title, message, click, buttons=(), topic=None):
    """Sends a message (tournaments use it). Needs the secrets TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID."""
    if not os.environ.get("TELEGRAM_BOT_TOKEN") or not os.environ.get("TELEGRAM_CHAT_ID"):
        return False
    text = f"🎾 {title}\n\n{message}"
    if len(text) > 3500:  # Telegram's limit is 4096 characters (HTML tags count too)
        text = plain(text)[:3490].rsplit("\n", 1)[0] + "\n…"
    keys = W.markup([[(t, u)] for t, u in list(buttons)[:8]] or [[("Open booking page", click)]])
    res = W._tg("sendMessage", text=telegram_html(text), parse_mode="HTML", disable_web_page_preview="true",
                reply_markup=keys, message_thread_id=W.topic(topic))
    return (res.get("message_id") if isinstance(res, dict) else None) or (res is not None)


def notify(title, message, click, tags="tennis", buttons=(), topic=None):
    """Sends the message; returns its id (or True). Stops the run when Telegram did not take it."""
    mid = send_telegram(title, message, click, buttons, topic)
    if not mid:
        print("Telegram message was not sent (secrets missing or network error).")
        sys.exit(3)
    return mid


def fetch_day(page, url):
    try:
        page.goto(url, wait_until="networkidle")
    except Exception as exc:  # noqa: BLE001
        text = str(exc)
        if "Timeout" not in text or "ERR_" in text:
            raise                      # the connection itself failed: nothing to read
        # The page may have loaded but never went "quiet" (a tracker or chat widget keeps talking).
        # Carry on with what is there: the court list is checked below.
        print("NOTE: page did not go quiet within 30 s, reading what is already loaded.")
    page.wait_for_selector("div.court[data-cid]", timeout=20000)
    page.wait_for_timeout(1000)
    return page.evaluate(JS)


def diagnose(url):
    """One plain web request, only to show in the log WHY pages do not load (blocked, no answer, or fine)."""
    t0 = time.time()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "padel-watch/1.0 (log diagnostic)"})
        with urllib.request.urlopen(req, timeout=15) as r:
            size = len(r.read(300000))
            print(f"DIAG: plain request -> HTTP {r.status} in {time.time() - t0:.1f} s, {size} bytes, "
                  f"server: {r.headers.get('server', '?')}")
    except urllib.error.HTTPError as exc:
        print(f"DIAG: plain request -> HTTP {exc.code} in {time.time() - t0:.1f} s, server: {exc.headers.get('server', '?')}")
    except Exception as exc:  # noqa: BLE001
        print(f"DIAG: plain request failed after {time.time() - t0:.1f} s: {type(exc).__name__}")


def snap_path():
    return URGENT_SNAP if urgent_mode() else SNAP


def load_state():
    """Returns (first_run, {(loc, date, hhmm): text})."""
    path = snap_path()
    if not path.exists():
        return True, {}
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].strip() != STATE_HEADER:
        return True, {}  # old format from an earlier version: start fresh
    old = {}
    for l in lines[1:]:
        parts = l.strip().split("|")
        if len(parts) >= 4:
            old[tuple(parts[:3])] = "|".join(parts[3:])
    return False, old


def save_state(current):
    out = [STATE_HEADER]
    for (loc, date, hhmm), text in sorted(current.items()):
        out.append(f"{loc}|{date}|{hhmm}|{text}")
    snap_path().parent.mkdir(exist_ok=True)
    snap_path().write_text("\n".join(out) + "\n", encoding="utf-8")


def bookable(date_iso, hhmm, now):
    """True when a window starting at date/hhmm can already be booked (<= 14 days ahead)."""
    h, m = map(int, hhmm.split(":"))
    start = dt.datetime.combine(dt.date.fromisoformat(date_iso), dt.time(h, m), TZ)
    return start <= now + dt.timedelta(days=BOOK_AHEAD_DAYS)


def is_network_error(exc):
    """True when the website did not answer at all (timeout, connection refused ...), as opposed to a changed page."""
    text = str(exc)
    return any(w in text for w in ("Timeout", "ERR_CONNECTION", "ERR_NAME", "ERR_INTERNET", "ERR_TIMED_OUT", "ERR_NETWORK"))


def health_threshold():
    """On request (button) you hear about a problem at once; automatic runs wait for a second failure."""
    return 1 if os.environ.get("MODE", "").strip().lower() == "report" else 2


# ==== MESSAGES (layout of 2026-11-28): week overview, urgent live board, short "new court" ping ========
OVERVIEW_FILE = W.state_file("overview.json")          # the last week overview (replaced by the next one)
BOARD_FILE = W.state_file("urgent_board.json")         # the urgent live board and its "new" pings
MAX_HTML = 3900
esc = html.escape


def club(loc):
    """'Erdberg', 'Stadlau', 'Gänserndorf' - the short name used in the messages."""
    name = dict(LOCATIONS).get(loc) or dict(FAR_LOCATIONS).get(loc, loc)
    for word in ("Padeldome ", "The Dome ", "Playpadel "):
        name = name.replace(word, "")
    return name


def hm(m):
    """1080 -> '18', 1230 -> '20:30'"""
    h, mi = divmod(int(m), 60)
    return f"{h}" if mi == 0 else f"{h}:{mi:02d}"


def day_name(d, today):
    label = f"{WEEKDAY_NAMES[d.weekday()][:3]} {d:%d.%m}"
    if d == today:
        return f"TODAY · {label.upper()}"
    if d == today + dt.timedelta(days=1):
        return f"TOMORROW · {label.upper()}"
    return label.upper()


def blocks(items):
    """{(loc, date, hhmm): text} -> {(date, loc): [(start, end, courts text, {hhmm…})]} in time order."""
    rows = {}
    for (loc, date, hhmm), text in items.items():
        rows.setdefault((date, loc), []).append((hhmm, text))
    out = {}
    for key, lst in rows.items():
        found = []
        for first, line in compress_day(lst):
            b = block_info(first, line)
            a, e = minutes(b["start"]), minutes(b["end"])
            courts = b["courts"].replace(" / ", ", ") if b["courts"] else "court change"
            found.append((a, e, courts, {h for h, _ in lst if a <= minutes(h) < e}))
        out[key] = sorted(found)
    return out


def order_key(loc):
    ids = [l for l, _ in LOCATIONS + FAR_LOCATIONS]
    return ids.index(loc) if loc in ids else 99


def not_read(report):
    """'Alte Donau 03.12, 04.12' for days that could not be read (and could be booked)."""
    out = []
    for loc, rows in sorted(report.items(), key=lambda x: order_key(x[0])):
        bad = [f"{d:%d.%m}" for d, slots, n, ok in rows if not ok and not n and bookable(d.isoformat(), "20:00", dt.datetime.now(TZ))]
        if bad:
            out.append(f"{club(loc)} {', '.join(bad[:4])}{' …' if len(bad) > 4 else ''}")
    return out


def fit(lines_with_links, render):
    """Telegram allows 4096 characters: drop links from the end first, then whole lines."""
    lines = list(lines_with_links)
    text = render(lines, len(lines))
    keep = len(lines)
    while len(text) > MAX_HTML and keep > 0:
        keep -= 1
        text = render(lines, keep)
    while len(text) > MAX_HTML and len(lines) > 3:
        lines = lines[:-2] + [("…and more (list too long)", None)]
        text = render(lines, 0)
    return text


# ---- one line per free time window: "🟢 <b>19–23</b>  Erdberg (1030) · Platz 2"
def pc(loc):
    code = POSTCODES.get(loc)
    return f" ({code})" if code else ""


def club_name(loc, date, linked):
    name = esc(club(loc))
    return f'<a href="{esc(day_url(loc, date))}">{name}</a>' if linked else name


def day_clubs(by_day, date):
    """The main clubs free on one day, in order of their first free time: [(loc, [(start, end, courts, hhmms)])]."""
    clubs = [(loc, blks) for (d, loc), blks in by_day.items() if d == date and blks]
    return sorted(clubs, key=lambda x: (x[1][0][0], order_key(x[0])))


def club_block(loc, date, blks, new, linked, icon="🎾"):
    """🎾 Erdberg (1030)            <- link to that day's booking page
          • 14–18 · Platz 1, 3
          • 20:30–22:30 · Platz 2  🆕"""
    out = [f"{icon} <b>{club_name(loc, date, linked)}</b>{esc(pc(loc))}"]
    for a, e, courts, hs in blks:
        mark = "  🆕" if any((loc, date, h) in new for h in hs) else ""
        out.append(f"      • <b>{hm(a)}–{hm(e)}</b> · {esc(courts)}{mark}")
    return "\n".join(out)


def hours(blks):
    """All free windows of a club on one day joined: [(8:00, 19:00), (20:30, 23:00)]."""
    out = []
    for a, e, *_ in sorted(blks):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((a, e))
    return out


def summary_line(loc, date, blks, new, linked):
    """Urgent: '🎾 Stadlau (1220)  8–19 · 20:30–23  🆕' (🚗 for the further away clubs)."""
    icon = "🚗" if is_far(loc) else "🎾"
    mark = "  🆕" if any((loc, date, h) in new for *_, hs in blks for h in hs) else ""
    times = " · ".join(f"{hm(a)}–{hm(e)}" for a, e in hours(blks))
    return f"{icon} {club_name(loc, date, linked)}{esc(pc(loc))}  <b>{times}</b>{mark}"


def further_rows(far_items, today, short_days):
    """'Other further away locations': [(loc, [(date, label, blks)])], every day that fits the rules."""
    per_club = {}
    for (date, loc), blks in sorted(blocks(far_items).items()):
        d = dt.date.fromisoformat(date)
        if short_days:
            label = "today" if d == today else "tomorrow" if d == today + dt.timedelta(days=1) else WEEKDAY_NAMES[d.weekday()][:3]
        else:
            label = f"{WEEKDAY_NAMES[d.weekday()][:3]} {d:%d.%m}"
        per_club.setdefault(loc, []).append((date, label, blks))
    return sorted(per_club.items(), key=lambda x: order_key(x[0]))


def footer(report, now, with_time=True):
    bad = not_read(report)
    when = f"checked {now:%H:%M} · " if with_time else ""
    if bad:
        return f"⚠️ <i>{when}not read: {esc('; '.join(bad))}</i>"
    return f"✅ <i>{when}all {len(report)} clubs read</i>"


def render(head, parts, far_rows, foot, keep_links):
    """parts = text lines or ("club", loc, date, blks, new). Links count from the top: main clubs first,
    then the further-away days; the first keep_links of them are links."""
    out, n = list(head), 0
    for p in parts:
        if isinstance(p, str):
            out.append(p)
            continue
        _, loc, date, blks, new, *icon = p
        n += 1
        if icon and icon[0] == "sum":
            out.append(summary_line(loc, date, blks, new, n <= keep_links))
        else:
            out.append(club_block(loc, date, blks, new, n <= keep_links, *(icon or [])))
    fold = next((i for i, l in enumerate(out) if "📍 LATER" in l), None)
    if fold is not None:          # the days under LATER are folded ('show more'): this week and next stay in view
        body = "\n".join(out[fold + 1:]).strip("\n")
        out = out[:fold + 1] + ([f"<blockquote expandable>{body}</blockquote>"] if body else [])
    if far_rows:
        out += ["", "🚗 <b>Other further away locations:</b>"]
        for loc, days in far_rows:
            out.append(f"• <b>{esc(club(loc))}</b>{esc(pc(loc))}")
            bits = []
            for date, label, blks in days:
                n += 1
                lab = f'<a href="{esc(day_url(loc, date))}">{esc(label)}</a>' if n <= keep_links else esc(label)
                bits.append(f"{lab} " + ", ".join(f"{hm(a)}–{hm(e)}" for a, e, *_ in blks))
            out.append("      " + " · ".join(bits))
    out += ["", foot]
    return "\n".join(out)


def fit_links(head, parts, far_rows, foot):
    """Telegram allows 4096 characters: drop links from the end first, then whole days."""
    total = sum(1 for p in parts if not isinstance(p, str)) + sum(len(d) for _, d in far_rows)
    keep = total
    text = render(head, parts, far_rows, foot, keep)
    while len(text) > MAX_HTML and keep > 0:
        keep = max(0, keep - 3)
        text = render(head, parts, far_rows, foot, keep)
    while len(text) > MAX_HTML and len(parts) > 3:
        parts = parts[:-3] + ["…and more (list too long)"]
        text = render(head, parts, far_rows, foot, 0)
    return text


def week_ref(today):
    """On Saturday and Sunday 'this week' means the coming Monday to Sunday."""
    return today + dt.timedelta(days=7 - today.weekday()) if today.weekday() >= 5 else today


def overview_text(current, report, now):
    """Plan my week: this week / next week, one block per day, one line per free window (layout of 2026-11-29)."""
    today = now.date()
    near = {k: v for k, v in current.items() if not is_far(k[0])}
    far = {k: v for k, v in current.items() if is_far(k[0])}
    by_day, far_by_day = blocks(near), blocks(far)
    days = sorted({d for rows in report.values() for d, *_ in rows})
    weeks = DAYS_AHEAD // 7
    head = ["🗓 <b>PLAN MY WEEK · PADELDOME &amp; MORE</b>",
            f"<i>{esc(weekday_text(WEEKDAYS))} · start {hm(minutes(START_TIMES[0]))}–{hm(minutes(START_TIMES[-1]))} · "
            f"{weeks} week{'s' if weeks != 1 else ''}</i>"]
    parts, section, ref = [], None, week_ref(today)
    for d in days:
        if not bookable(d.isoformat(), START_TIMES[-1], now):
            continue                                   # cannot be booked yet: not shown
        week = (d.isocalendar()[1] - ref.isocalendar()[1]) % 53
        name = "THIS WEEK" if week == 0 else "NEXT WEEK" if week == 1 else "LATER"
        if name != section:
            section = name
            parts += ["", f"<b>━━━━ 📍 {name} ━━━━</b>"]
        label = f"📅 <b><u>{WEEKDAY_NAMES[d.weekday()][:3]} {d:%d.%m}</u></b>"
        clubs = day_clubs(by_day, d.isoformat())
        far_clubs = day_clubs(far_by_day, d.isoformat())
        if not clubs and not far_clubs:
            parts += ["", f"{label}  ⚪️ <i>nothing free</i>"]
            continue
        parts += ["", label] + [("club", loc, d.isoformat(), blks, frozenset()) for loc, blks in clubs]
        if not clubs:
            parts.append("   ⚪️ <i>nothing free nearby</i>")
        parts += [("club", loc, d.isoformat(), blks, frozenset(), "🚗") for loc, blks in far_clubs]
    return fit_links(head, parts, [], footer(report, now))


def urgent_since_text():
    words = urgent_words()
    try:
        return dt.datetime.fromisoformat(words[1])
    except (IndexError, ValueError):
        return None


def conditions_short():
    cfg = urgent_cfg()
    starts = active_starts()
    when = "any time" if starts and starts[0] == URGENT_FIRST and starts[-1] == URGENT_LAST else "start"
    span = f"{hm(minutes(starts[0]))}–{hm(minutes(starts[-1]))}" if starts else ""
    where = " · main clubs only" if "main" in urgent_opts() else " · all clubs"
    return f"next {cfg['days']} days · {weekday_text(cfg['weekdays'])} · {when} {span}{where}"


DAY_DOTS = ["🔴", "🟠", "🟡"]


def board_text(current, report, new, now, targets):
    """Urgent: ONE message, edited at every check. Days 🔴 today, 🟠 tomorrow, 🟡 later; numbered free windows."""
    today = now.date()
    near = {k: v for k, v in current.items() if not is_far(k[0])}
    far = {k: v for k, v in current.items() if is_far(k[0])}
    by_day = blocks(near)
    since = urgent_since_text()
    ends = f" · ON until {(since + dt.timedelta(hours=48)).astimezone(TZ):%a %H:%M}" if since else ""
    nxt = now + dt.timedelta(minutes=5)
    head = ["🚨 <b>URGENT · PADELDOME &amp; MORE</b>", f"<i>{esc(conditions_short())}</i>",
            f"⏱ <i>updated {now:%H:%M} · next check ~{nxt:%H:%M}{ends}</i>",
            "<i>times = when a court is free · start up to 2 h before the end · 🚗 = further away</i>"]
    parts = []
    for d in targets:
        diff = (d - today).days
        dot = DAY_DOTS[min(max(diff, 0), 2)]
        label = f"{WEEKDAY_NAMES[d.weekday()][:3]} {d:%d.%m}"
        label = f"TODAY · {label}" if diff == 0 else f"TOMORROW · {label}" if diff == 1 else label
        parts += ["", f"{dot} <b><u>{label}</u></b>"]
        clubs = day_clubs(by_day, d.isoformat()) + day_clubs(blocks(far), d.isoformat())
        if not clubs:
            parts.append("   ⚪️ <i>nothing free</i>")
        parts += [("club", loc, d.isoformat(), blks, new, "sum") for loc, blks in clubs]
    return fit_links(head, parts, [], footer(report, now, with_time=False))


BOARD_BUTTONS = [[("🛑 Stop", "us"), ("🔕 Pause 2 h", "up"), ("⏱ +48 h", "ux")]]


def ping_text(loc, date, block, today):
    a, e, courts, _ = block
    d = dt.date.fromisoformat(date)
    when = "TODAY" if d == today else "TOMORROW" if d == today + dt.timedelta(days=1) else f"{WEEKDAY_NAMES[d.weekday()][:3]} {d:%d.%m}"
    return (f"🆕🎾 <b>NEW FREE COURT</b>\n<b>{esc(club(loc))}{esc(pc(loc))} · {when} {hm(a)}–{hm(e)}</b>\n"
            f"{esc(courts)} · {esc(loc_name(loc))}")


def read_json(path, default):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, type(default)) else default
    except (OSError, ValueError):
        return default


def write_json(path, data):
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def send_overview(current, report, now):
    """Sends the new week overview and removes the previous one."""
    text = overview_text(current, report, now)
    mid = W.send(text, "week", buttons=[[("🚨 Watch these evenings", "w:14w"), ("🔄 Check again", "w:check")]])
    if not mid:
        print("Telegram did not take the overview.")
        sys.exit(3)
    old = read_json(OVERVIEW_FILE, {})
    if old.get("mid"):
        W.retire(old["mid"], old.get("sent"), "↑ replaced by a newer overview")
    write_json(OVERVIEW_FILE, {"mid": mid, "sent": W.now_utc().isoformat(timespec="seconds")})


def update_board(current, report, new, now, targets, first_run):
    """Edits the live board (or sends it), pings what is NEW, removes pings that are not true any more."""
    since = " ".join(urgent_words()[:2])
    st = read_json(BOARD_FILE, {})
    if st.get("since") != since:
        st = {"since": since, "pings": []}
    if not st.get("board"):
        new, first_run = set(), True       # first board of this search: nothing is "new" yet
    text = board_text(current, report, new, now, targets)
    if not (st.get("board") and W.edit(st["board"], text, BOARD_BUTTONS)):
        st["board"] = W.send(text, "urgent", buttons=BOARD_BUTTONS, silent=True)
        st["board_sent"] = W.now_utc().isoformat(timespec="seconds")
        if not st["board"]:
            print("Telegram did not take the live board.")
            sys.exit(3)
    today = now.date()
    near = blocks({k: v for k, v in current.items() if not is_far(k[0])})
    keep = []
    for p in st.get("pings", []):
        loc, date, start = p["key"].split("|")
        still = any(a <= int(start) < e for a, e, _, _ in near.get((date, loc), []))
        started = date == today.isoformat() and int(start) <= now.hour * 60 + now.minute
        if still and date >= today.isoformat() and not started:
            keep.append(p)
        else:
            W.retire(p["mid"], p.get("sent"), f"<s>{esc(p.get('label', 'free court'))}</s> · gone")
    known = {p["key"] for p in keep}
    if not first_run:
        for (date, loc), blks in sorted(near.items()):
            for b in blks:
                key = f"{loc}|{date}|{b[0]}"
                if key in known or not any((loc, date, h) in new for h in b[3]):
                    continue
                mid = W.send(ping_text(loc, date, b, today), "urgent",
                             buttons=[[(f"📲 Book {club(loc)}", day_url(loc, date))]])
                if mid:
                    keep.append({"mid": mid, "key": key, "sent": W.now_utc().isoformat(timespec="seconds"),
                                 "label": f"{club(loc)} {date[8:10]}.{date[5:7]} {hm(b[0])}–{hm(b[1])}"})
                else:
                    print("Telegram did not take a 'new court' message: it is sent again next time.")
                    for h in b[3]:
                        current.pop((loc, date, h), None)          # stays "new" for the next run
    st["pings"] = keep
    write_json(BOARD_FILE, st)



def run_all(page, today=None, now=None):
    now = now or dt.datetime.now(TZ)
    today = today or now.date()
    urgent = urgent_mode()
    if urgent:
        if not urgent_is_on():
            print("Urgent mode is switched off. Nothing to do.")
            return
    days = urgent_days() if urgent else DAYS_AHEAD
    targets = [
        today + dt.timedelta(days=i)
        for i in range(days)
        if (today + dt.timedelta(days=i)).weekday() in active_weekdays()
    ]
    first_run, old = load_state()
    if urgent and not targets:
        print("Urgent mode: none of the next days matches the chosen weekdays, nothing to check.")
        if first_run and still_urgent():
            update_board({}, {}, set(), now, [], True)
        save_state({})
        return
    current = {}
    report = {}
    ok_locations = 0

    scan = LOCATIONS if (urgent and "main" in urgent_opts()) else LOCATIONS + FAR_LOCATIONS
    dead, site_down = 0, False       # locations that did not answer at all
    PROGRESS.step(0, len(scan), "clubs", force=True)
    done_names = []
    for n_loc, (loc, loc_name) in enumerate(scan):
        if done_names:
            PROGRESS.step(n_loc, len(scan), "clubs", " · ".join(f"{x} ✓" for x in done_names[-3:]) + f" · {club(loc)} …")
        done_names.append(club(loc))
        free, names = {}, {}
        seen_dates, seen_slots = set(), set()
        stats = {}
        total = 0
        net_fail = 0
        for target in targets:
            if target in seen_dates:
                continue
            ts = int(dt.datetime.combine(target, dt.time(8, 0), TZ).timestamp())
            try:
                data = fetch_day(page, page_url(loc, ts))
            except Exception as exc:  # noqa: BLE001
                print(f"WARNING: {loc_name}: could not read {target}: {str(exc).splitlines()[0][:150]}")
                if is_network_error(exc):
                    net_fail += 1
                    if net_fail >= 2 and total == 0:   # two timeouts in a row: do not wait for the other days
                        print(f"WARNING: {loc_name}: not answering, skipping its other days.")
                        break
                continue
            n_total, n_free = ingest(data, free, names, seen_dates, seen_slots, stats, only_date=target)
            total += n_total
            print(f"{loc_name} {target}: {n_total} slots on page, {n_free} free")
            time.sleep(1)  # be gentle with the website

        overview = ", ".join(
            f"{WEEKDAY_NAMES[d.weekday()][:3]} {d:%d.%m}: {s[0]} slots, {s[1]} free, {s[2]} free 18-22h"
            for d, s in sorted(stats.items()) if d in set(targets)
        )
        not_found = [f"{d:%d.%m}" for d in targets if d not in seen_dates]
        print(f"OVERVIEW {loc_name}: {overview or 'nothing'}")
        if not_found:
            print(f"WARNING: {loc_name}: days not found on the page: {', '.join(not_found)}")

        if total == 0:
            print(f"WARNING: {loc_name}: no slots found, keeping previous state.")
            for k, v in old.items():
                if k[0] == loc:
                    current[k] = v
            report[loc] = [(d, 0, 0, False) for d in targets]
            if net_fail:
                dead += 1
                if dead >= 3 and ok_locations == 0:   # nothing answers: stop instead of waiting for every timeout
                    print("WARNING: the websites do not answer at all. Stopping early.")
                    site_down = True
                    break
            continue

        ok_locations += 1
        windows = find_windows(free, names, set(targets))
        per_day = {}
        for (date_iso, hhmm), text in windows.items():
            if not bookable(date_iso, hhmm, now):
                continue  # free, but the club does not allow booking it yet
            if urgent:
                h, m = map(int, hhmm.split(":"))
                if dt.datetime.combine(dt.date.fromisoformat(date_iso), dt.time(h, m), TZ) <= now:
                    continue  # already started
            current[(loc, date_iso, hhmm)] = text
            per_day[date_iso] = per_day.get(date_iso, 0) + 1
        rows = []
        for d in targets:
            s = stats.get(d, [0, 0, 0, 0])
            # A day counts as "read" when evening slots (free or booked) were found, or when
            # the page simply shows a normal number of slots (some venues block their evenings
            # on certain days). A broken page only carries a handful of slots.
            # Today is exempt: its evening slots may already be in the past.
            ok = d in seen_dates and (s[3] > 0 or s[0] >= MIN_SLOTS_READ or d == today)
            # Not bookable yet (more than 14 days ahead) counts as "not checkable".
            if not bookable(d.isoformat(), START_TIMES[-1], now):
                ok = False
            rows.append((d, s[0], per_day.get(d.isoformat(), 0), ok))
        report[loc] = rows
        # Days we could not load keep their old state (no false "new" alerts).
        missing = {d.isoformat() for d in targets if d not in seen_dates}
        for k, v in old.items():
            if k[0] == loc and k[1] in missing:
                current[k] = v

    if ok_locations == 0:
        print("No location could be read. The page may have changed.")
        if targets:
            diagnose(page_url(LOCATIONS[0][0], int(dt.datetime.combine(targets[0], dt.time(8, 0), TZ).timestamp())))
        reason = ("the website did not answer (timeouts), no layout problem seen" if dead
                  else "no location could be read (page empty or changed)")
        W.health_report("courts", False, reason, threshold=health_threshold())
        sys.exit(2)
    W.health_report("courts", True)

    new = {k: v for k, v in current.items() if k not in old}
    print("Matching windows now:", len(current), "| new:", len(new))

    if urgent and not still_urgent():
        print("The urgent search was stopped while this check ran: no board.")
    elif urgent:
        update_board(current, report, set(new), now, targets, first_run)
    else:
        send_overview(current, report, now)
    save_state(current)


PROGRESS = W.Progress("URGENT SEARCH" if os.environ.get("MODE", "").strip().lower() == "urgent" else "PLAN NEXT WEEK",
                      "urgent_check" if os.environ.get("MODE", "").strip().lower() == "urgent" else "check")


def main():
    W.prepare_state()
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = W.launch_browser(p)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        # No page.route() here: it would switch off the browser cache, and the club's code and styles would be
        # downloaded again for every day (40 MB per check instead of about 2). Images are off in W.launch_browser.
        W.skip_extras(page)
        try:
            run_all(page)
        except SystemExit as exc:
            if exc.code not in (0, None):
                PROGRESS.fail("the check stopped")
            else:
                PROGRESS.finish()
            raise
        except Exception as exc:  # noqa: BLE001
            W.health_report("courts", False, f"{type(exc).__name__}: {str(exc)[:80]}", threshold=health_threshold())
            PROGRESS.fail(type(exc).__name__)
            raise
        else:
            PROGRESS.finish()                  # the answer is there: the waiting message goes
        finally:
            browser.close()


if __name__ == "__main__":
    W.run_main("Court checks", main)   # a crash is explained in plain words on GitHub
