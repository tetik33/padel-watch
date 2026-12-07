"""PadelBlast (Vienna Padel Community) and Zii Padel events -> Live alerts.

One alert when registration opens for a tournament/event (a new one, or one that was closed before),
and one when a FULL event gets a free spot again. Alerts are removed when the event day is over.
Started by the Sun Set workflow (every 5 minutes); it reads the two pages at most every
[community] every_min minutes. Both pages are filled by JavaScript, so a real browser reads them.
"""
import datetime as dt
import html
import json
import os
import re
import sys
import unicodedata
from zoneinfo import ZoneInfo

import shared as W

TZ = ZoneInfo("Europe/Vienna")
SOURCES = {
    "padelblast": {"name": "PadelBlast", "label": "PADELBLAST",
                   "url": W.get("community", "padelblast_url",
                                "https://padelblast.co/tournaments?communityId=6a6364203f4e607b710ba5ad"),
                   "button": "Register on PadelBlast"},
    "zii": {"name": "Zii Padel", "label": "ZII PADEL",
            "url": W.get("community", "zii_url", "https://ziipadel.com/zii-padel/events"),
            "button": "Register on Zii Padel"},
}
EVERY_MIN = W.get("community", "every_min", 15)
ZII_CLOSE_HOURS = W.get("community", "zii_closes_hours", 24)   # Zii: registration closes this long before the start
STATE_FILE = W.state_file("community_events.json")             # {source: {key: event}} from the last read
SENT_FILE = W.state_file("community_messages.json")            # alerts sent: removed when their day is over
LAST_FILE = W.state_file("community_last.txt")                 # time of the last read (to read every N minutes)

MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                      "nov", "dec"], 1)}
WD = r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*"


# ---- small text helpers -------------------------------------------------------------------------
def clean(text):
    """Removes emojis and extra spaces: '🏆 VPC GOLDEN LEAGUE #14' -> 'VPC GOLDEN LEAGUE #14'."""
    out = "".join(c for c in text if unicodedata.category(c)[0] in "LNPZ" or c in "#&+'")
    return re.sub(r"\s+", " ", out).strip(" -·•")


def nice(text):
    """SHOUTED words in normal case, short ones without vowels (VPC) kept: 'VPC GOLDEN CUP' -> 'VPC Golden Cup'."""
    keep = lambda w: len(w) <= 4 and not re.search(r"[AEIOUÄÖÜ]", w)
    return " ".join(w.capitalize() if w.isupper() and not keep(w) else w for w in clean(text).split())


def day_of(month, day, today):
    """The date for 'Dec 3' without a year: the next one, or a recent one (up to 2 months back)."""
    try:
        d = dt.date(today.year, month, day)
    except ValueError:
        return None
    if d < today - dt.timedelta(days=60):
        d = d.replace(year=d.year + 1)
    return d


def hm(t):
    h, m = t.split(":")
    return f"{int(h):02d}:{m}"


def lines_of(text):
    """innerText of a card -> lines (a table row 'Date<TAB>Mon 30 Nov' becomes two lines)."""
    return [l.strip() for l in re.split(r"[\n\t]", text or "") if l.strip()]


