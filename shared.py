"""Shared helpers for all watchers: settings file, mute list, page-health tracking.

 * config.toml   all settings you may want to change (locations, weekdays, times, filters ...)
                A missing or broken file never stops anything: the built-in defaults are used.
 * mute.txt      "<watcher> <until, UTC>" lines written by the Telegram menu "Mute"
 * health_*.txt  one file per watcher: how many runs in a row could not read the website
"""
import datetime as dt
import html
import re
import json
import os
import pathlib
import subprocess
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request

CONFIG_FILE = pathlib.Path(os.environ.get("PADEL_CONFIG", "config.toml"))
MUTE_FILE = pathlib.Path("state/mute.txt")
MUTE_NAMES = ("sunset", "community", "events", "meetup")           # watchers that can be muted ("urgent" has its own pause)
HEALTH_NAMES = {"sunset": "📅 Sun Set events", "courts": "🎾 Court checks", "events": "🏆 Padel-Austria tournaments",
                "padelblast": "🏟 PadelBlast tournaments", "zii": "🏟 Zii Padel events"}

_cache = {}


# ---- settings ---------------------------------------------------------------------------------
def config():
    """The parsed config.toml ({} when it is missing or has a typing mistake)."""
    if "cfg" not in _cache:
        try:
            _cache["cfg"] = tomllib.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            _cache["cfg"] = {}
        except (OSError, ValueError) as exc:   # tomllib.TOMLDecodeError is a ValueError
            print(f"WARNING: {CONFIG_FILE} could not be read ({exc}). Built-in defaults are used.")
            _cache["cfg"] = {}
    return _cache["cfg"]


def reload_config():
    _cache.pop("cfg", None)


def get(section, key, default):
    """config.toml value, or the default when it is missing or has the wrong kind (number / text / list)."""
    value = config().get(section, {}).get(key)
    if value is None:
        return default
    if isinstance(default, bool):
        return value if isinstance(value, bool) else default
    if isinstance(value, bool):
        return default
    if isinstance(default, (int, float)) and not isinstance(default, bool):
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else default
    if isinstance(default, str):
        return value if isinstance(value, str) else default
    if isinstance(default, list):
        return value if isinstance(value, list) and value else default
    if isinstance(default, dict):
        return value if isinstance(value, dict) else default
    return value


def table(section, key, fields, default):
    """A list of tables like [[courts.locations]]: returns a list of dicts that contain all `fields` as text."""
    rows = config().get(section, {}).get(key)
    if not isinstance(rows, list) or not rows:
        return default
    out = []
    for row in rows:
        if not isinstance(row, dict) or not all(isinstance(row.get(f), str) and row.get(f) for f in fields):
            print(f"WARNING: config.toml [{section}.{key}] has an incomplete entry, defaults are used.")
            return default
        out.append(row)
    return out


WEEKDAY_SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def weekday_set(names, default):
    """['Mon','Tue'] -> {0, 1}. Anything unknown -> default."""
    try:
        out = {WEEKDAY_SHORT.index(str(n).strip()[:3].title()) for n in names}
    except ValueError:
        return default
    return out or default


def minutes(text, default):
    """'18:00' -> 1080"""
    try:
        h, m = str(text).split(":")
        return int(h) * 60 + int(m)
    except ValueError:
        return default


# ---- bot memory: all files the bot writes live in state/ ---------------------------------------
STATE_DIR = pathlib.Path("state")


def state_file(name):
    return STATE_DIR / name


def night_pause(now=None):
    """True from 00:00 to 07:00 Vienna time ([sunset] night): Sun Set, PadelBlast, Zii and Padel-Austria are not read then."""
    span = get("sunset", "night", [0, 7])
    try:
        start, end = int(span[0]), int(span[1])
    except (TypeError, ValueError, IndexError):
        return False
    h = (now or dt.datetime.now(dt.timezone.utc)).astimezone(VIENNA).hour
    return start <= h < end if start <= end else (h >= start or h < end)


