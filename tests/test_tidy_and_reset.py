"""Alerts that are not useful any more go away; 🧹 fresh start; the version check; the Tests notice (no notification)."""
import os, sys, json, tempfile, datetime as dt
os.environ.setdefault("LISTEN_SECONDS", "0")
os.environ.update(TELEGRAM_BOT_TOKEN="t", TELEGRAM_CHAT_ID="1", GITHUB_TOKEN="g", GITHUB_REPOSITORY="o/r")
sys.path.insert(0, os.getcwd())
import telegram_bot as L
import shared as W
import sunset_events as S
import tournaments as T
os.chdir(tempfile.mkdtemp()); os.makedirs("state")
W.LAST_FILE = W.pathlib.Path("state/last_answers.json")
W.TOPICS_FILE = W.pathlib.Path("state/topics.json")
fails = []
def check(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m)

# ---- Sun Set: full (it had room at the alert), started today, no longer listed
now = dt.datetime(2026, 12, 2, 19, 30, tzinfo=S.TZ)
check(S.event_over({"count": 20, "cap": 20}, "2026-12-05", now) == "full", "full after the alert")
check(S.event_over({"count": 20, "cap": 20}, "2026-12-05", now, was_full=True) == "", "the alert said full already: stays")
check(S.event_over({"count": 3, "cap": 20, "when": "Wed 02 Dec at 19:00 - 21:00"}, "2026-12-02", now) == "over", "started today")
check(S.event_over({"count": 3, "cap": 20, "when": "Wed 02 Dec at 20:00 - 22:00"}, "2026-12-02", now) == "", "later today: stays")
S.SENT_FILE = W.pathlib.Path("state/sunset_messages.json")
S.save_sent([{"mid": 1, "day": "2026-12-05", "label": "Gone", "sent": "x"}, {"mid": 2, "day": "2026-12-05", "label": "Here", "sent": "x"}])
gone = []
S.W.retire = lambda mid, sent, text: gone.append((mid, text))
keep = S.tidy_sent(now.date(), {"Here": {"count": 1, "cap": 20, "when": ""}}, now)
check([m["mid"] for m in keep] == [2] and gone == [(1, "<s>Gone</s> · no longer listed")], "an event gone from the page: alert removed")

# ---- tournaments: an alert goes once none of its tournaments is open any more
T.W.retire = lambda mid, sent, text: gone.append((mid, text))
gone.clear()
sent = [{"mids": [7, 8], "keys": ["a", "b"], "sent": "x", "label": "Padel-Austria: 2 open tournaments"}]
check(T.tidy_sent(sent, {"b"}, now) == sent and not gone, "one still open: stays")
check(T.tidy_sent(sent, set(), now) == [] and [m for m, _ in gone] == [7, 8], "all closed / full / over: both parts removed")

# ---- 🧹 fresh start
W.TOPICS_FILE.write_text(json.dumps({"alerts": 11, "week": 12, "urgent": 13, "tournaments": 14, "status": 15}))
open(L.PINNED_FILE, "w").write(json.dumps({"status": 40}))
W.LAST_FILE.write_text(json.dumps({"help": {"mids": [41], "sent": "x"}}))
calls, commits = [], []
def fake_tg(method, **p):
    calls.append((method, p))
    if method == "getMe":
        return {"result": {"has_topics_enabled": True}}
    if method == "createForumTopic":
        return {"result": {"message_thread_id": 600 + len([c for c in calls if c[0] == "createForumTopic"])}}
    return {"result": {"message_id": 99}}
L.tg = fake_tg
DISP = []
L.dispatch = lambda mode, workflow=None, note=None: DISP.append((mode, workflow or L.WORKFLOW))
L.community_show = lambda mid, which: DISP.append(("community", which)) if False else None
L.commit_files = lambda msg, add=(), remove=(): commits.append(list(add))
status = []
L.update_status = lambda force=False, create=False: status.append(create)
W.send = lambda text, topic=None, buttons=None, **k: (calls.append(("sendMessage", {"text": text, "b": buttons})), 98)[1]
L.process(["reset"], False)
check(any("FRESH START" in p.get("text", "") for m, p in calls if m == "sendMessage"), "reset asks first")
check(not [c for c in calls if c[0] == "deleteForumTopic"], "nothing deleted before the confirmation")
calls.clear()
L.process(["reset_yes"], False)
deleted = sorted(p["message_thread_id"] for m, p in calls if m == "deleteForumTopic")
check(deleted == [11, 12, 13, 14, 15], "all 5 topics deleted (with their messages)")
new = json.load(open("state/topics.json"))
check(sorted(new.values()) == [601, 602, 603, 604, 605], "5 new topics made and saved")
check(json.load(open(L.PINNED_FILE)) == {}, "old pinned message numbers forgotten")
check(json.load(open("state/sunset_messages.json")) == [] and json.load(open("state/urgent_board.json")) == {},
      "the lists of old messages are emptied")
