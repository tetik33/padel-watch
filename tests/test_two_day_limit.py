"""Alerts are deleted after about 2 days (45 hours, before Telegram's 48-hour limit); the lists stay."""
import os, sys, json, tempfile, datetime as dt, subprocess, shutil
sys.path.insert(0, os.getcwd())
ROOT = os.getcwd()
os.chdir(tempfile.mkdtemp()); os.makedirs("state", exist_ok=True)
import shared as W
fails = []
def check(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m)

gone, edited = [], []
W.delete = lambda mid: gone.append(mid) or True
W.edit = lambda mid, text, buttons=None: edited.append(mid) or True
now = W.now_utc()
iso = lambda h: (now - dt.timedelta(hours=h)).isoformat(timespec="seconds")

p = W.state_file("sunset_messages.json")
p.write_text(json.dumps([{"mid": 1, "sent": iso(46), "label": "Old"}, {"mid": 2, "sent": iso(3), "label": "New"},
                         {"mid": 3, "label": "no time"}]))
check(W.drop_old_alerts(p) and gone == [1], "Sun Set / community alert older than 45 h deleted")
check([m["mid"] for m in json.loads(p.read_text())] == [2, 3], "younger alerts stay in the list")
check(not W.drop_old_alerts(p), "nothing to do: file unchanged")

t = W.state_file("tournaments_sent.json")
t.write_text(json.dumps([{"mids": [7, 8], "keys": ["a"], "sent": iso(45.5), "label": "Cup"},
                         {"mids": [9], "keys": ["b"], "sent": iso(10), "label": "Open"}]))
check(W.drop_old_alerts(t) and gone[-2:] == [7, 8], "tournament alert (several messages) deleted after 45 h")
check([m["mids"] for m in json.loads(t.read_text())] == [[9]], "younger tournament alert stays")

t.write_text(json.dumps([{"mids": [10], "sent": iso(60), "label": "Very old"}]))
W.drop_old_alerts(t)
check(10 in edited and 10 not in gone, "older than Telegram allows: shortened instead")

W.LAST_FILE.write_text(json.dumps({"whatsapp": {"mids": [20], "sent": iso(46)}, "community": {"mids": [21], "sent": iso(46)}}))
W.expire_last({"whatsapp": W.ALERT_HOURS * 60})
check(20 in gone and 21 not in gone, "WhatsApp summary goes after 2 days, the 🎾 community list stays")

# the WhatsApp bridge: Telegram messages shown for 45 hours are removed
node = shutil.which("node")
if node:
    js = ("const c=require('./backup/whatsapp_server/core');const n=Date.now(),h=3600000;"
          "const a={old:{tgMessageId:1,tgSentAt:new Date(n-46*h).toISOString(),timestamp:(n-50*h)/1000},"
          "fresh:{tgMessageId:2,tgSentAt:new Date(n-2*h).toISOString(),timestamp:(n-60*h)/1000},"
          "legacy:{tgMessageId:3,timestamp:(n-46*h)/1000},queued:{queued:true,timestamp:(n-46*h)/1000}};"
          "console.log(JSON.stringify(c.shownTooLongIds(a,n)))")
    out = json.loads(subprocess.run([node, "-e", js], cwd=ROOT, capture_output=True, text=True).stdout)
    check(sorted(out) == ["legacy", "old"], f"bridge: shown 45 h -> removed, sent time counts ({out})")
print("FAILED:", fails) if fails else print("ALL OK")
sys.exit(1 if fails else 0)
