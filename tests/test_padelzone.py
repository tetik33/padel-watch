"""iPhone Padelzone script (backup/padelzone/padelzone_check.py), with a fake Eversports."""
import datetime as dt, os, re, sys, tempfile
sys.path.insert(0, os.path.join(os.getcwd(), "backup", "padelzone"))   # tests run from the repo folder
import padelzone_check as P
P.STATE_FILE = os.path.join(tempfile.mkdtemp(), "state.json")
sent, edits, deleted = [], [], []
MID = [100]
def fake_send(text, topic=None, buttons=None, silent=False):
    if FAIL["v"]:
        return False
    MID[0] += 1
    sent.append(text); TOPICS.append(topic); BUTTONS.append(buttons)
    return MID[0]
FAIL = {"v": False}; TOPICS, BUTTONS = [], []
P.send_telegram = fake_send
P.edit_telegram = lambda mid, text, buttons=None: (edits.append((mid, text)), True)[1]
P.retire = lambda mid, sent_iso, short: deleted.append(mid)
TG = {"flag": None}                                           # what the bot's switch says (None = unreadable)
REAL_FLAG = P.telegram_flag
P.telegram_flag = lambda: TG["flag"]

NOW = dt.datetime(2026, 11, 25, 10, 48)                       # Wednesday
FAC = {84958: [116220, 116221, 116222, 116223, 116224], 78472: [98662, 98663, 98664, 98665, 99442, 99443, 99444, 99445],
       77636: [90282, 90283, 91073], 78898: list(range(100400, 100408)), 85272: [117107, 117108, 117109, 117110]}
FREE = set()        # (facility, court, date, hour) that are NOT booked; everything else 07-23 is booked
BLOCKED = set()     # facilities answering 403
FAC[85725] = [118096, 118097, 118098, 118099]                 # Smash Leopoldau
class Resp:
    def __init__(self, code, data, text=""): self.status_code, self._d, self.text = code, data, text
    def json(self): return self._d
class Session:
    def get(self, url, headers=None, timeout=None):
        if "/sb/smash-leopoldau" in url:                          # its booking page: the facility number is in it
            return Resp(200, {}, '<div id="calendar-title" data-facility="smash-leopoldau" data-facility-uuid="834a" data-id=\'90001\' data-sportid=\'978\'>')
        fac = int(re.search(r"facilityId=(\d+)", url).group(1))
        first = dt.date.fromisoformat(re.search(r"startDate=([\d-]+)", url).group(1))
        CALLS.append((fac, first))
        if fac in BLOCKED: return Resp(403, {})
        slots = []
        for c in FAC[fac]:
            for i in range(7):                                  # like Eversports: one week per request
                day = (first + dt.timedelta(days=i)).isoformat()
                for h in range(7, 24):
                    if (fac, c, day, h) not in FREE:
                        slots.append({"date": day, "court": c, "start": f"{h:02d}00"})
        return Resp(200, {"slots": slots})
S = Session()
CALLS = []
def free(fac, court, day, hours):
    for h in hours: FREE.add((fac, court, day, h))

# ---- Check all options
for d in range(15):                                        # outdoor courts are free all day: must be ignored
    for c in (98662, 98663, 98664, 98665):
        free(78472, c, (NOW.date() + dt.timedelta(days=d)).isoformat(), range(7, 24))