# ---- PadelBlast cards -----------------------------------------------------------------------------
def parse_padelblast(card, today):
    """One card -> event dict, or None. Card text (from the page):
    VPC Mixed Couple #10 / Thu, Dec 3, 20:30 - 22:30 / Padel SÜSSENBRUNN, Vienna / Rating range: 500 - 3500 /
    Americano • DOUBLE • Competitive / 30€ / 1/8 / TEAMS / Registration open"""
    ls = lines_of(card.get("text"))
    di = next((i for i, l in enumerate(ls) if re.match(
        rf"^{WD},?\s+([A-Za-z]{{3}})[a-z]*\.?\s+(\d{{1,2}}),?\s+(\d{{1,2}}:\d{{2}})\s*[-–]\s*(\d{{1,2}}:\d{{2}})", l)), None)
    if di is None:
        return None
    m = re.match(rf"^{WD},?\s+([A-Za-z]{{3}})[a-z]*\.?\s+(\d{{1,2}}),?\s+(\d{{1,2}}:\d{{2}})\s*[-–]\s*(\d{{1,2}}:\d{{2}})",
                 ls[di])
    day = day_of(MONTHS.get(m.group(1).lower(), 0), int(m.group(2)), today)
    title = next((nice(l) for l in reversed(ls[:di]) if clean(l)), "")
    if not day or not title:
        return None
    ev = {"title": title, "day": day.isoformat(), "start": hm(m.group(3)), "end": hm(m.group(4)),
          "place": "", "rating": "", "kind": "", "count": None, "cap": None, "unit": "players",
          "status": "", "url": card.get("href") or ""}
    rest = ls[di + 1:]
    ev["price"] = W.euro(next((l for l in rest if "€" in l), ""))
    other = lambda l: not re.search(r"(?i)rating|•|€|^\d+\s*/\s*\d+|^teams$|registration|completed|cancel|closed|full", l) \
        and len(l) > 3 and clean(l)
    place = next((l for l in ls if re.search(r",\s*(Vienna|Wien)\b", l)), "") or next((l for l in rest if other(l)), "")
    if place:
        ev["place"] = nice(re.sub(r",\s*(Vienna|Wien)\b.*$", "", place))
    joined = "\n".join(rest)
    r = re.search(r"(?i)rating range:?\s*(\d+)\s*[-–]\s*(\d+)", joined)
    if r:
        ev["rating"] = f"{r.group(1)}–{r.group(2)}"
    k = next((l for l in rest if "•" in l), "")
    if k:
        parts = [p.strip() for p in k.split("•")]
        kind = parts[0]
        if len(parts) > 1:
            kind += " · " + {"double": "doubles", "single": "singles"}.get(parts[1].lower(), parts[1].lower())
        ev["kind"] = kind
    for i, l in enumerate(rest):
        c = re.match(r"^(\d+)\s*/\s*(\d+)(\s*teams)?$", l, re.I)
        if c:
            ev["count"], ev["cap"] = int(c.group(1)), int(c.group(2))
            nxt = rest[i + 1] if i + 1 < len(rest) else ""
            if c.group(3) or nxt.lower() == "teams":
                ev["unit"] = "teams"
            break
    st = next((l for l in reversed(rest) if re.search(r"(?i)registration|completed|closed|full|cancel|ongoing|live", l)), "")
    ev["status"] = st
    return ev


def padelblast_open(ev):
    s = ev["status"].lower()
    return "open" in s and "not open" not in s


# ---- Zii Padel cards ------------------------------------------------------------------------------
# "Mon 30 Nov at 21:00 - 2h", also "Mon, Nov 30 at 9:00 PM - 3h 30m"
ZII_DATE = re.compile(rf"{WD},?\s+(?:(?P<d1>\d{{1,2}})\s+(?P<m1>[A-Za-z]{{3}})[a-z]*\.?|(?P<m2>[A-Za-z]{{3}})[a-z]*\.?\s+(?P<d2>\d{{1,2}}))"
                      r",?\s+(?:at\s+)?(?P<h>\d{1,2}):(?P<min>\d{2})\s*(?P<ap>[AaPp]\.?[Mm]\.?)?"
                      r"(?:\s*[-–]\s*(?:(?P<lh>\d+)\s*h)?\s*(?:(?P<lm>\d+)\s*m(?:in)?)?)?")


