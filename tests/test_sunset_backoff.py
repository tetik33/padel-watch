"""Sun Set is read every 15 minutes, and only hourly while the site cannot be read."""
import os, sys, tempfile, datetime as dt
sys.path.insert(0, os.getcwd())
os.chdir(tempfile.mkdtemp()); os.makedirs("state", exist_ok=True)
import sunset_events as S
fails = []
def check(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m)
T = dt.datetime(2026, 12, 2, 8, 0, tzinfo=dt.timezone.utc)
check(S.due(T), "first run reads")
S.LAST_FILE.write_text(T.isoformat())
check(not S.due(T + dt.timedelta(minutes=10)), "10 min later: skipped")
check(S.due(T + dt.timedelta(minutes=15)), "15 min later: read")
check(S.due(T + dt.timedelta(minutes=30), fails=2), "2 failures: still every 15 min")
check(not S.due(T + dt.timedelta(minutes=30), fails=3), "3 failures: site down, wait")
check(S.due(T + dt.timedelta(minutes=60), fails=54), "site down: read once an hour")
print("FAILED:", fails) if fails else print("ALL OK")
sys.exit(1 if fails else 0)