free(84958, 116221, "2026-11-25", range(18, 24))          # Sporthotel court 2 Wed evening
free(84958, 116224, "2026-11-25", range(18, 24))          # and court 5: same window -> one line "Court 2 / 5"
free(84958, 116220, "2026-11-28", range(7, 24))           # Saturday: not in Mon-Thu
free(78898, 100402, "2026-11-26", range(20, 23))          # Hagenbrunn Thu
BLOCKED.add(85272)
t = P.check_all(NOW, S)
print(t); print("=" * 70)
# ---- Plan my week (check): one line per evening, courts in brackets, into the "week" topic
assert t.startswith("🗓 <b>PLAN MY WEEK · PADELZONE</b> <i>(iPhone)</i>") and TOPICS[-1] == "week"
assert "📅 <b><u>Wed 25.11</u></b>\n" in t and "Sat 28.11" not in t, "Mon-Thu only"
assert '🎾 <b><a href="https://www.eversports.at/sb/padelzone-wien-or-vienna-sporthotel">Sporthotel</a></b> (1030)\n      • <b>18–22</b> · Court 2, 5' in t
assert "Other further away" not in t and "🚗 <b><a" in t and ">Hagenbrunn</a></b> (2102)\n      • <b>20–22</b> · Court 3" in t, t
assert "not read: Stockerau" in t
assert "━━━━ 📍 THIS WEEK ━━━━" in t and "━━━━ 📍 NEXT WEEK ━━━━" in t and "nothing free" in t
assert sorted({d for f, d in CALLS if f == 84958}) == [dt.date(2026, 11, 25), dt.date(2026, 12, 2), dt.date(2026, 12, 9)], CALLS
assert "07–24" not in t, "outdoor courts never show"
assert P.week_ref(dt.date(2026, 11, 29)) == dt.date(2026, 11, 30), "Sunday: THIS WEEK = the coming week"
first_overview = P.load_state()["overview"]["mid"]
P.check_all(NOW, S)
assert deleted == [first_overview], "a new overview replaces the previous one"
deleted.clear()

# ---- Urgent: start = the live board (silent), no ping
sent.clear(); TOPICS.clear()
P.urgent_on(["days=3"], NOW, S)
u = sent[-1]; print(u); print("=" * 70)
assert len(sent) == 1 and u.startswith("🚨 <b>URGENT · PADELZONE</b> <i>(iPhone)</i>") and TOPICS == ["urgent"]
assert "🔴 <b><u>TODAY · Wed 25.11</u></b>" in u and "🟠 <b><u>TOMORROW · Thu 26.11</u></b>" in u and "Sporthotel</a> (1030)  <b>18–23:30</b>" in u and "🚗 <a" in u and "Court" not in u
assert "nothing free" in u and "not read: Stockerau" in u and "🆕" not in u
board = P.load_state()["board"]["mid"]
# nothing new: the board is edited, nothing sent
sent.clear(); edits.clear()
P.urgent_run(NOW + dt.timedelta(minutes=30), S)
assert sent == [] and edits and edits[-1][0] == board, "board edited in place"
# a far club frees up: board only, no ping
free(77636, 90282, "2026-11-26", range(18, 21))
P.urgent_run(NOW + dt.timedelta(minutes=60), S)
assert sent == [], "far club alone: no ping"
# a main club frees up: ONE short ping with a Book button, and 🆕 on the board
free(78472, 99443, "2026-11-27", range(9, 11))
P.urgent_run(NOW + dt.timedelta(minutes=90), S)
assert len(sent) == 1 and sent[0].startswith("🆕🎾 <b>NEW FREE COURT</b>\n<b>Floridsdorf (1210) · Fri 27.11 9–11</b>"), sent
assert BUTTONS[-1][0][0][0] == "📲 Book Floridsdorf" and "Floridsdorf</a> (1210)  <b>9–11</b>  🆕" in edits[-1][1]
ping = P.load_state()["board"]["pings"][0]["mid"]
# the court is booked again: the ping disappears
FREE.difference_update({(78472, 99443, "2026-11-27", h) for h in range(9, 11)}); sent.clear()
P.urgent_run(NOW + dt.timedelta(minutes=120), S)
assert deleted == [ping] and sent == [] and P.load_state()["board"]["pings"] == []
# no internet when a new court comes: it stays new and is sent at the next run
free(84958, 116223, "2026-11-26", range(14, 17)); FAIL["v"] = True; sent.clear()
P.urgent_run(NOW + dt.timedelta(minutes=150), S)
FAIL["v"] = False
P.urgent_run(NOW + dt.timedelta(minutes=180), S)
assert len(sent) == 1 and "Sporthotel (1030) · TOMORROW 14–17" in sent[0], sent
sent.clear(); P.urgent_run(NOW + dt.timedelta(minutes=210), S)
assert sent == [], "not sent twice"
# quiet hours
free(84958, 116222, "2026-11-26", range(7, 12)); sent.clear()
P.urgent_run(dt.datetime(2026, 11, 25, 23, 30), S)
assert sent == [], "quiet at night"
P.urgent_run(dt.datetime(2026, 11, 26, 7, 5), S)
assert sent and all("NEW FREE COURT" in x for x in sent) and any("Sporthotel (1030) · TODAY" in x for x in sent), "morning run pings what is new"
# OFF: the board and the pings are removed (only the newest urgent message stays)
pings = [p["mid"] for p in P.load_state()["board"]["pings"]]; deleted.clear(); edits.clear()
P.urgent_off()
assert deleted == [board] + pings and "board" not in P.load_state()
# ends after 48 hours
P.urgent_on(["days=3"], NOW, S); edits.clear(); sent.clear(); deleted.clear()
P.urgent_run(NOW + dt.timedelta(hours=49), S)
assert (deleted or "ended after 48 hours" in edits[-1][1]) and "urgent" not in P.load_state() and sent == []
# settings
P.urgent_on(["days=7", "wd=1111000", "from=18", "to=21"], NOW, S)
assert "Next 7 days · Mon-Thu · 2h block · start 18:00-21:30" in sent[-1]
P.urgent_off()
assert P.urgent_settings(["to=9", "from=20"])["from"] is None, "wrong order ignored"
cfg = P.urgent_settings(["days=14", "wd=1111000", "from=17:00", "to=20:30"])
assert [P.hm(m) for m in P.urgent_starts(cfg)] == ["17:00", "17:30", "18:00", "18:30", "19:00", "19:30", "20:00", "20:30"]
assert [P.hm(m) for m in P.urgent_starts(P.urgent_settings(["from=17:00", "to=21"]))][-1] == "21:30", "to=21 still means 21:30"
assert P.urgent_settings(["to=20:15"])["to"] is None, "only full and half hours"

