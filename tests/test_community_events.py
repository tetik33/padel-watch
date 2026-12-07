"""PadelBlast and Zii Padel: cards are read, registration-open and spot-free alerts go into Live alerts."""
import os, sys, json, tempfile, datetime as dt
sys.path.insert(0, os.getcwd())   # tests run from the repo folder
os.environ.update(TELEGRAM_BOT_TOKEN="t", TELEGRAM_CHAT_ID="1")
os.chdir(tempfile.mkdtemp()); os.makedirs("state")
import community_events as C
import shared as W
fails = []
def check(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m)

# card texts as the pages show them (screenshots of 28.11.2026)
PB = [
    {"text": "🏆 VPC GOLDEN LEAGUE #14\nSun, Nov 29, 11:30 - 13:30\nPADELDOME The Dome, Vienna\nRating range: 1300 - 2500\n"
             "Mexicano • SINGLE • Competitive\n30€\n3/8\nRegistration open", "href": "https://padelblast.co/tournaments/a14"},
    {"text": "VPC Mixed Couple #10\nThu, Dec 3, 20:30 - 22:30\nPadel SÜSSENBRUNN, Vienna\nRating range: 500 - 3500\n"
             "Americano • DOUBLE • Competitive\n30€\nAB\nCD\n1/8\nTEAMS\nRegistration open", "href": "https://padelblast.co/tournaments/m10"},
    {"text": "Fun Game\nSat, Nov 28, 13:30 - 15:30\nPadel SÜSSENBRUNN, Vienna\nRating range: 500 - 3000\n"
             "Mexicano • SINGLE • Competitive\n30€\nEF\n16/16\nCompleted", "href": "https://padelblast.co/tournaments/f1"},
]
ZII = [
    {"text": "Booking open\n€ 23,00\nMONDAY MADNESS 🏓\n🎾 Play with random partners in competitive, balanced matches.\n"
             "King of The Court 👑\n🔥 Advanced and Expert players only.\nDate\tMon 30 Nov at 21:00 - 2h\nLocation\tPadeldome Erdberg\n"
             "Players\t8/12 confirmed\nWaitlist\t0/4\nRegistration and cancellation close 24 hours before the event start.\nView Details",
     "href": ""},
    {"text": "Booking open\n€ 23,00\nFRIDAY FUSION\nMeet new players, mix with different partners.\nDate\nFri 04 Dec at 20:00 - 2h\n"
             "Location\nPadeldome Erdberg\nPlayers\n0/8 confirmed\nWaitlist\n0/5\nView Details", "href": ""},
    {"text": "Booking open\n€ 37,00\n🎄🏆 ZII CHRISTMAS WINTER CUP 2026 ❄️🎄\nThe ultimate Christmas padel showdown is here!\n"
             "Teams battle for the title.\nDate\nSun 13 Dec at 12:30 - 3h 30m\nLocation\nComing soon! 🎄❄️\nTeams\n10 / 10 teams\nView Details",
     "href": ""},
]
today = dt.date(2026, 11, 28)
pb = C.parse_cards("padelblast", PB, today)
m10 = pb["https://padelblast.co/tournaments/m10"]
check(len(pb) == 3 and m10["title"] == "VPC Mixed Couple #10" and m10["day"] == "2026-12-03" and m10["start"] == "20:30"
      and m10["end"] == "22:30", "PadelBlast card read")
check(m10["count"] == 1 and m10["cap"] == 8 and m10["unit"] == "teams" and m10["rating"] == "500–3500"
      and m10["place"] == "Padel Süssenbrunn" and m10["kind"] == "Americano · doubles" and m10["open"], "PadelBlast details")
check(pb["https://padelblast.co/tournaments/a14"]["title"] == "VPC Golden League #14", "emoji removed, shouting toned down")
check(not pb["https://padelblast.co/tournaments/f1"]["open"], "completed = not open")
z = C.parse_cards("zii", ZII, today)
mm, ff, cup = (z[k] for k in sorted(z, key=lambda k: z[k]["day"]))
check(len(z) == 3 and mm["title"] == "Monday Madness" and mm["day"] == "2026-11-30" and mm["start"] == "21:00"
      and mm["end"] == "23:00" and mm["count"] == 8 and mm["cap"] == 12 and mm["waitlist"] == "0 / 4", "Zii card (tabs) read")
check(ff["title"] == "Friday Fusion" and ff["count"] == 0 and ff["place"] == "Padeldome Erdberg", "Zii card (lines) read")
check(cup["end"] == "16:00" and cup["unit"] == "teams" and cup["count"] == 10 and cup["place"] == "location: coming soon",
      "Zii teams event, 3h 30m, location coming soon")

