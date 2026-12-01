"""The message layout of 2026-11-28: week overview, urgent live board + pings, Sun Set alerts, topics."""
import os, sys, json, io, tempfile, datetime as dt, urllib.error
sys.path.insert(0, os.getcwd())   # tests run from the repo folder
os.environ["MODE"] = "urgent"
os.environ.update(TELEGRAM_BOT_TOKEN="t", TELEGRAM_CHAT_ID="1")
os.chdir(tempfile.mkdtemp()); os.makedirs("state")
open("state/urgent_settings.txt", "w").write("on 2026-11-30T15:00:00+00:00 days=3 wd=1111111 from=7 to=21\n")
import free_courts as F
import shared as W
REAL_SEND = W.send
F.URGENT_FLAG = F.pathlib.Path("state/urgent_settings.txt")
fails = []
def check(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m)

out = []
F.W.send = lambda text, topic=None, buttons=None, silent=False, html=True: (out.append(("send", topic, text, buttons, silent)), len(out))[1]
F.W.edit = lambda mid, text, buttons=None, html=True: (out.append(("edit", mid, text, buttons, None)), True)[1]
F.W.retire = lambda mid, sent, text: out.append(("retire", mid, text, None, None))
now = dt.datetime(2026, 11, 30, 17, 5, tzinfo=F.TZ)
L = [l for l, _ in F.LOCATIONS]; FAR = [l for l, _ in F.FAR_LOCATIONS]
def w(loc, date, hhmm, courts):
    a = F.minutes(hhmm); e = a + 120
    return {(loc, date, hhmm): f"{courts} · {hhmm}-{e // 60:02d}:{e % 60:02d}"}
cur = {}
for x in (w(L[0], "2026-11-30", "18:00", "Platz 3"), w(L[1], "2026-11-30", "19:00", "Platz 1 / Platz 3"),
          w(L[1], "2026-11-30", "19:30", "Platz 1 / Platz 3"), w(L[2], "2026-12-01", "18:00", "Platz 2"),
          w(FAR[0], "2026-11-30", "19:00", "Platz 2")):
    cur.update(x)
days3 = [dt.date(2026, 11, 30) + dt.timedelta(days=i) for i in range(3)]
report = {loc: [(d, 40, 1, True) for d in days3] for loc, _ in F.LOCATIONS + F.FAR_LOCATIONS}

# ---- urgent: first run = board only (silent), into the Urgent topic, with Stop / Pause / +48 h
F.update_board(cur, report, set(), now, days3, True)
kind, topic, text, buttons, silent = out[-1]
print(text)
check(kind == "send" and topic == "urgent" and silent is True and len(out) == 1, "first run: one silent board")
check("🔴 <b><u>TODAY · Mon 30.11</u></b>" in text and "🟠 <b><u>TOMORROW · Tue 01.12</u></b>" in text and "🟡 <b><u>Wed 02.12</u></b>\n   ⚪️ <i>nothing free</i>" in text, "grouped by day")
check(">Erdberg</a> (1030)  <b>19–21:30</b>" in text and "Platz" not in text and "🚗 <a href=" in text and ">Alterlaa</a> (1230)  <b>19–21</b>" in text and "Other further away" not in text, "summary: free hours per club, further away inside the day")
check(buttons == F.BOARD_BUTTONS and [b[1] for b in buttons[0]] == ["us", "up", "ux"], "board buttons")
# new court -> board edited + one loud ping with a Book button
out.clear()
cur2 = dict(cur); new = w(L[1], "2026-12-01", "20:30", "Platz 2"); cur2.update(new)
F.update_board(cur2, report, set(new), now, days3, False)
check(out[0][0] == "edit" and out[0][1] == 1 and ">Erdberg</a> (1030)  <b>20:30–22:30</b>  🆕" in out[0][2], "board edited, new court marked")
ping = [o for o in out if o[0] == "send"]
check(len(ping) == 1 and ping[0][1] == "urgent" and ping[0][4] is False and "Erdberg (1030) · TOMORROW 20:30–22:30" in ping[0][2] and ping[0][2].startswith("🆕🎾 <b>NEW FREE COURT</b>"), "one loud ping")
check(ping[0][3][0][0][0] == "📲 Book Erdberg" and ping[0][3][0][0][1].startswith("https://"), "ping has a Book button")
# the same court next time: no second ping; gone -> ping removed
out.clear(); F.update_board(cur2, report, set(), now, days3, False)
check(not [o for o in out if o[0] == "send"], "no second ping")
out.clear(); F.update_board(cur, report, set(), now, days3, False)
check([o[0] for o in out] == ["edit", "retire"] and "gone" in out[1][2], "court gone -> ping removed")
# Telegram refuses a ping: it stays "new"
F.W.send = lambda *a, **k: None if a[1] == "urgent" and "NEW FREE" in a[0] else 99
c3 = dict(cur); c3.update(new)
F.update_board(c3, report, set(new), now, days3, False)
check(not any(k in c3 for k in new), "unsent ping: the court stays new for the next run")

