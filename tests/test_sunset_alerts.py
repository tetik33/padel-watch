"""Sun Set alerts: only a FULL event that gets a free spot (or a new event) sends a message,
and the new list is saved only after Telegram took the message."""
import os, sys, tempfile
sys.path.insert(0, os.getcwd())   # tests run from the repo folder
import sunset_events as CK
os.chdir(tempfile.mkdtemp()); os.makedirs("state", exist_ok=True)
fails = []
def check(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m)

def ev(count, cap):
    return {"when": "", "where": "", "count": count, "cap": cap, "price": ""}

# the real changes of the last days: only the Ladies Night 20 -> 19 of 20 was a real freed spot
check(CK.build_changes({"Training Weekend 28.11": ev(4, 8)}, {"Training Weekend 28.11": (5, 8)}) is None,
      "5 -> 4 of 8 (not full): no alert")
check(CK.build_changes({"Ladies Night 03.12": ev(16, 20)}, {"Ladies Night 03.12": (17, 20)}) is None,
      "17 -> 16 of 20 (not full): no alert")
check(CK.build_changes({"Training Weekend 28.11": ev(2, 4)}, {"Training Weekend 28.11": (2, 8)}) is None,
      "fewer places, not full: no alert")
r = CK.build_changes({"Ladies Night 03.12": ev(19, 20)}, {"Ladies Night 03.12": (20, 20)})
check(r is not None and "1 spot free" in r[1] and "with a free spot" in r[0], "20 -> 19 of 20 (was full): alert")
r = CK.build_changes({"Big Saturday Padel 28.11": ev(45, 48)}, {"Big Saturday Padel 28.11": (45, 45)})
check(r is not None and "3 spots free" in r[1] and "45 -> 48 places" in r[1], "places added to a full event: alert")
check(CK.build_changes({"A": ev(20, 20)}, {"A": (20, 20)}) is None, "still full: no alert")
r = CK.build_changes({"A": ev(20, 20), "New Event 01.01": ev(0, 16)}, {"A": (20, 20)})
check(r is not None and "1 new event" in r[0] and "🆕 New Event 01.01" in r[1], "new event: alert")
# the old behaviour can be switched back on in config.toml (spot_alerts = "any")
CK.SPOT_ALERTS = "any"
check(CK.build_changes({"T": ev(4, 8)}, {"T": (5, 8)}) is not None, "'any' alerts on every drop")
CK.SPOT_ALERTS = "full"

# ---- the list is saved only after Telegram took the alert
PAGE = "\n".join(["Sun Set", "Upcoming Events",
                  "Ladies Night 03.12", "Wednesday, 03.12.2026 at 19:00 (Austria)", "Sun Set Padel", "Fun",
                  "19 / 20 participants", "25 €", "Past Events"])
CK.read_data = lambda: None   # the data file is tested in test_sunset_data.py
CK.read_page = lambda: PAGE
CK.set_output = lambda n, v: None
open(CK.SNAP, "w").write("Ladies Night 03.12 | 20 / 20\n")
CK.send_alert = lambda title, message, url=None: False                     # Telegram down
try:
    CK.main(); check(False, "a failed send must stop the run")
except SystemExit as e:
    check(e.code == 3, "failed send -> exit code 3")
check(open(CK.SNAP).read() == "Ladies Night 03.12 | 20 / 20\n", "failed send -> old list kept, so it is sent again")
sent = []
CK.send_alert = lambda title, message, url=None: sent.append(title) or True
CK.main()
check(len(sent) == 1 and open(CK.SNAP).read() == "Ladies Night 03.12 | 19 / 20\n", "next run sends it and saves the list")
sent.clear(); CK.main()
check(not sent, "no second alert for the same spot")

if fails:
    print("FAILED:", fails); sys.exit(1)
print("ALL OK")