def parse_zii(card, today):
    """One card -> event dict, or None. Card text (from the page):
    Booking open / € 23,00 / MONDAY MADNESS 🏓 / (description) / Date / Mon 30 Nov at 21:00 - 2h /
    Location / Padeldome Erdberg / Players / 8/12 confirmed / Waitlist / 0/4 / … / View Details"""
    ls = lines_of(card.get("text"))
    di = next((i for i, l in enumerate(ls) if ZII_DATE.search(l)), None)
    if di is None:
        return None
    m = ZII_DATE.search(ls[di])
    mon = (m.group("m1") or m.group("m2")).lower()
    day = day_of(MONTHS.get(mon, 0), int(m.group("d1") or m.group("d2")), today)
    if not day:
        return None
    hh, mm = int(m.group("h")), m.group("min")
    ampm = (m.group("ap") or "").lower()
    if ampm == "pm" and hh < 12:
        hh += 12
    elif ampm == "am" and hh == 12:
        hh = 0
    start = f"{hh:02d}:{mm}"
    length = int(m.group("lh") or 0) * 60 + int(m.group("lm") or 0)
    end = ""
    if length:
        e = int(start[:2]) * 60 + int(start[3:]) + length
        end = f"{e // 60 % 24:02d}:{e % 60:02d}"
    pi = next((i for i, l in enumerate(ls[:di]) if "€" in l), None)
    after = ls[pi + 1:di] if pi is not None else ls[1:di]
    title = next((nice(l) for l in after if clean(l) and l.lower() not in ("date",)), "")
    if not title:
        return None
    status = next((l for l in ls[:pi if pi is not None else di]
                   if re.search(r"(?i)booking|registration|sold out|full|closed|coming", l)), "")

    def value(name, pattern=r"."):
        """The value next to a label ('Players' -> '8/12 confirmed'), on the next line or the same line."""
        for i, l in enumerate(ls):
            v = ls[i + 1] if l.lower() == name and i + 1 < len(ls) else (
                l[len(name):].strip(" :") if l.lower().startswith(name + " ") or l.lower().startswith(name + ":") else None)
            if v and re.search(pattern, v):
                return v
        return ""

    ev = {"title": title, "day": day.isoformat(), "start": start, "end": end, "place": "", "rating": "",
          "kind": "", "count": None, "cap": None, "unit": "players", "waitlist": "", "status": status,
          "url": card.get("href") or "", "price": W.euro(ls[pi]) if pi is not None else ""}
    place = clean(value("location"))
    ev["place"] = "location: coming soon" if re.search(r"(?i)coming soon|tba|tbd", place) else place
    for name, unit in (("players", "players"), ("teams", "teams")):
        c = re.match(r"^(\d+)\s*/\s*(\d+)", value(name, r"^\d+\s*/\s*\d+"))
        if c:
            ev["count"], ev["cap"], ev["unit"] = int(c.group(1)), int(c.group(2)), unit
            break
    w = re.match(r"^(\d+)\s*/\s*(\d+)", value("waitlist", r"^\d+\s*/\s*\d+"))
    if w:
        ev["waitlist"] = f"{w.group(1)} / {w.group(2)}"
    return ev


def zii_open(ev):
    s = ev["status"].lower()
    return ("open" in s or not s) and "closed" not in s


PARSERS = {"padelblast": (parse_padelblast, padelblast_open), "zii": (parse_zii, zii_open)}


# ---- the sites' own data files (read first: a fraction of the whole page) ----
def _community_id():
    m = re.search(r"communityId=([0-9a-f]+)", SOURCES["padelblast"]["url"])
    return m.group(1) if m else ""


API = {"padelblast": W.get("community", "padelblast_api",
                           "https://api.padelblast.co/api/tournaments?communityId=" + _community_id()),
       "zii": W.get("community", "zii_api", "https://ziipadel.com/api/events")}
FORMATS = {"americana": "Americano", "americano": "Americano", "mexicana": "Mexicano", "mexicano": "Mexicano",
           "roundrobin": "Round robin", "swiss": "Swiss"}


def _local(value):
    try:
        d = dt.datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return (d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)).astimezone(TZ)


def _status(value):
    return str(value or "").replace("_", " ").strip().capitalize()


