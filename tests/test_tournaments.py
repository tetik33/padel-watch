import json, datetime as dt, os, pathlib, tempfile, sys
sys.path.insert(0, ".")
import tournaments as E

def card(title, loc, date, time, cat, slots, status):
    return f"{title}\n{loc}\n{date}\n{time}\n{cat}\n{slots}\n{status}\n"
cards_txt = "Offener Bewerb\nNovember 2026\n" + "".join([
 card("PD Süßenbrunn NEWCOMER OPEN SPECIAL","PADELDOME Süßenbrunn - Wien","So. 22.11.2026","16:00 - 21:00","Offener Bewerb - Starter","14/16","Anmeldung geschlossen"),   # closed
 card("PD Süßenbrunn AFTERWORK STARTER","PADELDOME Süßenbrunn - Wien","Di. 24.11.2026","18:30 - 23:00","Offener Bewerb - Starter","15/16","Anmeldung offen"),          # ok
 card("Frühschicht Starter","smash | Leopoldau - Wien","Mi. 25.11.2026","09:00 - 14:00","Offener Bewerb - Starter","1/16","Anmeldung offen"),                        # weekday morning -> out
 card("Turbo-Turnier Newcomer 🚅⚡","The Dome - Wien","Di. 01.12.2026","20:00 - 22:45","Offener Bewerb - Starter","0/16","Anmeldung offen"),                              # ok, same title
 card("Turbo-Turnier Newcomer 🚅⚡","The Dome - Wien","Di. 08.12.2026","18:00 - 20:45","Offener Bewerb - Starter","0/16 (2)","Anmeldung offen"),                         # holiday evening ok
 card("Breakfast Club","PADELDOME Erdberg - Wien","Di. 08.12.2026","09:30 - 14:30","Offener Bewerb - Starter","3/9","Anmeldung offen"),                                 # holiday morning -> ok
 card("Saturday Morning","PADELDOME Alte Donau - Wien","Sa. 05.12.2026","10:00 - 15:00","Offener Bewerb - Starter","16/16 (3)","Anmeldung offen"),                      # full -> out
 card("Saturday Morning Newcomer","PADELDOME Alte Donau - Wien","Sa. 05.12.2026","10:00 - 15:00","Offener Bewerb - Starter","6/16 (1)","Anmeldung offen"),               # weekend ok, waitlist 1
 card("Herren Starter Cup","The Dome - Wien","Sa. 05.12.2026","12:00 - 15:00","Herren - Starter","2/16","Anmeldung offen"),                                              # Herren -> out
 card("Padel Loft Starter","Padel Loft - Steiermark","Sa. 05.12.2026","12:00 - 15:00","Offener Bewerb - Starter","2/16","Anmeldung offen"),                              # other state -> out
]) + "Weiter ›\n"
titles=["PD Süßenbrunn NEWCOMER OPEN SPECIAL","PD Süßenbrunn AFTERWORK STARTER","Frühschicht Starter","Turbo-Turnier Newcomer 🚅⚡","Turbo-Turnier Newcomer 🚅⚡","Breakfast Club","Saturday Morning","Saturday Morning Newcomer","Herren Starter Cup","Padel Loft Starter"]
def href(i): return f"https://padel-austria.at/ranked/tournaments/{i:08x}-1111-2222-3333-444444444444"
# case A: one link per card, but extra non-card links in between (counts differ) -> title matching
anchors=[("https://padel-austria.at/locations/padeldome","PADELDOME")]
for i,t in enumerate(titles): anchors += [(href(i), t), (href(i), "Details")]
anchors.append(("https://padel-austria.at/tournaments?page=2","Weiter"))
cards=E.parse_cards(cards_txt, anchors)
print(len(cards),"cards; links ok:", all(c["url"]==href(i) for i,c in enumerate(cards)))
print("same-title cards got different links:", cards[3]["url"]!=cards[4]["url"])
print("wanted:", [(c["title"][:24], c["date"], c["time"]) for c in cards if E.matches(c) and E.wanted(c)])
print("holidays:", E.holiday_name(dt.date(2026,12,8)), E.holiday_name(dt.date(2026,4,6)), E.holiday_name(dt.date(2026,5,14)), E.holiday_name(dt.date(2026,11,17)))
tmp=pathlib.Path(tempfile.mkdtemp()); E.STATE=tmp/"s.txt"; E.SENT=tmp/"sent.json"
os.chdir(tmp); os.makedirs("state", exist_ok=True)
fails=[]
def check(c, m):
    print(("PASS " if c else "FAIL ")+m)
    if not c: fails.append(m)
