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
check(calls[-1][1].get("message_thread_id") is None, "no topic -> normal chat")
# a topic Telegram refuses is made again at the next run
L.BROKEN.add(topics["urgent"]); calls.clear()
L.ensure_topics()
check([p["name"] for m, p in calls if m == "createForumTopic"] == ["Urgent"], "broken topic is made again")
# the keyboard of the new layout
k = [[b["text"] for b in r] for r in json.loads(L.keyboard())["keyboard"]]
check(k == [["🗓 Plan next week", "🚨 Urgent padel"], ["📱 WhatsApp summary", "📅 Sun Set events"],
            ["🤝 Meetup events", "🏆 Tournaments"], ["🔕 Mute"]], "bottom buttons")
check(L.COMMANDS[L.norm("🗓 Plan next week")] == "check" and L.COMMANDS[L.norm("🏆 Tournaments")] == "padel_events", "buttons understood")
if fails:
    print("FAILED:", fails); sys.exit(1)
print("ALL OK")
