"""cron-job.org watch: when nobody starts the bot by dispatch any more, the problems message says so."""
import os
os.environ.setdefault("LISTEN_SECONDS", "0")
import datetime as dt, sys, tempfile
os.environ.update(TELEGRAM_BOT_TOKEN="t", TELEGRAM_CHAT_ID="1", GITHUB_TOKEN="g", GITHUB_REPOSITORY="o/r")
sys.path.insert(0, os.getcwd())   # tests run from the repo folder
import telegram_bot as L
os.chdir(tempfile.mkdtemp()); os.makedirs("state", exist_ok=True)
fails = []
def check(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m)

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
asked = []
RUNS = {"v": []}
def fake_gh(path, body=None, method=None):
    asked.append(path)
    if path.startswith("actions/workflows/telegram_bot.yml/runs") and "event=workflow_dispatch" in path:
        return {"workflow_runs": RUNS["v"]}
    return {"workflow_runs": []}
L.gh = fake_gh
iso = lambda t: t.isoformat().replace("+00:00", "Z")

# cron-job.org started the bot 1 minute ago: no problem
RUNS["v"] = [{"created_at": iso(NOW - dt.timedelta(minutes=1))}]
t = L.cron_last_start()
check(t == NOW - dt.timedelta(minutes=1), "time of the last dispatch run is read")
info = {"now": NOW, "watchers": [], "wa": {"state": None}, "meetup": {"configured": False}, "cron_t": t}
check("cron_stopped" not in L.find_problems(info, {}), "recent dispatch -> no problem")

# the last dispatch was 40 minutes ago (token expired): problem with what to do
info["cron_t"] = NOW - dt.timedelta(minutes=40)
probs = L.find_problems(info, {})
check("cron_stopped" in probs, "40 min without dispatch -> problem")
label, problem, action = probs["cron_stopped"]
check("cron-job.org" in label and "token" in action and "401" in action, "problem explains the token")

# GitHub could not be asked, or there was never a dispatch: no false alarm
RUNS["v"] = []
check(L.cron_last_start() is None, "no dispatch run known -> None")
L.gh = lambda *a, **k: (_ for _ in ()).throw(OSError("down"))
check(L.cron_last_start() is None, "GitHub unreachable -> None, no crash")
info["cron_t"] = None
check("cron_stopped" not in L.find_problems(info, {}), "unknown -> no problem")

# a run started by GitHub's own timer always refreshes the pinned messages (it may start at any minute)
called = []
L.gather = lambda now: called.append(now) or (_ for _ in ()).throw(TimeoutError("stop here"))
L.SCHEDULED = False
real_now = dt.datetime.now(UTC)
L.update_status()
skipped = not called
L.SCHEDULED = True
L.update_status()
check(called, "scheduled run refreshes the pinned messages")
print("(minute check without timer skipped:", skipped, ")")

if fails:
    print("FAILED:", fails); sys.exit(1)
print("ALL OK")