check(True in status, "pinned messages made again")
check(any("Fresh start done" in p.get("text", "") for m, p in calls if m == "sendMessage"), "says it is done")
check(sorted(w for _, w in DISP) == ["free_courts.yml", "tournaments.yml"], "after the fresh start: Plan and tournaments started once")

# ---- version check
os.makedirs("backup/whatsapp_server", exist_ok=True); os.makedirs("backup/padelzone", exist_ok=True)
for f in ("a.py", "b.py", "backup/whatsapp_server/core.js", "backup/padelzone/padelzone_check.py"):
    open(f, "w").write(f"print('{f}')\n")
stamps = {f: W.file_stamp(f) for f in ("a.py", "b.py", "backup/whatsapp_server/core.js", "backup/padelzone/padelzone_check.py")}
W.VERSIONS_FILE.write_text("# update\n" + "".join(f"{s} {f}\n" for f, s in stamps.items()))
wa = {"answered": True, "files": {"core.js": stamps["backup/whatsapp_server/core.js"]}, "iphone": now,
      "iphone_v": stamps["backup/padelzone/padelzone_check.py"]}
check(L.version_problems(wa) == [], "everything from the same update")
open("b.py", "w").write("print('older')\r\n")
check(L.version_problems(wa) == [("GitHub", "b.py")], "an older file on GitHub is found")
open("b.py", "w").write("print('b.py')\r\n")
check(L.version_problems(wa) == [], "line endings do not count")
check(L.version_problems({**wa, "files": {}, "iphone_v": None}) == [("Wispbyte", "core.js"), ("iPhone", "padelzone_check.py")],
      "Wispbyte and the iPhone not updated")
check(L.version_problems({}) == [], "server not answering: nothing claimed")

# ---- problems: tests failed / versions are shown, but never sent as a notification
info = {"now": now, "watchers": [], "wa": {"files": {}, "answered": True, "state": "connected"}, "flag": None,
        "tests": {"ok": False, "url": "https://github.com/o/r/actions/runs/1"}, "meetup": {"configured": False}}
p = L.find_problems(info, {})
check("tests_failed" in p and "versions" in p and "Wispbyte: core.js" in p["versions"][1], "Tests and versions in the problems")
sent = []
W.telegram_send = lambda text: sent.append(text) or 5
pstate = {}
L.problem_notes({k: v for k, v in p.items() if k in ("tests_failed", "versions")}, pstate, now.astimezone(dt.timezone.utc).replace(hour=12))
check(not sent and set(pstate["open"]) == {"tests_failed", "versions"}, "no notification for them")
info["tests"] = {"ok": True, "url": ""}
check("tests_failed" not in L.find_problems(info, {}), "the next good run: gone by itself")

# ---- the tournaments check is started by the bot when GitHub's hourly timer skipped it
started = []
L.dispatch = lambda mode, workflow=None, note=None: started.append(workflow)
RUNS = {"v": [{"status": "completed"}]}
L.gh = lambda path, data=None: {"workflow_runs": RUNS["v"]}
tw = lambda mins: {"watchers": [{"workflow": "tournaments.yml", "muted": None, "error": None, "t": now - dt.timedelta(minutes=mins)}]}
check(not L.kick_late(tw(40), now) and not started, "40 min: nothing")
check(L.kick_late(tw(80), now) and started == ["tournaments.yml"], "80 min late: started")
RUNS["v"] = [{"status": "queued"}]; started.clear()
check(not L.kick_late(tw(80), now) and not started, "already waiting: not started twice")

# ---- the bottom buttons come with one short line that stays; the help text itself is plain
keys = [p for m, p in calls if m == "sendMessage" and p.get("text") == L.KEYS_TEXT]
helps = [p for m, p in calls if m == "sendMessage" and "Buttons:" in p.get("text", "")]
check(keys and all(p.get("reply_markup") for p in keys), "the one-line message carries the buttons")
check(helps and not any(p.get("reply_markup") for p in helps), "the help text has no buttons (so it can be deleted)")

# ---- two bot runs overlap: a ✅ saved by the other run is kept
m = L.merge_renewals({"whatsapp": "2026-11-28", "wispbyte": "2026-12-01", "reminders": {"wispbyte": [5]}},
                     {"whatsapp": "2026-12-01", "wispbyte": "2026-11-28", "github_token": "2028-11-26", "reminders": {"whatsapp": [4]}})
check(m["whatsapp"] == m["wispbyte"] == "2026-12-01" and m["github_token"] == "2028-11-26"
      and m["reminders"] == {"whatsapp": [4], "wispbyte": [5]}, "the later date wins for each item")