def prepare_state():
    """Creates state/ if it is missing. Called at the start of every program."""
    STATE_DIR.mkdir(exist_ok=True)


def _git(*args, check=True):
    return subprocess.run(["git", *args], check=check, capture_output=True, text=True)


def save_files(message, add=(), remove=()):
    """Saves files to GitHub (used by the Telegram bot and by every workflow). If another run changed the same file at the same moment (for example the urgent
    check saved urgent_state.txt while you pressed Stop), our change is put on top of the newest version."""
    # GitHub's own bot identity (the old name "watcher" belonged to a stranger's GitHub account)
    _git("config", "user.name", "github-actions[bot]")
    _git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    wanted = {}
    for f in add:                                   # remember what we want to save
        try:
            wanted[f] = open(f, "rb").read()
        except OSError:
            pass

    def stage():
        for f, data in wanted.items():
            with open(f, "wb") as fh:
                fh.write(data)
            _git("add", f)
        for f in remove:
            _git("rm", "-f", "--ignore-unmatch", "-q", f, check=False)
            try:
                os.remove(f)
            except OSError:
                pass
        if _git("diff", "--cached", "--quiet", check=False).returncode == 0:
            return False                            # nothing to save
        _git("commit", "-q", "-m", message)
        return True

    if not stage():
        return
    for attempt in range(4):
        if _git("push", "-q", check=False).returncode == 0:
            return
        # Someone else saved first: take the newest version and put our change on top of it.
        _git("rebase", "--abort", check=False)
        branch = _git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip() or "main"
        if _git("fetch", "-q", "origin", branch, check=False).returncode != 0:
            time.sleep(3 + attempt * 3)
            continue
        _git("reset", "-q", "--hard", f"origin/{branch}")
        if not stage():
            return                                  # the newest version already has our change
        time.sleep(1 + attempt)
    raise RuntimeError("push failed")

