"""Telegram remote control for the Padeldome court check."""
import datetime as dt
import html
import json
import pathlib
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

import shared as W
import community_list as CL

# WhatsApp bridge (Wispbyte server): address and key come from GitHub secrets, never from this public file.
WISPBYTE_URL = os.environ.get("WISPBYTE_URL", "").strip().rstrip("/")
WISPBYTE_KEY = os.environ.get("WISPBYTE_KEY", "").strip()
# The bridge answers over HTTPS with its own certificate; this is its SHA-256 fingerprint (shown in the Wispbyte console).
WISPBYTE_FINGERPRINT = re.sub(r"[^0-9a-f]", "", os.environ.get("WISPBYTE_FINGERPRINT", "").lower())

WORKFLOW = "free_courts.yml"
EVENTS_WORKFLOW = "tournaments.yml"
FLAG = "state/urgent_settings.txt"
URGENT_STATE = "state/urgent_reported.txt"
LISTEN_SECONDS = int(os.environ.get("LISTEN_SECONDS", "50"))
MAX_AGE_SEC = 30 * 60
URGENT_EVERY_SEC = W.get("urgent", "every_sec", 270)
URGENT_BACKOFF_SEC = W.get("urgent", "backoff_sec", 900)
URGENT_MAX_HOURS = W.get("urgent", "max_hours", 48)
EVENTS_FILE = "state/sunset_events.txt"

def _date(text, default):
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        return default

REMIND_DAYS = tuple(n for n in W.get("bot", "remind_days", [14, 7, 3, 1, 0]) if isinstance(n, int))
STATUS_EVERY_MIN = W.get("bot", "status_every_min", 5)

WATCHERS = [
    ("📅 Sun Set events", "sunset_events.yml", 45),
    ("🎾 Court checks", "free_courts.yml", None),
    ("🏆 Padel-Austria tournaments", "tournaments.yml", 100),
]
CADENCE = {
    "sunset_events.yml": "Sun Set 5 min, others 15, not 0-7h", "free_courts.yml": "on request + urgent", "tournaments.yml": "hourly, not 0-7h", "urgent": "checked every 5 min",
    "meetup": "every 5 min",
}
CADENCE.update({k: v for k, v in W.get("bot", "cadence", {}).items() if k in CADENCE and isinstance(v, str)})
HEALTH_KEY = {"sunset_events.yml": "sunset", "free_courts.yml": "courts", "tournaments.yml": "events"}
MUTE_KEY = {"sunset_events.yml": "sunset", "tournaments.yml": "events"}
MUTE_LABELS = {"sunset": "🟩 Sun Set events", "community": "🟧🟪 PadelBlast & Zii", "events": "🏆 Tournaments", "meetup": "🤝 Meetup events"}
MUTE_HOURS = [h for h in W.get("bot", "mute_hours", [2, 8, 24, 72, 168]) if isinstance(h, int) and 0 < h <= 24 * 60] or [2, 8, 24]
QUIET_FROM, QUIET_TO = W.get("urgent", "quiet_from", 23), W.get("urgent", "quiet_to", 7)

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")
MEETUP_URL = os.environ.get("MEETUP_EVENTS_URL", "")
GH_TOKEN = os.environ.get("GITHUB_TOKEN", "")
REPO = os.environ.get("GITHUB_REPOSITORY", "")
REF = os.environ.get("GITHUB_REF_NAME", "main") or "main"
# cron-job.org starts this bot every minute ("workflow_dispatch"). GitHub's own timer starts it every 15 minutes
# as a backup ("schedule"): then the bot still works (slowly) and can tell you that cron-job.org stopped.
SCHEDULED = os.environ.get("GITHUB_EVENT_NAME", "") == "schedule"
BOT_WORKFLOW = "telegram_bot.yml"
CRON_LATE_MIN = 15

COMMANDS = {
    "plan next week": "check",
    "check all options": "check",
    "urgent padel": "urgent",
    "extend urgent +48h": "extend",
    "sun set events": "community",
    "community events": "community",
    "community": "community",
    "meetup events": "meetup",
    "meetup": "meetup",
    "mute": "mute",
    "mute alerts": "mute",
    "unmute": "mute",
    "padel-austria tournaments": "padel_events",
    "padel austria events": "padel_events",
    "stop urgent check": "stop",
    "whatsapp summary": "whatsapp_summary",
    "extend": "extend",
    "sun set": "community",
    "tournaments": "padel_events",
    "help": "menu",
    "status": "status",
    "check": "check",
    "urgent": "urgent",
    "padeldome check": "check",
    "padeldome urgent": "urgent",
    "stop": "stop",
    "/check": "check",
    "/urgent": "urgent",
    "/stop": "stop",
    "/start": "menu",
    "reset": "reset",
    "fill": "fill",
    "/fill": "fill",
    "/reset": "reset",
    "fresh start": "reset",
    "/menu": "menu",
    "menu": "menu",
}

def keyboard():
    # always the same buttons: the bottom buttons are not sent again when the urgent search starts or stops,
    # so a "Stop" here would stay after the search ended. Stop is on the live board in the Urgent topic.
    rows = [["🗓 Plan next week", "🚨 Urgent padel"],
            ["📱 WhatsApp summary", "🎾 Community events"],
            ["🏆 Tournaments", "🔕 Mute"]]
    return json.dumps({
        "keyboard": [[{"text": t} for t in row] for row in rows],
        "resize_keyboard": True,
        "is_persistent": True,
    })

# ---- topics: five tabs in the bot chat (Telegram "Threaded Mode" must be on for the bot in BotFather) ----
TOPICS_ON = W.get("telegram", "topics", True)
TOPIC_COLORS = {"alerts": 9367192, "week": 16766590, "urgent": 16478047, "tournaments": 13338331, "status": 7322096}
BROKEN = set()        # topic numbers Telegram refused in this run: made again next run


def ensure_topics():
    """Creates the missing topics once and saves their numbers in state/topics.json."""
    if not TOPICS_ON:
        return
    have = W.topics()
    for k in [k for k, v in have.items() if v in BROKEN]:
        have.pop(k)
    missing = [k for k in W.TOPIC_NAMES if k not in have]
    if not missing:
        return
    try:
        me = tg("getMe").get("result", {})
        if not me.get("has_topics_enabled"):
            print("Topics are off for the bot (BotFather Mini App -> Bot Settings -> Threads Settings -> "
                  "Threaded Mode). Everything stays in the normal chat.")
            return
        for k in missing:
            res = tg("createForumTopic", chat_id=CHAT, name=W.TOPIC_NAMES[k], icon_color=TOPIC_COLORS[k])
            have[k] = int(res["result"]["message_thread_id"])
    except Exception as exc:  # noqa: BLE001
        print(f"WARNING: could not create the topics ({type(exc).__name__}).")
        if not any(k in have for k in missing):
            return
    _json_write(str(W.TOPICS_FILE), have)
    commit_files("Topics", add=[str(W.TOPICS_FILE)])


PRESETS = {"3": ["days=3", "wd=1111111", "from=7", "to=21"],
           "7e": ["days=7", "wd=1111111", "from=17", "to=20:30"],
           "14": ["days=14", "wd=1111111", "from=7", "to=21"],
           "14w": ["days=14", "wd=1111000", "from=17", "to=20:30"]}


def quick_start(opts):
    """Starts the urgent search with these settings. Returns the confirmation text (HTML)."""
    flag = read_flag()
    if flag and flag["opts"] == opts:
        return f"🚨 The urgent search already runs with these settings ({html.escape(opts_text(opts))})."
    set_urgent(True, opts)
    dispatch("urgent", note=start_progress("urgent_check"))
    ends = vienna(dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=URGENT_MAX_HOURS))
    return (f"🚨 Searching <b>{html.escape(opts_text(opts))}</b>, until {ends:%a %H:%M}.\n"
            "The live board follows in a few minutes; a short message comes for every NEW free court.")


WIZ_KINDS = ("d", "t", "p", "n", "f", "o", "g", "b", "x", "m", "u", "r", "q", "v", "y", "k")
WIZ = []
WIZ_EARLIEST = [7, 9, 12, 16, 17, 18]
WIZ_DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
WIZ_MAX_DAYS = W.get("courts", "days_ahead", 15)

def wiz_pack(st):
    return f"{st['days']}.{st['mask']}.{st['main']}.{'-' if st['frm'] is None else st['frm']}"

def wiz_unpack(text):
    try:
        days, mask, main, frm = text.split(".")
        st = {"days": int(days), "mask": mask, "main": int(main),
              "frm": None if frm == "-" else int(frm), "step": 2}
        if not (1 <= st["days"] <= WIZ_MAX_DAYS and len(mask) == 7 and set(mask) <= {"0", "1"}
                and st["main"] in (0, 1) and (st["frm"] is None or 0 <= st["frm"] <= 23)):
            return None
        return st
    except (ValueError, AttributeError):
        return None

def wiz_btn(text, data):
    return {"text": text, "callback_data": data}

def wiz_render(st):
    pk = wiz_pack(st) if isinstance(st, dict) else ""
    if st is None:
        text = "<b>🚨 URGENT · when do you want to play?</b>\n\n“evenings” = start 17:00–20:30 · all clubs"
        rows = [[wiz_btn("Next 3 days · any time", "q:3"), wiz_btn("7 days · evenings", "q:7e")],
                [wiz_btn("14 days · any time", "q:14"), wiz_btn("Custom…", "q:c")],
                [wiz_btn("❌ Cancel", "x")]]
        return text, json.dumps({"inline_keyboard": rows})
    if st == "custom":
        text = ("<b><u>🚨 URGENT SEARCH · step 1 of 3</u></b>\n\n<b>How many days ahead?</b>\n"
                "Today counts as day 1. The club books up to 14 days ahead, so 15 is the maximum.")
        nums = [wiz_btn(str(n), f"d:{n}") for n in range(1, WIZ_MAX_DAYS + 1)]
        rows = [nums[i:i + 5] for i in range(0, len(nums), 5)]
        rows.append([wiz_btn("❌ Cancel", "x")])
        return text, json.dumps({"inline_keyboard": rows})
    summary = f"📅 <b>{st['days']} days</b>"
    if st["step"] == 2:
        text = (f"<b><u>🚨 URGENT SEARCH · step 2 of 3</u></b>\n{summary}\n\n"
                "<b>Which weekdays?</b> Tap single days and then Next, or tap a ready-made set to go on right away.")
        day_btns = [wiz_btn(("✅ " if c == "1" else "⬜ ") + WIZ_DAY_NAMES[i], f"t:{pk}:{i}")
                    for i, c in enumerate(st["mask"])]
        rows = [day_btns[:4], day_btns[4:],
                [wiz_btn("Mon-Thu", f"p:{pk}:1111000"), wiz_btn("All days", f"p:{pk}:1111111"),
                 wiz_btn("Sat-Sun", f"p:{pk}:0000011")],
                [wiz_btn("➡️ Next", f"n:{pk}")],
                [wiz_btn("❌ Cancel", "x")]]
        return text, json.dumps({"inline_keyboard": rows})
    where = "main 4 locations only" if st["main"] else "all locations"
    summary += f" · 🗓 <b>{wd_text(st['mask'])}</b> · 📍 {where}"
    if st["frm"] is None:
        text = (f"<b><u>🚨 URGENT SEARCH · step 3 of 3</u></b>\n{summary}\n\n"
                "<b>Earliest start of the game?</b> (a game lasts 2 hours)\n"
                "Or tap a shortcut to start the search right away.")
        rows = [[wiz_btn("⚡ 18-20 evening", f"g:{pk}:18:20"), wiz_btn("⚡ 17-21", f"g:{pk}:17:21"),
                 wiz_btn("⚡ Any time", f"g:{pk}:7:21")],
                [wiz_btn(f"{h:02d}:00", f"f:{pk}:{h}") for h in WIZ_EARLIEST],
                [wiz_btn(("🏠 Main 4 only: ON" if st["main"] else "🏠 Main 4 only: OFF"), f"o:{pk}")],
                [wiz_btn("⬅️ Back", f"b:{pk}"), wiz_btn("❌ Cancel", "x")]]
        return text, json.dumps({"inline_keyboard": rows})
    text = (f"<b><u>🚨 URGENT SEARCH · step 3 of 3</u></b>\n{summary}\n"
            f"⏰ earliest start <b>{st['frm']:02d}:00</b>\n\n<b>Latest start?</b> The search starts right after your tap.")
    hours = list(range(st["frm"], 22)) or [21]
    btns = [wiz_btn(f"{h:02d}:{'30' if h >= 21 else '00'}", f"g:{pk}:{st['frm']}:{h}") for h in hours]
    rows = [btns[i:i + 5] for i in range(0, len(btns), 5)]
    rows.append([wiz_btn("⬅️ Earlier start", f"n:{pk}"), wiz_btn("❌ Cancel", "x")])
    return text, json.dumps({"inline_keyboard": rows})

def wiz_send_first():
    text, markup = wiz_render(None)
    try:
        res = tg("sendMessage", chat_id=CHAT, text=text, parse_mode="HTML", reply_markup=markup,
                 message_thread_id=W.topic("urgent"))
        keep("urgent_info", (res or {}).get("result", {}).get("message_id"))
    except Exception as exc:
        print(f"WARNING: could not send the urgent menu ({type(exc).__name__}).")

def wiz_edit(mid, text, markup=None):
    try:
        tg("editMessageText", chat_id=CHAT, message_id=mid, text=text, parse_mode="HTML",
           reply_markup=markup or json.dumps({"inline_keyboard": []}))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "ignore") if hasattr(exc, "read") else ""
        if "not modified" not in body.lower():
            print(f"WARNING: could not update the urgent menu: HTTP {exc.code} {body[:150]}")
    except Exception as exc:
        print(f"WARNING: could not update the urgent menu ({type(exc).__name__}).")