# a new urgent search: its first board marks nothing as new and sends no ping
F.W.send = lambda text, topic=None, buttons=None, silent=False, html=True: (out.append(("send", topic, text, buttons, silent)), len(out))[1]
F.write_json(F.BOARD_FILE, {})
out.clear(); F.update_board(cur2, report, set(new), now, days3, False)
check(len(out) == 1 and "🆕" not in out[0][2], "first board of a search: no 🆕, no ping")

# ---- long lists fit into one message (links are dropped first)
F.W.send = lambda text, topic=None, buttons=None, silent=False, html=True: (out.append(("send", topic, text, buttons, silent)), len(out))[1]
big = {}
days14 = [dt.date(2026, 11, 30) + dt.timedelta(days=i) for i in range(14)]
for d in days14:
    for loc in L:
        for h in ("07:00", "11:00", "15:00", "19:00"):
            big.update(w(loc, d.isoformat(), h, "Platz 1 / Platz 2 / Platz 3"))
text = F.board_text(big, report, set(), now, days14)
check(len(text) <= F.MAX_HTML and text.count("<a ") < 4 * 14, f"14 days fit ({len(text)} characters)")

# ---- week overview: this week / next week, nothing free, replaces the old one, into the Week topic
os.environ["MODE"] = "report"
days = [d for d in (dt.date(2026, 11, 30) + dt.timedelta(days=i) for i in range(15)) if d.weekday() < 4]
rep2 = {loc: [(d, 40, 1, True) for d in days] for loc, _ in F.LOCATIONS + F.FAR_LOCATIONS}
out.clear()
F.send_overview(cur, rep2, now)
F.send_overview(cur, rep2, now)
o = out[0]
print(o[2])
check(o[1] == "week" and o[2].startswith("🗓 <b>PLAN MY WEEK · PADELDOME &amp; MORE</b>"), "overview in the Week topic")
check("📅 <b><u>Mon 30.11</u></b>\n🎾 <b><a" in o[2] and ">Stadlau</a></b> (1220)\n      • <b>18–20</b> · Platz 3" in o[2] and "📅 <b><u>Wed 02.12</u></b>  ⚪️ <i>nothing free</i>" in o[2] and "━━━━ 📍 NEXT WEEK ━━━━" in o[2], "one block per evening, one block per club")
check("Mon 14.12" not in o[2], "days that cannot be booked yet are left out")
check([b[1] for b in o[3][0]] == ["w:14w", "w:check"], "overview buttons")
check(out[-1][0] == "retire" and out[-1][1] == 1, "the older overview is replaced")
check("all 8 clubs read" in o[2], "footer")
check(F.week_ref(dt.date(2026, 11, 29)) == dt.date(2026, 11, 30) and F.week_ref(dt.date(2026, 12, 2)) == dt.date(2026, 12, 2),
      "Saturday/Sunday: THIS WEEK = the coming Mon-Thu")