def traffic_log(page, name):
    """Notes every file a page downloads. Returns write(): saves state/debug_traffic_<name>.txt
    (biggest first, no query values, so no keys land in the repo). Only a log: it never stops a check."""
    rows = []

    def done(req, status="ok"):
        try:
            size = max(0, req.sizes().get("responseBodySize", 0)) if status == "ok" else 0   # 0 = from the cache
        except Exception:  # noqa: BLE001
            size = 0
        rows.append((req.resource_type, status, size, req.url))
    try:
        page.on("requestfinished", done)
        page.on("requestfailed", lambda req: done(req, "skipped"))
    except Exception:  # noqa: BLE001
        pass

    def write():
        try:
            out, total = [], 0
            for kind, status, size, url in sorted(rows, key=lambda r: -(r[2] or 0)):
                u = urllib.parse.urlsplit(url)
                q = ("?" + "&".join(sorted({k for k, _ in urllib.parse.parse_qsl(u.query, keep_blank_values=True)}))
                     if u.query else "")
                total += size or 0
                out.append(f"{kind:<10} {status:<7} {(size or 0) / 1024:8.1f} KB  {u.netloc}{u.path}{q}")
            head = (f"# {name} · {now_utc():%Y-%m-%d %H:%M} UTC · {len(rows)} files · "
                    f"{total / 1024:.0f} KB downloaded")
            STATE_DIR.mkdir(exist_ok=True)
            (STATE_DIR / f"debug_traffic_{name}.txt").write_text(head + "\n" + "\n".join(out) + "\n", encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    return write


SKIP_URLS = ["*.woff", "*.woff2", "*.ttf", "*.otf", "*.woff?*", "*.woff2?*", "*.ttf?*",
             "*googletagmanager.com*", "*google-analytics.com*", "*cloudflareinsights.com*"]


def skip_extras(page):
    """Fonts and trackers are not loaded (some sites send them again for every page). Done through Chrome itself,
    so the browser cache keeps working (page.route() would switch it off). Never stops a check."""
    try:
        cdp = page.context.new_cdp_session(page)
        cdp.send("Network.enable")
        cdp.send("Network.setBlockedURLs", {"urls": SKIP_URLS})
    except Exception as exc:  # noqa: BLE001
        print(f"NOTE: fonts are loaded this time ({type(exc).__name__}).")


def launch_browser(p):
    """Starts Chrome. On GitHub, Google Chrome is already installed, so no browser download is needed.
    Falls back to Playwright's own Chromium (for example on a computer without Chrome).
    Images are never loaded (only the text is needed). This needs no page.route(), which would switch off the
    browser cache: with the cache, a site's code is downloaded once per run instead of once per page."""
    args = ["--blink-settings=imagesEnabled=false"]
    try:
        return p.chromium.launch(channel="chrome", args=args)
    except Exception:  # noqa: BLE001
        return p.chromium.launch(args=args)


# ---- Telegram: topics (tabs in the bot chat) --------------------------------------------------
# The bot creates five topics and writes their numbers into state/topics.json. Every program posts into
# its topic; when a topic does not work (Telegram refuses it), the message goes to the normal chat instead.
TOPICS_FILE = pathlib.Path("state/topics.json")
TOPIC_NAMES = {"alerts": "Live alerts", "week": "Plan my week", "urgent": "Urgent",
               "tournaments": "Tournaments", "status": "Status & problems"}


VERSIONS_FILE = pathlib.Path("versions.txt")    # "<stamp> <path>" per code file, written with every update


try:
    from zoneinfo import ZoneInfo as _ZI
    VIENNA = _ZI("Europe/Vienna")
except Exception:  # noqa: BLE001
    VIENNA = dt.timezone(dt.timedelta(hours=1))


def bar(done, total, slots=8):
    """🟩🟩🟩⬜⬜⬜⬜⬜"""
    k = 0 if not total else max(0, min(slots, round(done / total * slots)))
    return "🟩" * k + "⬜" * (slots - k)


def progress_text(title, tapped, started=False, done=None, total=None, unit="", detail="", typical=""):
    """⏳ PLAN NEXT WEEK · tapped 14:40 / ✅ got it · 🚀 starting the check… / 🔎 clubs 3 of 8 🟩🟩🟩⬜⬜⬜⬜⬜"""
    lines = [f"⏳ <b>{title}</b>" + (f" · tapped {tapped}" if tapped else ""),
             "✅ got it · " + ("✅ check started" if started else "🚀 starting the check…")]
    if done is not None and total:
        lines.append(f"🔎 {unit} <b>{done} of {total}</b>  {bar(done, total)}")
    if detail:
        lines.append(f"<i>{detail}</i>")
    elif typical and not started:
        lines.append(f"<i>{typical}</i>")
    return "\n".join(lines)


class Progress:
    """The waiting message the bot sent for a button tap (NOTE_ID = 'message id|tap time'): edited while a check
    runs, deleted when the answer is there, '❌ did not work' with 🔄 Try again when the check failed."""

    def __init__(self, title, retry, typical=""):
        raw = os.environ.get("NOTE_ID", "").strip()
        mid, _, tapped = raw.partition("|")
        self.mid = int(mid) if mid.isdigit() else None
        self.title, self.retry, self.tapped, self.typical = title, retry, tapped, typical
        self.last = 0.0

    def step(self, done, total, unit, detail="", force=False):
        if not self.mid:
            return
        import time as _t
        if not force and _t.time() - self.last < 8:      # at most every 8 seconds
            return
        self.last = _t.time()
        edit(self.mid, progress_text(self.title, self.tapped, True, done, total, unit, detail))

    def finish(self):
        if self.mid:
            delete(self.mid)

    def fail(self, why=""):
        if self.mid:
            edit(self.mid, f"❌ <b>{self.title} · did not work</b>\n"
                           f"the check stopped with an error at {dt.datetime.now(VIENNA):%H:%M}"
                           + (f" ({html_escape(why[:60])})" if why else "") +
                 "\n<i>It is in the problems message; tap 🔄 to try again.</i>",
                 buttons=[[("🔄 Try again", f"pg:{self.retry}")]])


def html_escape(text):
    import html as _h
    return _h.escape(str(text))


def euro(text):
    """'30€', '€ 23,00', '20 €', '€10.50' -> '30 €', '23 €', '20 €', '10.50 €'; 0 -> 'free'; nothing found -> ''."""
    m = re.search(r"(?:€\s*(\d+(?:[.,]\d{1,2})?)|(\d+(?:[.,]\d{1,2})?)\s*(?:€|EUR\b))", str(text or ""), re.I)
    if not m:
        return "free" if re.search(r"(?i)\b(free|gratis|kostenlos)\b", str(text or "")) else ""
    n = (m.group(1) or m.group(2)).replace(",", ".")
    value = float(n)
    if value == 0:
        return "free"
    return (f"{value:.0f}" if value == int(value) else f"{value:.2f}") + " €"


def file_stamp(path):
    """8 characters that change when the file changes (line endings ignored), or None when it is missing."""
    import hashlib
    try:
        data = pathlib.Path(path).read_bytes().replace(b"\r", b"")
    except OSError:
        return None
    return hashlib.sha256(data).hexdigest()[:8]


def versions():
    """{path: stamp} from versions.txt (empty when there is none)."""
    out = {}
    try:
        for line in VERSIONS_FILE.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) == 2 and not line.startswith("#"):
                out[parts[1]] = parts[0]
    except OSError:
        pass
    return out