def wiz_start(st, first, last):
    opts = [f"days={st['days']}", f"wd={st['mask']}", f"from={first}", f"to={last}"]
    if st["main"]:
        opts.append("main")
    flag = read_flag()
    if flag and flag["opts"] == opts:
        say(f"🚨 Urgent mode is already on with these settings ({opts_text(opts)}).", topic="urgent", slot="urgent_info")
        return False
    set_urgent(True, opts)
    dispatch("urgent", note=start_progress("urgent_check"))
    today = dt.datetime.now(ZoneInfo("Europe/Vienna")).date()
    n_days = sum(1 for i in range(st["days"]) if st["mask"][(today + dt.timedelta(days=i)).weekday()] == "1")
    minutes = n_days * (4 if st["main"] else 8) * 2.8 / 60
    text = (f"🚨 Urgent search {'switched' if flag else 'ON'}\n"
            f"📅 Next {st['days']} days (today counts as day 1)\n"
            f"🗓 {wd_text(st['mask'])}\n"
            f"🕕 Starts {first:02d}:00-{last:02d}:{'30' if last >= 21 else '00'}, 2h block\n"
            f"📍 {'Main 4 locations only' if st['main'] else 'All locations'}\n"
            "🔁 About every 5 minutes, ends after 48 hours, no checks 23:00-07:00.")
    if minutes >= 4:
        text += (f"\n⏱ One round takes about {minutes:.0f} minutes with this many days, so a message can come a "
                 "little later." + ("" if st["main"] else " 'Main 4 only' makes it about twice as fast."))
    say(text + "\n\nThe live board follows in a few minutes.", topic="urgent", slot="urgent_info")
    return True

def wiz_run(ops):
    started = False
    cache = {}
    for mid, data in ops:
        parts = data.split(":")
        kind = parts[0]
        if kind == "x":
            cache[mid] = "cancel"
            continue
        if kind == "q":
            preset = parts[1] if len(parts) > 1 else ""
            if preset == "c":
                cache[mid] = "custom"
            elif preset in PRESETS:
                cache[mid] = ("done", quick_start(PRESETS[preset]))
                started = True
            continue
        if kind == "d":
            try:
                n = int(parts[1])
            except (IndexError, ValueError):
                continue
            if 1 <= n <= WIZ_MAX_DAYS:
                cache[mid] = {"days": n, "mask": "1111000", "main": 0, "frm": None, "step": 2}
            continue
        st = cache.get(mid)
        if isinstance(st, str) and st != "custom":
            continue
        if st == "custom":
            st = None
        if kind in ("m", "u", "r", "v", "y", "k"):
            cache[mid] = ("mute", *mute_apply(kind, parts[1:]))
            continue
        if isinstance(st, tuple):
            continue
        if st is None:
            st = wiz_unpack(parts[1]) if len(parts) > 1 else None
        if st is None:
            continue
        try:
            if kind == "t":
                i = int(parts[2])
                mask = list(st["mask"])
                mask[i] = "0" if mask[i] == "1" else "1"
                st["mask"], st["step"] = "".join(mask), 2
            elif kind == "p":
                if len(parts[2]) == 7 and "1" in parts[2] and set(parts[2]) <= {"0", "1"}:
                    st["mask"] = parts[2]
                    st["step"], st["frm"] = 3, None
            elif kind == "b":
                st["step"], st["frm"] = 2, None
            elif kind == "n":
                if "1" in st["mask"]:
                    st["step"], st["frm"] = 3, None
            elif kind == "f":
                st["step"], st["frm"] = 3, int(parts[2])
            elif kind == "o":
                st["main"] = 0 if st["main"] else 1
                st["step"] = 3
            elif kind == "g":
                first, last = int(parts[2]), int(parts[3])
                if "1" in st["mask"] and 0 <= first <= last <= 23:
                    if wiz_start(st, first, last):
                        started = True
                    cache[mid] = "done"
                    continue
        except (IndexError, ValueError):
            continue
        cache[mid] = st
    for mid, st in cache.items():
        if isinstance(st, tuple) and st[0] == "done":
            wiz_edit(mid, st[1])
        elif st == "custom":
            wiz_edit(mid, *wiz_render("custom"))
        elif isinstance(st, tuple):
            wiz_edit(mid, st[1], st[2])
        elif st == "cancel":
            wiz_edit(mid, "❌ Cancelled.")
        elif st == "done":
            wiz_edit(mid, "✅ Urgent search set up, details in the message below.")
        else:
            wiz_edit(mid, *wiz_render(st))
    return started

def hours_label(h):
    return f"{h} h" if h < 24 else f"{h // 24} day" + ("s" if h >= 48 else "")

def mute_items():
    mutes = W.mute_read()
    items = [(k, MUTE_LABELS[k], mutes.get(k)) for k in W.MUTE_NAMES]
    flag = read_flag()
    if flag:
        paused = flag["pause"] if flag["pause"] and flag["pause"] > dt.datetime.now(dt.timezone.utc) else None
        items.append(("urgent", "🚨 Urgent search", paused))
    return items

def mute_keys(key):
    if key == "all":
        return [k for k, _, _ in mute_items()]
    return [key] if key in [k for k, _, _ in mute_items()] else []

def mute_set(keys, until):
    mutes = W.mute_read()
    for k in keys:
        if k == "urgent":
            flag = read_flag()
            if flag:
                write_flag(True, flag["opts"], since=flag["since"], pause=until,
                           message="Urgent alerts paused" if until else "Urgent alerts resumed")
        elif until:
            mutes[k] = until
        else:
            mutes.pop(k, None)
    os.makedirs("state", exist_ok=True)
    with open(W.MUTE_FILE, "w", encoding="utf-8") as f:
        f.write(W.mute_text(mutes))
    commit_files("Mute list changed", add=[str(W.MUTE_FILE)])

DAY_NAMES = {"mon": "Mon", "tue": "Tue", "wed": "Wed", "thu": "Thu", "fri": "Fri", "sat": "Sat", "sun": "Sun"}
VACATION_DAYS = [3, 7, 14, 21, 28]          # 🔕 Everything for 3 days or more = 🏖 vacation
KEEP = {"s": ("sunset", "🟩 Sun Set"), "c": ("community", "🟧🟪 PadelBlast & Zii"), "e": ("events", "🏆 Tournaments"),
        "m": ("meetup", "🤝 Meetup"), "w": ("whatsapp", "📱 WhatsApp"), "p": ("problems", "⚠️ Problem notes")}


def days_label(days):
    """{'tue','wed','thu','fri','sat'} -> 'Tue–Sat'; {'tue','thu'} -> 'Tue, Thu'."""
    idx = sorted(W.WEEKDAYS.index(d) for d in days)
    runs, start = [], idx[0]
    for a, b in zip(idx, idx[1:] + [None]):
        if b != a + 1:
            runs.append((start, a))
            start = b
    name = lambda i: DAY_NAMES[W.WEEKDAYS[i]]
    return ", ".join(name(s) if s == e else (f"{name(s)}, {name(e)}" if e == s + 1 else f"{name(s)}–{name(e)}")
                     for s, e in runs)


def vacation_line(now=None):
    """'🏖 Vacation until Mon 28.12. 07:00 · 🏆 Tournaments still on' (or '' when there is none)."""
    until = W.vacation_until(now)
    if not until:
        return ""
    kept = [label for code, (key, label) in KEEP.items() if key in W.vacation_keep()]
    return (f"🏖 <b>Vacation until {vienna(until):%a %d.%m. %H:%M}</b> · "
            + (" · ".join(kept) + " still on" if kept else "everything quiet"))


def mute_render(pick=None):
    items = mute_items()
    days = W.days_off_read()
    if pick is None:
        lines = ["<b><u>🔕 MUTE ALERTS</u></b>", "", "<b>What should be quiet?</b>", ""]
        for key, label, until in items:
            state = f"🔕 muted until <b>{vienna(until):%a %d.%m. %H:%M}</b>" if until else "🔔 on"
            if key in days:
                state += f" · 📅 off {days_label(days[key])}"
            lines.append(f"{label}: {state}")
        vac = vacation_line()
        if vac:
            lines += ["", vac]
        lines += ["", "Tap a check for how long, or for weekdays off. 🔕 Everything for 3 days or more is a",
                  "🏖 vacation. When a mute ends you get what is new since before (after a vacation: a fresh start)."]
        btns = [wiz_btn(("🔕 " if until else "") + label, f"m:{key}") for key, label, until in items]
        rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
        rows.append([wiz_btn("🔕 Everything · 🏖 Vacation", "m:all")])
        if any(until for _, _, until in items) or W.vacation_until():
            rows.append([wiz_btn("🔔 Unmute all", "r:all")])
        rows.append([wiz_btn("❌ Close", "x")])
        return "\n".join(lines), json.dumps({"inline_keyboard": rows})
    names = dict((k, label) for k, label, _ in items)
    if pick == "all":
        text = ("<b><u>🔕 MUTE ALERTS</u></b>\nEverything\n\n<b>For how long?</b>\n"
                "<i>3 days or more = 🏖 vacation: next you choose what may still alert, "
                "and afterwards the checks start fresh.</i>")
        btns = [wiz_btn(hours_label(h), f"u:all:{h}") for h in MUTE_HOURS if h < 72]
        rows = [btns[i:i + 3] for i in range(0, len(btns), 3)]
        rows.append([wiz_btn(f"🏖 {d} days", f"k:{d}:") for d in VACATION_DAYS[:2]])
        rows.append([wiz_btn(f"🏖 {d} days", f"k:{d}:") for d in VACATION_DAYS[2:]])
        if W.vacation_until():
            rows.append([wiz_btn("🔔 End vacation now", "v:0")])
        elif any(until for _, _, until in items):
            rows.append([wiz_btn("🔔 Unmute now", "r:all")])
        rows.append([wiz_btn("⬅️ Back", "m:menu"), wiz_btn("❌ Cancel", "x")])
        return text, json.dumps({"inline_keyboard": rows})
    label = names.get(pick, pick)
    muted_now = any(until for k, _, until in items if k == pick)
    text = f"<b><u>🔕 MUTE ALERTS</u></b>\n{label}\n\n<b>For how long?</b>"
    btns = [wiz_btn(hours_label(h), f"u:{pick}:{h}") for h in MUTE_HOURS]
    rows = [btns[i:i + 3] for i in range(0, len(btns), 3)]
    if muted_now:
        rows.append([wiz_btn("🔔 Unmute now", f"r:{pick}")])
    if pick in W.MUTE_NAMES:                       # weekdays off (not for the urgent search)
        off = days.get(pick, set())
        text += ("\n\n<b>Weekdays off</b> <i>(tap to switch · ⛔ = not checked, the next day on catches up)</i>"
                 + (f"\nNow: off {days_label(off)}" if off else ""))
        dbtns = [wiz_btn(("⛔ " if d in off else "✅ ") + DAY_NAMES[d], f"y:{pick}:{d}") for d in W.WEEKDAYS]
        rows += [dbtns[:4], dbtns[4:]]
        if off:
            rows.append([wiz_btn("✅ Every day again", f"y:{pick}:none")])
    rows.append([wiz_btn("⬅️ Back", "m:menu"), wiz_btn("✔️ Done", "x")])
    return text, json.dumps({"inline_keyboard": rows})


def days_set(pick, day):
    days = W.days_off_read()
    off = set(days.get(pick, set()))
    if day == "none":
        off = set()
    elif day in W.WEEKDAYS:
        off ^= {day}
        if len(off) == 7:                  # all 7 off = muted for good: use the mute times instead
            off.discard(day)
    if off:
        days[pick] = off
    else:
        days.pop(pick, None)
    os.makedirs("state", exist_ok=True)
    W.DAYS_FILE.write_text(W.days_off_text(days), encoding="utf-8")
    commit_files("Weekdays off changed", add=[str(W.DAYS_FILE)])


def keep_render(days, codes):
    """🏖 step 2: what may still alert during the vacation (🔔 = keeps alerting)."""
    local = vienna(dt.datetime.now(dt.timezone.utc)) + dt.timedelta(days=days)
    text = (f"<b><u>🔕 MUTE ALERTS · 🏖 Vacation {days} days</u></b>\nuntil {local:%a %d.%m.} 07:00\n\n"
            "<b>Keep anything on?</b> Tap to switch (🔔 = keeps alerting).\n"
            "<i>Renewal reminders always come, so nothing stops working.</i>")
    btns = [wiz_btn(("🔔 " if c in codes else "🔕 ") + label, f"k:{days}:{''.join(sorted(set(codes) ^ {c}))}")
            for c, (_, label) in KEEP.items()]
    rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
    rows.append([wiz_btn("▶️ Start vacation", f"k:{days}:{codes}:go")])
    rows.append([wiz_btn("⬅️ Back", "m:all"), wiz_btn("❌ Cancel", "x")])
    return text, json.dumps({"inline_keyboard": rows})


def vacation_set(days, codes=""):
    """days > 0: vacation until 07:00 on the last day, with the checks in codes still on; 0: ends now."""
    now = dt.datetime.now(dt.timezone.utc)
    kept = [KEEP[c][0] for c in codes if c in KEEP]
    if days > 0:
        local = vienna(now) + dt.timedelta(days=days)
        until = dt.datetime.combine(local.date(), dt.time(7), local.tzinfo).astimezone(dt.timezone.utc)
        mute_set([k for k, _, _ in mute_items() if k not in kept], until)
        since = now
    else:
        _, old_until = W.vacation_read()
        mute_set([k for k, _, until in mute_items() if until and until == old_until], None)
        since, _ = W.vacation_read()
        until, kept = now, W.vacation_keep()
    os.makedirs("state", exist_ok=True)
    W.VACATION_FILE.write_text(f"until={until.isoformat(timespec='seconds')} "
                               f"since={(since or now).isoformat(timespec='seconds')} keep={','.join(kept)}\n",
                               encoding="utf-8")
    commit_files("Vacation changed", add=[str(W.VACATION_FILE)])
    if days > 0:
        on = [label for c, (key, label) in KEEP.items() if key in kept]
        return (f"🏖 <b>Vacation until {vienna(until):%a %d.%m. %H:%M}</b>. "
                + ("Still on: " + ", ".join(on) + "." if on else "Everything is quiet until then.")
                + "\nRenewal reminders still come. To end it earlier: Mute → 🔕 Everything → End vacation now, "
                "or type <code>vacation off</code>.")
    return "🔔 <b>Vacation ended.</b> The checks start fresh now: you get what is new from now on."


