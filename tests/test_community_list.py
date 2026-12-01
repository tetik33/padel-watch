"""🎾 Community events: four organizers in one list by date, or one organizer; long lists continue."""
import os, sys, datetime as dt
sys.path.insert(0, os.getcwd())
import community_list as CL
fails = []
def check(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m)

now = dt.datetime(2026, 11, 29, 10, 0)
today = now.date()
sunset = {"Ladies Night 03.12": {"when": "Wednesday, 03.12.2026 at 19:00", "where": "Sun Set Padel", "count": 20, "cap": 20, "day": "2026-12-03"},
          "Old one": {"when": "Monday, 01.11.2026 at 19:00", "where": "", "count": 1, "cap": 8, "day": "2026-11-01"}}
comm = {"padelblast": {"u1": {"title": "VPC Golden League #14", "day": "2026-11-29", "start": "11:30", "end": "13:30", "place": "Padeldome The Dome",
                               "rating": "1300–2500", "kind": "Mexicano · singles", "count": 3, "cap": 8, "unit": "players", "status": "Registration open", "open": True, "url": "https://pb/1"},
                        "u2": {"title": "Fun Game", "day": "2026-11-28", "start": "13:30", "end": "15:30", "status": "Completed", "open": False, "url": "x"}},
        "zii": {"z1": {"title": "Christmas Winter Cup 2026", "day": "2026-12-13", "start": "12:30", "end": "16:00", "place": "location: coming soon",
                       "count": 10, "cap": 10, "unit": "teams", "waitlist": "", "status": "Booking open", "open": True, "url": ""}}}
meetup = "# v1\n2026-11-30|18:00|Padel Monday|Padelzone Wien||12|https://meetup/1\n2026-10-01|18:00|Past|x||1|u\n"
events = CL.from_sunset(sunset, today) + CL.from_community(comm, today) + CL.from_meetup(meetup, today)
check(len(events) == 4, "past and completed events left out")
msgs = CL.build("all", events, now)
t = msgs[0]
print(t)
check(len(msgs) == 1 and t.startswith("🎾 <b>COMMUNITY EVENTS · ALL</b>"), "one message, title")
check(t.index("Golden League") < t.index("Padel Monday") < t.index("Ladies Night") < t.index("Christmas"), "sorted by date")
check('🟧 <b>11:30–13:30</b> · <a href="https://pb/1">VPC Golden League #14</a>' in t, "organizer square, time, link")
check("👥 3 / 8 players\n📍 Padeldome The Dome" in t and "👥 20 / 20 participants · 🔴 full" in t and "👥 10 / 10 teams · 🔴 full" in t,
      "the numbers as the site writes them")
check("🟦 <b>18:00</b>" in t and "👥 12 going" in t, "Meetup")
check(not any(l.startswith(" ") for l in t.splitlines()), "no indented lines")
check('href="https://ziipadel.com/zii-padel/events"' in t, "no own link: the organizer's page")
check("📅 <b><u>Sun 29.11</u></b>  <i>today</i>" in t and "✅ <i>4 events · 4 organizers</i>" in t, "days and footer")
one = CL.build("zii", events, now)[0]
check(one.startswith("🟪 <b>ZII PADEL EVENTS</b>") and "Golden" not in one, "one organizer only")
check(CL.buttons("all")[2] == [("🔄 Refresh", "c:all")] and CL.buttons("pb")[0][0] == ("🌍 All together", "c:all"), "buttons")
many = [dict(events[1], title=f"Event {i}", day=today + dt.timedelta(days=i)) for i in range(60)]
parts = CL.build("all", many, now)
check(len(parts) > 1 and all(len(p) <= CL.MAX for p in parts) and "Event 59" in parts[-1], "no time limit: a long list continues in more messages")
check("no upcoming events" in CL.build("mu", [], now)[0], "empty list")
if fails:
    print("FAILED:", fails); sys.exit(1)
print("ALL OK")