us = C.parse_cards("zii", [{"text": "Booking open\n€ 23,00\nFRIDAY FUSION\nDate\nFri, Dec 4 at 8:00 PM - 2h\nPlayers\n0/8 confirmed", "href": ""}], today)
check([(e["day"], e["start"], e["end"]) for e in us.values()] == [("2026-12-04", "20:00", "22:00")], "Zii date in US format")
pl = C.parse_cards("padelblast", [{"text": "📍 PADELDOME The Dome, Vienna\nVPC X #1\nSun, Nov 29, 11:30 - 13:30\nRating range: 1 - 2\n3/8", "href": "u"}], today)
check(pl["u"]["place"] == "Padeldome The Dome", "PadelBlast place found anywhere in the card")
# ---- runs: first = baseline, then new / opened / spot free
out = []
C.send_alert = lambda source, text, url: (out.append((source, text, url)), 100 + len(out))[1]
ALL_GONE = []
C.W.retire = lambda mid, sent, text: (out.append(("retire", mid, text)), ALL_GONE.append(text))
EDITS = []
C.W.edit = lambda mid, text, buttons=None, html=True: (EDITS.append((mid, text)), True)[1]
now = dt.datetime(2026, 11, 28, 20, 0, tzinfo=C.TZ)
pages = {"padelblast": (PB[:1], "x"), "zii": (ZII[1:2], "x")}
C.main(now, pages)
check(not out and json.load(open("state/community_events.json")).keys() == {"padelblast", "zii"}, "first run: no alerts")
now += dt.timedelta(minutes=10)
full_cup = dict(ZII[2])
C.main(now, {"padelblast": (PB, "x"), "zii": (ZII, "x")})
texts = [t for s, t, u in out]
print("\n\n".join(texts))
check(len(out) == 3, "new: Mixed Couple + Monday Madness + Christmas Cup (Fun Game is completed)")
mc = next(t for t in texts if "Mixed Couple" in t)
check(mc.startswith("🟧 <b>PADELBLAST · REGISTRATION OPEN</b>\n<b>VPC Mixed Couple #10</b>\n📅 Thu 03.12 · <b>20:30–22:30</b>\n"
                    "📍 Padel Süssenbrunn · 💶 30 €\n👥 1 / 8 teams\n🎯 Americano · doubles · rating 500–3500"), "PadelBlast alert layout")
mz = next(t for t in texts if "Monday" in t)
check("<b>ZII PADEL · NEW EVENT</b>" in mz and "👥 8 / 12 confirmed · waitlist 0 / 4" in mz and "📍 Padeldome Erdberg · 💶 23 €" in mz,
      "Zii alert layout")
check(next(u for s, t, u in out if "Mixed" in t) == "https://padelblast.co/tournaments/m10", "button opens the tournament")
check("👥 10 / 10 teams · 🔴 full" in next(t for t in texts if "Christmas" in t), "full event marked")
# a spot frees up in the Christmas Cup (more than 24 h before) and in Golden League
out.clear(); now += dt.timedelta(minutes=10)
pb2 = [dict(PB[0], text=PB[0]["text"].replace("3/8", "8/8")), PB[1], PB[2]]
C.main(now, {"padelblast": (pb2, "x"), "zii": (ZII, "x")})
out.clear(); now += dt.timedelta(minutes=10)
pb3 = [dict(PB[0], text=PB[0]["text"].replace("3/8", "7/8")), PB[1], PB[2]]
z3 = [ZII[0], ZII[1], dict(ZII[2], text=ZII[2]["text"].replace("10 / 10", "9 / 10"))]
C.main(now, {"padelblast": (pb3, "x"), "zii": (z3, "x")})
texts = [t for s, t, u in out]
print("\n\n".join(texts))
check(len(out) == 2 and any("PADELBLAST · SPOT FREE" in t and "👥 7 / 8 players" in t and "it was full" in t for t in texts)
      and any("ZII PADEL · SPOT FREE" in t and "👥 9 / 10 teams" in t for t in texts),
      "spot free alerts")
check(any("🔄 updated" in t for m, t in EDITS), "alerts still shown get the newest numbers (silent edit)")
# nothing changed: nothing sent
out.clear(); now += dt.timedelta(minutes=10)
C.main(now, {"padelblast": (pb3, "x"), "zii": (z3, "x")})
check(not out, "no change, no alert")
# Zii: a spot within 24 h of the start is not sent (registration closed)
out.clear()
zf = [dict(ZII[0], text=ZII[0]["text"].replace("8/12", "12/12"))]
C.main(dt.datetime(2026, 11, 29, 20, 0, tzinfo=C.TZ), {"padelblast": (pb3, "x"), "zii": (zf + z3[1:], "x")})
out.clear()
C.main(dt.datetime(2026, 11, 29, 22, 0, tzinfo=C.TZ), {"padelblast": (pb3, "x"), "zii": (ZII[:1] + z3[1:], "x")})
check(not [t for s, t, u in out if "Monday" in t], "Zii spot inside the last 24 h: no alert")
# empty Zii page is fine; a broken page is a problem
out.clear()
C.main(dt.datetime(2026, 11, 29, 23, 0, tzinfo=C.TZ), {"padelblast": (pb3, "x"), "zii": ([], "No events available yet.")})
check(W.health_read("zii") is None, "'No events available yet' is not a problem")
r = C.main(dt.datetime(2026, 11, 29, 23, 10, tzinfo=C.TZ), {"padelblast": ([], "Loading…"), "zii": ([], "No events available yet.")})
check(r == 3 and W.health_read("padelblast")["fails"] == 1, "PadelBlast without events counts as a failed read")
check(W.health_read("zii") is None, "Zii stays fine")
# events that were missing for a moment come back: no second alert
out.clear()
C.main(dt.datetime(2026, 11, 30, 8, 0, tzinfo=C.TZ), {"padelblast": (pb3, "x"), "zii": (z3, "x")})
check(not [o for o in out if o[0] == "zii"], "events back after an empty page: no second alert")
check(cup["title"] == "Zii Christmas Winter Cup 2026", "title in normal case")
# after the day: alerts removed
out.clear()
C.main(dt.datetime(2026, 12, 4, 8, 0, tzinfo=C.TZ), {"padelblast": (pb3, "x"), "zii": (z3, "x")})
gone = [o for o in out if o[0] == "retire"]
check(gone and all("over" in o[2] for o in gone), "alerts of past events removed")
check(any("Monday Madness</s> · " in t and t.endswith("⛔ full") for m, t in EDITS) and not any("Monday Madness</s> · full" in t for t in ALL_GONE),
      "an event that became full stays as one '⛔ full' line")