def mute_apply(kind, args):
    try:
        if kind == "k":                                # 🏖 vacation: what stays on, then ▶️ Start
            days = int(args[0])
            codes = "".join(c for c in (args[1] if len(args) > 1 else "") if c in KEEP)
            if days not in VACATION_DAYS and not 1 <= days <= 60:
                return mute_render("all")
            if len(args) > 2 and args[2] == "go":
                return vacation_set(days, codes), json.dumps({"inline_keyboard": []})
            return keep_render(days, codes)
        if kind == "v":                                # end the vacation now
            return vacation_set(0), json.dumps({"inline_keyboard": []})
        if kind == "y":                                # weekdays off: tap a day
            if args[0] in W.MUTE_NAMES and len(args) > 1:
                days_set(args[0], args[1])
            return mute_render(args[0] if args[0] in W.MUTE_NAMES else None)
        if kind == "m":
            return mute_render(None if args[0] == "menu" else args[0])
        keys = mute_keys(args[0])
        if not keys:
            return mute_render(None)
        names = dict((k, label) for k, label, _ in mute_items())
        label = "All alerts" if args[0] == "all" else names[args[0]]
        if kind == "u":
            hours = int(args[1])
            if hours not in MUTE_HOURS:
                return mute_render(None)
            if args[0] == "all" and hours >= 72:       # 3 days or more of everything: a vacation
                return keep_render(hours // 24, "")
            until = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=hours)
            mute_set(keys, until)
            text = (f"🔕 <b>{label}</b> muted for {hours_label(hours)}, until <b>{vienna(until):%a %d.%m. %H:%M}</b>.\n"
                    "Then you get what is new since before. To end it earlier: tap Mute again.")
            if "urgent" in keys:
                text += "\n🚨 The urgent search is paused until then."
        else:
            if args[0] == "all" and W.vacation_until():
                return vacation_set(0), json.dumps({"inline_keyboard": []})
            mute_set(keys, None)
            text = f"🔔 <b>{label}</b> switched on again."
        return text, json.dumps({"inline_keyboard": []})
    except (IndexError, ValueError):
        return mute_render(None)
    except Exception as exc:
        print(f"ERROR: mute menu failed ({type(exc).__name__}).")
        return "⚠️ Could not change the mute. See the run log on GitHub.", json.dumps({"inline_keyboard": []})


def mute_send_menu():
    text, markup = mute_render(None)
    try:
        tg("sendMessage", chat_id=CHAT, text=text, parse_mode="HTML", reply_markup=markup,
           message_thread_id=W.topic("status"))
    except Exception as exc:
        print(f"WARNING: could not send the mute menu ({type(exc).__name__}).")

HELP = (
    "Buttons: Plan next week · Urgent padel · WhatsApp summary · Community events · Tournaments · Mute.\n"
    "Community events: Sun Set, PadelBlast, Zii Padel and Meetup together, or one organizer.\n"
    "Mute: silence Sun Set, PadelBlast & Zii, tournaments, Meetup or the urgent search for 2 hours up to 7 days.\n"
    "Timing: Sun Set every 5 min, PadelBlast & Zii every 15, Meetup every 5, tournaments hourly; "
    "nothing 00:00-07:00.\n"
    "Mute → a check: also its weekdays off (e.g. PadelBlast & Zii only Sun + Mon). Mute → 🔕 Everything for 3 days or "
    "more = 🏖 vacation, you choose what may still alert (or type 'vacation 21').\n"
    "Urgent padel: pick Next 3 days, 7 days evenings, 14 days or Custom (days, weekdays, times).\n"
    "The live board in the Urgent topic has Stop, Pause 2 h and +48 h.\n\n"
    "You can also type: stop · extend · community · meetup · status · help · fill (everything once) · reset"
)

HELP_MINUTES = W.get("bot", "help_minutes", 10)
def unique_live(items):
    """Each item once, in order, including items appended while looping."""
    seen, i = set(), 0
    while i < len(items):
        item = items[i]
        i += 1
        if item not in seen:
            seen.add(item)
            yield item


# "fill" (and every fresh start): the Plan, the tournaments list, all community events and the WhatsApp summary once
FILL = ["check", "padel_events", "fill_community", "whatsapp_summary"]
KEYS_TEXT = "🎾 Buttons below ⬇️ · type help for the full list"


def show_keys():
    """The bottom buttons come with this one short line. It stays (Telegram neither lets a bot edit a message that
    has these buttons, nor keeps the buttons when it is deleted); /start replaces it with a new one."""
    say(KEYS_TEXT, markup=keyboard(), topic="status", slot="keys")



RESET_TEXT = ("🧹 <b>FRESH START?</b>\n"
              "All 5 topics are deleted with every message in them, then made again, empty. "
              "The pinned messages come back, the checks go on as before. Your settings stay, and events "
              "you already know are not sent again. Then the Plan, the tournaments, all community events and the "
              "WhatsApp summary are shown once, so every topic starts with the newest state.\n"
              "<i>This cannot be undone.</i>")


OLD_MESSAGE_LISTS = [("state/sunset_messages.json", "[]"), ("state/community_messages.json", "[]"),
                     ("state/tournaments_sent.json", "[]"), ("state/last_tournaments.json", "{}"),
                     ("state/urgent_board.json", "{}"), ("state/progress.json", "{}"), ("state/stray_topics.json", "{}")]


def fresh_start():
    """🧹 reset: the five topics are deleted with all their messages (no 48-hour limit for whole topics),
    made again, and the bot forgets its old message numbers. The other programs find the new topics by themselves."""
    for name, tid in W.topics().items():
        try:
            tg("deleteForumTopic", chat_id=CHAT, message_thread_id=tid)
        except Exception as exc:  # noqa: BLE001
            print(f"Topic {name} could not be deleted ({type(exc).__name__}): probably already gone.")
    for f in (str(W.TOPICS_FILE), PINNED_FILE, str(W.LAST_FILE)):
        with open(f, "w", encoding="utf-8") as fh:
            fh.write("{}\n")
    # the lists of old messages (all gone with the topics) are emptied too; what the checks know about the
    # events stays, so known events do not come again as new alerts
    for f, empty in OLD_MESSAGE_LISTS:
        os.makedirs(os.path.dirname(f), exist_ok=True)
        with open(f, "w", encoding="utf-8") as fh:
            fh.write(empty + "\n")
    LAST_DIRTY.clear()
    ensure_topics()                                       # new topics, saved to GitHub
    commit_files("Fresh start", add=[PINNED_FILE, str(W.LAST_FILE)] + [f for f, _ in OLD_MESSAGE_LISTS])
    show_keys()
    say("🧹 Fresh start done. Everything new appears in these topics from now on.\n\n" + HELP, topic="status", slot="help")
    update_status(force=True, create=True)