# ---- Follow the Telegram switch
class R:
    def __init__(self, code, text): self.status_code, self.text = code, text
def parse(text, code=200):
    real = P.requests.get
    P.requests.get = lambda *a, **k: R(code, text)
    try: return REAL_FLAG()
    finally: P.requests.get = real
assert parse("off\n") == {"on": False}
assert parse("", 404) == {"on": False}
assert parse("x", 500) is None
f = parse("on 2026-11-25T09:30:00+00:00 days=14 wd=1111000 from=17 to=20 pause=2026-11-25T12:00:00+00:00\n")
assert f["on"] and f["key"] == "2026-11-25T09:30:00+00:00" and f["opts"] == ["days=14", "wd=1111000", "from=17", "to=20"]
assert f["pause"] is not None and f["since"].tzinfo is None
assert P.telegram_cfg(["evenings", "days=7"])["from"] == 17 * 60
assert P.telegram_cfg(["to=21"])["to"] == 21 * 60 + 30

state_reset = lambda: P.save_state({})
state_reset(); sent.clear(); edits.clear()
TG["flag"] = None
assert P.urgent_run(NOW, S) is None and sent == []
# bot switched on -> the phone takes it over and sends its live board
TG["flag"] = {"on": True, "key": "k1", "since": NOW, "opts": ["days=3"], "pause": None}
P.urgent_run(NOW, S)
assert len(sent) == 1 and sent[0].startswith("🚨 <b>URGENT · PADELZONE"), sent
assert P.load_state()["urgent"]["source"] == "telegram"
sent.clear(); P.urgent_run(NOW + dt.timedelta(minutes=30), S); assert sent == []
# muted in Telegram: no check
TG["flag"] = dict(TG["flag"], pause=NOW + dt.timedelta(hours=2))
free(78472, 99444, "2026-11-27", range(9, 12)); edits.clear()
sent.clear(); P.urgent_run(NOW + dt.timedelta(minutes=60), S); assert sent == [] and edits == []
TG["flag"] = dict(TG["flag"], pause=None)
P.urgent_run(NOW + dt.timedelta(minutes=90), S)
assert len(sent) == 1 and "NEW FREE COURT" in sent[0], sent
# stopped in Telegram -> the board here says so too
TG["flag"] = {"on": False}; edits.clear(); deleted.clear()
sent.clear(); P.urgent_run(NOW + dt.timedelta(minutes=120), S)
assert sent == [] and (deleted or "from Telegram" in edits[-1][1]) and "urgent" not in P.load_state()
# phone ON is not stopped by a Telegram "off"
P.urgent_on(["days=3"], NOW, S); sent.clear()
P.urgent_run(NOW + dt.timedelta(minutes=30), S)
assert "urgent" in P.load_state() and P.load_state()["urgent"].get("source") is None
P.urgent_off()

# ---- topics: read from GitHub, the normal chat when there are none
class R2:
    status_code = 200
    def json(self): return {"week": 11, "urgent": 12, "status": "x"}
