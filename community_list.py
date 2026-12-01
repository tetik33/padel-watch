"""🎾 Community events: Sun Set, PadelBlast, Zii Padel and Meetup in one list (or one organizer), by date.

Built from what the checks already saved (state/sunset_details.json, state/community_events.json) and the
Meetup list of the Google script. Every upcoming event is listed, no time limit; a long list continues in a
second message.
"""
import datetime as dt
import html
import json
import re

import shared as W

ORGS = {  # key: (colour square + name, short name, page when an event has no own link)
    "ss": ("🟩", "SUN SET", "Sun Set", "https://sunsetpadel.at/events"),
    "pb": ("🟧", "PADELBLAST", "PadelBlast", "https://padelblast.co/tournaments?communityId=6a6364203f4e607b710ba5ad"),
    "zii": ("🟪", "ZII PADEL", "Zii Padel", "https://ziipadel.com/zii-padel/events"),
    "mu": ("🟦", "MEETUP", "Meetup", "https://www.meetup.com"),
}
ORDER = ["ss", "pb", "zii", "mu"]
MAX = 3900
WD = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
e = html.escape


def tag(org):
    sq, big, _, _ = ORGS[org]
    return f"{sq} <b>{big}</b>"


def spots(count, cap, unit="", waitlist=""):
    """The numbers as the site writes them: '19 / 20 participants', '4 / 8 teams' (+ '· 🔴 full')."""
    if count is None or not cap:
        return ""
    out = f"{count} / {cap} {unit or 'participants'}"
    if waitlist:
        out += f" · waitlist {waitlist}"
    return out + (" · 🔴 full" if count >= cap else "")


# ---- reading the saved lists -> one common shape --------------------------------------------------
def from_sunset(details, today):
    out = []
    for title, d in (details or {}).items():
        try:
            day = dt.date.fromisoformat(d.get("day", ""))
        except ValueError:
            continue
        if day < today:
            continue
        m = re.search(r"\bat\s+(\d{1,2}:\d{2})(?:\s*[-–]\s*(\d{1,2}:\d{2}))?", d.get("when", ""))
        out.append({"org": "ss", "day": day, "start": m.group(1) if m else "", "end": (m.group(2) or "") if m else "",
                    "title": title,
                    "url": d.get("url") or ORGS["ss"][3], "spots": spots(d.get("count"), d.get("cap")),
                    "where": d.get("where", ""), "extra": "", "price": W.euro(d.get("price"))})
    return out


def from_community(saved, today):
    out = []
    for src, org in (("padelblast", "pb"), ("zii", "zii")):
        for ev in ((saved or {}).get(src) or {}).values():
            try:
                day = dt.date.fromisoformat(ev.get("day", ""))
            except ValueError:
                continue
            status = (ev.get("status") or "").lower()
            if day < today or "complet" in status or "cancel" in status:
                continue
            unit = "teams" if ev.get("unit") == "teams" else ("confirmed" if src == "zii" else "players")
            s = spots(ev.get("count"), ev.get("cap"), unit, ev.get("waitlist", ""))
            if not ev.get("open"):
                s = "⚪ registration not open" + (f" · {s}" if s else "")
            extra = " · ".join(x for x in (ev.get("kind", ""), ev.get("rating", "")) if x)
            out.append({"org": org, "day": day, "start": ev.get("start", ""), "end": ev.get("end", ""),
                        "title": ev.get("title", ""), "url": ev.get("url") or ORGS[org][3], "spots": s,
                        "where": ev.get("place", "").replace("location:", "").strip(), "extra": extra,
                        "price": ev.get("price", "")})
    return out


def from_meetup(body, today):
    """The Google script's list: '# v1' then day|time|title|venue|price|going|url."""
    out = []
    if not body or not body.startswith("# v1"):
        return out
    for line in body.splitlines()[1:]:
        f = (line.split("|") + [""] * 7)[:7]
        try:
            day = dt.date.fromisoformat(f[0])
        except ValueError:
            continue
        if day < today:
            continue
        out.append({"org": "mu", "day": day, "start": f[1], "end": "", "title": f[2], "url": f[6] or ORGS["mu"][3],
                    "spots": f"{f[5]} going" if f[5] else "", "where": f[3], "extra": "", "price": W.euro(f[4])})
    return out