def topics():
    try:
        data = json.loads(TOPICS_FILE.read_text(encoding="utf-8"))
        return {k: int(v) for k, v in data.items() if k in TOPIC_NAMES and str(v).isdigit()}
    except (OSError, ValueError, AttributeError):
        return {}


def topic(name):
    return topics().get(name) if name else None


def _tg_raw(method, **params):
    """Calls the Telegram Bot API. Returns (result, error text); never raises, never prints the token."""
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return None, "telegram not configured"
    params = {k: v for k, v in params.items() if v is not None}
    for attempt in range(3):
        data = urllib.parse.urlencode({"chat_id": chat, **params}).encode()
        try:
            with urllib.request.urlopen(urllib.request.Request(
                    f"https://api.telegram.org/bot{token}/{method}", data=data), timeout=20) as r:
                return json.loads(r.read().decode("utf-8")).get("result"), ""
        except urllib.error.HTTPError as exc:
            try:
                body = json.loads(exc.read().decode("utf-8", "ignore")).get("description", "")
            except Exception:  # noqa: BLE001
                body = ""
            if "message_thread_id" in params and ("thread" in body.lower() or "topic" in body.lower()):
                print(f"WARNING: the Telegram topic did not take the message ({body[:60]}); sent to the normal chat.")
                params.pop("message_thread_id")              # topic broken: the normal chat instead
                continue
            if exc.code == 429 and attempt < 2:
                time.sleep(3)
                continue
            print(f"WARNING: Telegram {method} refused ({exc.code} {body[:80]}).")
            return None, body or str(exc.code)
        except Exception as exc:  # noqa: BLE001
            print(f"WARNING: Telegram {method} failed ({type(exc).__name__}), attempt {attempt + 1}.")
            time.sleep(2)
    return None, "network"


def _tg(method, **params):
    """Returns the result, or None when it failed (never raises)."""
    return _tg_raw(method, **params)[0]


def markup(buttons):
    """[[("Label", "https://…" or "callback")], …] -> Telegram inline keyboard (JSON)."""
    rows = [[{"text": t, ("url" if str(v).startswith("http") else "callback_data"): v} for t, v in row]
            for row in (buttons or []) if row]
    return json.dumps({"inline_keyboard": rows})


def send(text, topic_name=None, buttons=None, silent=False, html=True):
    """Sends a message into a topic. Returns its message id, or None."""
    res = _tg("sendMessage", text=text, parse_mode="HTML" if html else None,
              disable_web_page_preview="true", message_thread_id=topic(topic_name),
              disable_notification="true" if silent else None,
              reply_markup=markup(buttons) if buttons else None)
    return res.get("message_id") if isinstance(res, dict) else None