def api_padelblast(item):
    start, end = _local(item.get("startDate")), _local(item.get("endDate"))
    name = nice(str(item.get("name") or ""))
    if not start or not name or not item.get("_id"):
        return None
    teams = str(item.get("participantRegister") or "").lower() == "team"
    courts = sum(len(g) for g in item.get("groupCourts") or [] if isinstance(g, list))
    players = item.get("players") if isinstance(item.get("players"), list) else []
    club = item.get("club") if isinstance(item.get("club"), dict) else {}
    fmt = str(item.get("format") or "").lower()
    rating = (f"{item['minRating']}–{item['maxRating']}"
              if isinstance(item.get("minRating"), int) and isinstance(item.get("maxRating"), int) else "")
    ev = {"title": name, "day": start.date().isoformat(), "start": f"{start:%H:%M}", "end": f"{end:%H:%M}" if end else "",
          "place": nice(re.sub(r",\s*(Vienna|Wien)\b.*$", "", str(club.get("name") or ""))), "rating": rating,
          "kind": (FORMATS.get(fmt, fmt.capitalize()) + (" · doubles" if teams else " · singles")) if fmt else "",
          "count": (item.get("teamsCount") if teams else len(players)),
          "cap": (courts * (2 if teams else 4)) or None, "unit": "teams" if teams else "players",
          "status": _status(item.get("status")),
          "url": f"https://padelblast.co/tournaments/{item['_id']}/overview", "price": W.euro(item.get("price"))}
    if not isinstance(ev["count"], int):
        ev["count"] = None
    return ev