sent=[]
E.W.send=lambda text, topic=None, buttons=None, silent=False, html=True: (sent.append((text, buttons, silent)), 100+len(sent))[1]
E.W.retire=lambda *a, **k: True
now=dt.datetime(2026,11,18,15,13,tzinfo=E.TZ); os.environ["MODE"]=""
E.run(all_cards=cards,now=now)
first=sent[0][0]
print(first)
check(first.startswith("🏆 <b>TOURNAMENTS · OPEN FOR YOU</b>") and "match your rules" in first, "first run: the list")
check("📅 <b><u>Tue 24.11</u></b>" in first and "👥 15 / 16 players" in first and "🎉" in first, "days, numbers as the site, holiday")
check("👥 6 / 16 players · waiting list 1" in first, "waiting list as the site writes it")
check(not any(l.startswith(" ") for l in first.splitlines()), "no indented lines")
check(sent[-1][1] and sent[-1][1][0][0][1] == "t:list", "🔄 Refresh button")
sent.clear(); E.run(all_cards=cards,now=now); check(not sent, "second run: nothing new, nothing sent")
c2=[dict(c) for c in cards]; c2[0]["status"]="Anmeldung offen"; c2[0]["taken"]=13   # becomes open
c2.append(dict(cards[1], title="NEW Afterwork", time="19:00-22:00", date="2026-11-26"))
E.run(all_cards=c2,now=now)
print("\n---\n".join(t for t,_,_ in sent))
check(len(sent) == 2, "one alert per tournament")
spot=next(t for t,_,_ in sent if "SPOT FREE" in t); new=next(t for t,_,_ in sent if "NEW TOURNAMENT" in t)
check("🏆 <b>PADEL-AUSTRIA · SPOT FREE</b>" in spot and "📅 Sun 22.11 · <b>16:00–21:00</b>" in spot and "👥 13 / 16 players" in spot,
      "spot free alert")
check("NEW Afterwork" in new and "🔎 your rules:" in new and "🎯 <i>Starter · Offener Bewerb</i>" in new, "new tournament alert")
# many new at once (a new season): one combined message instead of one alert each
sent.clear()
c3 = c2 + [dict(cards[1], title=f"Season {i}", date="2026-12-0%d" % (i + 1), time="19:00-22:00") for i in range(5)]
E.run(all_cards=c3, now=now)
check(len(sent) == 1 and "5 NEW OR FREE TOURNAMENTS" in sent[0][0] and sent[0][0].count("🏆 <b>19:00–22:00</b>") == 5,
      "more than 3 at once: one combined message")
saved = json.loads(E.SENT.read_text())
check(len(saved[-1]["keys"]) == 5, "the combined message goes when all five are closed")
# long list is split into several messages
big=[dict(cards[1], title=f"Event {i}", date=(dt.date(2026,12,10)+dt.timedelta(days=i%20)).isoformat()) for i in range(40)]
os.environ["MODE"]="report"; sent.clear(); E.STATE.unlink(); E.run(all_cards=big,now=now)
check(len(sent) >= 2 and max(len(t) for t,_,_ in sent) < 4000 and sent[1][0].startswith("🏆 <i>(continued)</i>"), "long list split")
if fails:
    print("FAILED:", fails); sys.exit(1)
print("test_tournaments OK")
