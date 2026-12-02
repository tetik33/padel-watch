"""PadelBlast and Zii from their data files: the same events as from the pages."""
import os, sys, tempfile
sys.path.insert(0, os.getcwd())
os.chdir(tempfile.mkdtemp()); os.makedirs("state", exist_ok=True)
import community_events as C
fails = []
def check(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m)
pb = [{"_id": "6af198b6415bbe89ad229b31", "name": "🏆 VPC GOLDEN LEAGUE #14", "participantRegister": "single",
       "status": "registration_open", "format": "mexicana", "minRating": 1300, "maxRating": 2500, "price": "30€",
       "startDate": "2026-12-06T09:30:00.000Z", "endDate": "2026-12-06T11:30:00.000Z", "groupCourts": [["a", "b"]],
       "players": [{}, {}, {}], "teamsCount": 0, "club": {"name": "Padeldome The Dome"}},
      {"_id": "6afc5d0040d9930066efcc6f", "name": "VPC Mixed Couple #10", "participantRegister": "team",
       "status": "completed", "format": "americana", "minRating": 500, "maxRating": 3500, "price": "30€",
       "startDate": "2026-12-03T15:00:00.000Z", "endDate": "2026-12-03T17:00:00.000Z", "groupCourts": [["a", "b", "c"]],
       "players": [{}] * 10, "teamsCount": 5, "club": {"name": "Padel SÜSSENBRUNN, Vienna"}}]
ev = C.from_api("padelblast", pb)
g = ev["https://padelblast.co/tournaments/6af198b6415bbe89ad229b31/overview"]
check({k: g[k] for k in ("title", "day", "start", "end", "count", "cap", "unit", "status", "price", "place", "rating", "kind", "open")} ==
      {"title": "VPC Golden League #14", "day": "2026-12-06", "start": "10:30", "end": "12:30", "count": 3, "cap": 8,
       "unit": "players", "status": "Registration open", "price": "30 €", "place": "Padeldome The Dome",
       "rating": "1300–2500", "kind": "Mexicano · singles", "open": True}, "PadelBlast single event like on the page")
m = ev["https://padelblast.co/tournaments/6afc5d0040d9930066efcc6f/overview"]
check((m["count"], m["cap"], m["unit"], m["status"], m["open"], m["place"], m["kind"]) ==
      (5, 6, "teams", "Completed", False, "Padel Süssenbrunn", "Americano · doubles"), "PadelBlast team event, completed")
z = {"events": [
    {"id": "f411", "isTest": False, "name": "MONDAY MADNESS ☄️", "status": "SCHEDULED", "eventType": "KING_OF_THE_COURT",
     "eventDate": "2026-12-07T20:00:00.000Z", "endDate": "2026-12-07T22:00:00.000Z", "participantLimit": 12,
     "waitlistLimit": 4, "waitlistCount": 1, "priceMinor": 2300, "location": "Padeldome Erdberg", "confirmedCount": 3},
    {"id": "b34b", "name": "🎄🏆 ZII CHRISTMAS WINTER CUP 2026 ❄️🎄", "status": "SCHEDULED", "eventType": "TOURNAMENT",
     "eventDate": "2026-12-13T13:30:00.000Z", "endDate": "2026-12-13T17:30:00.000Z", "participantLimit": 20,
     "waitlistLimit": 4, "priceMinor": 4000, "location": "Padelzone Sporthotel", "confirmedCount": 20, "waitlistCount": 0},
    {"id": "test", "isTest": True, "name": "Test", "eventDate": "2026-12-13T13:30:00.000Z"},
    {"id": "c1", "name": "Old one", "status": "COMPLETED", "eventDate": "2026-11-13T13:30:00.000Z", "participantLimit": 8,
     "confirmedCount": 8}]}
ev = C.from_api("zii", z)
mm = ev["https://ziipadel.com/zii-padel/events/f411"]
check((mm["title"], mm["start"], mm["end"], mm["count"], mm["cap"], mm["waitlist"], mm["price"], mm["status"], mm["open"]) ==
      ("Monday Madness", "21:00", "23:00", 3, 12, "1 / 4", "23 €", "Booking open", True), "Zii event like on the page")
cup = ev["https://ziipadel.com/zii-padel/events/b34b"]
check((cup["title"], cup["count"], cup["cap"], cup["unit"], cup["waitlist"]) == ("Zii Christmas Winter Cup 2026", 10, 10, "teams", ""),
      "Zii cup counted in teams")
check("https://ziipadel.com/zii-padel/events/test" not in ev, "test events skipped")
check(ev["https://ziipadel.com/zii-padel/events/c1"]["open"] is False, "completed event not open")
check(C.from_api("zii", {"error": "x"}) is None and C.from_api("zii", [{"x": 1}]) is None and C.from_api("zii", []) == {},
      "other format -> None (page is read instead), empty list is fine")
# safeguards
bad = [dict(pb[0], groupCourts=[])]
check(C.from_api("padelblast", bad) is None, "open event without places -> page read instead")
over = [dict(pb[0], players=[{}] * 9)]
check(C.from_api("padelblast", over) is None, "more players than places -> page read instead")
done = [dict(pb[0], status="completed", groupCourts=[])]
check(C.from_api("padelblast", done) is not None, "finished events do not matter")
new = C.from_api("padelblast", [dict(pb[0], name="NEW NAME", format="roundrobin")])
k = "https://padelblast.co/tournaments/6af198b6415bbe89ad229b31/overview"
oldst = {k: {"title": "VPC Golden League #14", "place": "Padeldome The Dome", "kind": "Mexicano · singles", "rating": "1300–2500"}}
C.keep_known_text(new, oldst)
check((new[k]["title"], new[k]["kind"], new[k]["count"]) == ("VPC Golden League #14", "Mexicano · singles", 3),
      "known event keeps its words, numbers come from the data file")
fresh = C.from_api("padelblast", [dict(pb[0], _id="zzz", format="roundrobin")])
C.keep_known_text(fresh, oldst)
check(fresh["https://padelblast.co/tournaments/zzz/overview"]["kind"] == "Round robin · singles", "new event: words from the data file")
# main: data files used, no browser; one data file broken -> only that page read
C.read_api = lambda s: C.from_api(s, pb if s == "padelblast" else z) if s == "padelblast" else None
read = []
C.read_pages = lambda srcs: (read.extend(srcs), {s: (None, "TimeoutError: x") for s in srcs})[1]
C.due = lambda now: True
C.W.night_pause = lambda now=None: False
C.main()
check(read == ["zii"], "only the source whose data file failed is read with the browser")
check("padelblast" in C.load(C.STATE_FILE, {}), "PadelBlast saved from its data file")
print("FAILED:", fails) if fails else print("ALL OK")
sys.exit(1 if fails else 0)
