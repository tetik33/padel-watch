"""🏖 Vacation, 📅 weekdays off, and full events kept as one '⛔ full' line."""
import os, sys, json, tempfile, datetime as dt
sys.path.insert(0, os.getcwd())
os.chdir(tempfile.mkdtemp()); os.makedirs("state", exist_ok=True)
import shared as W
fails = []
def check(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m)

V = W.VIENNA
at = lambda y, mo, d, h=12: dt.datetime(y, mo, d, h, 0, tzinfo=V).astimezone(dt.timezone.utc)
# --- weekdays off ---------------------------------------------------------------------------------
W.DAYS_FILE.write_text("community tue wed thu fri sat\nsunset sun\nbogus mon\nevents mon tue wed thu fri sat sun\n")
d = W.days_off_read()
check(d == {"community": {"tue", "wed", "thu", "fri", "sat"}, "sunset": {"sun"}}, "days file read (all 7 off or unknown names ignored)")
tue = at(2026, 12, 8)                      # a Tuesday
check(W.day_off_until("community", tue) == at(2026, 12, 13, 0), "Tue off: quiet until Sun 00:00")
check(W.day_off_until("community", at(2026, 12, 13)) is None, "Sun: checked")
check(W.day_off_until("community", at(2026, 12, 14)) is None, "Mon: checked")
check(W.muted("community", tue) == at(2026, 12, 13, 0) and W.muted("events", tue) is None, "muted() includes days off")
check(W.days_off_text({"community": {"sat", "tue"}}) == "community tue sat\n", "days written in week order")

# --- vacation -------------------------------------------------------------------------------------
now = W.now_utc()
W.VACATION_FILE.write_text(f"until={(now + dt.timedelta(days=21)).isoformat()} since={now.isoformat()}\n")
check(W.vacation_until() is not None, "vacation running")
check(not W.back_from_vacation("sunset"), "no fresh start while on vacation")
W.VACATION_FILE.write_text(f"until={(now - dt.timedelta(minutes=5)).isoformat()} since={(now - dt.timedelta(days=21)).isoformat()}\n")
check(W.vacation_until() is None, "vacation over")
check(W.back_from_vacation("sunset") and not W.back_from_vacation("sunset"), "fresh start once per watcher")
check(W.back_from_vacation("community"), "each watcher gets its own fresh start")
W.VACATION_FILE.write_text(f"until={(now - dt.timedelta(days=20)).isoformat()}\n")
check(not W.back_from_vacation("events"), "a vacation long ago does not matter")

# --- full events: kept as one line ------------------------------------------------------------------
import sunset_events as S
edits, gone = [], []
W.edit = lambda mid, text, buttons=None: edits.append((mid, text)) or True
W.delete = lambda mid: gone.append(mid) or True
S.SENT_FILE.write_text(json.dumps([{"mid": 5, "day": "2026-12-17", "label": "Perfect Match 17.12", "kind": "new",
                                    "count": 19, "was_full": False, "sent": W.now_utc().isoformat()}]))
ev = {"Perfect Match 17.12": {"when": "Thursday 17 December at 19:00 - 21:00", "count": 20, "cap": 20}}
keep = S.tidy_sent(dt.date(2026, 12, 7), ev, dt.datetime(2026, 12, 7, 21, 5, tzinfo=S.TZ))
check(len(keep) == 1 and keep[0]["marked"] and not gone, "filled up: alert kept, not deleted")
check(edits and edits[-1][1] == "🟩 <s>Perfect Match</s> · Thu 17.12 · ⛔ full", f"shown as one struck '⛔ full' line ({edits[-1][1]})")
n = len(edits)
keep = S.update_counts(keep, ev)
keep = S.tidy_sent.__wrapped__(keep) if hasattr(S.tidy_sent, "__wrapped__") else keep
check(len(edits) == n, "marked line is not written again")

import community_events as C
sent = [{"mid": 7, "source": "zii", "key": "k", "label": "Monday Madness 07.12", "day": "2026-12-14", "count": 11,
         "was_full": False, "sent": W.now_utc().isoformat()}]
state = {"zii": {"k": {"count": 12, "cap": 12, "status": "Booking open", "start": "21:00"}}}
keep = C.tidy_sent(sent, dt.date(2026, 12, 7), state, dt.datetime(2026, 12, 7, 20, 0, tzinfo=C.TZ))
check(len(keep) == 1 and keep[0]["marked"] and "🟪 <s>Monday Madness 07.12</s> · ⛔ full" in edits[-1][1],
      "PadelBlast / Zii: full event kept as one line")

# --- the Mute menu (no Telegram: only the texts and buttons) -----------------------------------------
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "x"); os.environ.setdefault("TELEGRAM_CHAT_ID", "1")
import telegram_bot as B
B.commit_files = lambda *a, **k: None
B.read_flag = lambda: None
W.VACATION_FILE.unlink(missing_ok=True); W.DAYS_FILE.unlink(missing_ok=True); W.MUTE_FILE.unlink(missing_ok=True)
btn = lambda markup: [b["text"] for r in json.loads(markup)["inline_keyboard"] for b in r]
t, m = B.mute_render(None)
check("🔕 Everything · 🏖 Vacation" in btn(m) and not any("Weekdays" in b for b in btn(m)), "first screen: no extra buttons")
t, m = B.mute_apply("m", ["community"])
check("Weekdays off" in t and "✅ Tue" in btn(m), "a check: how long + its weekdays")
for d in ("tue", "wed", "thu", "fri", "sat"):
    t, m = B.mute_apply("y", ["community", d])
check("Now: off Tue–Sat" in t and "⛔ Sat" in btn(m) and W.days_off_read() == {"community": {"tue", "wed", "thu", "fri", "sat"}},
      "weekday taps saved and shown")
t, m = B.mute_apply("m", ["all"])
check("🏖 21 days" in btn(m) and "2 h" in btn(m), "Everything: hours and vacation days")
t, m = B.mute_apply("k", ["21", ""])
check("Keep anything on?" in t and "🔕 🏆 Tournaments" in btn(m), "vacation step 2: what may still alert")
t, m = B.mute_apply("k", ["21", "e"])
check("🔔 🏆 Tournaments" in btn(m), "tap: tournaments kept on")
t, m = B.mute_apply("k", ["21", "e", "go"])
mutes = W.mute_read()
check("Still on: 🏆 Tournaments" in t and "events" not in mutes and {"sunset", "community", "meetup"} <= set(mutes),
      "vacation started, tournaments not muted")
check(W.vacation_keep() == {"events"} and W.vacation_until() is not None, "vacation file with what stays on")
check("🏆 Tournaments still on" in B.vacation_line(), "status line names what stays on")
t, m = B.mute_apply("v", ["0"])
check("Vacation ended" in t and not W.mute_read() and W.vacation_until() is None, "vacation ended early")
check(not W.back_from_vacation("events") and W.back_from_vacation("sunset"), "only muted checks start fresh")
print("FAILED:", fails) if fails else print("ALL OK")
sys.exit(1 if fails else 0)