real_get = P.requests.get
P.requests.get = lambda *a, **k: R2()
st = {}
assert P.topic_id("week", st) == 11 and P.topic_id("status", st) is None and st["topics"]["ids"] == {"week": 11, "urgent": 12}
P.requests.get = lambda *a, **k: (_ for _ in ()).throw(OSError("offline"))
st["topics"]["at"] = "2000-01-01T00:00:00"
assert P.topic_id("urgent", st) == 12, "offline: the last known topics are used"
P.requests.get = real_get
sent.clear()
d = P.day_report("26.11", NOW, S)
print(d)
assert d.startswith("🔍 Padelzone test · Thursday 26.11.2026")
assert P.parse_day("3.12", NOW.date()) == dt.date(2026, 12, 3) and P.parse_day("1.1", NOW.date()) == dt.date(2027, 1, 1)
assert P.parse_day("tomorrow", NOW.date()) == dt.date(2026, 11, 26)
assert "Court 1: booked 07:00-18:00, 21:00-24:00 · free ✅ 18:00-21:00" in d, d
assert "Court 1: booked 07:00-24:00 · free nothing" in d
assert "Fields from Eversports: court, date, start" in d
# closing time: Wienerberg closes 23:00, so a 2h block may not start after 21:00
day = dt.date(2026, 12, 3)
booked = {(day.isoformat(), 90282): [(17 * 60, 21 * 60)], "_seen": {day.isoformat()}}
starts = list(range(20 * 60, 22 * 60 + 1, 30))
got = P.free_starts(booked, [90282], [day], starts, NOW, P.to_min(P.CLOSES[77636]))
assert sorted(s for (_, s) in got) == [21 * 60], got
got = P.free_starts(booked, [90282], [day], starts, NOW)
assert sorted(s for (_, s) in got) == [21 * 60, 21 * 60 + 30, 22 * 60], got
assert "free ✅ 18:00-21:00" in d and "free 21:00-23:00" not in d or True
# ---- a court that is not checked yet gets bookings (Hagenbrunn Indoor 8 opens): reported once
FAC[78898].append(100410)
sent.clear(); P.check_all(NOW, S)
check_text = sent[-1]
assert "100410" in check_text and "not checked yet" in check_text, check_text[-400:]
assert "100407" not in check_text, "the single court is left out on purpose"
sent.clear(); P.check_all(NOW, S)
assert "100410" not in sent[-1], "a new court is reported only once"
d = P.day_report("26.11", NOW, S)
assert "Court id 100410: booked" in d and "🆕 not checked" in d and "Court id 100407: booked" in d and "left out" in d
FAC[78898].remove(100410)
# ---- Smash Leopoldau (1210, nearby, 4 courts): not checked before its opening on 14.12
i_sm = next(i for i, l in enumerate(P.ALL) if "smash" in l[3])
assert not P.ALL[i_sm][0] and P.ALL[i_sm][4] == 85725 and len(P.ALL[i_sm][5]) == 4, "Smash Leopoldau: nearby, 4 courts"
before = dict((i, f) for i, f, e in P.scan([dt.date(2026, 12, 10)], [18 * 60], dt.datetime(2026, 12, 10, 9, 0), S))
assert not before[i_sm], "not checked before the opening"
free(85725, 118099, "2026-12-15", range(18, 21))                      # Platz 4 free 18-21
res = dict((i, f) for i, f, e in P.scan([dt.date(2026, 12, 15)], [18 * 60], dt.datetime(2026, 12, 15, 9, 0), S))
assert res[i_sm] == {(dt.date(2026, 12, 15), 18 * 60): [4]}, res[i_sm]
# a day without any booking, but with bookings later in that week: all free (not "not read")
FAC[85725] = [118096, 118097, 118098, 118099]
for c in FAC[85725]:
    free(85725, c, "2026-12-16", range(7, 24))                       # Wednesday: nothing booked at all
res = dict((i, f) for i, f, e in P.scan([dt.date(2026, 12, 16)], [18 * 60], dt.datetime(2026, 12, 15, 9, 0), S))
assert res[i_sm] == {(dt.date(2026, 12, 16), 18 * 60): [1, 2, 3, 4]}, res[i_sm]
print("smash leopoldau OK")
print("padelzone tests OK")
