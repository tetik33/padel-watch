"""Only the newest answer of each kind stays in the chat (WhatsApp summary, lists, urgent messages, help)."""
import os, sys, json, tempfile
os.environ.setdefault("LISTEN_SECONDS", "0")
os.environ.update(TELEGRAM_BOT_TOKEN="t", TELEGRAM_CHAT_ID="1", GITHUB_TOKEN="g", GITHUB_REPOSITORY="o/r")
sys.path.insert(0, os.getcwd())
import telegram_bot as L
import shared as W
os.chdir(tempfile.mkdtemp()); os.makedirs("state")
W.LAST_FILE = W.pathlib.Path("state/last_answers.json")
fails = []
def check(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m)
mid = {"n": 100}
def tg(method, **p):
    mid["n"] += 1
    return {"result": {"message_id": mid["n"]}}
deleted = []
L.tg = tg
W.delete = lambda m: (deleted.append(m), True)[1]
W.edit = lambda *a, **k: True
commits = []
L.commit_files = lambda msg, add=(), remove=(): commits.append(list(add))
a = L.say("summary 1", topic="alerts", slot="whatsapp")
b = L.say("summary 2", topic="alerts", slot="whatsapp")
check(deleted == [a], "second WhatsApp summary removes the first")
L.say("tournaments?", slot="help")
check(deleted == [a], "other kinds stay")
e = L.say("📌 Status updated.", slot="ephemeral")
L.process([], False)
check(e in deleted, "short confirmation deleted at the end of the run")
check(commits and "state/last_answers.json" in commits[-1][0], "saved to GitHub")
data = json.load(open("state/last_answers.json"))
check(data["whatsapp"]["mids"] == [b], "newest remembered")
if fails:
    print("FAILED:", fails); sys.exit(1)
print("ALL OK")