check(any("Golden League #14</s> · started" in t for t in ALL_GONE), "an alert goes when the event has started")
check(not any("Christmas" in t and "full" in t for t in ALL_GONE), "an alert sent while full stays")
# Telegram refuses: the event is sent again next time
out.clear()
C.send_alert = lambda *a: None
new = [dict(PB[1], text=PB[1]["text"].replace("#10", "#11"), href="https://padelblast.co/tournaments/m11")]
C.main(dt.datetime(2026, 12, 1, 9, 0, tzinfo=C.TZ), {"padelblast": (pb3 + new, "x"), "zii": (z3, "x")})
C.send_alert = lambda source, text, url: (out.append((source, text, url)), 1)[1]
C.main(dt.datetime(2026, 12, 1, 9, 10, tzinfo=C.TZ), {"padelblast": (pb3 + new, "x"), "zii": (z3, "x")})
check(any("#11" in t for s, t, u in out), "unsent alert is tried again")
# read only every N minutes
C.LAST_FILE.write_text(dt.datetime(2026, 12, 1, 9, 10, tzinfo=C.TZ).isoformat())
check(not C.due(dt.datetime(2026, 12, 1, 9, 15, tzinfo=C.TZ)) and C.due(dt.datetime(2026, 12, 1, 9, 25, tzinfo=C.TZ)),
      "pages read every 15 minutes")
import shared as W
check(W.night_pause(dt.datetime(2026, 12, 1, 3, 0, tzinfo=C.TZ)) and W.night_pause(dt.datetime(2026, 12, 1, 0, 0, tzinfo=C.TZ))
      and not W.night_pause(dt.datetime(2026, 12, 1, 7, 0, tzinfo=C.TZ)) and not W.night_pause(dt.datetime(2026, 12, 1, 23, 59, tzinfo=C.TZ)),
      "night pause 00:00-07:00 Vienna")

# ---- the card finder in a real browser (fake page, no internet)
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
if sync_playwright:
    page_html = ("<div class=grid>" + "".join(
        f"<a href='/tournaments/{i}'><div class=card><img><div class=body><h3>{t}</h3><p>{d}</p><p>Padel X, Vienna</p></div>"
        f"<div class=foot><span>{c}</span><button>Registration open</button></div></div></a>"
        for i, (t, d, c) in enumerate([("A #1", "Thu, Dec 3, 20:30 - 22:30", "1/8"), ("B #2", "Sun, Nov 29, 11:30 - 13:30", "3/8")]))
        + "</div>")
    zii_html = ("<section>" + "".join(
        f"<div class=card><p>Booking open</p><p>€ 23,00</p><h3>{t}</h3><table><tr><td>Date</td><td>{d}</td></tr>"
        f"<tr><td>Players</td><td>{c} confirmed</td></tr></table><button>View Details</button></div>"
        for t, d, c in [("MONDAY", "Mon 30 Nov at 21:00 - 2h", "8/12"), ("FRIDAY", "Fri 04 Dec at 20:00 - 2h", "0/8")]) + "</section>")
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.set_content(page_html)
        cards = pg.evaluate(C.CARDS_JS, "padelblast")
        ev = C.parse_cards("padelblast", cards, today)
        check(len(cards) == 2 and all(e["href"].endswith(f"/tournaments/{i}") for i, e in enumerate(cards))
              and {e["title"] for e in ev.values()} == {"A #1", "B #2"}, "browser: PadelBlast cards and links found")
        pg.set_content(zii_html)
        cards = pg.evaluate(C.CARDS_JS, "zii")
        ev = C.parse_cards("zii", cards, today)
        check(len(cards) == 2 and {e["title"] for e in ev.values()} == {"Monday", "Friday"}
              and all(e["count"] is not None for e in ev.values()), "browser: Zii cards found")
        b.close()
if fails:
    print("FAILED:", fails); sys.exit(1)
print("ALL OK")