# ---- ⏳ waiting messages after a button tap
check(W.bar(3, 8) == "🟩🟩🟩⬜⬜⬜⬜⬜" and W.bar(0, 0) == "⬜" * 8, "progress bar")
t = W.progress_text("PLAN NEXT WEEK", "14:40", True, 3, 8, "clubs", "Erdberg ✓ · Stadlau …")
check("⏳ <b>PLAN NEXT WEEK</b> · tapped 14:40" in t and "✅ check started" in t and "clubs <b>3 of 8</b>  🟩🟩🟩⬜" in t, "progress text")
os.environ["NOTE_ID"] = "555|14:40"
pr = W.Progress("PLAN NEXT WEEK", "check")
ed, de = [], []
W.edit = lambda mid, text, buttons=None, html=True: ed.append((mid, text, buttons)) or True
W.delete = lambda mid: de.append(mid) or True
pr.step(1, 8, "clubs", force=True); pr.step(2, 8, "clubs")        # the second one within 8 s: skipped
check(len(ed) == 1 and ed[0][0] == 555 and "1 of 8" in ed[0][1], "the check edits the waiting message (not too often)")
pr.fail("TimeoutError"); check("did not work" in ed[-1][1] and ed[-1][2][0][0][1] == "pg:check", "failed: ❌ with Try again")
pr.finish(); check(de == [555], "answer there: waiting message deleted")
os.environ.pop("NOTE_ID")
sends = []
W.send = lambda text, topic=None, buttons=None, silent=False, html=True: (sends.append((text, topic)), 600 + len(sends))[1]
note = L.start_progress("check")
check(note.startswith("601|") and sends[-1][1] == "week" and "usually about 3 minutes" in sends[-1][0], "bot sends the waiting message")
since = dt.datetime.fromisoformat(json.load(open(L.PROGRESS_FILE))["items"][-1]["since"])
RUNS2 = {"v": []}
L.gh = lambda path, data=None: {"workflow_runs": RUNS2["v"]}
ed.clear(); de.clear()
L.check_progress(since + dt.timedelta(minutes=3)); check(not ed and not de, "3 min, nothing yet: left alone")
L.check_progress(since + dt.timedelta(minutes=9))
check(ed and "looks stuck" in ed[-1][1] and ed[-1][2][0][0][1] == "pg:check", "9 min, no run: ⚠️ looks stuck + Try again")
n = len(ed); L.check_progress(since + dt.timedelta(minutes=10)); check(len(ed) == n, "stuck note only once")
RUNS2["v"] = [{"created_at": (since + dt.timedelta(seconds=20)).isoformat().replace("+00:00", "Z"), "event": "workflow_dispatch",
               "status": "completed", "conclusion": "failure"}]
L.check_progress(since + dt.timedelta(minutes=11))
check("did not work" in ed[-1][1] and json.load(open(L.PROGRESS_FILE))["items"] == [], "the check failed: ❌ and forgotten")
L.start_progress("padel_events")
since = dt.datetime.fromisoformat(json.load(open(L.PROGRESS_FILE))["items"][-1]["since"])
RUNS2["v"] = [{"created_at": (since + dt.timedelta(seconds=20)).isoformat().replace("+00:00", "Z"), "event": "workflow_dispatch",
               "status": "completed", "conclusion": "success"}]
de.clear(); L.check_progress(since + dt.timedelta(minutes=2))
check(de and json.load(open(L.PROGRESS_FILE))["items"] == [], "the check worked: nothing left")

# ---- a pinned message that cannot be edited is replaced, and the old copy is removed (never two)
import io, urllib.error
pc = []
def pin_tg(method, **p):
    pc.append((method, p.get("message_id")))
    if method == "editMessageText":
        raise urllib.error.HTTPError("u", 400, "Bad", {}, io.BytesIO(b'{"description":"Bad Request: message can\'t be edited"}'))
    return {"result": {"message_id": 777}}
L.tg = pin_tg
ids = {"status": 1040, "topic": L.W.topic("status")}
check(L.pinned_show(ids, "status", "x") and ("deleteMessage", 1040) in pc and ids["status"] == 777
      and pc.index(("deleteMessage", 1040)) < pc.index(("sendMessage", None)), "old copy removed before the new one")
L.tg = fake_tg

# ---- the help text goes after 10 minutes (other answers stay)
W.LAST_FILE.write_text(json.dumps({"help": {"mids": [70], "sent": (W.now_utc() - dt.timedelta(minutes=11)).isoformat()},
                                   "whatsapp": {"mids": [71], "sent": (W.now_utc() - dt.timedelta(hours=5)).isoformat()}}))
gone = []
W.retire = lambda mid, sent, text: gone.append(mid) or True
check(W.expire_last({"help": 10}) and gone == [70] and list(json.load(open(W.LAST_FILE))) == ["whatsapp"], "help removed after 10 min")
W.LAST_FILE.write_text(json.dumps({"help": {"mids": [72], "sent": (W.now_utc() - dt.timedelta(minutes=3)).isoformat()}}))
check(not W.expire_last({"help": 10}), "help younger than 10 min stays")
W.LAST_FILE.write_text(json.dumps({"renew": {"mids": [73], "sent": (W.now_utc() - dt.timedelta(minutes=16)).isoformat()}}))
gone.clear()
check(W.expire_last({"help": 10, "renew": 15, "error": 15}) and gone == [73], "'✅ Noted' goes after 15 min")

if fails:
    print("FAILED:", fails); sys.exit(1)
print("test_tidy_and_reset OK")