def tg(method, **params):
    http_timeout = params.pop("_timeout", 20)
    params = {k: v for k, v in params.items() if v is not None}
    data = urllib.parse.urlencode(params).encode("utf-8")
    for attempt in range(4):
        req = urllib.request.Request(f"https://api.telegram.org/bot{TOKEN}/{method}", data=data)
        try:
            with urllib.request.urlopen(req, timeout=http_timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 400 and params.get("message_thread_id") and method != "deleteForumTopic":
                body = exc.read().decode("utf-8", "ignore").lower() if hasattr(exc, "read") else ""
                if "thread" in body or "topic" in body:
                    BROKEN.add(int(params.pop("message_thread_id")))   # topic broken: normal chat, made again later
                    data = urllib.parse.urlencode(params).encode("utf-8")
                    continue
            if exc.code < 500 and exc.code != 429:
                raise
            err = exc
        except (urllib.error.URLError, OSError) as exc:
            err = exc
        if attempt < 3:
            time.sleep(2 * (attempt + 1))
    raise err

IPHONE_LATE_MIN = 75       # urgent on: the iPhone checks every 30 minutes, ⚠️ after this long without one
LAST_DIRTY = []   # "only the newest answer stays": the file must be saved at the end of the run
EPHEMERAL = []    # short confirmations ("📌 Status updated."): deleted at the end of the run


def keep(slot, mid):
    """Only the newest answer of this kind stays in the chat; the previous one is removed."""
    if slot and mid and W.keep_last(slot, mid):
        LAST_DIRTY.append(1)


def say(text, markup=None, topic="status", html_mode=False, slot=None):
    """Sends a reply into a topic (Status & problems unless another is named). Returns its message id, or None.
    slot: the kind of answer; the previous answer of the same kind is removed (see keep)."""
    try:
        # only the help message carries the bottom buttons: deleting any other answer then never takes them away
        res = tg("sendMessage", chat_id=CHAT, text=text, reply_markup=markup,
                 message_thread_id=W.topic(topic), parse_mode="HTML" if html_mode else None,
                 disable_web_page_preview="true")
        mid = (res or {}).get("result", {}).get("message_id")
        if slot == "ephemeral":
            EPHEMERAL.append(mid)
        else:
            keep(slot, mid)
        return mid
    except Exception as exc:
        print(f"WARNING: reply failed ({type(exc).__name__}).")
        return None

def gh(path, body=None, method=None):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/{path}",
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        method=method or ("POST" if body is not None else "GET"),
        headers={
            "Authorization": f"Bearer {GH_TOKEN}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read()
    return json.loads(raw) if raw else {}

def dispatch(mode, workflow=None, note=None):
    inputs = {"mode": mode}
    if note:
        inputs["note"] = str(note)          # the "Checking…" message: deleted when the answer is there
    gh(f"actions/workflows/{workflow or WORKFLOW}/dispatches", {"ref": REF, "inputs": inputs})

def last_run():
    runs = gh(f"actions/workflows/{WORKFLOW}/runs?per_page=1").get("workflow_runs", [])
    return runs[0] if runs else None

def commit_files(message, add=(), remove=()):
    W.save_files(message, add, remove)

def read_flag():
    try:
        text = open(FLAG, encoding="utf-8").read().strip()
    except OSError:
        return None
    words = text.split()
    if not words or words[0].lower() != "on":
        return None
    since, pause, opts = None, None, []
    for w in words[1:]:
        if w in ("evenings", "main") or w.split("=")[0] in ("days", "wd", "from", "to"):
            opts.append(w)
        elif w.startswith("pause="):
            try:
                pause = dt.datetime.fromisoformat(w[6:])
            except ValueError:
                pass
        elif since is None:
            try:
                since = dt.datetime.fromisoformat(w)
            except ValueError:
                pass
    return {"since": since or dt.datetime.now(dt.timezone.utc), "opts": opts, "pause": pause}

def urgent_since():
    flag = read_flag()
    return flag["since"] if flag else None

def write_flag(on, opts=(), since=None, pause=None, message=None, reset_state=False):
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    if on:
        parts = ["on", (since or dt.datetime.now(dt.timezone.utc)).isoformat(timespec="seconds"), *opts]
        if pause:
            parts.append("pause=" + pause.isoformat(timespec="seconds"))
        line = " ".join(parts)
    else:
        line = "off"
    os.makedirs("state", exist_ok=True)
    with open(FLAG, "w", encoding="utf-8") as f:
        f.write(line + "\n")
    remove = [URGENT_STATE] if (reset_state or not on) else []
    if not on:
        remove.append(BOARD_FILE)
    commit_files(message or ("Urgent mode " + ("on" if on else "off")), add=[FLAG], remove=remove)

def set_urgent(on, opts=()):
    write_flag(on, opts, reset_state=True)

def wd_text(mask):
    days = [i for i, c in enumerate(mask) if c == "1"]
    names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    if len(days) == 7:
        return "any day"
    if len(days) > 1 and days == list(range(days[0], days[-1] + 1)):
        return f"{names[days[0]]}-{names[days[-1]]}"
    return ", ".join(names[i] for i in days)

def opts_text(opts):
    cfg = {w.split("=")[0]: w.split("=", 1)[1] for w in opts if "=" in w}
    parts = []
    if "days" in cfg:
        parts.append(f"next {cfg['days']} days")
    if len(cfg.get("wd", "")) == 7:
        parts.append(wd_text(cfg["wd"]))
    if "from" in cfg or "to" in cfg:
        def hhmm(v, is_to):
            h, _, m = str(v).partition(":")
            return f"{int(h):02d}:{m or ('30' if is_to and int(h) >= 21 else '00')}"
        parts.append(f"starts {hhmm(cfg.get('from', 7), False)}-{hhmm(cfg.get('to', 21), True)}")
    if "evenings" in opts:
        parts.append("starts from 17:00 only")
    if "main" in opts:
        parts.append("main 4 locations only")
    elif cfg:
        parts.append("all locations")
    return " · ".join(parts) or "all locations, any time"

def vienna(t):
    return t.astimezone(ZoneInfo("Europe/Vienna"))

def events_text():
    try:
        lines = [l.strip() for l in open(EVENTS_FILE, encoding="utf-8") if l.strip()]
    except OSError:
        return "No event list saved yet."
    out = ["📅 SUN SET EVENTS (list from the last check)", ""]
    for l in lines:
        title, _, rest = l.partition(" | ")
        out.append(f"• {title} ({rest.replace(' / ', ' of ')} spots taken)" if rest and rest != "?" else f"• {title}")
    out += ["", "https://sunsetpadel.at/events"]
    return "\n".join(out)

CLIST = []        # 🎾 Community events buttons pressed: (message id, which)


def saved_json(path):
    """The newest saved version of a state file (straight from GitHub; this copy may be a few minutes old)."""
    try:
        import base64
        data = gh(f"contents/{path}?ref={REF}")
        return json.loads(base64.b64decode(data.get("content", "")).decode("utf-8"))
    except Exception:  # noqa: BLE001
        return CL.load_json(path)


def community_show(mid, which):
    """Shows the community events list in the message whose button was pressed (Live alerts)."""
    if mid:                                       # ⏳ the pressed message shows that the list is being read
        W.edit(mid, "⏳ <b>COMMUNITY EVENTS</b>\n✅ got it · reading 🟩 Sun Set · 🟧 PadelBlast · 🟪 Zii · 🟦 Meetup …")
    now = dt.datetime.now(ZoneInfo("Europe/Vienna"))
    today = now.date()
    events = CL.from_sunset(saved_json("state/sunset_details.json"), today) + \
        CL.from_community(saved_json("state/community_events.json"), today)
    unread = []
    if which in ("all", "mu"):
        body = meetup_fetch(timeout=30) if MEETUP_URL else None
        if body and body.startswith("# v1"):
            events += CL.from_meetup(body, today)
        else:
            unread.append("Meetup")
    msgs = CL.build(which, events, now, unread)
    if not (mid and W.edit(mid, msgs[0], CL.buttons(which))):
        W.send(msgs[0], "alerts", buttons=CL.buttons(which))
    extra = [W.send(m, "alerts") for m in msgs[1:]]
    keep("community", [mid] + extra)


def say_html(text, topic="status", slot=None):
    return say(text, topic=topic, html_mode=True, slot=slot)


# ---- ⏳ waiting messages: what happens after a button tap ------------------------------------------
PROGRESS_FILE = "state/progress.json"
PROGRESS_KINDS = {   # kind: (title, topic, workflow, minutes until "looks stuck", what it usually takes)
    "check": ("PLAN NEXT WEEK", "week", WORKFLOW, 8, "usually about 3 minutes"),
    "padel_events": ("TOURNAMENTS", "tournaments", EVENTS_WORKFLOW, 6, "usually about 2 minutes"),
    "urgent_check": ("URGENT SEARCH", "urgent", WORKFLOW, 10, "the live board follows in a few minutes"),
}


def start_progress(kind):
    """Sends the waiting message and remembers it. Returns 'message id|tap time' for the check (NOTE_ID)."""
    title, topic, workflow, _, typical = PROGRESS_KINDS[kind]
    now = dt.datetime.now(dt.timezone.utc)
    mid = W.send(W.progress_text(title, f"{vienna(now):%H:%M}", typical=typical), topic)
    if not mid:
        return None
    data = _json_read(PROGRESS_FILE) or {}
    items = data.get("items", [])
    items.append({"mid": mid, "kind": kind, "since": now.isoformat(timespec="seconds")})
    _json_write(PROGRESS_FILE, {"items": items[-10:]})
    LAST_DIRTY.append(1)
    return f"{mid}|{vienna(now):%H:%M}"


def check_progress(now=None):
    """Waiting messages whose check failed or hangs: '❌ did not work' / '⚠️ looks stuck' with 🔄 Try again."""
    data = _json_read(PROGRESS_FILE) or {}
    items = data.get("items", [])
    if not items:
        return
    now = now or dt.datetime.now(dt.timezone.utc)
    keep_items, runs_of = [], {}
    for it in items:
        kind = it.get("kind")
        if kind not in PROGRESS_KINDS:
            continue
        title, _, workflow, limit, _ = PROGRESS_KINDS[kind]
        since = dt.datetime.fromisoformat(it["since"])
        age = (now - since).total_seconds() / 60
        if age > 120:
            continue                                         # far too old: forget it
        try:
            if workflow not in runs_of:
                runs_of[workflow] = gh(f"actions/workflows/{workflow}/runs?per_page=6").get("workflow_runs", [])
        except Exception:  # noqa: BLE001
            keep_items.append(it)
            continue
        mine = [r for r in runs_of[workflow] if r.get("created_at") and r.get("event") == "workflow_dispatch"
                and dt.datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) >= since - dt.timedelta(seconds=60)]
        done = [r for r in mine if r.get("status") == "completed"]
        busy = [r for r in mine if r.get("status") != "completed"]
        retry = [[("🔄 Try again", f"pg:{kind}"), ("📌 Status", "pg:status")]]
        if done and not busy:
            if done[0].get("conclusion") == "success":
                W.delete(it["mid"])                         # the check deletes it too: just to be sure
            else:
                W.edit(it["mid"], f"❌ <b>{title} · did not work</b>\nthe check stopped with an error\n"
                                  "<i>It is in the problems message; tap 🔄 to try again.</i>", buttons=retry)
            continue
        if age >= limit and not it.get("stuck"):
            W.edit(it["mid"], f"⚠️ <b>{title} · looks stuck</b>\nno answer since {vienna(since):%H:%M}"
                              + (" · the check is still waiting to start" if not busy or all(r.get("status") == "queued" for r in busy) else "")
                              + "\n<i>GitHub may be busy. Tap 🔄 to try again, or see Status.</i>", buttons=retry)
            it["stuck"] = True
        keep_items.append(it)
    if _json_write(PROGRESS_FILE, {"items": keep_items}):
        LAST_DIRTY.append(1)

def meetup_fetch(timeout=15):
    try:
        req = urllib.request.Request(MEETUP_URL, headers={"User-Agent": "padel-watch"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except Exception as exc:
        print(f"WARNING: Meetup list not reachable ({type(exc).__name__}).")
        return None

def meetup_text():
    if not MEETUP_URL:
        return "🤝 The Meetup list is not connected yet."
    body = meetup_fetch(timeout=30)
    if body is None:
        return "🤝 Could not read the Meetup list right now."
    if not body.startswith("# v1"):
        return "🤝 The Meetup list address did not answer correctly."
    today = dt.datetime.now(ZoneInfo("Europe/Vienna")).date()
    rows = []
    for line in body.splitlines()[1:]:
        f = (line.split("|") + [""] * 7)[:7]
        try:
            day = dt.date.fromisoformat(f[0])
        except ValueError:
            continue
        if day >= today:
            rows.append((day, *f[1:]))
    e = html.escape
    out = ["<b><u>🤝 MEETUP · upcoming padel events</u></b>", "",]
    if not rows:
        out.append("No upcoming padel events known yet.")
    last = None
    for day, tm, title, venue, price, going, url in rows:
        if day != last:
            if last is not None:
                out.append("")
            out.append(f"<b><u>{day:%a %d.%m.}</u></b>")
            last = day
        name = f'<a href="{e(url)}">{e(title)}</a>' if url else e(title)
        out.append(f"{'⏰ ' + tm + '  ' if tm else ''}🏆 <i>{name}</i>")
        extra = [x for x in (f"📍 <b>{e(venue)}</b>" if venue else "",
                             f"👥 {e(going)} going" if going else "") if x]
        if extra:
            out.append("   " + " · ".join(extra))
    return "\n".join(out)

# ---- WhatsApp bridge: every request is signed with the shared key (the key itself is never sent) ----
def wa_configured():
    return bool(WISPBYTE_URL and WISPBYTE_KEY)

class WaCertError(ConnectionError):
    """The bridge's certificate is not the one in WISPBYTE_FINGERPRINT (or the secret is missing)."""


def wa_encrypted():
    return WISPBYTE_URL.lower().startswith("https://")


def wa_get(path, timeout=10):
    """Reads a JSON answer from the bridge. The server deletes expired requests (48 h) itself.
    Over HTTPS the server's certificate must match WISPBYTE_FINGERPRINT before anything is sent."""
    import hashlib, hmac, http.client, ssl
    ts = str(int(time.time()))
    sig = hmac.new(WISPBYTE_KEY.encode(), f"{ts}\n{path}".encode(), hashlib.sha256).hexdigest()
    headers = {"User-Agent": "padel-watch", "x-ts": ts, "x-sig": sig}
    if not wa_encrypted():                         # old, unencrypted address (before the server update)
        req = urllib.request.Request(WISPBYTE_URL + path, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    if len(WISPBYTE_FINGERPRINT) != 64:
        raise WaCertError("the GitHub secret WISPBYTE_FINGERPRINT is missing")
    url = urllib.parse.urlsplit(WISPBYTE_URL)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False                     # the certificate is checked by its fingerprint instead
    ctx.verify_mode = ssl.CERT_NONE
    conn = http.client.HTTPSConnection(url.hostname, url.port or 443, timeout=timeout, context=ctx)
    try:
        conn.connect()
        der = conn.sock.getpeercert(binary_form=True) or b""
        if not hmac.compare_digest(hashlib.sha256(der).hexdigest(), WISPBYTE_FINGERPRINT):
            raise WaCertError("the WhatsApp server's certificate does not match WISPBYTE_FINGERPRINT")
        conn.request("GET", path, headers=headers)
        r = conn.getresponse()
        body = r.read()
        if r.status != 200:
            raise urllib.error.HTTPError(path, r.status, r.reason, r.headers, None)
        return json.loads(body.decode("utf-8"))
    finally:
        conn.close()


# ---- WhatsApp summary layout: grouped by day, key facts first -----------------------------------
VIENNA = ZoneInfo("Europe/Vienna")
LINK_RE = re.compile(r"https://chat\.whatsapp\.com/[A-Za-z0-9]+")
WEEKDAYS = {"montag": 0, "monday": 0, "dienstag": 1, "tuesday": 1, "mittwoch": 2, "wednesday": 2,
            "donnerstag": 3, "thursday": 3, "freitag": 4, "friday": 4, "samstag": 5, "saturday": 5,
            "sonntag": 6, "sunday": 6}
MONTHS = {"jan": 1, "feb": 2, "mar": 3, "mär": 3, "apr": 4, "may": 5, "mai": 5, "jun": 6, "jul": 7, "aug": 8,
          "sep": 9, "oct": 10, "okt": 10, "nov": 11, "dec": 12, "dez": 12}
VENUES = r"padeldome|the dome|padelzone|\bpz\b|europahalle|racketworld|playpadel|sporthotel|alterlaa|stadlau|erdberg|süßenbrunn|süssenbrunn|alte donau"


def _clean_line(s):
    return re.sub(r"^[^\w€]+", "", s).strip()


def parse_day(text, today):
    """The day a post is about (a date) or None. today = date in Vienna."""
    t = text.lower()
    for m in re.finditer(r"\b(\d{1,2})\.\s?(\d{1,2})\.(\d{4}|\d{2})?(?!\d)", t):
        d, mo = int(m.group(1)), int(m.group(2))
        if not (1 <= d <= 31 and 1 <= mo <= 12):
            continue
        y = int(m.group(3)) if m.group(3) else today.year
        y += 2000 if y < 100 else 0
        try:
            day = dt.date(y, mo, d)
        except ValueError:
            continue
        if not m.group(3) and day < today - dt.timedelta(days=5):
            day = dt.date(y + 1, mo, d)
        return day
    m = re.search(r"\b(\d{1,2})\.?\s+(jan|feb|mar|mär|apr|may|mai|jun|jul|aug|sep|oct|okt|nov|dec|dez)[a-zä]*", t)
    if m:
        try:
            day = dt.date(today.year, MONTHS[m.group(2)], int(m.group(1)))
            return day if day >= today - dt.timedelta(days=5) else day.replace(year=today.year + 1)
        except ValueError:
            pass
    if re.search(r"\b(heute|today)\b", t):
        return today
    if re.search(r"(?<!guten )\b(morgen|tomorrow)\b", t):
        return today + dt.timedelta(days=1)
    for name, wd in WEEKDAYS.items():
        if re.search(rf"\b{name}\b", t):
            return today + dt.timedelta(days=(wd - today.weekday()) % 7)
    return None


def _hm(h, m):
    return f"{int(h)}:{m}" if m else f"{int(h)}"


def parse_time(text):
    """First time range like 20-22, 17:30-19:30, 13 bis 15 Uhr; else a single time; else None. Returns (label, start_minutes)."""
    for m in re.finditer(r"(?<![\d.,:])(\d{1,2})(?:[:.]([0-5]\d))?\s*(?:uhr)?\s*(?:-|–|—|bis|to)\s*(\d{1,2})(?:[:.]([0-5]\d))?(?![\d,])", text.lower()):
        h1, h2 = int(m.group(1)), int(m.group(3))
        if 6 <= h1 <= 23 and 0 <= h2 <= 24 and h1 != h2:
            start = h1 * 60 + int(m.group(2) or 0)
            return f"{_hm(h1, m.group(2))}–{_hm(h2, m.group(4))}", start
    m = re.search(r"(?<![\d.,])(\d{1,2}):([0-5]\d)(?![\d.])|(?<![\d.,])(\d{1,2})\s*uhr", text.lower())
    if m:
        h, mi = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), None)
        if 6 <= int(h) <= 23:
            return _hm(h, mi if mi and mi != "00" else None), int(h) * 60 + int(mi or 0)
    return None, 9999


def parse_place(text):
    for line in text.splitlines():
        if re.search(r"^[\s]*[📍📌]", line):
            return (_clean_line(line).split(',')[0])[:60] or None
    for line in text.splitlines():
        if re.search(VENUES, line.lower()) and len(line) < 80:
            return _clean_line(re.sub(r"(?i)^(ort|location|wo)\s*:\s*", "", _clean_line(line))).split(',')[0][:60]
    return None


def parse_level(text):
    for line in text.splitlines():
        if re.search(r"^[\s]*[📈🎯]", line) or re.match(r"(?i)\s*level\s*:", line):
            return re.sub(r"(?i)^level\s*:\s*", "", _clean_line(line))[:50] or None
    m = re.search(r"(?i)\b((?:low|mid|high)[\s–/-]*(?:mid|high)?[\s–/-]*(?:advanced|adv|intermediate|exp\w*)|anfänger\w*|beginner|starter|c[12])\b", text)
    return m.group(1) if m else None


def group_html(name, link):
    g = html.escape(str(name or "Unknown"))
    link = str(link or "")
    return f'<a href="{link}">{g}</a>' if LINK_RE.fullmatch(link) else g


def ago(minutes):
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{int(minutes)} min ago"
    return f"{int(minutes // 60)} h ago"


def day_header(day, today):
    label = day.strftime("%a %d.%m.")
    if day == today:
        return f"TODAY · {label}"
    if day == today + dt.timedelta(days=1):
        return f"TOMORROW · {label}"
    return label


def wa_summary(data, now=None, limit=3900):
    now = now or dt.datetime.now(dt.timezone.utc)
    local = now.astimezone(VIENNA)
    today = local.date()
    items, hidden = [], 0
    for m in data.values():
        text = str(m.get("text", ""))
        day = parse_day(text, today)
        if day and day < today:
            hidden += 1                     # the game day has passed
            continue
        label, start = parse_time(text)
        items.append({"m": m, "text": text, "day": day, "time": label, "start": start,
                      "place": parse_place(text), "level": parse_level(text)})
    items.sort(key=lambda x: (x["day"] is None, x["day"] or today, x["start"]))

    head = f"🎾 <b>Padel requests from WhatsApp · {len(items)} open</b>\nUpdated {local:%H:%M}"
    blocks, last = [], "-"
    n = 0
    for it in items:
        m = it["m"]
        key = it["day"]
        if key != last:
            title = day_header(key, today) if key else "OTHER · day not recognised"
            blocks.append(f"\n<b>━━ {html.escape(title)} ━━</b>")
            last = key
        n += 1
        facts = " · ".join(x for x in (f"⏰ {html.escape(it['time'])}" if it["time"] else "",
                                       f"📍 {html.escape(it['place'])}" if it["place"] else "") if x)
        lines = [f"<b>{n}.</b> {facts}" if facts else f"<b>{n}.</b>"]
        who = f"👤 {html.escape(str(m.get('sender', 'Unknown')))}"
        ts = m.get("timestamp")
        if ts and not m.get("timestampGuess"):
            posted = dt.datetime.fromtimestamp(float(ts), dt.timezone.utc)
            mins = (now - posted).total_seconds() / 60
            who += f" · posted {posted.astimezone(VIENNA):%H:%M} ({ago(mins)})" + (" 🆕" if mins < 60 else "")
        lines.append(who)
        if it["level"]:
            lines.append(f"📈 {html.escape(it['level'])}")
        known = sum(bool(x) for x in (it["time"], it["place"], it["level"]))
        flat = re.sub(r"\s+", " ", it["text"]).strip()
        cut = 90 if known >= 2 else 300
        lines.append(f"<i>“{html.escape(flat[:cut])}{'…' if len(flat) > cut else ''}”</i>")
        groups = [group_html(m.get("group"), m.get("link"))] + [
            group_html(a.get("name"), a.get("link")) for a in (m.get("also") or []) if isinstance(a, dict)]
        shown = " + ".join(groups[:3]) + (f" + {len(groups) - 3} more" if len(groups) > 3 else "")
        if m.get("queued"):
            shown += " · 🌙 in the morning digest"
        lines.append(f"👥 {shown}")
        blocks.append(("\n" if not blocks[-1].startswith("\n<b>━━") else "") + "\n".join(lines))
    foot = f"\n\n<i>{hidden} older request(s) hidden (day already passed)</i>" if hidden else ""
    out, used = [head], len(head) + len(foot)
    for i, b in enumerate(blocks):
        if used + len(b) + 1 > limit:
            out.append(f"\n…and more (list too long)")
            break
        out.append(b)
        used += len(b) + 1
    return "\n".join(out) + foot

def norm(text):
    text = re.sub(r"[^\w\s/+.-]", " ", (text or "").lower())
    return re.sub(r"\s+", " ", text).strip()

BOARD_KEYS = {"us": "stop", "ux": "extend", "up": "pause_urgent"}
BOARD_FILE = "state/urgent_board.json"


def finish_board(reason):
    """The urgent search ended: the live board says so, the 'new court' messages are removed."""
    st = saved_json(BOARD_FILE) or _json_read(BOARD_FILE)     # the newest board (a check may have just posted it)
    if st.get("board"):                    # the board goes away (only the newest urgent message stays)
        W.retire(st["board"], st.get("board_sent"), f"🚨 <b>URGENT · PADELDOME &amp; MORE</b>\n{html.escape(reason)}")
    for p in st.get("pings", []):
        W.retire(p.get("mid"), p.get("sent"), f"<s>{html.escape(p.get('label', 'free court'))}</s> · search ended")


def read_commands(wait=0):
    res = tg("getUpdates", timeout=wait, _timeout=wait + 15,
             allowed_updates=json.dumps(["message", "callback_query"]))
    updates = res.get("result", [])
    cmds, other, last_id, now = [], False, 0, time.time()
    for u in updates:
        last_id = max(last_id, u["update_id"])
        cb = u.get("callback_query")
        if cb:
            if str((cb.get("message") or {}).get("chat", {}).get("id")) != str(CHAT):
                continue
            mid = (cb.get("message") or {}).get("message_id")
            data = cb.get("data") or ""
            toast = {"rn:gh": "✅ Got it. In Status & problems: send me the new expiry date.",
                     "rn:wa": "✅ Noted: WhatsApp opened.", "rn:wb": "✅ Noted: logged in to Wispbyte."}.get(data)
            try:                                       # a short note on your screen, so the tap is confirmed at once
                tg("answerCallbackQuery", callback_query_id=cb["id"], text=toast)
            except Exception:
                pass
            if data in ("rs:yes", "rs:no"):            # 🧹 fresh start: confirmed or cancelled
                if data == "rs:yes":
                    cmds.append("reset_yes")
                elif mid:
                    W.delete(mid)
                continue
            if data in RENEW_KEYS:                     # ✅ in the pinned renewals message (keeps its buttons)
                RENEW.append(RENEW_KEYS[data])
                continue
            if data in BOARD_KEYS:                     # buttons of the urgent live board (keeps its buttons)
                cmds.append(BOARD_KEYS[data])
                continue
            if data[:2] == "c:" and data[2:] in ("all", "ss", "pb", "zii", "mu"):   # 🎾 Community events
                CLIST.append((mid, data[2:]))
                cmds.append("clist")
                continue
            if data.startswith("pg:"):                 # 🔄 Try again / 📌 Status on a waiting message
                kind = data[3:]
                if kind == "status":
                    cmds.append("status")
                elif kind in PROGRESS_KINDS:
                    if mid:
                        W.delete(mid)
                    cmds.append(kind)
                continue
            if data == "t:list":                       # 🔄 Refresh under the tournaments list
                cmds.append("padel_events")
                continue
            if data.startswith("w:"):                  # buttons of the week overview
                cmds.append("check" if data == "w:check" else "quick:" + data[2:])
                continue
            if mid and data[:1] in WIZ_KINDS and (data == "x" or data[1:2] == ":"):
                WIZ.append((mid, data))
                continue
            if mid:                                    # an old button that does nothing any more: remove it
                try:
                    tg("editMessageReplyMarkup", chat_id=CHAT, message_id=mid,
                       reply_markup=json.dumps({"inline_keyboard": []}))
                except Exception:
                    pass
            continue
        m = u.get("message") or {}
        if str(m.get("chat", {}).get("id")) != str(CHAT):
            continue
        thread = m.get("message_thread_id")
        if thread and not (m.get("from") or {}).get("is_bot") and int(thread) not in set(W.topics().values()):
            STRAY.add(int(thread))   # a tap in "New chat" opened a topic of its own: answered elsewhere, then removed
        if now - m.get("date", 0) > MAX_AGE_SEC:
            continue
        text = norm(m.get("text"))
        vac = re.fullmatch(r"(?:/?vacation|holiday|urlaub)\s*(off|end|stop|\d{1,2})?\s*(?:days?|d|tage?)?", text or "")
        if vac:
            arg = vac.group(1)
            cmds.append("vacation:menu" if not arg else "vacation:0" if not arg.isdigit() else f"vacation:{int(arg)}")
            if m.get("message_id"):
                TAPS.append(m["message_id"])
            continue
        if text in COMMANDS:
            cmds.append(COMMANDS[text])
            if not (thread and int(thread) in STRAY) and m.get("message_id"):
                TAPS.append(m["message_id"])     # the tap itself is deleted once the answer is there
        elif text:
            TEXTS.append(str(m.get("text")))
            other = True
    if updates:
        tg("getUpdates", offset=last_id + 1, limit=1, timeout=0)
    remove_stray_topics()
    return cmds, other


STRAY = set()      # topics Telegram opened for a button tap in "New chat"
TAPS = []          # messages of button taps: deleted after the answer


def remove_taps():
    while TAPS:
        mid = TAPS.pop()
        try:
            tg("deleteMessage", chat_id=CHAT, message_id=mid)
        except Exception as exc:  # noqa: BLE001
            print(f"WARNING: could not delete the tap message {mid} ({type(exc).__name__}).")


STRAY_FILE = "state/stray_topics.json"   # extra topics Telegram did not let us delete yet: tried again next runs


def remove_stray_topics():
    """Every message sent in "New chat" opens a new topic (named after the button). The bot answers in its own
    five topics, so these extra topics are deleted (with the tap in them). One that cannot be deleted right away
    is remembered and tried again at the next runs (for up to a day)."""
    waiting = _json_read(STRAY_FILE) or {}
    now = time.time()
    for t in STRAY:
        waiting.setdefault(str(t), now)
    STRAY.clear()
    if not waiting:
        return
    left = {}
    for t, since in waiting.items():
        try:
            tg("deleteForumTopic", chat_id=CHAT, message_thread_id=int(t))
            print(f"Removed the extra topic {t} (opened by a button tap).")
        except Exception as exc:  # noqa: BLE001
            why = str(exc)[:120]
            try:                                          # Telegram's own reason, for the log
                why = exc.read().decode("utf-8", "ignore")[:160] or why
            except Exception:  # noqa: BLE001
                pass
            if "not found" in why.lower() or "invalid" in why.lower() or now - float(since) > 86400:
                print(f"Extra topic {t}: gone or too old, not tried again ({why}).")
            else:
                print(f"WARNING: could not remove the extra topic {t} yet ({why}); trying again next run.")
                left[t] = since
    if left != (_json_read(STRAY_FILE) or {}):
        _json_write(STRAY_FILE, left)
        LAST_DIRTY.append(1)

def run_times(workflow):
    runs = gh(f"actions/workflows/{workflow}/runs?per_page=8").get("workflow_runs", [])
    done = [r for r in runs if r.get("status") == "completed"]
    ok = next((r for r in done if r.get("conclusion") == "success"), None)
    t = dt.datetime.fromisoformat(ok["updated_at"].replace("Z", "+00:00")) if ok else None
    running = next((r for r in runs if r.get("status") == "in_progress"), None)
    if running and running.get("run_started_at"):
        started = dt.datetime.fromisoformat(running["run_started_at"].replace("Z", "+00:00"))
        if t is None or started > t:
            t = started
    failed = bool(done) and done[0].get("conclusion") not in ("success", "cancelled", "skipped")
    return t, failed

def stamp(t, now=None):
    return f"{vienna(t):%a %d.%m. %H:%M}"

# ==== THE THREE PINNED MESSAGES ===================================================================
# 📌 status (what is watched, updated … ago) · 📌 renewals (what must be renewed when) · 📌 problems
# They are edited in place (no new messages, no sound). New problems and due renewals send ONE short
# notification each, which is deleted again when the problem is solved or the item renewed.
PINNED_FILE = "state/pinned_messages.txt"
RENEWALS_FILE = "state/renewals.txt"
PROBLEMS_FILE = "state/problems.txt"
CYCLE_DAYS = W.get("renewals", "cycle_days", 14)
GITHUB_TOKEN_EXPIRES = _date(W.get("renewals", "github_token_expires", W.get("bot", "token_expires", "2026-12-12")),
                             dt.date(2026, 12, 12))
LINKS = {
    "github_token": "https://github.com/settings/personal-access-tokens",
    "wispbyte": "https://wispbyte.com/client/servers",
    "server_key": f"https://github.com/{os.environ.get('GITHUB_REPOSITORY', '')}/settings/secrets/actions",
    "bot_token": "https://t.me/BotFather",
    "cron": "https://console.cron-job.org/jobs",
    "google": "https://script.google.com/home",
}
RENEW = []        # renewal buttons pressed in this run
TEXTS = []        # free texts sent in this run (the new GitHub token date)


def _json_read(path):
    try:
        data = json.loads(open(path, encoding="utf-8").read())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _json_write(path, data):
    os.makedirs("state", exist_ok=True)
    text = json.dumps(data, indent=1, sort_keys=True) + "\n"
    try:
        if open(path, encoding="utf-8").read() == text:
            return False
    except OSError:
        pass
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return True


def time_ago(t, now):
    """3 min ago · 2 h ago · yesterday 18:05 · Mon 23.11."""
    if t is None:
        return "not run yet"
    mins = (now - t).total_seconds() / 60
    if mins < 1:
        return "just now"
    if mins < 60:
        return f"{int(mins)} min ago"
    if mins < 24 * 60:
        return f"{int(mins // 60)} h ago"
    if mins < 48 * 60:
        return f"yesterday {vienna(t):%H:%M}"
    return f"{vienna(t):%a %d.%m.}"


def is_quiet(now):
    h = vienna(now).hour
    return h >= QUIET_FROM or h < QUIET_TO


def _count_lines(path, skip_header=True, today=None):
    try:
        lines = [l for l in open(path, encoding="utf-8").read().splitlines() if l.strip()]
    except OSError:
        return None
    if skip_header:
        lines = [l for l in lines if not l.startswith("#")]
    if today:
        lines = [l for l in lines if l[:10] >= today]
    return len(lines)


KICK_MIN = 70     # GitHub's hourly timer often skips runs: the bot starts the tournaments check after this long


def kick_late(info, now):
    """The tournaments check did not run for KICK_MIN minutes: started by the bot (like the 🏆 button, but silent)."""
    w = next((x for x in info["watchers"] if x["workflow"] == EVENTS_WORKFLOW), None)
    if not w or w["muted"] or w["error"] or w["t"] is None or (now - w["t"]).total_seconds() < KICK_MIN * 60:
        return False
    try:
        runs = gh(f"actions/workflows/{EVENTS_WORKFLOW}/runs?per_page=3").get("workflow_runs", [])
        if any(r.get("status") not in ("completed", None) for r in runs):
            return False                          # one is already waiting or running
        dispatch("check", EVENTS_WORKFLOW)
        print("Tournaments check was late: started it.")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"Could not start the late tournaments check ({type(exc).__name__}).")
        return False


def gather(now):
    """Everything the three messages show, read once per update."""
    info = {"now": now, "flag": read_flag(), "watchers": [],
            "mutes": {k: u for k in W.MUTE_NAMES if (u := W.muted(k, now))}}   # menu mutes and weekdays off
    today = vienna(now).date().isoformat()
    counts = {
        "sunset_events.yml": (_count_lines(EVENTS_FILE, skip_header=False), "event", "events"),
        "tournaments.yml": (_count_lines("state/tournaments.txt", today=today), "open", "open"),
        "free_courts.yml": (_count_lines("state/free_courts.txt"), "window", "windows"),
    }
    for label, workflow, limit in WATCHERS:
        w = {"label": label, "workflow": workflow, "cadence": CADENCE[workflow], "t": None, "failed": False,
             "error": None, "muted": info["mutes"].get(MUTE_KEY.get(workflow, "")), "health": HEALTH_KEY.get(workflow)}
        n, one, many = counts.get(workflow, (None, "", ""))
        w["count"] = None if n is None else f"{n} {one if n == 1 else many}"
        try:
            w["t"], w["failed"] = run_times(workflow)
        except Exception as exc:  # noqa: BLE001
            w["error"] = type(exc).__name__
        if workflow == "free_courts.yml":
            flag = info["flag"]
            watching = flag and not is_quiet(now) and not (flag["pause"] and flag["pause"] > now)
            limit = 15 if watching else None
        w["stale"] = (limit is not None and not w["muted"] and w["error"] is None
                      and (w["t"] is None or (now - w["t"]).total_seconds() / 60 > limit))
        info["watchers"].append(w)
    kick_late(info, now)
    # Meetup (Google script)
    m = {"configured": bool(MEETUP_URL), "muted": info["mutes"].get("meetup"), "t": None, "count": None, "ok": False}
    if m["configured"] and not m["muted"]:
        body = meetup_fetch()
        if body and body.startswith("# v1"):
            m["ok"] = True
            hit = re.search(r"checked=(\S+)", body.splitlines()[0])
            try:
                m["t"] = dt.datetime.fromisoformat(hit.group(1).replace("Z", "+00:00")) if hit else None
            except ValueError:
                m["t"] = None
            m["count"] = len([l for l in body.splitlines()[1:] if l.strip()])
    info["meetup"] = m
    # PadelBlast + Zii Padel (read inside the Sun Set run)
    cm = {"muted": W.muted("community"), "t": None, "counts": {}, "bad": []}
    try:
        cm["t"] = dt.datetime.fromisoformat(pathlib.Path("state/community_last.txt").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        pass
    saved = CL.load_json("state/community_events.json")
    today = now.astimezone(ZoneInfo("Europe/Vienna")).date().isoformat()
    for src, name in (("padelblast", "PadelBlast"), ("zii", "Zii")):
        evs = (saved.get(src) or {}).values() if isinstance(saved, dict) else []
        cm["counts"][name] = sum(1 for e in evs if e.get("open") and e.get("day", "") >= today)
        if W.health_read(src):
            cm["bad"].append(name)
    info["community"] = cm
    # WhatsApp bridge
    wa = {"configured": wa_configured(), "state": None, "n": 0, "queued": 0}
    if wa["configured"]:
        try:
            data = wa_get("/status", timeout=5)
            wa["state"] = str(data.get("whatsapp", "connected"))
            wa["n"] = int(data.get("activeGames", 0) or 0)
            wa["queued"] = int(data.get("queued", 0) or 0)
            wa["telegram"] = data.get("telegram") or {}
            wa["pending"] = int(data.get("pending", 0) or 0)
            wa["files"] = data.get("files") or {}
            wa["answered"] = True
            ip = data.get("iphone") or {}
            wa["iphone_v"] = ip.get("v") if ip else None
            try:
                wa["iphone"] = dt.datetime.fromisoformat(str(ip.get("at", "")).replace("Z", "+00:00")) if ip else None
            except ValueError:
                wa["iphone"] = None
        except WaCertError:
            wa["state"] = "wrong_cert"
        except Exception:  # noqa: BLE001
            wa["state"] = "unreachable"
    info["wa"] = wa
    info["tests"] = tests_result()
    try:
        info["urgent_t"], info["urgent_failed"] = run_times(WORKFLOW)
    except Exception:  # noqa: BLE001
        info["urgent_t"], info["urgent_failed"] = None, False
    info["cron_t"] = cron_last_start()
    return info


def cron_last_start():
    """When cron-job.org last started this bot (the newest run started by a dispatch), or None if unknown."""
    try:
        runs = gh(f"actions/workflows/{BOT_WORKFLOW}/runs?event=workflow_dispatch&per_page=1").get("workflow_runs", [])
        return dt.datetime.fromisoformat(runs[0]["created_at"].replace("Z", "+00:00")) if runs else None
    except Exception:  # noqa: BLE001
        return None


# ---- 📌 1 · status -------------------------------------------------------------------------------
def short_ago(t, now):
    """now · 5 min · 2 h · yesterday · 3 days (for the status table)."""
    if t is None:
        return "never"
    mins = (now - t).total_seconds() / 60
    if mins < 1:
        return "now"
    if mins < 60:
        return f"{int(mins)} min"
    if mins < 24 * 60:
        return f"{int(mins // 60)} h"
    if mins < 48 * 60:
        return "yesterday"
    return f"{int(mins // 1440)} days"


def status_rows(info):
    """[(group, name, when, detail, warn)] for the status table."""
    now = info["now"]
    rows = []
    def muted(until):
        local = vienna(until)
        if (local.hour, local.minute, local.second) == (0, 0, 0):   # a weekday off ends at midnight
            return f"📅 day off · back {local:%a}"
        return f"🔕 until {stamp(until)}"
    for w in info["watchers"]:
        group, name = {"sunset_events.yml": ("EVENTS", "🟩 Sun Set"), "free_courts.yml": ("COURTS", "Padeldome+"),
                       "tournaments.yml": ("TOURNAMENTS", "Padel-Austria")}.get(w["workflow"], ("EVENTS", w["label"]))
        if w["muted"]:
            rows.append((group, name, "", muted(w["muted"]), False))
        elif w["error"]:
            rows.append((group, name, "", "⚠️ could not read", True))
        else:
            warn = bool(w["failed"] or w["stale"])
            detail = ("⚠️ failed · " if w["failed"] else "⚠️ late · " if w["stale"] else "") + (w["count"] or "")
            rows.append((group, name, short_ago(w["t"], now) if w["t"] else "not yet", detail, warn))
    cm = info.get("community") or {}
    for key, name, label in (("PadelBlast", "🟧 PadelBlast", "PadelBlast"), ("Zii", "🟪 Zii Padel", "Zii")):
        if cm.get("muted"):
            rows.append(("EVENTS", name, "", muted(cm["muted"]), False))
        elif cm:
            bad = label in cm.get("bad", [])
            rows.append(("EVENTS", name, short_ago(cm.get("t"), now), ("⚠️ could not read" if bad else
                         f"{cm['counts'].get(key, 0)} open"), bad))
    m = info["meetup"]
    if m["muted"]:
        rows.append(("EVENTS", "🟦 Meetup", "", muted(m["muted"]), False))
    elif not m["configured"]:
        rows.append(("EVENTS", "🟦 Meetup", "", "not connected", False))
    elif not m["ok"]:
        rows.append(("EVENTS", "🟦 Meetup", "", "⚠️ could not read", True))
    else:
        late = m["t"] is None or (now - m["t"]).total_seconds() > 20 * 60
        n = m["count"]
        rows.append(("EVENTS", "🟦 Meetup", short_ago(m["t"], now),
                     ("⚠️ late · " if late else "") + (f"{n} event{'' if n == 1 else 's'}" if n is not None else ""), late))
    wa = info["wa"]
    req = f"{wa['n']} request{'' if wa['n'] == 1 else 's'}"
    st = wa.get("state")
    if not wa["configured"]:
        rows.append(("EVENTS", "🟫 WhatsApp", "", "not connected", False))
    elif st in ("logged_out", "unreachable", "wrong_cert"):
        rows.append(("EVENTS", "🟫 WhatsApp", "", {"logged_out": "⚠️ logged out", "unreachable": "⚠️ server down",
                                                    "wrong_cert": "⚠️ certificate"}[st], True))
    elif st == "reconnecting":
        rows.append(("EVENTS", "🟫 WhatsApp", "", f"⚠️ reconnecting · {req}", True))
    else:
        rows.append(("EVENTS", "🟫 WhatsApp", "live", req + (f" · {wa['queued']} for morning" if wa["queued"] else ""), False))
    if wa["configured"] and st not in ("unreachable", "wrong_cert"):
        t = wa.get("iphone")
        if t is None:
            rows.append(("COURTS", "Padelzone", "", "not reported yet", False))
        else:
            late = bool(info["flag"] and (now - t).total_seconds() > IPHONE_LATE_MIN * 60)
            rows.append(("COURTS", "Padelzone", short_ago(t, now),
                         ("⚠️ late · " if late else "") + ("iPhone · urgent" if info["flag"] else "iPhone"), late))
    flag = info["flag"]
    rows.append(("COURTS", "Urgent", "ON" if flag else "off", "", False))
    return rows


STATUS_ICON = {"Padeldome+": ("🏟", "Padeldome"), "Padelzone": ("📲", "Padelzone"), "Urgent": ("🚨", "Urgent"),
               "Padel-Austria": ("🏆", "Padel-Austria")}


def status_line(name, when, detail, warn):
    """'🟩 <b>Sun Set</b> · now · 7 events' (a row that needs a look starts with ⚠️ instead of its icon)."""
    icon, label = STATUS_ICON.get(name) or tuple(name.split(" ", 1))
    if when not in ("", "now", "live", "never", "yesterday", "not yet", "off", "ON") and not when.endswith("days"):
        when += " ago"
    elif when.endswith("days"):
        when += " ago"
    detail = detail.replace("⚠️ late · ", "").replace("⚠️ ", "")
    parts = [f"{'⚠️' if warn else icon} <b>{html.escape(label)}</b>"] + [html.escape(x) for x in (when, detail) if x]
    return " · ".join(parts)


def status_text(info):
    """📌 status, style A: groups Courts · Events · Tournaments, one line per check."""
    now = info["now"]
    rows = status_rows(info)
    warn = sum(1 for r in rows if r[4])
    out = ["📌 <b>PADEL WATCH · STATUS</b>",
           (f"⚠️ <i>{warn} need{'s' if warn == 1 else ''} a look" if warn else "✅ <i>all running")
           + f" · updated {vienna(now):%H:%M}</i>"]
    vac = vacation_line(now)
    if vac:
        out.insert(1, vac)
    for group, icon in (("COURTS", "🎾"), ("EVENTS", "🎉"), ("TOURNAMENTS", "🏆")):
        part = [r for r in rows if r[0] == group]
        if part:
            out += ["", f"{icon} <b><u>{group}</u></b>"] + [status_line(*r[1:]) for r in part]
    flag = info["flag"]
    if flag:
        ends = vienna(flag["since"] + dt.timedelta(hours=URGENT_MAX_HOURS))
        if flag["pause"] and flag["pause"] > now:
            nxt = f"paused until {stamp(flag['pause'])}"
        elif is_quiet(now):
            nxt = f"resting at night until {QUIET_TO:02d}:00"
        else:
            t = info.get("urgent_t")
            wait = URGENT_BACKOFF_SEC if info.get("urgent_failed") else URGENT_EVERY_SEC
            left = None if t is None else int(((t - now).total_seconds() + wait) // 60)
            nxt = "next check any moment" if left is None or left <= 0 else f"next check in ~{left} min"
        i = out.index("🚨 <b>Urgent</b> · ON") if "🚨 <b>Urgent</b> · ON" in out else None
        line = f"🚨 <b>Urgent</b> · ON until {ends:%a %d.%m. %H:%M}\n      <i>{html.escape(opts_text(flag['opts']))} · {nxt}</i>"
        if i is not None:
            out[i] = line
        else:
            out.append(line)
    return "\n".join(out)


# ---- 📌 2 · renewals ------------------------------------------------------------------------------
def renewals_state(today):
    """The renewal dates: the newest saved version on GitHub merged with this copy (two bot runs can overlap by
    a few seconds: a ✅ saved by the other run must not be overwritten by this run's older copy)."""
    data = merge_renewals(_json_read(RENEWALS_FILE), saved_json(RENEWALS_FILE))
    changed = False
    for k in ("whatsapp", "wispbyte"):            # the countdown starts on the first day
        if not data.get(k):
            data[k] = today.isoformat()
            changed = True
    return data, changed


def merge_renewals(mine, newest):
    """Per date the later one wins; reminders of both are kept."""
    out = dict(newest or {})
    for k, v in (mine or {}).items():
        if k in ("whatsapp", "wispbyte", "github_token", "await_date"):
            out[k] = max(str(v), str(out.get(k, "")))
        elif k == "reminders":
            rem = dict(out.get("reminders") or {})
            for key, mids in (v or {}).items():
                rem[key] = sorted(set(rem.get(key, [])) | set(mids))
            out["reminders"] = rem
        else:
            out.setdefault(k, v)
    return out


def renewal_items(data, today):
    """[(key, due date, days left)] for the items with a date."""
    gh_date = GITHUB_TOKEN_EXPIRES
    try:
        gh_date = max(gh_date, dt.date.fromisoformat(data.get("github_token", "")))
    except ValueError:
        pass
    items = []
    for k in ("whatsapp", "wispbyte"):
        try:
            due = dt.date.fromisoformat(data[k]) + dt.timedelta(days=CYCLE_DAYS)
        except (KeyError, ValueError):
            due = today + dt.timedelta(days=CYCLE_DAYS)
        items.append((k, due, (due - today).days))
    items.append(("github_token", gh_date, (gh_date - today).days))
    return sorted(items, key=lambda x: x[1])


def _due_mark(key, left):
    warn = 14 if key == "github_token" else 4
    if left <= 1 or (key == "github_token" and left <= 3):
        return "🔴 "
    return "⚠️ " if left <= warn else ""


def renewals_text(data, today):
    """📌 renewals in the status style: groups, one line per item (a due item starts with ⚠️ / 🔴)."""
    a = lambda key, text: f'<a href="{LINKS[key]}">{text}</a>'
    items = renewal_items(data, today)
    due_soon = sum(1 for k, _, left in items if _due_mark(k, left))
    out = ["📌 <b>PADEL WATCH · RENEWALS</b>",
           f"⚠️ <i>{due_soon} due soon · press ✅ right after doing it</i>" if due_soon
           else "✅ <i>nothing due soon · press ✅ right after doing it</i>"]
    def icon(key, left, normal):
        return _due_mark(key, left).strip() or normal
    def date(due, left, year=False):
        if left < 0:
            return f"<b>overdue</b> since {due:%a %d.%m}"
        if left == 0:
            return "<b>TODAY</b>"
        return f"{due:%a %d.%m}" + (f".{due:%Y}" if year else "") + f" · in {left} day{'s' if left != 1 else ''}"
    out += ["", "🔁 <b><u>EVERY 14 DAYS</u></b>", "<i>open WhatsApp on the spare phone · log in to Wispbyte</i>"]
    for key, due, left in items:
        if key == "whatsapp":
            out.append(f"{icon(key, left, '📱')} <b>WhatsApp</b> · {date(due, left)}")
        elif key == "wispbyte":
            out.append(f"{icon(key, left, '🖥')} <b>{a('wispbyte', 'Wispbyte')}</b> · {date(due, left)}")
    out += ["", "🔑 <b><u>TOKENS</u></b>"]
    for key, due, left in items:
        if key == "github_token":
            out.append(f"{icon(key, left, '🔑')} <b>{a('github_token', 'GitHub token')}</b> · {date(due, left, year=True)}")
    out += ["", "♾️ <b><u>NEVER EXPIRE</u></b>",
            f"🔐 {a('server_key', 'Server key')} · 🤖 {a('bot_token', 'Bot token')}",
            f"⏰ {a('cron', 'cron-job.org')} · 🤝 {a('google', 'Google script')}"]
    return "\n".join(out)


RENEW_BUTTONS = {"whatsapp": ("✅ WhatsApp", "rn:wa"), "wispbyte": ("✅ Wispbyte", "rn:wb"),
                 "github_token": ("✅ GitHub token", "rn:gh")}
RENEW_KEYS = {"rn:wa": "whatsapp", "rn:wb": "wispbyte", "rn:gh": "github_token"}


def renewals_markup(data, today):
    row = [{"text": RENEW_BUTTONS[k][0], "callback_data": RENEW_BUTTONS[k][1]}
           for k, _, left in renewal_items(data, today) if k in ("whatsapp", "wispbyte") or _due_mark(k, left)]
    return {"inline_keyboard": [row[i:i + 2] for i in range(0, len(row), 2)]}


def renewal_reminders(data, now):
    """At 09:00: one notification for due items (deleted when you press ✅). Returns True when data changed."""
    local = vienna(now)
    if local.hour != 9:
        return False
    changed = False
    sent = data.setdefault("sent", [])
    for key, due, left in renewal_items(data, local.date()):
        days = REMIND_DAYS if key == "github_token" else (2, 0)
        if left not in days:
            continue
        tag = f"{key}:{due.isoformat()}:{left}"
        if tag in sent:
            continue
        what = {"whatsapp": "open WhatsApp on the spare phone (otherwise the bridge is logged out)",
                "wispbyte": "log in to Wispbyte (otherwise the WhatsApp bridge stops)",
                "github_token": "renew the GitHub token for cron-job.org (otherwise the checks stop)"}[key]
        when = "today" if left == 0 else ("tomorrow" if left == 1 else f"within {left} days")
        mid = W.telegram_send(f"🔔 Reminder: {what} — {when}.\nAfterwards press ✅ in the pinned 'renewals' message. "
                              "This reminder then disappears.")
        sent.append(tag)
        if mid:
            data.setdefault("reminders", {}).setdefault(key, []).append(mid)
        changed = True
    data["sent"] = sent[-40:]
    return changed


def renew_done(data, key, today, new_date=None):
    """A ✅ button (or the new token date): restart the countdown and remove its reminders."""
    if key == "github_token":
        data["github_token"] = new_date.isoformat()
    else:
        data[key] = today.isoformat()
    for mid in data.get("reminders", {}).pop(key, []):
        W.telegram_resolve(mid, "✅ Done.")


def parse_expiry(text, today):
    m = re.search(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{4})\b", text) or re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", text)
    if not m:
        return None
    try:
        a, b, c = (int(x) for x in m.groups())
        d = dt.date(a, b, c) if a > 31 else dt.date(c, b, a)
    except ValueError:
        return None
    return d if d > today else None


def handle_renewals(data, now):
    """Button presses and the typed date. Returns True when data changed."""
    today = vienna(now).date()
    changed = False
    for key in RENEW:
        if key == "github_token":
            data["await_date"] = now.isoformat(timespec="seconds")
            say("🔑 Send me the new expiry date of the GitHub token, for example 12.03.2027 "
                "(it is shown on the token page on GitHub).", slot="renew")
        else:
            renew_done(data, key, today)
            nxt = dt.date.fromisoformat(data[key]) + dt.timedelta(days=CYCLE_DAYS)
            say(f"✅ Noted. Next time by {nxt:%a %d.%m.}", slot="renew")
        changed = True
    RENEW.clear()
    waiting = data.get("await_date")
    if waiting and TEXTS:
        try:
            fresh = (now - dt.datetime.fromisoformat(waiting)).total_seconds() < 30 * 60
        except ValueError:
            fresh = False
        if fresh:
            day = next((d for d in (parse_expiry(t, today) for t in TEXTS) if d), None)
            if day:
                renew_done(data, "github_token", today, day)
                data.pop("await_date", None)
                say(f"✅ Saved: the GitHub token now expires {day:%a %d.%m.%Y}. "
                    "Remember to put the new token into cron-job.org.", slot="renew")
            else:
                say("Please send the date like this: 12.03.2027", slot="renew")
            changed = True
        else:
            data.pop("await_date", None)
            changed = True
    TEXTS.clear()
    return changed


# ---- 📌 3 · problems ------------------------------------------------------------------------------
QUIET_PROBLEMS = ("tests_failed", "versions")     # shown in the pinned problems message only, never as a notification


def tests_result():
    """The newest finished run of the Tests on GitHub: {'ok': bool, 'url': …} or None (unknown)."""
    try:
        runs = gh(f"actions/workflows/tests.yml/runs?per_page=1&status=completed&branch={REF}").get("workflow_runs", [])
    except Exception:  # noqa: BLE001
        return None
    if not runs:
        return None
    return {"ok": runs[0].get("conclusion") in ("success", "skipped", "cancelled"), "url": runs[0].get("html_url", "")}


def version_problems(wa):
    """Files that do not match the newest update (versions.txt): [(place, file name)]."""
    out = []
    for path, stamp in W.versions().items():
        name = path.rsplit("/", 1)[-1]
        if W.file_stamp(path) != stamp:
            out.append(("GitHub", name))
        elif path.startswith("backup/whatsapp_server/") and wa.get("answered"):
            if (wa.get("files") or {}).get(name) != stamp:
                out.append(("Wispbyte", name))
        elif path == "backup/padelzone/padelzone_check.py" and wa.get("answered") and wa.get("iphone"):
            if wa.get("iphone_v") != stamp:                  # the iPhone says which file it runs at every check
                out.append(("iPhone", name))
    return out

def find_problems(info, pstate):
    """{key: (label, what happened, what to do)} for everything that is broken right now."""
    now = info["now"]
    out = {}
    for w in info["watchers"]:
        h = W.health_read(w["health"]) if w["health"] and not w["muted"] else None
        if h and h["fails"] >= 2:
            problem, action = W.explain(h["detail"] or "no data found")
            out[w["health"]] = (w["label"], problem, action)
        elif w["stale"]:
            out["late_" + (w["health"] or w["workflow"])] = (
                w["label"], f"did not run for a while (last run {time_ago(w['t'], now)})" if w["t"] else "has not run yet",
                "Check that its job is active on cron-job.org; if the GitHub token expired, renew it.")
    community_muted = W.muted("community")
    for key in ("padelblast", "zii"):            # read inside the Sun Set workflow, so they have no row of their own
        h = W.health_read(key) if not community_muted else None
        if h and h["fails"] >= 2:
            problem, action = W.explain(h["detail"] or "no data found")
            out[key] = (W.HEALTH_NAMES[key], problem, action)
    tests = info.get("tests")
    if tests and not tests["ok"]:
        out["tests_failed"] = ("🧪 Tests", "the tests failed after the last upload" + (f" ({tests['url']})" if tests.get("url") else ""),
                               "Usually a file is missing or old: open the link and send the result to Claude.")
    bad = version_problems(info.get("wa") or {})
    if bad:
        where = {}
        for place, name in bad:
            where.setdefault(place, []).append(name)
        out["versions"] = ("🧩 Update", "files from different updates: " + " · ".join(f"{k}: {', '.join(v)}" for k, v in where.items()),
                           "Upload these files from the newest package again (Wispbyte: then Restart; "
                           "iPhone: replace padelzone_check.py in a-Shell).")
    for key, a in W._alerts_read().items():
        out["alert_" + key] = ("🤖 Telegram bot", a.get("problem", "unexpected error"), "Press the button again; if it repeats, send the log to Claude.")
    wa = info["wa"]
    flag = info.get("flag")
    t = wa.get("iphone")
    quiet = is_quiet(now) or (flag and flag.get("pause") and flag["pause"] > now)
    if flag and t and not quiet and (now - t).total_seconds() > 2 * 3600 \
            and (now - flag["since"]).total_seconds() > 2 * 3600:
        out["iphone_late"] = ("📲 Padelzone (iPhone)", f"no check from the iPhone for {time_ago(t, now).replace(' ago', '')}",
                              "Open the iPhone: Low Power Mode or a switched-off automation stops the Shortcut. "
                              "Run 'Padelzone urgent run' once by hand.")
    tgh = wa.get("telegram") or {}
    if tgh.get("errorAt") and (not tgh.get("okAt") or tgh["errorAt"] > tgh["okAt"]):
        err = str(tgh.get("error", ""))
        token = "unauthorized" in err.lower()
        out["wa_telegram"] = ("📱 WhatsApp bridge",
                              f"Telegram refuses its messages ({err[:60]})" + (f" · {wa.get('pending')} posts waiting" if wa.get("pending") else ""),
                              "The bot token on Wispbyte is old: put the current token into secrets.json and .env there, then Restart."
                              if token else "Usually temporary. If it stays, send the Wispbyte console to Claude.")
    if wa["state"] == "unreachable":
        since = pstate.get("wa_down_since") or now.isoformat(timespec="seconds")
        pstate["wa_down_since"] = since
        if (now - dt.datetime.fromisoformat(since)).total_seconds() > 30 * 60:
            out["wa_down"] = ("📱 WhatsApp bridge", "the Wispbyte server does not answer",
                              "Open the Wispbyte console and press Start if the server is off.")
    else:
        pstate.pop("wa_down_since", None)
    if wa["state"] == "wrong_cert":
        out["wa_cert"] = ("📱 WhatsApp bridge", "the encrypted connection to the Wispbyte server was refused: its "
                          "certificate is not the one GitHub knows (or the secret WISPBYTE_FINGERPRINT is missing)",
                          "Open the Wispbyte console, copy the line 'Fingerprint for the GitHub secret "
                          "WISPBYTE_FINGERPRINT' and put it into that GitHub secret.")
    if wa["state"] == "logged_out":
        out["wa_logout"] = ("📱 WhatsApp bridge", "WhatsApp logged the bridge out",
                            "Open the Wispbyte console and scan the QR code with the spare phone.")
    cron_t = info.get("cron_t")
    if cron_t and (now - cron_t).total_seconds() > CRON_LATE_MIN * 60:
        out["cron_stopped"] = ("⏰ cron-job.org", f"has not started the checks since {stamp(cron_t)} "
                               "(the bot now runs only every 15 minutes, Sun Set every 30)",
                               "Open cron-job.org: are both jobs switched on? If they show error 401 or 403, the GitHub "
                               "token has expired: make a new one and put it into both jobs (see the renewals message).")
    m = info["meetup"]
    if m["configured"] and not m["muted"] and m["ok"] and m["t"] and (now - m["t"]).total_seconds() > 30 * 60:
        out["meetup_late"] = ("🤝 Meetup", f"the Google script did not run for a while (last run {time_ago(m['t'], now)})",
                              "Open script.google.com → your project → Executions and look for errors.")
    return out


def problems_text(problems, pstate, now):
    lines = ["📌 <b>PADEL WATCH · problems</b>", ""]
    if not problems:
        return "\n".join(lines + ["✅ No problems. Everything works."])
    lines[0] += f"   {len(problems)} open"
    opened = pstate.get("open", {})
    for key, (label, problem, action) in problems.items():
        since = opened.get(key, {}).get("since")
        when = f" · since {vienna(dt.datetime.fromisoformat(since)):%H:%M}" if since else ""
        lines += [f"⚠️ {label}{when}", f"   {html.escape(problem[0].upper() + problem[1:])}.",
                  f"   What to do: {html.escape(action)}", ""]
    return "\n".join(lines).rstrip()


def problem_notes(problems, pstate, now):
    """One notification per new problem (held from 23:00 to 07:00), deleted when it is solved.
    Returns True when pstate changed."""
    opened = pstate.setdefault("open", {})
    changed = False
    for key in [k for k in opened if k not in problems]:           # solved
        note = opened.pop(key).get("note")
        if note:
            W.telegram_resolve(note, "✅ Solved.")
        changed = True
    for key, (label, problem, action) in problems.items():
        entry = opened.get(key)
        if entry is None:
            entry = opened[key] = {"since": now.isoformat(timespec="seconds"), "note": None,
                                   "pending": not key.startswith("alert_") and key not in QUIET_PROBLEMS}
            changed = True
        if (entry.get("pending") and not is_quiet(now)
                and not (W.vacation_until() and "problems" not in W.vacation_keep())):   # held during a vacation
            entry["note"] = W.telegram_send(
                f"⚠️ {label}: {problem}.\nWhat to do: {action}\n\nDetails in the pinned 'problems' message. "
                "This message disappears when it is solved.")
            entry["pending"] = False
            changed = True
    return changed


# ---- showing and pinning --------------------------------------------------------------------------
def pinned_ids():
    return _json_read(PINNED_FILE)


def pinned_show(ids, kind, text, markup=None, create=False):
    """Edits the pinned message of this kind; creates and pins it when it is missing.
    Returns True when a new message was created (its id must be saved)."""
    params = dict(chat_id=CHAT, text=text, parse_mode="HTML", disable_web_page_preview="true",
                  reply_markup=json.dumps(markup or {"inline_keyboard": []}))
    if (W.topic("status") or None) != ids.get("topic"):     # topics were switched on: new pinned messages there
        old = ids.get(kind)
        if old:
            try:
                tg("unpinChatMessage", chat_id=CHAT, message_id=old)
            except Exception:  # noqa: BLE001
                pass
        create = True
    if create and ids.get(kind):        # made again (/start): the old one is unpinned and removed
        for method in ("unpinChatMessage", "deleteMessage"):
            try:
                tg(method, chat_id=CHAT, message_id=ids[kind])
            except Exception:  # noqa: BLE001
                pass
    mid = None if create else ids.get(kind)
    if mid:
        try:
            tg("editMessageText", message_id=mid, **params)
            return False
        except urllib.error.HTTPError as exc:
            low = (exc.read().decode("utf-8", "ignore") if hasattr(exc, "read") else "").lower()
            if "not modified" in low:
                return False
            print(f"The pinned {kind} message could not be edited: {low[:160]}")
            if not ("not found" in low or "can't be edited" in low or "invalid" in low):
                return False                                       # temporary error: next time
            for method in ("unpinChatMessage", "deleteMessage"):   # never two copies: the old one goes first
                try:
                    tg(method, chat_id=CHAT, message_id=mid)
                except Exception:  # noqa: BLE001
                    pass
    res = tg("sendMessage", message_thread_id=W.topic("status"), **params)
    ids[kind] = res["result"]["message_id"]
    try:
        tg("pinChatMessage", chat_id=CHAT, message_id=ids[kind], disable_notification="true")
    except Exception as exc:  # noqa: BLE001
        print(f"WARNING: could not pin the {kind} message ({type(exc).__name__}).")
    return True


def update_status(force=False, create=False):
    """Refreshes the three pinned messages (about every 5 minutes, or at once after a button)."""
    now = dt.datetime.now(dt.timezone.utc)
    if not force and not SCHEDULED and vienna(now).minute % STATUS_EVERY_MIN > 1:
        return
    try:
        info = gather(now)
        today = vienna(now).date()
        save = []
        rdata, rchanged = renewals_state(today)
        rchanged = handle_renewals(rdata, now) or rchanged
        rchanged = renewal_reminders(rdata, now) or rchanged
        pstate = _json_read(PROBLEMS_FILE)
        before = json.dumps(pstate, sort_keys=True)
        problems = find_problems(info, pstate)
        problem_notes(problems, pstate, now)
        ids = pinned_ids()
        new_ids = False
        # order: problems, renewals, status — the status is pinned last, so it shows at the top
        # /start makes all three again: after "Clear history" they are gone on your phone, but not for the bot
        new_ids |= pinned_show(ids, "problems", problems_text(problems, pstate, now), create=create)
        new_ids |= pinned_show(ids, "renewals", renewals_text(rdata, today), renewals_markup(rdata, today), create=create)
        new_status = pinned_show(ids, "status", status_text(info), create=create)
        if new_ids and not new_status and ids.get("status"):
            try:                                   # keep the status on top of the pinned bar
                tg("pinChatMessage", chat_id=CHAT, message_id=ids["status"], disable_notification="true")
            except Exception:  # noqa: BLE001
                pass
        new_ids |= new_status
        if new_ids:
            ids["topic"] = W.topic("status") or None
        if new_ids and _json_write(PINNED_FILE, ids):
            save.append(PINNED_FILE)
        if rchanged and _json_write(RENEWALS_FILE, rdata):
            save.append(RENEWALS_FILE)
        if json.dumps(pstate, sort_keys=True) != before and _json_write(PROBLEMS_FILE, pstate):
            save.append(PROBLEMS_FILE)
        if save:
            commit_files("Pinned messages updated", add=save)
    except (TimeoutError, urllib.error.URLError, ConnectionError, OSError) as exc:
        # A slow or unreachable network is temporary: the next refresh tries again, no message to you.
        print(f"WARNING: pinned messages not updated this time, network problem ({type(exc).__name__}).")
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: pinned messages failed ({type(exc).__name__}: {exc}).")
        W.annotate("Telegram bot · pinned messages", exc)


def process(cmds, other):
    started_now = False
    failed = False
    wiz_ops = list(WIZ)
    WIZ.clear()

    for cmd in unique_live(cmds):              # (commands added while running, e.g. by "fill", are done too)
        try:
            if cmd == "check":
                dispatch("report", note=start_progress("check"))
            elif cmd == "urgent":
                wiz_send_first()
            elif cmd.startswith("quick:") and cmd[6:] in PRESETS:
                say_html(quick_start(PRESETS[cmd[6:]]), topic="urgent", slot="urgent_info")
                started_now = True
            elif cmd == "pause_urgent":
                until = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2)
                mute_set(["urgent"], until)
                say(f"🔕 Urgent search paused until {vienna(until):%H:%M}.", topic="urgent", slot="urgent_info")
            elif cmd == "extend":
                flag = read_flag()
                if not flag:
                    say("Urgent mode is not running.", topic="urgent", slot="urgent_info")
                else:
                    write_flag(True, flag["opts"], pause=flag["pause"], message="Urgent mode extended")
                    ends = vienna(dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=URGENT_MAX_HOURS))
                    say(f"⏱ Urgent search extended. It now ends {ends:%a %d.%m. %H:%M}.", topic="urgent", slot="urgent_info")
                    started_now = True
            elif cmd == "events":
                say(events_text(), topic="alerts", slot="community")
            elif cmd == "community":
                keep("community", W.send(CL.CHOOSE_TEXT, "alerts", buttons=CL.CHOOSE_BUTTONS))
            elif cmd == "clist":
                for mid, which in dict.fromkeys(CLIST):
                    community_show(mid, which)
                CLIST.clear()
            elif cmd == "meetup":
                say_html(meetup_text(), topic="alerts", slot="community")
            elif cmd == "mute":
                mute_send_menu()
            elif cmd.startswith("vacation:"):
                arg = cmd.split(":", 1)[1]
                if arg == "0":
                    say_html(vacation_set(0), topic="status", slot="mute_info")
                else:                                  # the menu, or step 2 for that many days (Start is a tap)
                    text, markup = (keep_render(int(arg), "") if arg != "menu" and 1 <= int(arg) <= 60
                                    else mute_render("all"))
                    tg("sendMessage", chat_id=CHAT, text=text, parse_mode="HTML", reply_markup=markup,
                       message_thread_id=W.topic("status"))
            elif cmd == "whatsapp_summary":
                if not wa_configured():
                    say("⚪ WhatsApp bridge is not connected (secrets WISPBYTE_URL / WISPBYTE_KEY missing).", topic="alerts", slot="whatsapp")
                else:
                    wait = W.send("⏳ <b>WHATSAPP SUMMARY</b>\n✅ got it · 📡 asking the WhatsApp server…", "alerts")
                    try:
                        data = wa_get("/summary")
                        if not data:
                            say("No active WhatsApp games found right now.", topic="alerts", slot="whatsapp")
                        else:
                            say_html(wa_summary(data), topic="alerts", slot="whatsapp")
                    except WaCertError:
                        say("❌ The WhatsApp server's certificate does not match the GitHub secret WISPBYTE_FINGERPRINT. "
                            "See the pinned 'problems' message.")
                    except Exception as exc:
                        print(f"WARNING: WhatsApp summary failed ({type(exc).__name__}).")
                        say("❌ Could not reach the WhatsApp server (offline, or the key does not match).", topic="alerts", slot="whatsapp")
                    finally:
                        if wait:
                            W.delete(wait)
            elif cmd == "padel_events":
                dispatch("report", EVENTS_WORKFLOW, note=start_progress("padel_events"))
            elif cmd == "urgent_check":                     # 🔄 Try again on the urgent waiting message
                if urgent_since():
                    dispatch("urgent", note=start_progress("urgent_check"))
                else:
                    say("🛑 The urgent search is off.", topic="urgent", slot="urgent_info")
            elif cmd == "status":
                update_status(force=True, create=True)
                say("📌 Status updated.", topic="status", slot="ephemeral")
            elif cmd == "reset":
                keep("reset", W.send(RESET_TEXT, "status", buttons=[[("🧹 Yes, start fresh", "rs:yes"), ("✖️ Cancel", "rs:no")]]))
            elif cmd == "reset_yes":
                fresh_start()
                cmds.extend(FILL)                       # the clean topics get a first version of everything
            elif cmd == "fill":
                cmds.extend(FILL)
            elif cmd == "fill_community":
                community_show(None, "all")
            elif cmd == "menu":
                show_keys()
                say(HELP, topic="status", slot="help")
                update_status(force=True, create=True)     # /start also brings back the three pinned messages
            elif cmd == "stop":
                if urgent_since():
                    finish_board("🛑 Urgent search stopped.")
                    set_urgent(False)
                    say("🛑 Urgent search stopped.", topic="urgent", slot="urgent_info")
                else:
                    finish_board("🛑 Urgent search stopped.")     # a board left over from a check that was still running
                    say("🛑 The urgent search is off.", topic="urgent", slot="urgent_info")
        except Exception as exc:
            print(f"ERROR: could not handle '{cmd}' ({type(exc).__name__}).")
            W.annotate(f"Telegram bot · {cmd}", exc)
            failed = True
            try:
                say(f"⚠️ That did not work this time ({type(exc).__name__}). Please press the button again.", slot="error")
            except Exception:  # noqa: BLE001
                pass
    awaiting = bool(_json_read(RENEWALS_FILE).get("await_date"))
    if other and not cmds and not wiz_ops and not awaiting:
        say(HELP, topic="status", slot="help")
    if wiz_ops:
        try:
            if wiz_run(wiz_ops):
                started_now = True
        except Exception as exc:
            print(f"ERROR: urgent menu failed ({type(exc).__name__}).")
            failed = True

    flag = read_flag()
    since = flag["since"] if flag else None
    if since and not started_now:
        try:
            age_h = (dt.datetime.now(dt.timezone.utc) - since).total_seconds() / 3600
            if age_h >= URGENT_MAX_HOURS:
                finish_board(f"🛑 The urgent search ended by itself after {URGENT_MAX_HOURS} hours.")
                set_urgent(False)
                say("🛑 The urgent search ended by itself.", topic="urgent", slot="urgent_info")
            else:
                run = last_run()
                busy = run and run.get("status") in ("queued", "in_progress", "waiting", "pending")
                created = run and dt.datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
                failed_last = bool(run) and run.get("conclusion") == "failure"
                due = (not run) or (
                    (dt.datetime.now(dt.timezone.utc) - created).total_seconds()
                    >= (URGENT_BACKOFF_SEC if failed_last else URGENT_EVERY_SEC)
                )
                hour = dt.datetime.now(ZoneInfo("Europe/Vienna")).hour
                quiet = hour >= QUIET_FROM or hour < QUIET_TO
                paused = flag["pause"] and flag["pause"] > dt.datetime.now(dt.timezone.utc)
                if flag["pause"] and not paused:
                    write_flag(True, flag["opts"], since=flag["since"], message="Urgent alerts resumed")
                    say("▶️ Pause is over. The urgent search continues.", topic="urgent", slot="urgent_info")
                if not paused and not quiet and due and not busy:
                    dispatch("urgent")
        except Exception as exc:
            print(f"ERROR: urgent check could not be started ({type(exc).__name__}).")
            failed = True
    update_status(force=bool(cmds) or bool(wiz_ops) or bool(RENEW) or bool(TEXTS))
    remove_taps()
    while EPHEMERAL:
        W.delete(EPHEMERAL.pop())
    # the help text goes after 10 minutes (the buttons stay: they belong to the one-line message of show_keys),
    # "✅ Noted …" and error notes after 15 minutes
    try:
        check_progress()
    except Exception as exc:  # noqa: BLE001
        print(f"WARNING: could not check the waiting messages ({type(exc).__name__}).")
    if W.expire_last({"help": HELP_MINUTES, "renew": 15, "error": 15, "urgent_info": 15, "mute_info": 15,
                      "whatsapp": W.ALERT_HOURS * 60}):          # the WhatsApp summary goes after about 2 days
        LAST_DIRTY.append(1)
    if LAST_DIRTY:
        LAST_DIRTY.clear()
        try:
            commit_files("Newest answers", add=[str(W.LAST_FILE)] + [f for f in (STRAY_FILE, PROGRESS_FILE) if os.path.exists(f)])
        except Exception as exc:  # noqa: BLE001
            print(f"WARNING: could not save the newest answers ({type(exc).__name__}).")
    return failed

