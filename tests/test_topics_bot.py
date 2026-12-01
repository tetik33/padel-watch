"""The bot creates the five topics once (when Threaded Mode is on) and answers into the right one."""
import os
os.environ.setdefault("LISTEN_SECONDS", "0")
import json, sys, tempfile, time
os.environ.update(TELEGRAM_BOT_TOKEN="t", TELEGRAM_CHAT_ID="1", GITHUB_TOKEN="g", GITHUB_REPOSITORY="o/r")
sys.path.insert(0, os.getcwd())   # tests run from the repo folder
import telegram_bot as L
import shared as W
os.chdir(tempfile.mkdtemp()); os.makedirs("state")
fails = []
def check(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m)

calls, commits = [], []
ENABLED = {"v": False}
def fake_tg(method, **p):
    calls.append((method, p))
    if method == "getMe":
        return {"result": {"has_topics_enabled": ENABLED["v"]}}
    if method == "createForumTopic":
        return {"result": {"message_thread_id": 500 + len([c for c in calls if c[0] == "createForumTopic"])}}
    if method == "getUpdates":
        return {"result": []}
    return {"result": {"message_id": 9}}
L.tg = fake_tg
L.commit_files = lambda msg, add=(), remove=(): commits.append(list(add))

L.ensure_topics()
check(not os.path.exists("state/topics.json") and not [c for c in calls if c[0] == "createForumTopic"],
      "Threaded Mode off: no topics, everything stays in the normal chat")
ENABLED["v"] = True; calls.clear()
L.ensure_topics()
topics = json.load(open("state/topics.json"))
check(sorted(topics) == sorted(W.TOPIC_NAMES) and len(set(topics.values())) == 5, "five topics created")
names = [p["name"] for m, p in calls if m == "createForumTopic"]
check(names == list(W.TOPIC_NAMES.values()), "named Live alerts, Plan my week, Urgent, Tournaments, Status & problems")
check(commits and "state/topics.json" in commits[-1], "topic numbers saved to GitHub")
calls.clear(); L.ensure_topics()
check(not calls, "next run: nothing to do")
# answers go into their topic
calls.clear()
L.say("x", topic="week")
check(calls[-1][1]["message_thread_id"] == topics["week"], "reply into the Plan my week topic")
L.say("x")
check(calls[-1][1].get("message_thread_id") == topics["status"], "no topic named -> Status & problems")
# a button tap in "New chat" opens its own topic: the command is read, the extra topic deleted
import time as _t
UPD = {"v": []}
def fake_tg2(method, **p):
    calls.append((method, p))
    if method == "getUpdates":
        return {"result": UPD["v"]} if p.get("timeout") is not None and p.get("offset") is None else {"result": []}
    return {"result": {"message_id": 9}}
L.tg = fake_tg2
UPD["v"] = [{"update_id": 5, "message": {"message_id": 70, "chat": {"id": 1}, "date": int(_t.time()),
            "message_thread_id": 900, "is_topic_message": True, "from": {"is_bot": False}, "text": "🏆 Tournaments"}},
            {"update_id": 6, "message": {"message_id": 71, "chat": {"id": 1}, "date": int(_t.time()),
            "message_thread_id": topics["week"], "from": {"is_bot": False}, "text": "🗓 Plan next week"}}]
calls.clear()
cmds, _ = L.read_commands()
deleted = [p["message_thread_id"] for m, p in calls if m == "deleteForumTopic"]
check(cmds == ["padel_events", "check"] and deleted == [900], "tap in New chat: understood, its extra topic removed, own topics kept")
check(L.TAPS == [71], "the tap inside a topic is remembered")
calls.clear(); L.remove_taps()
check([p["message_id"] for m, p in calls if m == "deleteMessage"] == [71] and not L.TAPS, "...and deleted after the answer")
L.tg = fake_tg
# a topic Telegram refuses is made again at the next run
L.BROKEN.add(topics["urgent"]); calls.clear()
L.ensure_topics()
check([p["name"] for m, p in calls if m == "createForumTopic"] == ["Urgent"], "broken topic is made again")
# a topic Telegram does not let us delete right away is tried again at the next run
refuse = [True]
def picky(method, **p):
    if method == "deleteForumTopic" and refuse[0]:
        raise RuntimeError("busy")
    calls.append((method, p)); return {"result": True}
L.tg = picky
L.STRAY.add(901); calls.clear()
L.remove_stray_topics()
check(json.load(open(L.STRAY_FILE)) .get("901") is not None, "refused: remembered")
refuse[0] = False; L.remove_stray_topics()
check([p["message_thread_id"] for m, p in calls if m == "deleteForumTopic"] == [901] and json.load(open(L.STRAY_FILE)) == {},
      "next run: deleted and forgotten")
L.tg = fake_tg
# the keyboard of the new layout
k = [[b["text"] for b in r] for r in json.loads(L.keyboard())["keyboard"]]
check(k == [["🗓 Plan next week", "🚨 Urgent padel"], ["📱 WhatsApp summary", "🎾 Community events"],
            ["🏆 Tournaments", "🔕 Mute"]], "bottom buttons")
check(L.COMMANDS[L.norm("🗓 Plan next week")] == "check" and L.COMMANDS[L.norm("🏆 Tournaments")] == "padel_events", "buttons understood")
if fails:
    print("FAILED:", fails); sys.exit(1)
print("ALL OK")
