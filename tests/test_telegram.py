import os; os.environ.setdefault("LISTEN_SECONDS", "0")
import os, sys, json, time, tempfile
os.environ.update(TELEGRAM_BOT_TOKEN="t", TELEGRAM_CHAT_ID="1", GITHUB_TOKEN="g", GITHUB_REPOSITORY="o/r")
sys.path.insert(0, ".")
import telegram_bot as L
d = tempfile.mkdtemp(); os.chdir(d)
L.commit_files = lambda *a, **k: None
disp = []; L.dispatch = lambda mode, workflow=None, note=None: disp.append((mode, workflow))
L.last_run = lambda: None
sent = []; queue = []
def fake_tg(method, **p):
    if method == "getUpdates":
        if "allowed_updates" in p:
            ups = list(queue); queue.clear(); return {"result": ups}
        return {"result": []}
    if method == "sendMessage":
        sent.append(p); return {}
    return {}
L.tg = fake_tg
uid = [0]
def msg(text):
    uid[0] += 1; queue.append({"update_id": uid[0], "message": {"chat": {"id": 1}, "date": time.time(), "text": text}})
def cb(data):
    uid[0] += 1; queue.append({"update_id": uid[0], "callback_query": {"id": "x", "data": data, "message": {"chat": {"id": 1}, "message_id": 5}}})
def kb(p):
    if not p.get("reply_markup"):
        return None                     # only the help message carries the bottom buttons
    m = json.loads(p["reply_markup"])
    return [[b["text"] for b in r] for r in m["keyboard"]] if "keyboard" in m else ("INLINE", [[b["text"] for b in r] for r in m["inline_keyboard"]])
def step(label, *actions):
    sent.clear()
    for a in actions: a()
    L.main()
    print(f"--- {label}")
    for p in sent: print("  say:", p["text"][:70].replace("\n"," | "), "\n  keys:", kb(p))
    print("  flag:", open("state/urgent_settings.txt").read().strip() if os.path.exists("state/urgent_settings.txt") else "(none)", "| dispatched:", disp[-1:] )
step("1 idle, 'help'", lambda: msg("help"))
step("2 tap Urgent padel", lambda: msg("🚨 Urgent padel"))
step("3 choose a ready-made search in the menu", lambda: cb("g:3.1111111.0.-:7:21"))
step("4 extend", lambda: msg("⏱ Extend urgent +48h"))
step("5 an old button from before does nothing", lambda: cb("start_evenings"))
step("6 stop", lambda: msg("🛑 Stop urgent check"))
step("7 Sun Set + tournaments", lambda: msg("📅 Sun Set events"), lambda: msg("🏆 Padel-Austria tournaments"))