def main():
    if not TOKEN or not CHAT:
        sys.exit(3)
    deadline = time.time() + LISTEN_SECONDS
    failed, first = False, True
    ensure_topics()
    while True:
        wait = 0 if first else int(min(20, max(1, deadline - time.time())))
        t0 = time.time()
        try:
            cmds, other = read_commands(wait)
        except (urllib.error.URLError, OSError) as exc:
            if isinstance(exc, urllib.error.HTTPError) and exc.code < 500 and exc.code not in (429, 409):
                W.annotate("Telegram bot", "telegram refused the bot token" if exc.code in (401, 404) else exc)
                sys.exit(1)
            if first and LISTEN_SECONDS <= 0:
                return
            first = False
            if time.time() >= deadline:
                break
            time.sleep(2)
            continue
        if first or cmds or other or WIZ:
            failed = process(cmds, other) or failed
        first = False
        if time.time() >= deadline - 1:
            break
        if not cmds and time.time() - t0 < 1:
            time.sleep(1)
    if failed:
        sys.exit(1)

def save_alerts(message):
    path = str(W.ALERTS_FILE)
    commit_files(message, add=[path] if os.path.exists(path) else [], remove=[] if os.path.exists(path) else [path])


def run():
    """Runs the bot. A crash is reported ONCE in Telegram in plain words; that message is deleted again
    by the next run that works."""
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        W.annotate("Telegram bot", exc)
        try:
            if W.alert("bot", "Telegram bot", exc):
                save_alerts("Problem reported")
        except Exception as exc2:  # noqa: BLE001
            print(f"WARNING: could not report the problem ({type(exc2).__name__}).")
        raise
    try:
        if W.alert_clear("bot", "Telegram bot"):
            save_alerts("Problem solved")
    except Exception as exc:  # noqa: BLE001
        print(f"WARNING: could not remove the old problem message ({type(exc).__name__}).")


if __name__ == "__main__":
    run()