# ---- Sun Set: one short message per event
import sunset_events as CK
ev = lambda c, cap, when="Wednesday, 03.12.2026 at 19:00", where="Sun Set Padel": {"when": when, "where": where, "count": c, "cap": cap, "price": ""}
items = CK.alert_items({"Ladies Night 03.12": ev(19, 20), "Mixer 20.12": ev(0, 32, "Saturday, 20.12.2026 at 18:00")},
                       {"Ladies Night 03.12": (20, 20)})
check(len(items) == 2 and items[0][1].startswith("🟩 <b>SUN SET · SPOT FREE</b>") and "👥 19 / 20 participants" in items[0][1]
      and "it was full" in items[0][1], "spot free message")
check("<b>SUN SET · NEW EVENT</b>" in items[1][1] and "👥 0 / 32 participants" in items[1][1] and "📍 Sun Set Padel" in items[1][1], "new event message")
e12 = {"when": "Saturday 12 December at 17:15 - 21:00", "where": "Padelzone Sporthotel", "count": 0, "cap": 64}
lk = [("Stealth Padel One Game Challenge 12.12\nSat 12 Dec", "https://sunsetpadel.at/events/abc123"), ("Events", CK.URL)]
check(CK.event_link("Stealth Padel One Game Challenge 12.12", lk) == "https://sunsetpadel.at/events/abc123"
      and CK.event_link("Other", lk) == CK.URL, "each event's own link (else the events page)")
check('<a href="https://sunsetpadel.at/events/abc123">' in CK.alert_text("new", "X", {"url": "https://sunsetpadel.at/events/abc123"}),
      "the title links to the event")
check("📅 Sat 12.12 · <b>17:15–21:00</b>" in CK.alert_text("new", "Stealth Padel One Game Challenge 12.12", e12), "date and time in one line")
edits = []
CK.W.edit = lambda mid, text, buttons=None, html=True: (edits.append((mid, text)), True)[1]
sent = [{"mid": 5, "label": "Stealth Padel One Game Challenge 12.12", "kind": "new"}]
sent = CK.update_counts(sent, {"Stealth Padel One Game Challenge 12.12": {**e12, "count": 22}}, dt.datetime(2026, 12, 1, 8, 35))
check(edits and "👥 22 / 64 participants" in edits[0][1] and "🔄 updated 08:35" in edits[0][1] and sent[0]["count"] == 22, "the count is updated in the alert")
edits.clear(); CK.update_counts(sent, {"Stealth Padel One Game Challenge 12.12": {**e12, "count": 22}})
check(not edits, "no change: not edited")
check(items[0][2] == dt.date(2026, 12, 3), "event day read")
CK.SENT_FILE = F.pathlib.Path("state/sunset_messages.json")
CK.save_sent([{"mid": 5, "day": "2026-11-01", "label": "Old", "sent": "2026-10-30T10:00:00+00:00"},
              {"mid": 6, "day": "2099-01-01", "label": "Later", "sent": "2026-10-30T10:00:00+00:00"}])
gone = []
CK.W.retire = lambda mid, sent, text: gone.append(mid)
keep = CK.tidy_sent(dt.date(2026, 11, 30))
check(gone == [5] and [m["mid"] for m in keep] == [6], "alerts of past events are removed")

# ---- topics: a refused topic falls back to the normal chat
W.TOPICS_FILE.write_text(json.dumps({"alerts": 77, "bad": "x"}))
check(W.topics() == {"alerts": 77} and W.topic("alerts") == 77 and W.topic("week") is None, "topics file read")
calls = []
class Resp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False
def fake_open(req, timeout=None):
    body = req.data.decode()
    calls.append(body)
    if "message_thread_id" in body:
        raise urllib.error.HTTPError("u", 400, "bad", {}, io.BytesIO(b'{"description":"Bad Request: message thread not found"}'))
    return Resp(b'{"ok":true,"result":{"message_id":5}}')
real = W.urllib.request.urlopen
W.urllib.request.urlopen = fake_open
check(REAL_SEND("hi", "alerts") == 5 and len(calls) == 2 and "message_thread_id" not in calls[1], "broken topic -> normal chat")
W.urllib.request.urlopen = real
if fails:
    print("FAILED:", fails); sys.exit(1)
print("ALL OK")