def edit(message_id, text, buttons=None, html=True):
    """Changes a message in place. True when done (or nothing changed), False when the message is gone."""
    res, err = _tg_raw("editMessageText", message_id=message_id, text=text, parse_mode="HTML" if html else None,
                       disable_web_page_preview="true", reply_markup=markup(buttons) if buttons is not None else None)
    return res is not None or "not modified" in err.lower()


def delete(message_id):
    return bool(message_id) and bool(_tg("deleteMessage", message_id=message_id))


def retire(message_id, sent_iso, short_text):
    """A message that is not needed any more: deleted (Telegram allows that for 48 hours), else shortened."""
    try:
        age = (now_utc() - dt.datetime.fromisoformat(sent_iso)).total_seconds() / 3600
    except (TypeError, ValueError):
        age = 0
    if age < 47 and delete(message_id):
        return True
    return edit(message_id, short_text, buttons=[])


ALERT_HOURS = 45    # alerts are deleted after this long: before Telegram's 48-hour limit, so they really go


def too_old(sent_iso, hours=ALERT_HOURS):
    try:
        return (now_utc() - dt.datetime.fromisoformat(sent_iso)).total_seconds() >= hours * 3600
    except (TypeError, ValueError):
        return False


def drop_old_alerts(path, hours=ALERT_HOURS):
    """Alerts in a sent-list file ([{"mid" or "mids", "sent", "label"}]) shown for about 2 days: deleted.
    The lists (🏆 tournaments, 🎾 community events) keep showing what is still open. True when the file changed."""
    path = pathlib.Path(path)
    try:
        sent = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(sent, list):
        return False
    keep = []
    for m in sent:
        if isinstance(m, dict) and too_old(m.get("sent"), hours):
            for mid in ([m["mid"]] if m.get("mid") else []) + list(m.get("mids") or []):
                retire(mid, m.get("sent"), f"<s>{html.escape(str(m.get('label', 'alert')))}</s> · 2 days old")
        else:
            keep.append(m)
    if len(keep) == len(sent):
        return False
    path.write_text(json.dumps(keep, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{len(sent) - len(keep)} alert(s) older than {hours} hours removed from Telegram.")
    return True


LAST_FILE = state_file("last_answers.json")   # {kind: {"mids": [...], "sent": iso}}: only the newest answer stays


def keep_last(kind, mids, file=None):
    """A new answer of this kind (WhatsApp summary, tournament list, help…): the previous one is removed,
    so the chat keeps only the newest. Returns True when the file changed (save it)."""
    path = pathlib.Path(file) if file else LAST_FILE   # each workflow its own file: saving one never overwrites another
    mids = [m for m in (mids if isinstance(mids, (list, tuple)) else [mids]) if m]
    if not mids:
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    old = data.get(kind) or {}
    for m in old.get("mids", []):
        if m not in mids:
            retire(m, old.get("sent"), "<i>· replaced by a newer message ·</i>")
    data[kind] = {"mids": mids, "sent": now_utc().isoformat(timespec="seconds")}
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    return True


def expire_last(minutes):
    """{kind: minutes}: answers of that kind older than that are deleted (e.g. the help text after 10 minutes).
    Returns True when the file changed (save it)."""
    try:
        data = json.loads(LAST_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    changed = False
    for kind, mins in minutes.items():
        old = data.get(kind) or {}
        try:
            age = (now_utc() - dt.datetime.fromisoformat(old.get("sent", ""))).total_seconds() / 60
        except ValueError:
            continue
        if age >= mins:
            for m in old.get("mids", []):
                retire(m, old.get("sent"), "<i>· old message ·</i>")
            data.pop(kind)
            changed = True
    if changed:
        LAST_FILE.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    return changed


def telegram_send(text):
    """Sends a plain warning or reminder into the Status topic. Returns its message id, or None."""
    res = _tg("sendMessage", text=text, disable_web_page_preview="true", message_thread_id=topic("status"))
    return res.get("message_id") if isinstance(res, dict) else None


def telegram(text):
    return telegram_send(text) is not None


def telegram_resolve(message_id, solved_text):
    """Removes a warning that is no longer true. Telegram lets a bot delete its messages for 48 hours;
    an older warning is changed to the solved text instead."""
    if _tg("deleteMessage", message_id=message_id):
        return True
    return bool(_tg("editMessageText", message_id=message_id, text=solved_text))


# ---- plain-English errors -----------------------------------------------------------------
def explain(error):
    """Turns an error (exception or text) into (what happened, what to do) in plain words."""
    t = f"{type(error).__name__}: {error}" if isinstance(error, BaseException) else str(error)
    low = t.lower()
    rules = [
        (("err_cert", "certificate", "ssl"),
         "the website sent a wrong security certificate (a problem on their side)",
         "Nothing to do. It is checked again at the next run."),
        (("401", "unauthorized") if "telegram" in low else ("telegram refused the bot token",),
         "Telegram refused the bot token",
         "Check the secret TELEGRAM_BOT_TOKEN (BotFather -> API Token)."),
        (("push failed", "could not save"),
         "could not save to GitHub because another check saved at the same moment",
         "Press the button again. If it keeps happening, send the log to Claude."),
        (("err_name_not_resolved", "err_connection", "err_timed_out", "err_internet", "err_address",
          "timeout", "timed out", "did not answer", "urlerror", "connectionreset", "connection refused"),
         "the website did not answer",
         "Nothing to do if it is short. If it lasts, open the website on your phone; if it works there, send the log to Claude."),
        (("no events found", "no tournaments found", "no location could be read", "looks different", "page looks"),
         "the page looks different than expected",
         "The website may have changed its layout. Send the log to Claude so the script can be adjusted."),
        (("403", "bad credentials", "resource not accessible"),
         "GitHub refused the request (the token may have expired or lacks permission)",
         "Renew the GitHub token and put it into cron-job.org; check the repo's Actions permissions."),
    ]
    for keys, problem, action in rules:
        if any(k in low for k in keys):
            return problem, action
    return f"unexpected error ({t[:80]})", "Send the log to Claude."


def annotate(label, error):
    """Marks the error on GitHub in plain words (shown on the run page instead of only "exit code 1")."""
    problem, action = explain(error)
    clean = lambda x: str(x).replace("%", "%25").replace("\r", " ").replace("\n", " ")
    print(f"::error title={clean(label)}::{clean(problem[0].upper() + problem[1:])}. What to do: {clean(action)}")
    return problem, action


def run_main(label, main):
    """Runs a program; an unexpected crash is explained in plain words on GitHub and then shown as failed."""
    try:
        return main()
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        annotate(label, exc)
        raise


# ---- alerts of the Telegram bot itself (one message per problem, removed when solved) -------------
ALERTS_FILE = pathlib.Path("state/alerts.txt")


def _alerts_read():
    try:
        data = json.loads(ALERTS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _alerts_write(data):
    if data:
        STATE_DIR.mkdir(exist_ok=True)
        ALERTS_FILE.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    elif ALERTS_FILE.exists():
        ALERTS_FILE.unlink()


def alert(key, label, error, send=None):
    """Sends ONE warning for a problem (not again while it is still in the chat). Returns True when the
    alerts file changed (the caller saves it)."""
    send = send or telegram_send
    problem, action = explain(error)
    data = _alerts_read()
    if key in data and data[key].get("problem") == problem:
        return False                              # already in the chat
    text = (f"⚠️ PADEL WATCH · {label}\n\n{problem[0].upper() + problem[1:]}.\nWhat to do: {action}\n\n"
            "This message disappears by itself when it works again.")
    if key in data and data[key].get("id"):
        telegram_resolve(data[key]["id"], f"✅ {label}: solved.")
    mid = send(text)
    if not mid:
        return False
    data[key] = {"id": mid if isinstance(mid, int) and not isinstance(mid, bool) else None,
                 "problem": problem, "since": now_utc().isoformat(timespec="seconds")}
    _alerts_write(data)
    return True


def alert_clear(key, label, resolve=None):
    """The problem is gone: the warning is removed from the chat. Returns True when the alerts file changed."""
    resolve = resolve or telegram_resolve
    data = _alerts_read()
    if key not in data:
        return False
    if data[key].get("id"):
        resolve(data[key]["id"], f"✅ {label}: solved, everything works again.")
    del data[key]
    _alerts_write(data)
    return True


# ---- mute list --------------------------------------------------------------------------------
def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def mute_read(path=None, now=None):
    """{'sunset': until, ...} for mutes that are still running."""
    now = now or now_utc()
    out = {}
    try:
        lines = (path or MUTE_FILE).read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        parts = line.split()
        if len(parts) != 2 or parts[0] not in MUTE_NAMES:
            continue
        try:
            until = dt.datetime.fromisoformat(parts[1])
        except ValueError:
            continue
        if until.tzinfo is None:
            until = until.replace(tzinfo=dt.timezone.utc)
        if until > now:
            out[parts[0]] = until
    return out


def muted(name, now=None):
    """Until when this watcher is quiet (None = not): muted from the menu, or a weekday it has off."""
    now = now or now_utc()
    return mute_read(now=now).get(name) or day_off_until(name, now)


# ---- weekdays off (📅 in the Mute menu): e.g. PadelBlast & Zii only Sun + Mon --------------------------
DAYS_FILE = pathlib.Path("state/days_off.txt")       # lines: "community tue wed thu fri sat"
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def days_off_read(path=None):
    """{'community': {'tue', 'wed', ...}} (only watchers that can be muted, at least one day on)."""
    out = {}
    try:
        lines = (path or DAYS_FILE).read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        parts = line.lower().split()
        if len(parts) >= 2 and parts[0] in MUTE_NAMES:
            days = {d for d in parts[1:] if d in WEEKDAYS}
            if days and len(days) < 7:
                out[parts[0]] = days
    return out


def days_off_text(days):
    return "".join(f"{n} {' '.join(d for d in WEEKDAYS if d in ds)}\n" for n, ds in sorted(days.items()) if ds)


def day_off_until(name, now=None):
    """While today (Vienna) is a day off for this watcher: the start of its next day on. Else None."""
    days = days_off_read().get(name)
    if not days:
        return None
    local = (now or now_utc()).astimezone(VIENNA)
    if WEEKDAYS[local.weekday()] not in days:
        return None
    day = local.date()
    while WEEKDAYS[day.weekday()] in days:
        day += dt.timedelta(days=1)
    return dt.datetime.combine(day, dt.time(0), VIENNA).astimezone(dt.timezone.utc)


# ---- vacation (🏖 in the Mute menu): everything quiet for some days, then a fresh start without catch-up ----
VACATION_FILE = pathlib.Path("state/vacation.txt")   # "until=<iso> since=<iso>"


def vacation_read(path=None):
    """(since, until) of the last vacation, or (None, None)."""
    try:
        text = (path or VACATION_FILE).read_text(encoding="utf-8")
    except OSError:
        return None, None
    vals = dict(p.split("=", 1) for p in text.split() if "=" in p)
    try:
        return (dt.datetime.fromisoformat(vals["since"]) if vals.get("since") else None,
                dt.datetime.fromisoformat(vals["until"]))
    except (KeyError, ValueError):
        return None, None


def vacation_keep(path=None):
    """The checks that stay on during the vacation, e.g. {'events', 'whatsapp'}."""
    try:
        text = (path or VACATION_FILE).read_text(encoding="utf-8")
    except OSError:
        return set()
    vals = dict(p.split("=", 1) for p in text.split() if "=" in p)
    return {k for k in vals.get("keep", "").split(",") if k}


def vacation_until(now=None):
    """Until when the vacation runs (None = no vacation now)."""
    _, until = vacation_read()
    return until if until and until > (now or now_utc()) else None


def back_from_vacation(name, now=None):
    """True once per watcher after a vacation ended: its next read only saves what is there, without alerts,
    so you do not get weeks of old news at once. Remembered in state/back_<name>.txt."""
    _, until = vacation_read()
    now = now or now_utc()
    if not until or until > now or (now - until).days > 14 or name in vacation_keep():
        return False                   # (a check kept on during the vacation needs no fresh start)
    marker = STATE_DIR / f"back_{name}.txt"
    stamp = until.isoformat(timespec="seconds")
    try:
        if marker.read_text(encoding="utf-8").strip() == stamp:
            return False
    except OSError:
        pass
    STATE_DIR.mkdir(exist_ok=True)
    marker.write_text(stamp + "\n", encoding="utf-8")
    return True


def mute_text(mutes):
    return "".join(f"{n} {u.isoformat(timespec='seconds')}\n" for n, u in sorted(mutes.items()))


# ---- page health ------------------------------------------------------------------------------
def health_path(name):
    return STATE_DIR / f"health_{name}.txt"


def health_read(name):
    """None when the last run was fine, else {'fails': n, 'since': datetime, 'warned': bool, 'detail': text}."""
    try:
        text = health_path(name).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text.startswith("fails="):
        return None
    d = {}
    for part in text.split(" | "):
        k, _, v = part.partition("=")
        d[k] = v
    try:
        return {"fails": int(d["fails"]), "since": dt.datetime.fromisoformat(d["since"]),
                "warned": d.get("warned") == "1", "detail": d.get("detail", ""),
                "msg": int(d["msg"]) if d.get("msg", "").isdigit() else None}
    except (KeyError, ValueError):
        return None


def health_write(name, state):
    text = "ok" if state is None else (f"fails={state['fails']} | since={state['since'].isoformat(timespec='seconds')}"
                                       f" | warned={'1' if state['warned'] else '0'}"
                                       + (f" | msg={state['msg']}" if state.get("msg") else "")
                                       + f" | detail={state['detail']}")
    STATE_DIR.mkdir(exist_ok=True)
    health_path(name).write_text(text + "\n", encoding="utf-8")


def health_report(name, ok, detail="", threshold=2, send=None, now=None, resolve=None):
    """Call once per run. A run that cannot read the website counts as a failure; after `threshold` failures
    in a row you get ONE Telegram warning in plain words. When the page works again, that warning is
    deleted from the chat. Returns the message that was sent (or None).
    Without `send` nothing is sent: the Telegram bot shows the problem in its pinned 'problems' message."""
    quiet = send is None
    send = send or (lambda text: None)
    resolve = resolve or telegram_resolve
    now = now or now_utc()
    old = health_read(name)
    label = HEALTH_NAMES.get(name, name)
    if ok:
        if old is None:
            return None
        health_write(name, None)
        if old["warned"] and old.get("msg"):
            resolve(old["msg"], f"✅ Solved · {label}: the page can be read again.")
            return None
        if old["warned"]:                          # warning from before message ids were saved
            msg = f"✅ {label}: the page can be read again. Everything works as before."
            send(msg)
            return msg
        return None
    state = old or {"fails": 0, "since": now, "warned": False, "detail": "", "msg": None}
    state["fails"] += 1
    state["detail"] = detail.replace("|", "/").replace("\n", " ")[:120]
    problem, action = annotate(label, state["detail"] or "no data found")
    msg = None
    if not quiet and not state["warned"] and state["fails"] >= threshold:
        repo = os.environ.get("GITHUB_REPOSITORY", "")
        times = f"{state['fails']} time{'s' if state['fails'] != 1 else ''} in a row"
        msg = (f"⚠️ PADEL WATCH · {label}\n\n{problem[0].upper() + problem[1:]}.\nHappened {times}.\n"
               f"What to do: {action}\n"
               f"Details: {state['detail'] or 'no data found'}\n\n"
               "Until then you get no alerts from this watcher. "
               "This message disappears by itself when it works again."
               + (f"\n\nRun log: https://github.com/{repo}/actions" if repo else ""))
        r = send(msg)
        if r:
            state["warned"] = True
            state["msg"] = r if isinstance(r, int) and not isinstance(r, bool) else None
    health_write(name, state)
    return msg