def api_zii(item):
    start, end = _local(item.get("eventDate")), _local(item.get("endDate"))
    name = nice(str(item.get("name") or ""))
    if not start or not name or not item.get("id") or item.get("isTest") is True:
        return None
    teams = "TOURNAMENT" in str(item.get("eventType") or "").upper()     # a cup: 2 players per team
    count, cap = item.get("confirmedCount"), item.get("participantLimit")
    count = (count // 2 if teams else count) if isinstance(count, int) else None
    cap = (cap // 2 if teams else cap) if isinstance(cap, int) else None
    wl, wc = item.get("waitlistLimit"), item.get("waitlistCount")
    status = str(item.get("status") or "").upper()
    price = item.get("priceMinor")
    place = clean(str(item.get("location") or ""))
    return {"title": name, "day": start.date().isoformat(), "start": f"{start:%H:%M}", "end": f"{end:%H:%M}" if end else "",
            "place": "location: coming soon" if re.search(r"(?i)coming soon|tba|tbd", place) else place,
            "rating": "", "kind": "", "count": count, "cap": cap, "unit": "teams" if teams else "players",
            "waitlist": f"{wc} / {wl}" if not teams and isinstance(wl, int) and wl > 0 and isinstance(wc, int) else "",
            "status": "Booking open" if status == "SCHEDULED" else _status(status),
            "url": f"https://ziipadel.com/zii-padel/events/{item['id']}",
            "price": W.euro(f"€ {price / 100:.2f}") if isinstance(price, int) else ""}


def from_api(source, data):
    """The site's data file -> {key: event} like parse_cards. None when it does not look as expected."""
    items = data.get("events") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return None
    convert = api_padelblast if source == "padelblast" else api_zii
    out = {}
    for item in items:
        ev = convert(item) if isinstance(item, dict) else None
        if ev:
            ev["open"] = PARSERS[source][1](ev)
            out[ev["url"]] = ev
    if items and not out:
        return None                                     # entries we cannot read: the format changed
    if source == "padelblast":
        # The maximum is worked out from the courts (4 players or 2 teams per court). If that looks impossible
        # for an event that is still open (no courts, or more people than places), the page is read instead.
        for ev in out.values():
            if re.search(r"(?i)complet|cancel", ev["status"]):
                continue
            if not ev["cap"] or (ev["count"] is not None and ev["count"] > ev["cap"]):
                print(f"PadelBlast: places of '{ev['title']}' unclear in the data file.")
                return None
    return out


KEEP_TEXT = ("title", "place", "kind", "rating")   # an event already known keeps the words it had in its messages


def keep_known_text(events, old):
    """Events read from the data file that were already known keep their title, place and 🎯 line exactly
    as before, so no message changes its look. Only numbers and status come from the data file."""
    for key, ev in events.items():
        o = (old or {}).get(key) or {}
        for f in KEEP_TEXT:
            if o.get(f):
                ev[f] = o[f]
    return events


def read_api(source):
    """{key: event} from the data file, or None (then the page is read with a browser as before)."""
    import urllib.request
    try:
        req = urllib.request.Request(API[source], headers={"Accept": "application/json",
                                                           "User-Agent": "padel-watch (checks every 15 min)"})
        with urllib.request.urlopen(req, timeout=30) as r:
            events = from_api(source, json.loads(r.read().decode("utf-8")))
    except Exception as exc:  # noqa: BLE001
        print(f"{SOURCES[source]['name']}: data file not readable ({type(exc).__name__}), reading the page instead.")
        return None
    if events is None:
        print(f"{SOURCES[source]['name']}: data file looks different, reading the page instead.")
    return events


def read_all():
    """{source: (cards, text)} like read_pages; a source read from its data file gives ("data", events)."""
    out = {}
    for source in SOURCES:
        events = read_api(source)
        if events is not None:
            out[source] = ("data", events)
    rest = [s for s in SOURCES if s not in out]
    if rest:
        out.update(read_pages(rest))
    return out


def parse_cards(source, cards, today):
    """[{text, href}] -> {key: event}. The key is the event's link, or title + day."""
    parse, is_open = PARSERS[source]
    out = {}
    for c in cards:
        ev = parse(c, today)
        if not ev:
            continue
        ev["open"] = is_open(ev)
        out[ev["url"] if ev["url"] and ev["url"] != SOURCES[source]["url"] else f"{ev['title']}|{ev['day']}"] = ev
    return out


# ---- what changed -> alerts -----------------------------------------------------------------------
def starts_at(ev):
    try:
        return dt.datetime.fromisoformat(f"{ev['day']}T{ev['start']}").replace(tzinfo=TZ)
    except (KeyError, ValueError):
        return None


def full(ev):
    return ev.get("count") is not None and ev.get("cap") and ev["count"] >= ev["cap"]


def changes(source, events, old, now):
    """[(kind, key, event)] with kind 'open' (registration opened / new event) or 'spot' (a full one got room)."""
    out = []
    for key, ev in events.items():
        if not ev["open"] or ev["day"] < now.date().isoformat():
            continue
        start = starts_at(ev)
        if start and start <= now:
            continue
        before = old.get(key)
        if before is None or not before.get("open"):
            out.append(("open", key, ev))
            continue
        if full(before) and ev.get("count") is not None and ev.get("cap") and ev["count"] < ev["cap"]:
            if source == "zii" and start and start - now < dt.timedelta(hours=ZII_CLOSE_HOURS):
                continue                     # Zii closes registration 24 h before: a spot then cannot be taken
            out.append(("spot", key, ev))
    return out


def short_day(ev):
    d = dt.date.fromisoformat(ev["day"])
    return f"{W.WEEKDAY_SHORT[d.weekday()]} {d:%d.%m}"


def alert_text(source, kind, ev, before=None, updated=None):
    """Same look as the Sun Set alerts; written again (silently) at every check when the numbers change."""
    src = SOURCES[source]
    e = html.escape
    if kind == "open":
        head = f"{src['label']} · " + ("REGISTRATION OPEN" if source == "padelblast" else "NEW EVENT")
    else:
        head = f"{src['label']} · SPOT FREE"
    time = ev["start"] + (f"–{ev['end']}" if ev.get("end") else "")
    square = {"padelblast": "🟧", "zii": "🟪"}[source]
    lines = [f"{square} <b>{head}</b>", f"<b>{e(ev['title'])}</b>", f"📅 {short_day(ev)}" + (f" · <b>{time}</b>" if time else "")]
    place = (ev.get("place") or "").replace("location:", "").strip()
    if place or ev.get("price"):
        lines.append("📍 " + " · ".join(x for x in (e(place), f"💶 {ev['price']}" if ev.get("price") else "") if x))
    people = people_text(source, ev)
    if people:
        lines.append("👥 " + people)
    extra = " · ".join(x for x in (e(ev["kind"]) if ev.get("kind") else "", f"rating {e(ev['rating'])}" if ev.get("rating") else "") if x)
    if extra:
        lines.append(f"🎯 {extra}")
    if kind == "spot":
        lines.append("<i>it was full</i>")
    if updated:
        lines.append(f"<i>🔄 updated {updated:%H:%M}</i>")
    return "\n".join(lines)


def people_text(source, ev):
    """The numbers as the site writes them: '4 / 8 teams', '8 / 12 confirmed · waitlist 0 / 5' (+ '🔴 full')."""
    if ev.get("count") is None or not ev.get("cap"):
        return ""
    word = "teams" if ev.get("unit") == "teams" else ("confirmed" if source == "zii" else "players")
    out = f"{ev['count']} / {ev['cap']} {word}"
    if ev.get("waitlist"):
        out += f" · waitlist {html.escape(str(ev['waitlist']))}"
    return out + (" · 🔴 full" if ev["count"] >= ev["cap"] else "")


def update_counts(sent, state, now):
    """Alerts still shown: written again (silently) when the number of players changed since."""
    keep = []
    for m in sent:
        ev = ((state or {}).get(m.get("source")) or {}).get(m.get("key")) if m.get("key") else None
        if m.get("marked"):                            # filled up: stays as one '⛔ full' line
            keep.append(m)
            continue
        shown = [m.get("count"), m.get("waitlist")]
        if ev and ev.get("count") is not None and [ev.get("count"), ev.get("waitlist")] != shown:
            ok = W.edit(m["mid"], alert_text(m["source"], m.get("kind", "open"), ev, updated=now),
                        buttons=[[(SOURCES[m["source"]]["button"], ev.get("url") or SOURCES[m["source"]]["url"])]])
            if not ok:
                continue                               # the message is gone (deleted in Telegram)
            m["count"], m["waitlist"] = ev.get("count"), ev.get("waitlist")
        keep.append(m)
    return keep


# ---- reading the pages ----------------------------------------------------------------------------
# In the page: every smallest block that holds one event (a date line and a count), with its link.
CARDS_JS = r"""(kind) => {
  const date = kind === 'zii'
    ? /\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\w*,?\s+(\d{1,2}\s+[A-Za-z]{3}\w*\.?|[A-Za-z]{3}\w*\.?\s+\d{1,2}),?\s+(at\s+)?\d{1,2}:\d{2}/g
    : /\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\w*,?\s+[A-Za-z]{3}\w*\.?\s+\d{1,2},?\s+\d{1,2}:\d{2}/g;
  const dates = t => (t.match(date) || []).length;
  const want = t => dates(t) > 0 && /\d+\s*\/\s*\d+/.test(t);
  const all = [...document.querySelectorAll('body *')].filter(el => want(el.innerText || ''));
  // the smallest block with a date and a count, then widened as long as it still holds only this one event
  // (so the title, the status and the link above the details table belong to it)
  const cards = all.filter(el => !all.some(o => o !== el && el.contains(o))).map(el => {
    while (el.parentElement && el.parentElement !== document.body && dates(el.parentElement.innerText || '') === 1) el = el.parentElement;
    return el;
  }).filter((el, i, arr) => arr.indexOf(el) === i);
  return cards.map(el => {
    const own = el.closest('a[href]') || el.querySelector('a[href]');
    let href = own ? own.href : '';
    if (!href) {
      // a card that opens by a click: look for a link with the card's title one level up
      const up = el.parentElement && el.parentElement.querySelector('a[href*="event"], a[href*="tournament"]');
      href = up ? up.href : '';
    }
    return {text: el.innerText, href};
  });
}"""
EMPTY = {"zii": re.compile(r"(?i)no events available"), "padelblast": re.compile(r"(?i)no tournaments|no events")}


def read_pages(sources):
    """{source: (cards or None, page text)}. A page that does not load gives (None, error)."""
    from playwright.sync_api import sync_playwright

    out = {}
    with sync_playwright() as p:
        browser = W.launch_browser(p)
        try:
            for source in sources:
                # Vienna time and European dates, like on your phone (GitHub runs in UTC with US settings)
                page = browser.new_page(locale="en-GB", timezone_id="Europe/Vienna")
                page.route("**/*", lambda route: route.abort()
                           if route.request.resource_type in ("image", "font", "media") else route.continue_())
                try:
                    page.goto(SOURCES[source]["url"], wait_until="domcontentloaded", timeout=45000)
                    # the list is filled a moment later: wait for a count like "8/12" or the "no events" text
                    try:
                        page.wait_for_function(
                            "document.body && (/\\d+\\s*\\/\\s*\\d+/.test(document.body.innerText) || "
                            "/no (events|tournaments)/i.test(document.body.innerText))", timeout=25000)
                    except Exception:  # noqa: BLE001
                        print(f"{SOURCES[source]['name']}: no events on the page after 25 s.")
                    page.wait_for_timeout(1500)
                    text = page.inner_text("body")
                    cards = page.evaluate(CARDS_JS, source)
                    out[source] = (cards, text)
                except Exception as exc:  # noqa: BLE001
                    out[source] = (None, f"{type(exc).__name__}: {str(exc).splitlines()[0][:100]}")
                finally:
                    page.close()
        finally:
            browser.close()
    return out


# ---- memory ---------------------------------------------------------------------------------------
def load(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save(path, data):
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def due(now):
    """True when the last read is at least every_min minutes old (the Sun Set workflow runs every 5 minutes)."""
    try:
        last = dt.datetime.fromisoformat(LAST_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return True
    return (now - last).total_seconds() >= EVERY_MIN * 60 - 30


def tidy_sent(sent, today, state=None, now=None):
    """Alerts that are not useful any more (event over, started, full or cancelled): deleted
    (or shortened when Telegram no longer allows deleting)."""
    keep = []
    for m in sent if isinstance(sent, list) else []:
        why = "over" if m.get("day") and m["day"] < today.isoformat() else ""
        ev = ((state or {}).get(m.get("source")) or {}).get(m.get("key")) if m.get("key") else None
        if not why and ev:
            status = (ev.get("status") or "").lower()
            if "cancel" in status:
                why = "cancelled"
            elif not m.get("was_full") and ("complet" in status or (ev.get("count") is not None and ev.get("cap")
                                                                 and ev["count"] >= ev["cap"])):
                why = "full"
            elif now and ev.get("start") and m.get("day") == today.isoformat() and ev["start"] <= f"{now:%H:%M}":
                why = "started"
        if why == "full":
            # Filled up: kept as one line until it is over or about 2 days old (a free spot sends a new alert).
            if not m.get("marked"):
                icon = {"padelblast": "🟧", "zii": "🟪"}.get(m.get("source"), "🎾")
                title = (ev or {}).get("title") or m.get("label", "event")
                place = ((ev or {}).get("place") or "").replace("location:", "").strip()
                parts = [f"{icon} <s>{html.escape(title)}</s>", short_day(ev) if (ev or {}).get("day") else "",
                         html.escape(place), "⛔ full"]
                W.edit(m.get("mid"), " · ".join(p for p in parts if p), buttons=[])
                m["marked"] = True
            keep.append(m)
        elif why:
            W.retire(m.get("mid"), m.get("sent"), f"<s>{html.escape(m.get('label', 'event'))}</s> · {why}")
        else:
            keep.append(m)
    return keep


def send_alert(source, text, url):
    if not (os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID")):
        print("Telegram is not configured, alert only printed:\n" + text)
        return True
    return W.send(text, "alerts", buttons=[[(SOURCES[source]["button"], url or SOURCES[source]["url"])]])


def main(now=None, pages=None):
    W.prepare_state()
    now = now or dt.datetime.now(TZ)
    if W.muted("community"):
        print("PadelBlast & Zii Padel are muted. Nothing checked.")
        return 0
    W.drop_old_alerts(SENT_FILE)        # every 5 minutes, also at night: alerts go after about 2 days
    if pages is None and W.night_pause(now):
        print("Night pause (00:00-07:00): PadelBlast & Zii are not read now, to spare their sites.")
        return 0
    if pages is None and not due(now):
        print(f"Read less than {EVERY_MIN} minutes ago, nothing to do.")
        return 0
    pages = pages if pages is not None else read_all()
    LAST_FILE.write_text(now.isoformat(timespec="seconds") + "\n", encoding="utf-8")
    state = load(STATE_FILE, {})
    sent = tidy_sent(load(SENT_FILE, []), now.date())
    failed = False
    fresh = W.back_from_vacation("community")
    for source, (cards, text) in pages.items():
        name = SOURCES[source]["name"]
        if cards is None:
            print(f"{name}: page did not load ({text}).")
            W.health_report(source, False, text)
            failed = True
            continue
        from_data = cards == "data"
        events = text if from_data else parse_cards(source, cards, now.date())
        if not from_data and not events and not EMPTY[source].search(text or ""):
            print(f"{name}: no events found. First lines: " + " | ".join(lines_of(text)[:12])[:500])
            # the public page text, saved so Claude can see what the page showed (no secrets in it)
            W.state_file(f"debug_{source}.txt").write_text(
                f"{now:%d.%m.%Y %H:%M} · {len(cards)} blocks found\n\n--- page ---\n{(text or '')[:6000]}\n\n--- blocks ---\n"
                + "\n---\n".join(c.get("text", "")[:800] for c in cards[:6]) + "\n", encoding="utf-8")
            W.health_report(source, False, "no events found on the page")
            failed = True
            continue
        W.health_report(source, True)
        print(f"{name}: {len(events)} events read" + (" from the data file." if from_data else " from the page."))
        old = None if fresh else state.get(source)   # back from vacation: remember, no alerts
        if from_data:
            keep_known_text(events, old)
        if old is None:
            state[source] = events
            print(f"{name}: first run, list saved, no alert.")
            continue
        ok = True
        for kind, key, ev in changes(source, events, old, now):
            text_ = alert_text(source, kind, ev, old.get(key))
            print(text_ + "\n")
            mid = send_alert(source, text_, ev.get("url"))
            if not mid:
                ok = False                              # Telegram did not take it: keep the old state for this one
                events[key] = old.get(key) or {**ev, "open": False}
                continue
            if mid is not True:
                sent.append({"mid": mid, "day": ev["day"], "label": f"{SOURCES[source]['name']} · {ev['title']}",
                             "source": source, "key": key, "kind": kind, "count": ev.get("count"),
                             "waitlist": ev.get("waitlist"),
                             "was_full": bool(ev.get("count") is not None and ev.get("cap") and ev["count"] >= ev["cap"]),
                             "sent": W.now_utc().isoformat(timespec="seconds")})
        # an event that is no longer listed is remembered until its day: if it comes back, no second alert
        state[source] = {**{k: v for k, v in old.items() if v.get("day", "") >= now.date().isoformat()}, **events}
        failed = failed or not ok
    sent = tidy_sent(sent, now.date(), state, now)          # full / cancelled / started since the alert
    sent = update_counts(sent, state, now)                  # the alerts still shown get the newest numbers
    save(STATE_FILE, state)
    save(SENT_FILE, sent)
    return 3 if failed else 0


if __name__ == "__main__":
    sys.exit(W.run_main("PadelBlast & Zii Padel", main))