# ---- the message -----------------------------------------------------------------------------------
def event_block(ev):
    """🟧 16:00–18:00 · title (link) / 👥 4 / 8 teams / 📍 place · 💶 30 € / 🎯 Americano · doubles · 500–3500"""
    time = ev["start"] + (f"–{ev['end']}" if ev.get("end") else "")
    head = ORGS[ev["org"]][0] + (f" <b>{e(time)}</b> ·" if time else "") + f' <a href="{e(ev["url"])}">{e(ev["title"])}</a>'
    lines = [head]
    if ev.get("spots"):
        lines.append(f"👥 {ev['spots']}" if not ev["spots"].startswith("⚪") else ev["spots"])
    place = " · ".join(x for x in (e(ev.get("where", "")), f"💶 {e(ev['price'])}" if ev.get("price") else "") if x)
    if place:
        lines.append(f"📍 {place}")
    if ev.get("extra"):
        lines.append(f"🎯 <i>{e(ev['extra'])}</i>")
    return "\n".join(lines)


def build(which, events, now, unread=()):
    """which = 'all' or one of ss/pb/zii/mu -> [message texts] (the first one gets the buttons)."""
    today = now.date()
    chosen = [ev for ev in events if which == "all" or ev["org"] == which]
    chosen.sort(key=lambda ev: (ev["day"], ev["start"] or "99", ORDER.index(ev["org"])))
    if which == "all":
        head = ["🎾 <b>COMMUNITY EVENTS · ALL</b>",
                "  ".join(f"{ORGS[o][0]} {ORGS[o][2]}" for o in ORDER),
                "<i>every upcoming event the checks have seen</i>"]
    else:
        head = [f"{ORGS[which][0]} <b>{ORGS[which][1]} EVENTS</b>", "<i>every upcoming event the checks have seen</i>"]
    blocks, last = [], None
    for ev in chosen:
        part = ""
        if ev["day"] != last:
            d = ev["day"]
            label = "today" if d == today else "tomorrow" if d == today + dt.timedelta(days=1) else ""
            part = f"\n📅 <b><u>{WD[d.weekday()]} {d:%d.%m}</u></b>" + (f"  <i>{label}</i>" if label else "") + "\n"
            last = d
        blocks.append((part if part else "\n") + event_block(ev))
    orgs = len({ev["org"] for ev in chosen})
    foot = [f"\n✅ <i>{len(chosen)} event{'s' if len(chosen) != 1 else ''}"
            + (f" · {orgs} organizer{'s' if orgs != 1 else ''}" if which == "all" else "") + "</i>"]
    if unread:
        foot = [f"\n⚠️ <i>{len(chosen)} events · not read: {e(', '.join(unread))}</i>"]
    if not chosen:
        blocks = ["\n⚪️ <i>no upcoming events known right now</i>"]
    msgs, cur = [], "\n".join(head)
    for b in blocks + foot:
        if len(cur) + len(b) > MAX:
            msgs.append(cur)
            cur = "🎾 <i>(continued)</i>"
        cur += "\n" + b
    msgs.append(cur)
    return msgs


def buttons(which):
    if which == "all":
        return [[("🟩 Sun Set", "c:ss"), ("🟧 PadelBlast", "c:pb")], [("🟪 Zii Padel", "c:zii"), ("🟦 Meetup", "c:mu")],
                [("🔄 Refresh", "c:all")]]
    return [[("🌍 All together", "c:all"), ("🔄 Refresh", f"c:{which}")]]


CHOOSE_TEXT = "🎾 <b>COMMUNITY EVENTS</b>\n<i>Which events do you want to see?</i>"
CHOOSE_BUTTONS = [[("🌍 All together", "c:all")], [("🟩 Sun Set", "c:ss"), ("🟧 PadelBlast", "c:pb")],
                  [("🟪 Zii Padel", "c:zii"), ("🟦 Meetup", "c:mu")]]


def load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}
