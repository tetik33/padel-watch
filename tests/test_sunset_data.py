"""Sun Set events from their data file (instead of the whole page)."""
import os, sys, json, tempfile, datetime as dt
sys.path.insert(0, os.getcwd())
os.chdir(tempfile.mkdtemp()); os.makedirs("state", exist_ok=True)
import sunset_events as S
fails = []
def check(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m)
NOW = dt.datetime(2026, 12, 2, 9, 0, tzinfo=dt.timezone.utc)
data = [
    {"id": "a", "title": "Sunday Tandem 18.10", "date": "2026-10-18T15:00:00.000Z", "endDate": "2026-10-18T17:00:00.000Z",
     "location": "The Dome Stadlau", "status": "PUBLISHED", "maxParticipants": 32, "price": 24, "_count": {"participants": 30}},
    {"id": "b", "title": "Ladies Night 03.12", "date": "2026-12-03T17:00:00.000Z", "endDate": "2026-12-03T19:00:00.000Z",
     "location": "The Dome Stadlau", "status": "PUBLISHED", "publishAt": None, "maxParticipants": 20, "price": 20,
     "_count": {"participants": 19}},
    {"id": "c", "title": "Secret Draft", "date": "2026-12-20T17:00:00.000Z", "status": "DRAFT", "maxParticipants": 8,
     "price": 10, "_count": {"participants": 0}},
    {"id": "d", "title": "Later 24.12", "date": "2026-12-24T09:00:00.000Z", "publishAt": "2026-12-10T08:00:00.000Z",
     "maxParticipants": 8, "price": 10, "_count": {"participants": 0}},
    {"id": "e", "title": "Big Saturday Padel 05.12", "date": "2026-12-05T09:30:00.000Z", "endDate": "2026-12-05T11:30:00.000Z",
     "location": "The Dome Stadlau", "status": "PUBLISHED", "maxParticipants": 40, "price": 19.5, "_count": {"participants": 40}},
]
ev = S.events_from_data(data, NOW)
check(list(ev) == ["Ladies Night 03.12", "Big Saturday Padel 05.12"], "only upcoming, published, visible events, by date")
check(ev["Ladies Night 03.12"] == {"when": "Thursday 3 December at 18:00 - 20:00", "where": "The Dome Stadlau",
                                   "count": 19, "cap": 20, "price": "20 €"}, "same fields as from the page (Vienna time)")
check(ev["Big Saturday Padel 05.12"]["price"] == "19,50 €" and ev["Big Saturday Padel 05.12"]["count"] == 40, "price with cents")
check(S.event_day("Ladies Night 03.12", ev["Ladies Night 03.12"], NOW.date()) == dt.date(2026, 12, 3), "day found as before")
check(S.events_from_data({"events": data}, NOW) == ev, "list inside an object")
check(S._price("20") == "20 €" and S._price("0") == "0 €" and S._price(24) == "24 €", "price given as text or number")
check(S.events_from_data([], NOW) == {}, "no events at all is fine")
check(S.events_from_data([{"name": "x"}], NOW) is None, "other format -> None (page is read instead)")
check(S.events_from_data("<html>", NOW) is None, "not a list -> None")
check(S.events_from_data({"error": "x"}, NOW) is None, "error object -> None")
# main: data file used, browser never started
out = []
S.set_output = lambda n, v: out.append((n, v))
S.read_data = lambda: S.events_from_data(data, NOW)
S.read_page = lambda: (_ for _ in ()).throw(AssertionError("page must not be read when the data file works"))
S.main()
check(os.path.exists("state/sunset_events.txt") and "Ladies Night 03.12 | 19 / 20" in open("state/sunset_events.txt").read(),
      "snapshot saved from the data file")
# data file broken -> the page is read as before
S.read_data = lambda: None
S.read_page = lambda: "\n".join(["Upcoming Events", "Ladies Night 03.12", "Thursday 3 December at 18:00 - 20:00 (Austria)",
                                 "The Dome Stadlau", "text", "19 / 20 participants", "20 €", "Past Events"])
S.main()
check("Ladies Night 03.12 | 19 / 20" in open("state/sunset_events.txt").read(), "fallback to the page works")
print("FAILED:", fails) if fails else print("ALL OK")
sys.exit(1 if fails else 0)
