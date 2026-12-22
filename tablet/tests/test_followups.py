"""Wishlist 5+29 (T157): topics she brings up, promises, morning check-in, mutes, tools and phone routes.

Everything runs on throwaway temp paths set for the whole run before importing any rivia module.
    python test_followups.py
"""
import ast
import os
import sqlite3
import sys
import tempfile
import types
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

TMP = tempfile.mkdtemp(prefix="rivia-followups-")
DOT = os.path.join(TMP, "dot")
RIVIA = os.path.join(TMP, "rivia")
os.makedirs(DOT, mode=0o700)
os.makedirs(RIVIA)

os.environ.update(
    HOME=TMP,
    RIVIA_DIR=RIVIA,
    RIVIA_HOME=RIVIA,
    RIVIA_DOTDIR=DOT,
    RIVIA_DB=os.path.join(TMP, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(DOT, "admin.token"),
    RIVIA_JWT_KEY="followups-test-only-signing-key",
    RIVIA_TRUST_KILL="0",
)
for _k in ("RIVIA_CONNECTORS_DIR", "RIVIA_APPS_DIR", "GEMINI_API_KEY"):
    os.environ.pop(_k, None)

import _paths  # noqa: E402
_paths.add_code_to_path()

from starlette.testclient import TestClient  # noqa: E402
import rivia_auth as auth  # noqa: E402
import rivia_followups as fu  # noqa: E402
import rivia_followups_app as app  # noqa: E402
import rivia_registry as registry  # noqa: E402
import rivia_routines as routines  # noqa: E402
import rivia_speak as speak  # noqa: E402
import rivia_taint as taint  # noqa: E402
import rivia_time as rtime  # noqa: E402
import rivia_toggles as toggles  # noqa: E402

FAILED = 0
FAIL_LABELS = []
CHECKS = 0


def ok(cond, label):
    global FAILED, CHECKS
    CHECKS += 1
    if cond:
        print("  ok ·", label)
    else:
        print("FAIL ·", label)
        FAILED += 1
        FAIL_LABELS.append(label)


def at(year, month, day, hour, minute=0, second=0, fold=0):
    return datetime(year, month, day, hour, minute, second, fold=fold, tzinfo=rtime.TZ).timestamp()


def reset():
    p = routines.db_path()
    if os.path.exists(p):
        os.remove(p)
    for f in (toggles.path(), toggles.log_path()):
        if os.path.exists(f):
            os.remove(f)
    routines.clear_presence()
    taint.clear()
    routines.NOW = __import__("time").time
    taint.NOW = __import__("time").time


def present(ts, **flags):
    body = {"live": False, "audio_on": False, "headphones": True, **flags}
    routines.set_presence(door="app_button", now=ts, **body)


def talk_rows():
    p = routines.db_path()
    if not os.path.isfile(p):
        return []
    con = sqlite3.connect(p)
    con.row_factory = sqlite3.Row
    try:
        if not con.execute("select 1 from sqlite_master where type='table' and name='talk_queue'").fetchone():
            return []
        return [dict(r) for r in con.execute("select * from talk_queue order by id").fetchall()]
    finally:
        con.close()


def raises(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except fu.FollowupError as exc:
        return exc.code
    return None


# =============================================================================
print("1. Read-only calls and empty ticks never create routines.db")
# =============================================================================
reset()
t0 = at(2026, 12, 15, 10, 0)
scr = fu.screen(now=t0)
ok(scr["ok"] is True and scr["checkin_on"] is True and scr["items"] == [] and scr["caps"]["fired_today"] == 0,
   "empty screen returns defaults")
ok(fu.list_followups(now=t0) == [] and fu.get_settings(now=t0)["checkin_on"] is True, "empty list and settings")
ok(fu.tool_my_followups(now=t0)["items"] == [], "tool_my_followups empty")
present(t0)
ok(fu.tick(now=t0) == [], "empty tick does nothing")
ok(fu.on_event({"signal": "app_open", "value": True, "at": t0}, now=t0) == [],
   "morning check-in with nothing to say does nothing")
ok(raises(fu.delete, 999, now=t0) == "not_found", "deleting missing id returns not_found")
ok(raises(fu.close, 999, "done", now=t0) == "not_found", "closing missing id returns not_found")
ok(raises(fu.mute_item, 999, "1d", now=t0) == "not_found", "muting missing id returns not_found")
ok(not Path(routines.db_path()).exists(), "none of the read-only or 404 calls created routines.db")


# =============================================================================
print("2. Topics: once and repeating every N days")
# =============================================================================
reset()
# One-time topic with due date
t_add = at(2026, 12, 15, 10, 0)
t1 = fu.add("topic", "Ask about the plumber", due_at="2026-12-16", now=t_add)
ok(t1["kind"] == "topic" and t1["author"] == "jordan" and t1["due_date"] == "2026-12-16" and t1["every_days"] is None,
   "added one-time topic with due_date")
present(t_add)
ok(fu.tick(now=t_add) == [], "not due on Dec 15")
t_quiet = at(2026, 12, 16, 8, 59)
present(t_quiet)
ok(fu.tick(now=t_quiet) == [], "blocked during quiet hours on due day (08:59)")
t_due = at(2026, 12, 16, 9, 0)
present(t_due)
fired = fu.tick(now=t_due)
ok(len(fired) == 1 and fired[0]["id"] == t1["id"] and fired[0]["source_id"] == f"followup:{t1['id']}",
   "one-time topic fires at 09:00 on due day")
# Read it so talk_queue is empty, then check it NEVER fires a second time
ok(len(speak.read_waiting(now=t_due + 60)) == 1, "read one-time topic from talk_queue")
t_next = at(2026, 12, 17, 10, 0)
present(t_next)
ok(fu.tick(now=t_next) == [], "one-time topic does not fire a second time")
row = fu.list_followups(now=t_next)[0]
ok(row["raised_count"] == 1 and row["status"] == "active", "one-time topic kept raised_count=1 and active")

# Rescheduling a one-time topic to a new future date arms it again
fu.update(t1["id"], {"due_at": "2026-12-18"}, now=t_next)
t_resched = at(2026, 12, 18, 9, 30)
present(t_resched)
ok(len(fu.tick(now=t_resched)) == 1, "rescheduled one-time topic fires on new due date")
speak.read_waiting(now=t_resched + 60)

# Repeating topic: every 3 days (and boundary checks 1 and 30)
reset()
d0 = at(2026, 12, 15, 10, 0)
rep = fu.add("topic", "Check budget", every_days=3, now=d0)
ok(rep["every_days"] == 3, "created repeating topic every 3 days")
present(d0)
ok(len(fu.tick(now=d0)) == 1, "repeating topic fires first time")
speak.read_waiting(now=d0 + 60)
for offset in (1, 2):
    ti = at(2026, 12, 15 + offset, 10, 0)
    present(ti)
    ok(fu.tick(now=ti) == [], "repeating topic skips day +%d" % offset)
d3 = at(2026, 12, 18, 9, 0)
present(d3)
ok(len(fu.tick(now=d3)) == 1, "repeating topic fires again on day +3")
# If still waiting in talk_queue, don't duplicate on day +6!
d6 = at(2026, 12, 21, 9, 0)
present(d6)
ok(fu.tick(now=d6) == [], "does not duplicate topic already waiting in talk_queue")
speak.read_waiting(now=d6 + 60)
present(d6 + 120)
ok(len(fu.tick(now=d6 + 120)) == 1, "once read from talk_queue, repeating topic can fire again")
ok(fu.add("topic", "Min repeat", every_days=1, now=d0)["every_days"] == 1, "every_days=1 accepted")
ok(fu.add("topic", "Max repeat", every_days=30, now=d0)["every_days"] == 30, "every_days=30 accepted")


# =============================================================================
print("3. Promises: due day, undated 3-day cadence, max 3 raises, done/drop, max 10/day by Rivia")
# =============================================================================
reset()
# Dated promise
p_day = at(2026, 12, 15, 11, 0)
pr_res = fu.tool_track_promise("Send the lease renewal", due_date="2026-12-17", now=p_day)
ok(pr_res["ok"] is True and pr_res["item"]["author"] == "rivia" and pr_res["item"]["kind"] == "promise"
   and pr_res["item"]["due_date"] == "2026-12-17",
   "track_promise records dated promise with author='rivia'")
pid = pr_res["item"]["id"]
present(at(2026, 12, 16, 10, 0))
ok(fu.tick(now=at(2026, 12, 16, 10, 0)) == [], "dated promise does not fire before due day")
present(at(2026, 12, 17, 8, 59))
ok(fu.tick(now=at(2026, 12, 17, 8, 59)) == [], "dated promise waits for quiet hours to end")
for raise_idx, day_num in enumerate((17, 20, 23), start=1):
    # Check intermediate days don't fire
    if raise_idx > 1:
        for skip in (day_num - 2, day_num - 1):
            ts_skip = at(2026, 12, skip, 10, 0)
            present(ts_skip)
            ok(fu.tick(now=ts_skip) == [], "promise skips day Dec %d before 3-day interval" % skip)
    ts_fire = at(2026, 12, day_num, 9, 0)
    present(ts_fire)
    f = fu.tick(now=ts_fire)
    ok(len(f) == 1 and f[0]["id"] == pid, "dated promise raise #%d on Dec %d" % (raise_idx, day_num))
    speak.read_waiting(now=ts_fire + 60)
# 4th time (Dec 26): must wait quietly!
ts_fourth = at(2026, 12, 26, 10, 0)
present(ts_fourth)
ok(fu.tick(now=ts_fourth) == [], "after 3 raises, promise waits quietly in the list")
p_row = [x for x in fu.list_followups(now=ts_fourth) if x["id"] == pid][0]
ok(p_row["status"] == "active" and p_row["raised_count"] == 3, "promise stays active with raised_count=3")

# Closing via close_followup ("done" and "drop")
c_done = fu.tool_close_followup(pid, "done", now=ts_fourth + 60)
ok(c_done["ok"] is True and c_done["item"]["status"] == "done" and c_done["item"]["done_at"] == ts_fourth + 60,
   "close_followup('done') closes promise with done_at")
ok(fu.tool_close_followup(pid, "done", now=ts_fourth + 120)["code"] == "wrong_state",
   "closing an already-closed promise returns wrong_state")

# Undated promise: waits 3 days, then every 3 days, max 3 times; drop closes it & drops waiting talk item
reset()
u0 = at(2026, 12, 10, 14, 0)
up = fu.tool_track_promise("Clean the garage", "", now=u0)["item"]
for day_num in (10, 11, 12):
    ts_x = at(2026, 12, day_num, 15, 0)
    present(ts_x)
    ok(fu.tick(now=ts_x) == [], "undated promise silent on Dec %d (< 3 days)" % day_num)
u3 = at(2026, 12, 13, 9, 0)
present(u3)
ok(len(fu.tick(now=u3)) == 1, "undated promise raises on day +3 after quiet hours")
ok(speak.has_waiting(source="reminder", source_id=f"followup:{up['id']}"), "undated promise is waiting in talk_queue")
c_drop = fu.tool_close_followup(up["id"], "drop", now=u3 + 60)
ok(c_drop["ok"] is True and c_drop["item"]["status"] == "dropped", "close_followup('drop') marks dropped")
ok(not speak.has_waiting(source="reminder", source_id=f"followup:{up['id']}"),
   "dropping promise drops its waiting talk_queue row")
u6 = at(2026, 12, 16, 10, 0)
present(u6)
ok(fu.tick(now=u6) == [], "dropped promise never fires again")

# Rivia daily add cap: max 10 new promises/day, even if closed/deleted, resets at midnight
reset()
day_a = at(2026, 12, 15, 23, 50)
created_ids = []
for i in range(10):
    r = fu.tool_track_promise(f"Promise {i + 1}", now=day_a + i)
    ok(r["ok"] is True, "Rivia promise %d/10 accepted" % (i + 1))
    created_ids.append(r["item"]["id"])
# Delete one to prove cap is still enforced!
fu.delete(created_ids[0], now=day_a + 20)
r11 = fu.tool_track_promise("Promise 11", now=day_a + 30)
ok(r11["ok"] is False and r11["code"] == "daily_limit", "11th Rivia promise on same day refused (daily_limit)")
# Jordan can still add his own on the same day
ok(fu.add("promise", "Jordan's own promise", author="jordan", now=day_a + 35)["author"] == "jordan",
   "Jordan's own add is not limited by Rivia's 10/day cap")
# Midnight rollover: 00:00:00 next NY day resets Rivia's add cap
day_b = at(2026, 12, 16, 0, 0, 0)
ok(fu.tool_track_promise("Next day promise", now=day_b)["ok"] is True,
   "midnight rollover resets Rivia's 10/day promise cap")


# =============================================================================
print("4. Morning check-in: window, once/day, real content, calendar connector, checkin_on")
# =============================================================================
reset()
m_day = at(2026, 12, 15, 9, 5)
# Only app_open=True triggers check-in
fu.add("topic", "Discuss summer plans", now=at(2026, 12, 14, 15, 0))
present(m_day)
ok(fu.on_event({"signal": "app_open", "value": False, "at": m_day}, now=m_day) == [], "app_open=False ignored")
ok(fu.on_event({"signal": "headphones", "value": True, "at": m_day}, now=m_day) == [], "non-app_open signal ignored")
# Quiet hours (08:59) and noon (12:00) do not trigger check-in
present(at(2026, 12, 15, 8, 59))
ok(fu.on_event({"signal": "app_open", "value": True, "at": at(2026, 12, 15, 8, 59)},
               now=at(2026, 12, 15, 8, 59)) == [], "before quiet hours end: no check-in")
present(at(2026, 12, 15, 12, 0))
ok(fu.on_event({"signal": "app_open", "value": True, "at": at(2026, 12, 15, 12, 0)},
               now=at(2026, 12, 15, 12, 0)) == [], "at noon (12:00): no check-in")
# First app open at 09:05: fires ONCE with the due topic
present(m_day)
chk = fu.on_event({"signal": "app_open", "value": True, "at": m_day}, now=m_day)
ok(len(chk) == 1 and chk[0]["kind"] == "checkin" and "Discuss summer plans" in chk[0]["topic"],
   "morning check-in fires at 09:05 with due topic")
rows = talk_rows()
ok(len(rows) == 1 and rows[0]["source"] == "reminder" and rows[0]["source_id"] == chk[0]["source_id"],
   "morning check-in queued with source='reminder' and source_id='followup:<id>'")
# Second app open at 10:00 same day: NO second check-in
speak.read_waiting(now=m_day + 60)
m_second = at(2026, 12, 15, 10, 0)
present(m_second)
ok(fu.on_event({"signal": "app_open", "value": True, "at": m_second}, now=m_second) == [],
   "second app open same morning does not fire another check-in")
# tick() right after does not duplicate the one-time topic already included in the morning check-in
ok(fu.tick(now=m_second) == [], "topic already raised in morning check-in is not duplicated by tick()")

# Calendar connector OFF vs ON, plus untrusted calendar event tainting talk_queue
reset()
cal_calls = []


def _fake_call_tool_guarded(name, args=None, **kw):
    cal_calls.append((name, args))
    return {
        "ok": True,
        "events": [
            {
                "title": "Dentist appointment",
                "start": "2026-12-15T10:30:00-05:00",
                "end": "2026-12-15T11:30:00-05:00",
                "all_day": False,
                "from_others": True,
            }
        ],
        "untrusted": True,
    }


present(m_day)
with patch.object(toggles, "runs", side_effect=lambda sw: False if sw == "connector.calendar" else True), \
        patch.object(registry, "call_tool_guarded", side_effect=_fake_call_tool_guarded):
    ok(fu.on_event({"signal": "app_open", "value": True, "at": m_day}, now=m_day) == [],
       "calendar connector off + no due followups -> no check-in")
    ok(cal_calls == [], "calendar connector not called when switched off")
    ok(not Path(routines.db_path()).exists(), "nothing to say did not create routines.db")

with patch.object(toggles, "runs", side_effect=lambda sw: True), \
        patch.object(registry, "call_tool_guarded", side_effect=_fake_call_tool_guarded):
    chk_cal = fu.on_event({"signal": "app_open", "value": True, "at": m_day}, now=m_day)
    ok(len(chk_cal) == 1 and "Dentist appointment at 10:30 AM" in chk_cal[0]["topic"],
       "calendar connector on: morning check-in includes today's first calendar event")
    ok(len(cal_calls) == 1 and cal_calls[0][0] == "calendar_list_events", "calendar_list_events called once")
    taint.clear()
    with patch.object(routines, "NOW", return_value=m_day + 60):
        got = registry.my_talk_queue()
    ok(len(got) == 1 and got[0]["untrusted"] == 1 and taint.is_tainted(m_day + 60),
       "calendar event from others marks talk_queue untrusted=1 and taints on read")

# Broken calendar connector never breaks check-in (promise still fires it)
reset()
fu.add("promise", "Call mom", due_at="2026-12-15", now=at(2026, 12, 14, 10, 0))
present(m_day)
with patch.object(toggles, "runs", side_effect=lambda sw: True), \
        patch.object(registry, "call_tool_guarded", side_effect=RuntimeError("network down")):
    chk_err = fu.on_event({"signal": "app_open", "value": True, "at": m_day}, now=m_day)
    ok(len(chk_err) == 1 and "Call mom" in chk_err[0]["topic"],
       "broken calendar connector gracefully skipped; promise still triggers check-in")

# checkin_on = False disables morning check-in and drops any waiting check-in talk item
reset()
fu.add("topic", "Morning item", now=at(2026, 12, 14, 10, 0))
present(m_day)
chk_wait = fu.on_event({"signal": "app_open", "value": True, "at": m_day}, now=m_day)
ok(speak.has_waiting(source="reminder", source_id=chk_wait[0]["source_id"]), "check-in waiting in talk_queue")
fu.update_settings({"checkin_on": False}, now=m_day + 10)
ok(not speak.has_waiting(source="reminder", source_id=chk_wait[0]["source_id"]),
   "turning checkin_on off drops waiting check-in talk item")
m_next = at(2026, 12, 16, 9, 5)
fu.add("topic", "Next day topic", now=m_next - 3600)
present(m_next)
ok(fu.on_event({"signal": "app_open", "value": True, "at": m_next}, now=m_next) == [],
   "checkin_on=False blocks morning check-in next day")


# =============================================================================
print("5. Mutes: 1d, 1w, always, kind mutes, unmute, dropping already-waiting talk items")
# =============================================================================
reset()
t_m = at(2026, 12, 15, 10, 0)
item_a = fu.add("topic", "Topic A", every_days=1, now=t_m)
item_b = fu.add("topic", "Topic B", every_days=1, now=t_m)
other_q = speak.enqueue("Unrelated goal", "goal update", "goal", "g1", now=t_m)
present(t_m)
fu.tick(now=t_m)
ok(speak.has_waiting(source="reminder", source_id=f"followup:{item_a['id']}")
   and speak.has_waiting(source="reminder", source_id=f"followup:{item_b['id']}"),
   "both topics queued in talk_queue")

# Mute Topic A for 1 day: drops Topic A's waiting talk item, keeps Topic B and unrelated goal
m_a = fu.mute_item(item_a["id"], "1d", now=t_m + 10)
ok(m_a["muted"] is True and m_a["muted_until"] == t_m + 10 + 86400, "Topic A muted for 1d")
ok(not speak.has_waiting(source="reminder", source_id=f"followup:{item_a['id']}"),
   "muting Topic A drops its already-waiting talk_queue row")
ok(speak.has_waiting(source="reminder", source_id=f"followup:{item_b['id']}")
   and speak.has_waiting(source="goal", source_id="g1"),
   "muting Topic A leaves Topic B and unrelated talk items intact")
# Clear queue, verify Topic A does not fire at 1d - 1s, DOES fire at 1d!
speak.read_waiting(now=t_m + 20)
t_before_exp = t_m + 10 + 86400 - 1
present(t_before_exp)
fired_before = fu.tick(now=t_before_exp)
ok(all(x["id"] != item_a["id"] for x in fired_before), "Topic A stays muted 1s before 1d expiry")
speak.read_waiting(now=t_before_exp + 1)
t_exp = t_m + 10 + 86400
present(t_exp)
fired_after = fu.tick(now=t_exp)
ok(any(x["id"] == item_a["id"] for x in fired_after), "Topic A fires once 1d mute expires")

# Mute Topic A for 1w and always (-1)
fu.mute_item(item_a["id"], "1w", now=t_exp + 10)
ok(not speak.has_waiting(source="reminder", source_id=f"followup:{item_a['id']}"), "1w mute drops waiting row")
t_6d = t_exp + 10 + 7 * 86400 - 60
present(t_6d)
ok(all(x["id"] != item_a["id"] for x in fu.tick(now=t_6d)), "1w mute still active before 7 days")
speak.read_waiting(now=t_6d + 1)
t_7d = t_exp + 10 + 7 * 86400
present(t_7d)
ok(any(x["id"] == item_a["id"] for x in fu.tick(now=t_7d)), "1w mute expires at 7 days")

m_always = fu.mute_item(item_a["id"], "always", now=t_7d + 10)
ok(m_always["muted_until"] == -1.0 and m_always["muted"] is True, "always mute stores -1")
t_years = at(2030, 6, 1, 10, 0)
present(t_years)
ok(all(x["id"] != item_a["id"] for x in fu.tick(now=t_years)), "always mute never expires on its own")
fu.unmute_item(item_a["id"], now=t_years + 10)
speak.read_waiting(now=t_years + 20)
present(t_years + 30)
ok(any(x["id"] == item_a["id"] for x in fu.tick(now=t_years + 30)), "unmuting always-muted item lets it fire")

# Mute per kind: 'topic', 'promise', 'checkin'
reset()
t_k = at(2026, 12, 15, 10, 0)
ta = fu.add("topic", "Kind topic", every_days=1, now=t_k)
pa = fu.add("promise", "Kind promise", due_at="2026-12-15", now=t_k)
present(t_k)
fu.tick(now=t_k)
ok(speak.has_waiting(source="reminder", source_id=f"followup:{ta['id']}")
   and speak.has_waiting(source="reminder", source_id=f"followup:{pa['id']}"),
   "topic and promise both waiting")
fu.mute_kind("topic", "1w", now=t_k + 10)
ok(not speak.has_waiting(source="reminder", source_id=f"followup:{ta['id']}"),
   "muting kind 'topic' drops waiting topic talk items")
ok(speak.has_waiting(source="reminder", source_id=f"followup:{pa['id']}"),
   "muting kind 'topic' leaves promise talk items alone")
# Kind 'checkin' mute blocks morning check-in
fu.mute_kind("checkin", "always", now=t_k + 20)
t_next_m = at(2026, 12, 16, 9, 5)
fu.add("promise", "Due tomorrow", due_at="2026-12-16", now=t_k + 30)
present(t_next_m)
ok(fu.on_event({"signal": "app_open", "value": True, "at": t_next_m}, now=t_next_m) == [],
   "muting kind 'checkin' blocks morning check-in")
fu.unmute_kind("checkin", now=t_next_m + 10)
speak.read_waiting(now=t_next_m + 20)
present(t_next_m + 30)
ok(len(fu.on_event({"signal": "app_open", "value": True, "at": t_next_m + 30}, now=t_next_m + 30)) == 1,
   "unmuting kind 'checkin' restores morning check-in")


# =============================================================================
print("6. Speaking gate (may_speak: quiet, driving, presence, kill, switch) & 4/day cap")
# =============================================================================
reset()
t_g = at(2026, 12, 15, 10, 0)
for i in range(6):
    fu.add("topic", f"Cap topic {i + 1}", now=t_g - 60)

# No presence -> wait
ok(fu.tick(now=t_g) == [], "no presence -> may_speak blocks firing")
# DND and in_call -> wait
present(t_g, dnd=True)
ok(fu.tick(now=t_g) == [], "dnd=True -> blocked")
present(t_g, in_call=True)
ok(fu.tick(now=t_g) == [], "in_call=True -> blocked")
# speak.on_own off -> wait
present(t_g)
toggles.set_switch("speak.on_own", False, door="app_button")
ok(fu.tick(now=t_g) == [], "speak.on_own off -> blocked")
toggles.set_switch("speak.on_own", True, door="app_button")
# Kill switch -> wait
with patch.dict(os.environ, RIVIA_TRUST_KILL="1"):
    ok(fu.tick(now=t_g) == [], "kill switch -> blocked")

# Driving without headphones/audio_on -> blocked; driving with headphones -> allowed!
_fake_ctx = types.ModuleType("rivia_context")
_fake_ctx.current = lambda ts=None: {"motion": {"type": "in_vehicle", "since": t_g - 600}}
_orig_ctx = sys.modules.get("rivia_context")
sys.modules["rivia_context"] = _fake_ctx
try:
    present(t_g, headphones=False, audio_on=False)
    ok(fu.tick(now=t_g) == [], "driving without headphones or car audio -> blocked (no cap consumed)")
    ok(fu.screen(now=t_g)["caps"]["fired_today"] == 0, "blocked ticks do not consume daily cap")
    present(t_g, headphones=False, audio_on=True)
    fired_cap = fu.tick(now=t_g)
    ok(len(fired_cap) == 4, "driving with car audio fires up to the daily cap of 4: got %d" % len(fired_cap))
finally:
    if _orig_ctx is not None:
        sys.modules["rivia_context"] = _orig_ctx
    else:
        sys.modules.pop("rivia_context", None)

# 5th and 6th topics wait until tomorrow (midnight rollover!)
speak.read_waiting(now=t_g + 60)
present(at(2026, 12, 15, 23, 29))
ok(fu.tick(now=at(2026, 12, 15, 23, 29)) == [], "cap of 4/day blocks 5th firing at 23:29")
ok(fu.on_event({"signal": "app_open", "value": True, "at": at(2026, 12, 15, 11, 0)},
               now=at(2026, 12, 15, 11, 0)) == [], "cap of 4/day also blocks morning check-in")
# Next morning after quiet hours: cap reset -> remaining 2 fire!
t_tom = at(2026, 12, 16, 9, 0)
present(t_tom)
fired_tom = fu.tick(now=t_tom)
ok(len(fired_tom) == 2 and fu.screen(now=t_tom)["caps"]["fired_today"] == 2,
   "after midnight rollover, remaining 2 topics fire")


# =============================================================================
print("7. DST days (Spring Forward 23h & Fall Back 25h) and midnight rollover")
# =============================================================================
# 7a. Spring forward: Sunday 2026-03-08 (02:00 EST -> 03:00 EDT)
reset()
sf_sat = at(2026, 3, 7, 9, 0)
sf_sun = at(2026, 3, 8, 9, 0)
ok(sf_sun - sf_sat == 23 * 3600, "sanity: 2026-03-07 09:00 EST to 2026-03-08 09:00 EDT is 23 hours")
sf_topic = fu.add("topic", "Daily meds", every_days=1, now=sf_sat)
present(sf_sat)
ok(len(fu.tick(now=sf_sat)) == 1, "daily topic fires Saturday before spring forward")
speak.read_waiting(now=sf_sat + 60)
present(sf_sun)
ok(len(fu.tick(now=sf_sun)) == 1, "daily topic fires Sunday spring-forward 09:00 EDT (23h later, no drift)")
speak.read_waiting(now=sf_sun + 60)

# Nonexistent spring-forward wall minute 2026-03-08T02:30 parses cleanly to 03:00 EDT
gap_item = fu.add("topic", "DST gap test", due_at="2026-03-08T02:30", now=sf_sat)
ok(rtime.dt(gap_item["due_at"]).hour == 3 and rtime.dt(gap_item["due_at"]).minute == 0,
   "nonexistent DST spring-forward minute 02:30 advances cleanly to 03:00 EDT")

# Morning check-in on spring-forward day (08:59 EDT quiet -> blocked; 09:00 EDT -> fires; 12:00 EDT -> blocked)
fu.add("topic", "Spring check-in topic", now=sf_sat)
present(at(2026, 3, 8, 8, 59))
ok(fu.on_event({"signal": "app_open", "value": True, "at": at(2026, 3, 8, 8, 59)},
               now=at(2026, 3, 8, 8, 59)) == [], "spring-forward 08:59 EDT is quiet hours")
present(at(2026, 3, 8, 11, 59))
ok(len(fu.on_event({"signal": "app_open", "value": True, "at": at(2026, 3, 8, 11, 59)},
                   now=at(2026, 3, 8, 11, 59))) == 1, "spring-forward 11:59 EDT fires check-in")

# Midnight rollover on spring-forward night
ok(rtime.day_key(at(2026, 3, 8, 23, 59, 59)) == "2026-03-08"
   and rtime.day_key(at(2026, 3, 9, 0, 0, 0)) == "2026-03-09",
   "spring-forward midnight rollover day keys match")
ok(fu.screen(now=at(2026, 3, 9, 0, 0, 0))["caps"]["fired_today"] == 0,
   "spring-forward midnight rollover resets fired_today to 0")

# 7b. Fall back: Sunday 2026-11-01 (02:00 EDT -> 01:00 EST, 25-hour day)
reset()
fb_sat = at(2026, 10, 31, 9, 0)
fb_sun_fold0 = at(2026, 11, 1, 1, 30, fold=0)  # 01:30 EDT (quiet)
fb_sun_fold1 = at(2026, 11, 1, 1, 30, fold=1)  # 01:30 EST (quiet)
fb_sun_9 = at(2026, 11, 1, 9, 0)
ok(fb_sun_9 - fb_sat == 25 * 3600, "sanity: 2026-10-31 09:00 EDT to 2026-11-01 09:00 EST is 25 hours")
ok(fb_sun_fold1 - fb_sun_fold0 == 3600, "sanity: fall-back repeated 01:30 hour is 1h apart")
fb_topic = fu.add("topic", "Fall back daily", every_days=1, now=fb_sat)
fb_promise = fu.add("promise", "Fall back promise", now=at(2026, 10, 29, 10, 0))
present(fb_sat)
ok(len(fu.tick(now=fb_sat)) == 1, "daily topic fires Saturday before fall back")
speak.read_waiting(now=fb_sat + 60)
for ts_q in (fb_sun_fold0, fb_sun_fold1, at(2026, 11, 1, 8, 59)):
    present(ts_q)
    ok(fu.tick(now=ts_q) == [], "fall-back quiet hours block firing")
present(fb_sun_9)
fb_fired = fu.tick(now=fb_sun_9)
ok(len(fb_fired) == 2 and {x["id"] for x in fb_fired} == {fb_topic["id"], fb_promise["id"]},
   "fall-back 09:00 EST fires both daily topic (25h later) and 3-day promise cleanly")
speak.read_waiting(now=fb_sun_9 + 60)
present(at(2026, 11, 1, 10, 0))
ok(fu.tick(now=at(2026, 11, 1, 10, 0)) == [], "no double-firing on fall-back day")


# =============================================================================
print("8. Registry tools, descriptions, no Confirm card, and taint refusal")
# =============================================================================
reset()
by_name = {e.name: e for e in registry.REGISTRY}
for tname, kind in (("my_followups", "reads"), ("track_promise", "acts"), ("close_followup", "acts")):
    ok(tname in by_name and by_name[tname].kind == kind and by_name[tname].label == "Self"
       and by_name[tname].switch is None and by_name[tname].time_budget_s == 5,
       "registry has %s (kind=%s, Self, budget=5)" % (tname, kind))
tp_desc = by_name["track_promise"].description.lower()
ok("clearly" in tp_desc and "never invent" in tp_desc and "never nag" in tp_desc and "say plainly" in tp_desc,
   "track_promise description carries the required guidance")
cf_desc = by_name["close_followup"].description.lower()
ok("done" in cf_desc and "drop" in cf_desc and "never nag" in cf_desc and "say plainly" in cf_desc,
   "close_followup description carries the required guidance")

# Taint refusal through both registry.call_tool_guarded and direct tool calls
t_now = [at(2026, 12, 15, 11, 0)]
taint.NOW = lambda: t_now[0]
routines.NOW = lambda: t_now[0]
taint.clear()
r_ok = registry.call_tool_guarded("track_promise", {"text": "File taxes", "due_date": "2026-12-20"})
ok(r_ok.get("ok") is True and r_ok["item"]["author"] == "rivia",
   "untainted track_promise works directly (no Confirm card)")
fid_tax = r_ok["item"]["id"]

taint.mark("email")
ok(registry.call_tool_guarded("my_followups", {}).get("ok") is True, "my_followups still works while tainted")
r_t1 = registry.call_tool_guarded("track_promise", {"text": "Injected promise"})
r_t2 = registry.call_tool_guarded("close_followup", {"id": fid_tax, "how": "drop"})
r_d1 = fu.tool_track_promise("Direct injected promise")
r_d2 = fu.tool_close_followup(fid_tax, "drop")
ok(all(r.get("ok") is False and r.get("code") == "after_untrusted" for r in (r_t1, r_t2, r_d1, r_d2)),
   "both track_promise and close_followup refused while tainted (guarded and direct)")
t_now[0] += 599
ok(registry.call_tool_guarded("track_promise", {"text": "Still tainted"}).get("code") == "after_untrusted",
   "still refused at 9m59s")
# Phone route (app_button) still works while tainted!
ok(app.handle_post({"action": "add", "kind": "topic", "text": "Jordan topic while tainted"}, now=t_now[0])[0] == 200,
   "Jordan's app route is never blocked by taint")
t_now[0] += 1  # 600s -> taint expires
r_after = registry.call_tool_guarded("close_followup", {"id": fid_tax, "how": "done"})
ok(r_after.get("ok") is True and r_after["item"]["status"] == "done",
   "after 10m taint expires, close_followup works again")


# =============================================================================
print("9. Phone HTTP routes (auth, methods, all actions, malformed input)")
# =============================================================================
reset()
t_http = at(2026, 12, 15, 11, 0)
routines.NOW = lambda: t_http
ok(app.handle_get(door="chat")[0] == 403, "handle_get refuses non-app door")
ok(app.handle_post({"action": "settings", "checkin_on": False}, door="chat")[0] == 403,
   "handle_post refuses non-app door")

with TestClient(auth.build_app(extra_routes=app.routes())) as client:
    app_hdr = {"Authorization": "Bearer " + auth.mint_door_token("app", 1)["token"]}
    admin_hdr = {"Authorization": "Bearer " + auth.mint_door_token("admin", 1)["token"]}

    for hdr, expected in (({}, 401), (admin_hdr, 403)):
        ok(client.get(app.SCREEN_PATH, headers=hdr).status_code == expected,
           "GET %s with wrong auth -> %d" % (app.SCREEN_PATH, expected))
        ok(client.post(app.SETTINGS_PATH, headers=hdr, json={"action": "settings", "checkin_on": True}).status_code == expected,
           "POST %s with wrong auth -> %d" % (app.SETTINGS_PATH, expected))

    ok(client.post(app.SCREEN_PATH, headers=app_hdr, json={}).status_code == 405, "POST on screen -> 405")
    ok(client.get(app.SETTINGS_PATH, headers=app_hdr).status_code == 405, "GET on settings -> 405")
    ok(client.post(app.SETTINGS_PATH, headers=app_hdr, content="{").status_code == 400, "invalid JSON -> 400")

    # Malformed payloads (every one must return 400 and leave DB untouched)
    bad_bodies = [
        [],
        {},
        {"action": "nope"},
        {"action": "add", "kind": "topic", "text": ""},
        {"action": "add", "kind": "topic", "text": "   "},
        {"action": "add", "kind": "topic", "text": "x" * 121},
        {"action": "add", "kind": "topic", "text": "bad\x00char"},
        {"action": "add", "kind": "checkin", "text": "manual checkin"},
        {"action": "add", "kind": "unknown", "text": "x"},
        {"action": "add", "kind": "topic", "text": "x", "every_days": 0},
        {"action": "add", "kind": "topic", "text": "x", "every_days": 31},
        {"action": "add", "kind": "topic", "text": "x", "every_days": True},
        {"action": "add", "kind": "topic", "text": "x", "every_days": "3"},
        {"action": "add", "kind": "promise", "text": "x", "every_days": 2},
        {"action": "add", "kind": "topic", "text": "x", "due_date": "not-a-date"},
        {"action": "add", "kind": "topic", "text": "x", "due_date": "2026-02-30"},
        {"action": "add", "kind": "topic", "text": "x", "due_date": "   "},
        {"action": "add", "kind": "topic", "text": "x", "due_at": True},
        {"action": "add", "kind": "topic", "text": "x", "due_at": -5},
        {"action": "add", "kind": "topic", "text": "x", "due_at": 1000, "due_date": "2026-12-20"},
        {"action": "add", "kind": "topic", "text": "x", "extra": 1},
        {"action": "update", "id": True, "text": "x"},
        {"action": "update", "id": 1},
        {"action": "done", "id": "1"},
        {"action": "drop", "id": 0},
        {"action": "mute", "duration": "1d"},
        {"action": "mute", "id": 1, "kind": "topic", "duration": "1d"},
        {"action": "mute", "kind": "topic", "duration": "2d"},
        {"action": "mute", "kind": "topic", "duration": True},
        {"action": "mute", "kind": "bogus", "duration": "1d"},
        {"action": "unmute"},
        {"action": "unmute", "id": 1, "kind": "topic"},
        {"action": "unmute", "kind": "bogus"},
        {"action": "delete", "id": -1},
        {"action": "settings"},
        {"action": "settings", "checkin_on": 1},
        {"action": "settings", "checkin_on": "true"},
        {"action": "settings", "checkin_on": True, "extra": 1},
    ]
    for body in bad_bodies:
        resp = client.post(app.SETTINGS_PATH, headers=app_hdr, json=body)
        ok(resp.status_code == 400 and resp.json().get("ok") is False, "malformed body rejected (400): %r" % (body,))
    ok(not Path(routines.db_path()).exists(), "malformed requests never created routines.db")

    # Happy path across all 8 actions
    r_add = client.post(app.SETTINGS_PATH, headers=app_hdr, json={
        "action": "add", "kind": "topic", "text": "Plan camping trip", "due_date": "2026-12-16", "every_days": 7,
    })
    ok(r_add.status_code == 200 and len(r_add.json()["topics"]) == 1, "HTTP add topic -> 200")
    tid = r_add.json()["topics"][0]["id"]

    r_upd = client.post(app.SETTINGS_PATH, headers=app_hdr, json={
        "action": "update", "id": tid, "text": "Plan spring camping trip", "every_days": 14,
    })
    ok(r_upd.status_code == 200 and r_upd.json()["topics"][0]["text"] == "Plan spring camping trip"
       and r_upd.json()["topics"][0]["every_days"] == 14, "HTTP update topic -> 200")

    r_mute = client.post(app.SETTINGS_PATH, headers=app_hdr, json={"action": "mute", "id": tid, "duration": "1w"})
    ok(r_mute.status_code == 200 and r_mute.json()["topics"][0]["muted"] is True, "HTTP mute item -> 200")

    r_unmute = client.post(app.SETTINGS_PATH, headers=app_hdr, json={"action": "unmute", "id": tid})
    ok(r_unmute.status_code == 200 and r_unmute.json()["topics"][0]["muted"] is False, "HTTP unmute item -> 200")

    r_km = client.post(app.SETTINGS_PATH, headers=app_hdr, json={"action": "mute", "kind": "topic", "duration": "always"})
    ok(r_km.status_code == 200 and r_km.json()["muted_kinds"]["topic"] == -1.0
       and r_km.json()["topics"][0]["muted"] is True, "HTTP mute kind -> 200")

    r_ku = client.post(app.SETTINGS_PATH, headers=app_hdr, json={"action": "unmute", "kind": "topic"})
    ok(r_ku.status_code == 200 and r_ku.json()["muted_kinds"]["topic"] is None
       and r_ku.json()["topics"][0]["muted"] is False, "HTTP unmute kind -> 200")

    r_done = client.post(app.SETTINGS_PATH, headers=app_hdr, json={"action": "done", "id": tid})
    ok(r_done.status_code == 200 and r_done.json()["topics"][0]["status"] == "done", "HTTP done -> 200")
    ok(client.post(app.SETTINGS_PATH, headers=app_hdr, json={"action": "drop", "id": tid}).status_code == 409,
       "HTTP drop already-done item -> 409")

    r_del = client.post(app.SETTINGS_PATH, headers=app_hdr, json={"action": "delete", "id": tid})
    ok(r_del.status_code == 200 and r_del.json()["topics"] == [], "HTTP delete -> 200")
    ok(client.post(app.SETTINGS_PATH, headers=app_hdr, json={"action": "delete", "id": tid}).status_code == 404,
       "HTTP delete missing -> 404")

    r_set = client.post(app.SETTINGS_PATH, headers=app_hdr, json={"action": "settings", "checkin_on": False})
    ok(r_set.status_code == 200 and r_set.json()["checkin_on"] is False, "HTTP settings checkin_on=False -> 200")
    r_scr = client.get(app.SCREEN_PATH, headers=app_hdr)
    ok(r_scr.status_code == 200 and r_scr.json()["checkin_on"] is False, "HTTP GET screen reflects saved settings")


# =============================================================================
print("10. End-to-end run into the real talk_queue (topic + promise + check-in + mute drop)")
# =============================================================================
reset()
e2e_day0 = at(2026, 12, 15, 16, 0)
e2e_day1 = at(2026, 12, 16, 9, 10)
routines.NOW = lambda: e2e_day0
taint.NOW = lambda: e2e_day0

# 1. Jordan adds a topic via app route, Rivia tracks two promises via guarded tool
st, body = app.handle_post({"action": "add", "kind": "topic", "text": "Book dentist", "due_date": "2026-12-16"},
                           now=e2e_day0)
ok(st == 200, "E2E: Jordan added topic via app door")
e2e_topic_id = body["topics"][0]["id"]
r_p1 = registry.call_tool_guarded("track_promise", {"text": "Email the landlord", "due_date": "2026-12-16"})
r_p2 = registry.call_tool_guarded("track_promise", {"text": "Replace air filter", "due_date": "2026-12-16"})
ok(r_p1["ok"] and r_p2["ok"], "E2E: Rivia tracked two promises via guarded tool")
e2e_p1_id, e2e_p2_id = r_p1["item"]["id"], r_p2["item"]["id"]

# 2. Next morning 09:10: Jordan opens app -> presence + morning check-in event, then per-minute tick
routines.NOW = lambda: e2e_day1
taint.NOW = lambda: e2e_day1
present(e2e_day1, app_open=True, headphones=True)
chk_e2e = fu.on_event({"signal": "app_open", "value": True, "at": e2e_day1}, now=e2e_day1)
tick_e2e = fu.tick(now=e2e_day1 + 60)
ok(len(chk_e2e) == 1 and len(tick_e2e) == 1 and tick_e2e[0]["id"] == e2e_p2_id,
   "E2E: morning check-in raised promise 1 + topic; tick raised remaining promise 2")
ok(speak.context(now=e2e_day1 + 60) == {"waiting": 2, "held": 0, "mode": "speak"},
   "E2E: real talk_queue has 2 waiting items with mode='speak'")

# 3. Jordan mutes promise 2 -> its real talk_queue row is marked 'dropped'
app.handle_post({"action": "mute", "id": e2e_p2_id, "duration": "1d"}, now=e2e_day1 + 70)
ok(speak.context(now=e2e_day1 + 70) == {"waiting": 1, "held": 0, "mode": "speak"},
   "E2E: muting promise 2 drops its real talk_queue row, leaving 1 waiting")

# 4. Rivia reads my_talk_queue() and closes promise 1
told = registry.my_talk_queue()
ok(len(told) == 1 and told[0]["source"] == "reminder" and told[0]["source_id"] == chk_e2e[0]["source_id"],
   "E2E: my_talk_queue returns the morning check-in with source='reminder', source_id='followup:<id>'")
ok(registry.call_tool_guarded("close_followup", {"id": e2e_p1_id, "how": "done"})["ok"] is True,
   "E2E: Rivia closes promise 1 as done")
# Verify real SQLite statuses directly
all_q = talk_rows()
ok([r["status"] for r in all_q] == ["told", "dropped"] and all(r["source"] == "reminder" for r in all_q),
   "E2E: real talk_queue table shows ['told', 'dropped'] with source='reminder'")
ok(not taint.is_tainted(e2e_day1 + 80), "E2E: follow-ups with no external invite never tainted Rivia")


# =============================================================================
print("11. Static safety guards (no mood/memory/skill writes, no MCP in app door, no billing)")
# =============================================================================
for mod_name in ("rivia_followups", "rivia_followups_app"):
    src = Path(_paths.src(mod_name + ".py")).read_text(encoding="utf-8")
    tree = ast.parse(src)
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
    forbidden = {"rivia_emotion", "rivia_memory", "rivia_skills", "fastmcp", "mcp", "rivia_tools"}
    ok(not (mods & forbidden), "%s imports none of %s" % (mod_name, sorted(forbidden)))
    low = src.lower()
    ok(all(w not in low for w in ("paywall", "billing", "subscription", "purchase")),
       "%s contains no paywall/billing/purchase code" % mod_name)

print("\n%d checks, %d failed" % (CHECKS, FAILED))
if FAIL_LABELS:
    print("FAILED:", FAIL_LABELS)
sys.exit(1 if FAILED else 0)
