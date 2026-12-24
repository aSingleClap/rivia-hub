"""Wishlist 5+29 (T157): topics she brings up, promises, morning check-in, mutes, tools and phone routes.

Everything runs on throwaway temp paths set for the whole run before importing any rivia module.
    python test_followups.py
"""
import ast
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time as _time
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
import rivia_connectors_app as conn_app  # noqa: E402
import rivia_context as context  # noqa: E402
import rivia_followups as fu  # noqa: E402
import rivia_followups_app as app  # noqa: E402
import rivia_registry as registry  # noqa: E402
import rivia_routines as routines  # noqa: E402
import rivia_speak as speak  # noqa: E402
import rivia_store as store  # noqa: E402
import rivia_taint as taint  # noqa: E402
import rivia_time as rtime  # noqa: E402
import rivia_toggles as toggles  # noqa: E402
import rivia_turn_app as turn_app  # noqa: E402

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
    fu.wait_background(timeout=5.0)
    with fu._BG_LOCK:
        fu._CHECKIN_IN_FLIGHT.clear()
    for p in (routines.db_path(), store.db_path("context/context"), toggles.path(), toggles.log_path()):
        if os.path.exists(p):
            os.remove(p)
    context._accepted = None
    routines.clear_presence()
    routines.reset_tick_state()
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
ok(fu.tick(now=d6 + 120) == [], "raise counted at delivery (Dec 21): does not immediately nag 60s later")
d9 = at(2026, 12, 24, 9, 0)
present(d9)
ok(len(fu.tick(now=d9)) == 1, "repeating topic fires again 3 days after delivery (Dec 24)")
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
# Only app_open=True triggers check-in (through the real presence path)
fu.add("topic", "Discuss summer plans", now=at(2026, 12, 14, 15, 0))
# Quiet hours (08:59) do not trigger check-in
present(at(2026, 12, 15, 8, 59), app_open=True)
ok(talk_rows() == [], "before quiet hours end (08:59): no check-in")
# app_open=False and non-app_open signals do not trigger check-in
present(at(2026, 12, 15, 9, 1), app_open=False, headphones=True)
ok(talk_rows() == [], "app_open=False and non-app_open signals do not trigger check-in")
# First app open at 09:05: queues check-in ONCE; built when delivered
present(m_day, app_open=True)
rows = talk_rows()
ok(len(rows) == 1 and rows[0]["source"] == "reminder" and rows[0]["source_id"].startswith("followup:")
   and rows[0]["topic"] == "Morning check-in",
   "morning check-in queued at 09:05 via real presence with placeholder (built at delivery)")
delivered = speak.read_waiting(now=m_day + 60)
ok(len(delivered) == 1 and "Discuss summer plans" in delivered[0]["topic"]
   and delivered[0]["source"] == "reminder" and delivered[0]["source_id"] == rows[0]["source_id"],
   "morning check-in built at delivery includes due topic and uses source_id='followup:<id>'")
# Second app open at 10:00 same day: NO second check-in
m_second = at(2026, 12, 15, 10, 0)
present(m_second, app_open=False)
present(m_second + 10, app_open=True)
ok(len(talk_rows()) == 1, "second app open same morning does not queue another check-in")
# tick() right after does not duplicate the one-time topic already raised in the morning check-in
ok(fu.tick(now=m_second + 20) == [], "topic already raised in morning check-in is not duplicated by tick()")

# At noon (12:00): no morning check-in
reset()
fu.add("topic", "Noon topic", now=at(2026, 12, 14, 15, 0))
present(at(2026, 12, 15, 12, 0), app_open=True)
ok(talk_rows() == [], "at noon (12:00): no check-in")

# Calendar connector OFF vs ON (background thread), plus untrusted calendar event tainting on delivery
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


with patch.object(toggles, "runs", side_effect=lambda sw: False if sw == "connector.calendar" else True), \
        patch.object(registry, "call_tool_guarded", side_effect=_fake_call_tool_guarded):
    present(m_day, app_open=True)
    fu.wait_background()
    ok(talk_rows() == [], "calendar connector off + no due followups -> no check-in")
    ok(cal_calls == [], "calendar connector not called when switched off")
    ok(not Path(routines.db_path()).exists(), "nothing to say did not create routines.db")

with patch.object(toggles, "runs", side_effect=lambda sw: True), \
        patch.object(registry, "call_tool_guarded", side_effect=_fake_call_tool_guarded):
    present(m_day + 10, app_open=True)
    ok(fu.wait_background(timeout=5.0), "background calendar check-in thread finished")
    ok(len(cal_calls) == 1 and cal_calls[0][0] == "calendar_list_events", "calendar_list_events called once")
    taint.clear()
    with patch.object(routines, "NOW", return_value=m_day + 60):
        got = registry.my_talk_queue()
    ok(len(got) == 1 and "Dentist appointment at 10:30 AM" in got[0]["topic"],
       "calendar connector on: delivered morning check-in includes today's first calendar event")
    ok(len(got) == 1 and got[0]["untrusted"] == 1 and taint.is_tainted(m_day + 60),
       "calendar event from others marks talk_queue untrusted=1 and taints on delivery")

# Broken calendar connector never breaks check-in (promise still fires it)
reset()
fu.add("promise", "Call mom", due_at="2026-12-15", now=at(2026, 12, 14, 10, 0))
with patch.object(toggles, "runs", side_effect=lambda sw: True), \
        patch.object(registry, "call_tool_guarded", side_effect=RuntimeError("network down")):
    present(m_day, app_open=True)
    ok(fu.wait_background(timeout=5.0), "broken calendar background thread finished cleanly")
    got_err = speak.read_waiting(now=m_day + 60)
    ok(len(got_err) == 1 and "Call mom" in got_err[0]["topic"],
       "broken calendar connector gracefully skipped; promise still delivered in check-in")

# checkin_on = False disables morning check-in, drops any waiting check-in, and loses NO item raises
reset()
t_drop_test = fu.add("topic", "Morning item", now=at(2026, 12, 14, 10, 0))
present(m_day, app_open=True)
wait_rows = talk_rows()
ok(len(wait_rows) == 1 and speak.has_waiting(source="reminder", source_id=wait_rows[0]["source_id"]),
   "check-in waiting in talk_queue")
fu.update_settings({"checkin_on": False}, now=m_day + 10)
ok(not speak.has_waiting(source="reminder", source_id=wait_rows[0]["source_id"]),
   "turning checkin_on off drops waiting check-in talk item")
# Because raise is counted at delivery, dropping the check-in did NOT lose the one-time topic!
ok(fu.list_followups(now=m_day + 15)[0]["raised_count"] == 0,
   "dropping waiting check-in left one-time topic raised_count=0")
present(m_day + 20)
ok(len(fu.tick(now=m_day + 20)) == 1, "one-time topic is still raised by tick() after check-in was dropped")
speak.read_waiting(now=m_day + 30)
m_next = at(2026, 12, 16, 9, 5)
fu.add("topic", "Next day topic", now=m_next - 3600)
present(m_next, app_open=True)
ok(not any(r["status"] == "waiting" for r in talk_rows()),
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

# Morning check-in on spring-forward day through REAL presence (08:59 EDT quiet -> blocked; 11:59 EDT -> fires once)
reset()
fu.add("topic", "Spring check-in topic", now=sf_sat)
present(at(2026, 3, 8, 8, 59), app_open=True)
ok(talk_rows() == [], "spring-forward 08:59 EDT is quiet hours (no check-in via real presence)")
present(at(2026, 3, 8, 11, 59), app_open=True)
ok(len(talk_rows()) == 1, "spring-forward 11:59 EDT fires check-in via real presence")
sf_deliv = speak.read_waiting(now=at(2026, 3, 8, 11, 59, 30))
ok(len(sf_deliv) == 1 and "Spring check-in topic" in sf_deliv[0]["topic"],
   "spring-forward check-in delivers topic cleanly")
present(at(2026, 3, 8, 11, 59, 45), app_open=True)
ok(len(talk_rows()) == 1, "spring-forward second app_open does not fire twice")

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

# Fall-back repeated local hour (fold=0 vs fold=1) with custom quiet_end="01:30": check-in fires ONCE, never twice!
reset()
speak.update_settings({"quiet_start": "00:00", "quiet_end": "01:30"})
fu.add("topic", "Fall back check-in", now=at(2026, 10, 31, 12, 0))
fu.add("promise", "Fall back extra promise", due_at="2026-11-01", now=at(2026, 10, 31, 12, 0))
present(at(2026, 11, 1, 1, 29, fold=0), app_open=True)
ok(talk_rows() == [], "fall-back 01:29 EDT (fold=0) still quiet")
present(at(2026, 11, 1, 1, 30, fold=0), app_open=True)
ok(len(talk_rows()) == 1, "fall-back 01:30 EDT (fold=0) queues morning check-in once")
fb_chk = speak.read_waiting(now=at(2026, 11, 1, 1, 31, fold=0))
ok(len(fb_chk) == 1 and "Fall back" in fb_chk[0]["topic"], "fall-back fold=0 check-in delivers")
present(at(2026, 11, 1, 1, 30, fold=1), app_open=True)
ok(len(talk_rows()) == 1, "fall-back repeated 01:30 EST (fold=1) never fires a second check-in")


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

# 2. Next morning 09:10: Jordan opens app -> REAL presence path starts morning check-in, then per-minute tick
routines.NOW = lambda: e2e_day1
taint.NOW = lambda: e2e_day1
present(e2e_day1, app_open=True, headphones=True)
waiting_chk = [r for r in talk_rows() if r["status"] == "waiting"]
tick_e2e = fu.tick(now=e2e_day1 + 60)
ok(len(waiting_chk) == 1 and len(tick_e2e) == 1 and tick_e2e[0]["id"] == e2e_p2_id,
   "E2E: real presence queued morning check-in (covering promise 1 + topic); tick queued remaining promise 2")
ok(speak.context(now=e2e_day1 + 60) == {"waiting": 2, "held": 0, "mode": "speak"},
   "E2E: real talk_queue has 2 waiting items with mode='speak'")

# 3. Jordan mutes promise 2 -> its real talk_queue row is marked 'dropped'
app.handle_post({"action": "mute", "id": e2e_p2_id, "duration": "1d"}, now=e2e_day1 + 70)
ok(speak.context(now=e2e_day1 + 70) == {"waiting": 1, "held": 0, "mode": "speak"},
   "E2E: muting promise 2 drops its real talk_queue row, leaving 1 waiting")

# 4. Rivia reads my_talk_queue() and closes promise 1
told = registry.my_talk_queue()
ok(len(told) == 1 and told[0]["source"] == "reminder" and told[0]["source_id"] == waiting_chk[0]["source_id"]
   and "Email the landlord" in told[0]["topic"] and "Book dentist" in told[0]["topic"],
   "E2E: my_talk_queue builds and returns morning check-in with source='reminder', source_id='followup:<id>'")
ok(registry.call_tool_guarded("close_followup", {"id": e2e_p1_id, "how": "done"})["ok"] is True,
   "E2E: Rivia closes promise 1 as done")
# Verify real SQLite statuses directly
all_q = talk_rows()
ok([r["status"] for r in all_q] == ["told", "dropped"] and all(r["source"] == "reminder" for r in all_q),
   "E2E: real talk_queue table shows ['told', 'dropped'] with source='reminder'")
ok(not taint.is_tainted(e2e_day1 + 80), "E2E: follow-ups with no external invite never tainted Rivia")


# =============================================================================
print("12. T182 #1: First morning open via real presence & turn paths (seeded, restart, already open, sensing off)")
# =============================================================================
# 12a. Fresh context.db (no earlier app_open row) -> real presence starts morning check-in once
reset()
d12 = at(2026, 12, 18, 9, 5)
fu.add("promise", "Call accountant", due_at="2026-12-18", now=d12 - 3600 * 24)
ok(not Path(store.db_path("context/context")).exists(), "12a: no earlier app_open row (fresh context.db)")
st_p, _ = conn_app.handle_presence({"live": False, "audio_on": False, "headphones": True, "app_open": True}, now=d12)
ok(st_p == 200 and len(talk_rows()) == 1, "12a: first-ever app_open=True via handle_presence starts morning check-in")
deliv_12a = speak.read_waiting(now=d12 + 30)
ok(len(deliv_12a) == 1 and "Call accountant" in deliv_12a[0]["topic"], "12a: check-in delivered cleanly")
# Second app_open same morning never fires twice
conn_app.handle_presence({"live": False, "audio_on": False, "headphones": True, "app_open": True}, now=d12 + 60)
ok(len(talk_rows()) == 1, "12a: repeated app_open same morning never starts a second check-in")

# 12b. After a restart whose last stored app_open state in context.db was '1' ("open")
d12_next = at(2026, 12, 19, 9, 5)
fu.add("promise", "Send holiday cards", due_at="2026-12-19", now=d12)
# Simulate full server restart (in-memory state cleared; context.db still holds app_open='1' from yesterday!)
context._accepted = None
routines.clear_presence()
routines.reset_tick_state()
with sqlite3.connect(store.db_path("context/context")) as _cdb:
    last_stored = _cdb.execute("select value from events where signal='app_open' order by at desc, rowid desc limit 1").fetchone()
ok(last_stored == ("1",), "12b: last stored state in context.db before restart is '1' (open)")
conn_app.handle_presence({"live": False, "audio_on": False, "headphones": True, "app_open": True}, now=d12_next)
ok(len([r for r in talk_rows() if r["status"] == "waiting"]) == 1,
   "12b: after restart with stored 'open', first app_open after quiet hours starts morning check-in")
deliv_12b = speak.read_waiting(now=d12_next + 30)
ok(len(deliv_12b) == 1 and "Send holiday cards" in deliv_12b[0]["topic"], "12b: post-restart check-in delivered")

# 12c. App was ALREADY open as quiet hours ended (both heartbeat path AND routines.tick path)
reset()
d12c_q = at(2026, 12, 20, 8, 55)
d12c_a = at(2026, 12, 20, 9, 2)
fu.add("topic", "Review groceries", due_at="2026-12-20", now=d12c_q - 3600)
conn_app.handle_presence({"live": False, "audio_on": False, "headphones": True, "app_open": True}, now=d12c_q)
ok(talk_rows() == [], "12c: app open at 08:55 during quiet hours does not start check-in")
conn_app.handle_presence({"live": False, "audio_on": False, "headphones": True, "app_open": True}, now=d12c_a)
ok(len(talk_rows()) == 1, "12c: app still open at 09:02 (repeated true) starts morning check-in once")
deliv_12c = speak.read_waiting(now=d12c_a + 30)
ok(len(deliv_12c) == 1 and "Review groceries" in deliv_12c[0]["topic"], "12c: heartbeat check-in delivered")

# Also: app opened at 08:59 (quiet hours), quiet hours end at 09:00 while presence TTL still fresh -> routines.tick starts it
reset()
d12d_q = at(2026, 12, 21, 8, 59)
d12d_a = at(2026, 12, 21, 9, 0)
fu.add("promise", "Water ferns", due_at="2026-12-21", now=d12d_q - 3600)
conn_app.handle_presence({"live": False, "audio_on": False, "headphones": True, "app_open": True}, now=d12d_q)
ok(talk_rows() == [], "12c-tick: app open at 08:59 during quiet hours does not start check-in")
routines.tick(now=d12d_a)
ok(len(talk_rows()) == 1 and talk_rows()[0]["topic"] == "Morning check-in",
   "12c-tick: routines.tick at 09:00 starts morning check-in when app was already open as quiet hours ended")
deliv_12d = speak.read_waiting(now=d12d_a + 30)
ok(len(deliv_12d) == 1 and "Water ferns" in deliv_12d[0]["topic"], "12c-tick: check-in delivered")

# 12d. Presence sensing OFF (ctx.presence off, and ctx off): real HTTP GET /phone/v1/turn/context counts as open once
for off_switch in ("ctx.presence", "ctx"):
    reset()
    t_off = at(2026, 12, 22, 9, 15)
    routines.NOW = lambda t=t_off: t
    taint.NOW = lambda t=t_off: t
    fu.add("promise", f"Sensing off ({off_switch})", due_at="2026-12-22", now=t_off - 3600)
    toggles.set_switch(off_switch, False, door="app_button")
    import rivia_server as _rs  # the real server wraps every phone route: that is where a private request is marked
    with TestClient(auth.build_app(extra_routes=[_rs._logged_route(r_, "app_turn", "route.turn")
                                                 for r_ in turn_app.routes()])) as client:
        hdr = {"Authorization": "Bearer " + auth.mint_door_token("app", 1)["token"]}
        # Private turn, preview=1, and HEAD must NOT start the morning check-in
        r_priv = client.get("/phone/v1/turn/context?private=1", headers=hdr)
        r_prev = client.get("/phone/v1/turn/context?preview=1", headers=hdr)
        r_head = client.head("/phone/v1/turn/context", headers=hdr)
        ok(r_priv.status_code == 200 and r_prev.status_code == 200 and r_head.status_code == 200,
           f"12d ({off_switch} off): private, preview and HEAD answered 200")
        ok(talk_rows() == [], f"12d ({off_switch} off): private, preview and HEAD did not start morning check-in")
        # Ordinary (non-private) turn context fetch counts as the open!
        r_norm = client.get("/phone/v1/turn/context", headers=hdr)
        ok(r_norm.status_code == 200 and r_norm.json()["talk"]["waiting"] == 1,
           f"12d ({off_switch} off): ordinary turn context fetch starts morning check-in (waiting=1)")
        got_turn = registry.my_talk_queue()
        ok(len(got_turn) == 1 and f"Sensing off ({off_switch})" in got_turn[0]["topic"],
           f"12d ({off_switch} off): morning check-in delivered via my_talk_queue")
        # Second ordinary turn same morning never starts a second check-in
        fu.add("topic", "Added later same morning", due_at="2026-12-22", now=t_off + 10)
        r_norm2 = client.get("/phone/v1/turn/context", headers=hdr)
        ok(r_norm2.status_code == 200 and r_norm2.json()["talk"]["waiting"] == 0,
           f"12d ({off_switch} off): second ordinary turn same day never starts a second check-in")
        # Even turning presence sensing back ON and sending app_open=True same morning never fires twice
        toggles.set_switch(off_switch, True, door="app_button")
        conn_app.handle_presence({"live": False, "audio_on": False, "headphones": True, "app_open": True}, now=t_off + 60)
        ok(len([r for r in talk_rows() if r["status"] == "waiting"]) == 0,
           f"12d ({off_switch} off->on): still never fires a second check-in the same day")


# =============================================================================
print("13. T182 #2: Check-in built at delivery; mute/done/drop/delete remove from waiting; raises counted at delivery")
# =============================================================================
# 13a. Muting P1 before delivery removes P1 from delivered check-in; T1 still delivered; P1 raise_count stays 0
reset()
d13 = at(2026, 12, 15, 9, 10)
p_13 = fu.add("promise", "Fix leaky faucet", due_at="2026-12-15", now=d13 - 3600)
t_13 = fu.add("topic", "Plan weekend hike", due_at="2026-12-15", now=d13 - 3600)
present(d13, app_open=True)
ok(len(talk_rows()) == 1 and talk_rows()[0]["topic"] == "Morning check-in",
   "13a: queued check-in holds placeholder, not baked text")
ok(all(x["raised_count"] == 0 for x in fu.list_followups(now=d13 + 5)),
   "13a: queueing check-in does NOT increment raised_count before delivery")
fu.mute_item(p_13["id"], "1d", now=d13 + 10)
ok(speak.context(now=d13 + 15)["waiting"] == 1, "13a: check-in still waiting because topic T1 remains")
got_13a = speak.read_waiting(now=d13 + 20)
ok(len(got_13a) == 1 and "Plan weekend hike" in got_13a[0]["topic"] and "Fix leaky faucet" not in got_13a[0]["topic"],
   "13a: delivered check-in omits muted P1 and includes active T1")
by_id_13a = {x["id"]: x for x in fu.list_followups(now=d13 + 25)}
ok(by_id_13a[p_13["id"]]["raised_count"] == 0 and by_id_13a[t_13["id"]]["raised_count"] == 1,
   "13a: raise counted only for delivered T1, not muted P1")

# 13b. Each of mute, done, drop, delete on the ONLY item in a waiting check-in drops the check-in & says nothing
for mut_name, mut_fn in (
    ("mute", lambda fid, ts: fu.mute_item(fid, "1d", now=ts)),
    ("done", lambda fid, ts: fu.close(fid, "done", now=ts)),
    ("drop", lambda fid, ts: fu.close(fid, "drop", now=ts)),
    ("delete", lambda fid, ts: fu.delete(fid, now=ts)),
):
    reset()
    item_only = fu.add("promise", f"Only promise ({mut_name})", due_at="2026-12-15", now=d13 - 3600)
    present(d13, app_open=True)
    ok(speak.context(now=d13 + 5)["waiting"] == 1, f"13b ({mut_name}): check-in waiting before mutation")
    mut_fn(item_only["id"], d13 + 10)
    ok(speak.context(now=d13 + 15) == {"waiting": 0, "held": 0, "mode": "wait"},
       f"13b ({mut_name}): mutating sole item drops waiting check-in (waiting=0)")
    ok(speak.read_waiting(now=d13 + 20) == [], f"13b ({mut_name}): my_talk_queue says nothing when nothing left")

# 13c. Muting kind 'checkin' drops waiting check-in and loses nothing (one-time topic still fires via tick)
reset()
t_13c = fu.add("topic", "Never lose this topic", due_at="2026-12-15", now=d13 - 3600)
present(d13, app_open=True)
ok(speak.context(now=d13 + 5)["waiting"] == 1, "13c: check-in waiting")
fu.mute_kind("checkin", "1d", now=d13 + 10)
ok(speak.context(now=d13 + 15) == {"waiting": 0, "held": 0, "mode": "wait"},
   "13c: muting checkin kind drops waiting check-in")
ok(fu.list_followups(now=d13 + 15)[0]["raised_count"] == 0, "13c: topic raise_count still 0 after check-in dropped")
present(d13 + 20)
ok(len(fu.tick(now=d13 + 20)) == 1, "13c: tick still raises the topic after check-in was dropped")


# =============================================================================
print("14. T182 #3: Delivery-time checks (speak.on_own, mute, checkin_on, quiet/driving vs he starts talk, cal gap)")
# =============================================================================
reset()
d14 = at(2026, 12, 15, 23, 20)
p_14 = fu.add("promise", "Pack charger", due_at="2026-12-15", now=d14 - 3600)
present(d14, headphones=False)
ok(len(fu.tick(now=d14)) == 1, "14a: promise queued before quiet hours")
ok(speak.context(now=d14) == {"waiting": 1, "held": 0, "mode": "notify"}, "14a: notify allowed at 23:20")
# Turn speak.on_own OFF -> stops BOTH notification and my_talk_queue
toggles.set_switch("speak.on_own", False, door="app_button")
ok(speak.context(now=d14 + 10) == {"waiting": 0, "held": 0, "mode": "wait"}, "14a: speak.on_own off stops notification")
ok(speak.read_waiting(now=d14 + 10) == [], "14a: speak.on_own off stops my_talk_queue")
toggles.set_switch("speak.on_own", True, door="app_button")
# Quiet hours start (23:35) -> stops notification (mode=wait), yet he starting chat still delivers via my_talk_queue!
d14_quiet = at(2026, 12, 15, 23, 35)
present(d14_quiet, headphones=False)
ok(speak.context(now=d14_quiet) == {"waiting": 1, "held": 0, "mode": "wait"},
   "14a: quiet hours stop notification (mode=wait)")
got_14q = speak.read_waiting(now=d14_quiet)
ok(len(got_14q) == 1 and got_14q[0]["topic"] == "Pack charger",
   "14a: if he starts the talk himself during quiet hours, my_talk_queue still brings waiting item up")

# Driving stops notification, yet my_talk_queue still brings waiting item up when he starts talk
reset()
d14_drv = at(2026, 12, 15, 14, 0)
fu.add("topic", "Oil change", due_at="2026-12-15", now=d14_drv - 3600)
present(d14_drv, headphones=False)
ok(len(fu.tick(now=d14_drv)) == 1, "14b: topic queued while stationary")
with patch.object(context, "current", return_value={"motion": {"type": "in_vehicle", "since": d14_drv}}):
    present(d14_drv + 60, headphones=False, audio_on=False)
    ok(speak.context(now=d14_drv + 60) == {"waiting": 1, "held": 0, "mode": "wait"},
       "14b: driving without headphones/audio stops notification")
    got_14d = speak.read_waiting(now=d14_drv + 60)
    ok(len(got_14d) == 1 and got_14d[0]["topic"] == "Oil change",
       "14b: my_talk_queue still brings waiting item up when he starts the talk")

# Direct DB flip of checkin_on=False (bypassing update_settings) still caught at delivery (context + my_talk_queue)
reset()
d14_m = at(2026, 12, 16, 9, 10)
p_14c = fu.add("promise", "Sign permission slip", due_at="2026-12-16", now=d14_m - 3600)
present(d14_m, app_open=True, headphones=False)
ok(speak.context(now=d14_m + 5) == {"waiting": 1, "held": 0, "mode": "notify"}, "14c: check-in ready to notify")
with sqlite3.connect(routines.db_path()) as _c:
    _c.execute("insert or replace into meta(key, value) values(?, 'False')", (fu._META_CHECKIN_ON,))
ok(speak.context(now=d14_m + 10) == {"waiting": 0, "held": 0, "mode": "wait"},
   "14c: checkin_on=False rechecked at notification time")
ok(speak.read_waiting(now=d14_m + 10) == [], "14c: checkin_on=False rechecked at my_talk_queue delivery")
ok(fu.list_followups(now=d14_m + 15)[0]["raised_count"] == 0, "14c: dropped check-in did not count promise raise")

# Gap during background calendar read: presence changes to DND while calendar read is in flight -> not queued!
reset()
cal_started = threading.Event()
cal_release = threading.Event()


def _blocking_cal(name, args=None, **kw):
    cal_started.set()
    cal_release.wait(timeout=5.0)
    return {"ok": True, "events": [{"title": "Standup", "start": "2026-12-16T10:00:00-05:00", "all_day": False}]}


with patch.object(toggles, "runs", side_effect=lambda sw: True), \
        patch.object(registry, "call_tool_guarded", side_effect=_blocking_cal):
    present(d14_m, app_open=True)
    ok(cal_started.wait(timeout=3.0), "14d: background calendar thread started")
    # While calendar read is in flight, Jordan turns on DND
    present(d14_m + 1, app_open=True, dnd=True)
    cal_release.set()
    ok(fu.wait_background(timeout=5.0), "14d: background calendar thread finished")
    ok(talk_rows() == [], "14d: presence changed to DND during calendar read -> check-in NOT queued")


# =============================================================================
print("15. T182 #4: Per-date daily counters, date read inside write tx, TWO PROCESSES around midnight")
# =============================================================================
reset()
# 15a. Delayed yesterday add after today already started NEVER resets today's count (two real OS processes)
t_yest = at(2026, 12, 15, 23, 59, 59)
t_today = at(2026, 12, 16, 0, 0, 1)
# Seed DB schema cleanly
fu.add("topic", "Seed", now=t_yest - 60)

worker_code = (
    "import json, sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "import _paths; _paths.add_code_to_path()\n"
    "import rivia_followups as fu\n"
    "mode = sys.argv[2]\n"
    "if mode == 'add_many':\n"
    "    ts = float(sys.argv[3]); n = int(sys.argv[4]); tag = sys.argv[5]\n"
    "    oks = sum(1 for i in range(n) if fu.tool_track_promise(f'{tag}-{i}', now=ts)['ok'])\n"
    "    print(json.dumps({'ok': oks}))\n"
    "elif mode == 'add_live_clock':\n"
    "    # Returns yesterday until flag file appears, then today: proves add() reads date INSIDE begin immediate!\n"
    "    import os, rivia_routines as routines\n"
    "    t0, t1, flag = float(sys.argv[3]), float(sys.argv[4]), sys.argv[5]\n"
    "    routines.NOW = lambda: t1 if os.path.exists(flag) else t0\n"
    "    print('ready', flush=True)\n"
    "    r = fu.tool_track_promise('Across midnight', now=None)\n"
    "    print(json.dumps({'ok': r['ok'], 'created_at': r.get('item', {}).get('created_at')}), flush=True)\n"
    "elif mode == 'checkin_race':\n"
    "    import rivia_routines as routines, time as _t\n"
    "    ts = float(sys.argv[3]); go = float(sys.argv[4])\n"
    "    while _t.time() < go: _t.sleep(0.01)\n"
    "    routines.set_presence(False, False, door='app_button', now=ts, headphones=True, app_open=True)\n"
    "    print('done')\n"
)
tests_dir = str(Path(__file__).resolve().parent)

# 15a-i: Hold BEGIN IMMEDIATE across midnight while subprocess waits, then release: date is read INSIDE write tx!
midnight_flag = os.path.join(TMP, "midnight.flag")
if os.path.exists(midnight_flag):
    os.remove(midnight_flag)
blocker_mid = sqlite3.connect(routines.db_path(), isolation_level=None)
blocker_mid.execute("begin immediate")
p_live = subprocess.Popen(
    [sys.executable, "-c", worker_code, tests_dir, "add_live_clock", repr(t_yest), repr(t_today), midnight_flag],
    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
)
ready_line = p_live.stdout.readline().strip()
ok(ready_line == "ready", "15a: child process ready before entering write transaction")
_time.sleep(0.15)  # child is now past pre-lock validation and blocked on begin immediate
Path(midnight_flag).write_text("crossed", encoding="utf-8")
blocker_mid.execute("commit")
blocker_mid.close()
out_live, err_live = p_live.communicate(timeout=15)
res_live = json.loads(out_live.strip())
ok(p_live.returncode == 0 and res_live["ok"] is True and res_live["created_at"] == t_today,
   "15a: blocked add reads timestamp & date inside write transaction (got today): %s" % res_live)
ok(fu.screen(now=t_today)["caps"]["rivia_added_today"] == 1,
   "15a: today's counter is 1 after across-midnight write")

# 15a-ii: Two real processes racing: Proc A writes late yesterday (Dec 15) + today (Dec 16), Proc B writes today (Dec 16)
p_yest_late = subprocess.Popen(
    [sys.executable, "-c", worker_code, tests_dir, "add_many", repr(t_yest), "5", "yest"],
    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
)
p_tod_a = subprocess.Popen(
    [sys.executable, "-c", worker_code, tests_dir, "add_many", repr(t_today), "10", "todA"],
    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
)
p_tod_b = subprocess.Popen(
    [sys.executable, "-c", worker_code, tests_dir, "add_many", repr(t_today + 1), "10", "todB"],
    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
)
o_y, _ = p_yest_late.communicate(timeout=20)
o_a, _ = p_tod_a.communicate(timeout=20)
o_b, _ = p_tod_b.communicate(timeout=20)
y_ok = json.loads(o_y.strip())["ok"]
a_ok = json.loads(o_a.strip())["ok"]
b_ok = json.loads(o_b.strip())["ok"]
# Today already had 1 from 15a-i, so across both today processes AT MOST 9 more (total 10) may succeed!
ok(y_ok == 5 and (1 + a_ok + b_ok) == 10,
   "15b: two processes racing across midnight: yesterday=%d, today total=%d (exact 10 cap, never reset)" % (y_ok, 1 + a_ok + b_ok))
ok(fu.screen(now=t_yest)["caps"]["rivia_added_today"] == 5
   and fu.screen(now=t_today)["caps"]["rivia_added_today"] == 10,
   "15b: per-date rows preserve both yesterday (5) and today (10) independently")

# 15c: Two real processes racing on morning check-in at the same instant -> exactly ONE check-in queued!
reset()
t_race = at(2026, 12, 23, 9, 5)
fu.add("promise", "Race promise", due_at="2026-12-23", now=t_race - 3600)
go_at = _time.time() + 0.4
pr1 = subprocess.Popen(
    [sys.executable, "-c", worker_code, tests_dir, "checkin_race", repr(t_race), repr(go_at)],
    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
)
pr2 = subprocess.Popen(
    [sys.executable, "-c", worker_code, tests_dir, "checkin_race", repr(t_race), repr(go_at)],
    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
)
pr1.communicate(timeout=20)
pr2.communicate(timeout=20)
ok(pr1.returncode == 0 and pr2.returncode == 0 and len(talk_rows()) == 1,
   "15c: two processes racing on morning app_open queue exactly 1 check-in (got %d)" % len(talk_rows()))


# =============================================================================
print("16. T182 #5: Non-blocking background calendar read, routines tick order, 1s DB wait & next-minute retry")
# =============================================================================
# 16a. Real HTTP POST /phone/v1/turn/presence returns immediately while calendar read is blocked on an Event
reset()
t16 = at(2026, 12, 24, 9, 10)
routines.NOW = lambda: t16
taint.NOW = lambda: t16
cal_gate = threading.Event()
cal_entered = threading.Event()


def _slow_cal(name, args=None, **kw):
    cal_entered.set()
    cal_gate.wait(timeout=5.0)
    return {
        "ok": True,
        "events": [{"title": "Flight check-in", "start": "2026-12-24T14:00:00-05:00", "all_day": False}],
    }


trig_fired = []
fake_trig = types.SimpleNamespace(on_event=lambda ev, now: trig_fired.append((ev["signal"], _time.monotonic())))
# Seed headphones=False first so the presence batch has a real trigger event alongside app_open=True
present(t16 - 30, app_open=False, headphones=False)
with TestClient(auth.build_app(extra_routes=conn_app.routes())) as client, \
        patch.object(toggles, "runs", side_effect=lambda sw: True), \
        patch.object(registry, "call_tool_guarded", side_effect=_slow_cal), \
        patch.dict(sys.modules, {"rivia_triggers": fake_trig}):
    hdr = {"Authorization": "Bearer " + auth.mint_door_token("app", 1)["token"]}
    t_req0 = _time.monotonic()
    resp_p = client.post(
        conn_app.PRESENCE_PATH,
        headers=hdr,
        json={"live": False, "audio_on": False, "headphones": True, "app_open": True},
    )
    req_elapsed = _time.monotonic() - t_req0
    ok(resp_p.status_code == 200 and req_elapsed < 0.8,
       "16a: POST /phone/v1/turn/presence returned in %.3fs without waiting on calendar" % req_elapsed)
    ok(cal_entered.wait(timeout=3.0), "16a: calendar read is running in background thread")
    ok(any(sig == "headphones" for sig, _ in trig_fired),
       "16a: trigger event in the same presence batch was dispatched immediately, never delayed by calendar")
    cal_gate.set()
    ok(fu.wait_background(timeout=5.0), "16a: background calendar thread completed cleanly")
    got_16a = speak.read_waiting(now=t16 + 10)
    ok(len(got_16a) == 1 and "Flight check-in at 2:00 PM" in got_16a[0]["topic"],
       "16a: background calendar check-in queued and delivered after presence reply")

# 16b. Follow-up tick runs AFTER the ordinary routine scheduler inside routines.tick()
reset()
t16b = at(2026, 12, 24, 10, 0)
call_seq = []
rdir = Path(tempfile.mkdtemp(dir=TMP, prefix="r-ord-"))
rfolder = rdir / "morning_check"
rfolder.mkdir()
(rfolder / "routine.json").write_text(json.dumps({
    "name": "morning_check",
    "label": "Morning check",
    "summary": "Check tools",
    "version": "1.0.0",
    "connector": None,
    "author": "claude-code",
    "schedule": {"daily_at": "10:00"},
    "runs": {"type": "tool", "tool": "my_tools", "args": {}},
}), encoding="utf-8")
routines.load_routines(str(rdir))
orig_exec = routines._execute_routine
orig_fu_tick = fu.tick


def _spy_exec(rec, **kw):
    call_seq.append("routine")
    return {"status": "ok", "calls": [], "deferred": None}


def _spy_fu_tick(now=None):
    call_seq.append("followups")
    return orig_fu_tick(now=now)


try:
    with patch.object(routines, "_is_enabled", return_value=True), \
            patch.object(routines, "_execute_routine", side_effect=_spy_exec), \
            patch.object(fu, "tick", side_effect=_spy_fu_tick):
        routines.tick(now=t16b)
finally:
    routines.load_routines(tempfile.mkdtemp(dir=TMP, prefix="r-empty-"))
ok(call_seq == ["routine", "followups"],
   "16b: ordinary routine scheduler runs BEFORE rivia_followups.tick (%r)" % (call_seq,))

# 16c. Short 1-second database wait on busy lock + retry next minute
reset()
t16c = at(2026, 12, 24, 11, 0)
fu.add("topic", "Retry next minute topic", due_at="2026-12-24", now=t16c - 3600)
present(t16c)
blocker = sqlite3.connect(routines.db_path(), isolation_level=None)
blocker.execute("begin immediate")
t_wait0 = _time.monotonic()
try:
    busy_res = fu.tick(now=t16c)
finally:
    busy_elapsed = _time.monotonic() - t_wait0
    blocker.execute("rollback")
    blocker.close()
ok(busy_res == [] and 0.8 <= busy_elapsed <= 3.0,
   "16c: tick gave up cleanly after ~1s DB busy wait (%.2fs, not 10s)" % busy_elapsed)
ok(talk_rows() == [], "16c: nothing queued while DB was busy")
present(t16c + 60)
retry_res = fu.tick(now=t16c + 60)
ok(len(retry_res) == 1 and retry_res[0]["topic"] == "Retry next minute topic",
   "16c: next minute's tick retried and queued the topic cleanly")


# =============================================================================
print("17. T182 #6 & Restart: DB openers close on schema error; restart between queueing and delivery")
# =============================================================================
# 17a. Both rivia_followups._open_rw and rivia_routines._open_rw close the connection if executescript fails
reset()


class _FailingConn:
    def __init__(self):
        self.closed = False

    def executescript(self, sql):
        raise sqlite3.OperationalError("simulated schema setup failure")

    def close(self):
        self.closed = True


fake_c1 = _FailingConn()
err_c1 = None
with patch.object(routines, "_open_rw", return_value=fake_c1):
    try:
        fu._open_rw()
    except sqlite3.OperationalError as e:
        err_c1 = e
ok(err_c1 is not None and fake_c1.closed is True,
   "17a: rivia_followups._open_rw closes connection when schema setup fails")

fake_c2 = _FailingConn()
err_c2 = None
with patch.object(sqlite3, "connect", return_value=fake_c2):
    try:
        routines._open_rw()
    except sqlite3.OperationalError as e:
        err_c2 = e
ok(err_c2 is not None and fake_c2.closed is True,
   "17a: rivia_routines._open_rw closes connection when schema setup fails")

# 17b. Full restart between queueing and delivery (calendar + promise + topic + post-restart mute)
reset()
t17 = at(2026, 12, 25, 9, 10)
p_17 = fu.add("promise", "Wrap gifts", due_at="2026-12-25", now=t17 - 3600)
t_17 = fu.add("topic", "Call family", due_at="2026-12-25", now=t17 - 3600)
with patch.object(toggles, "runs", side_effect=lambda sw: True), \
        patch.object(registry, "call_tool_guarded", side_effect=_fake_call_tool_guarded):
    present(t17, app_open=True)
    ok(fu.wait_background(timeout=5.0), "17b: check-in queued with calendar before restart")
ok(len(talk_rows()) == 1 and talk_rows()[0]["status"] == "waiting", "17b: check-in persisted in routines.db")

# Simulate full server restart between queueing and delivery
context._accepted = None
routines.clear_presence()
routines.reset_tick_state()
taint.clear()
with fu._BG_LOCK:
    fu._CHECKIN_IN_FLIGHT.clear()

# After restart: re-opening app same morning must NOT queue a second check-in
present(t17 + 120, app_open=True)
ok(len(talk_rows()) == 1, "17b: after restart, app_open same morning does not queue a second check-in")
# After restart: muting promise removes it from the waiting check-in before delivery
fu.mute_item(p_17["id"], "1d", now=t17 + 150)
# After restart: delivering via my_talk_queue builds live check-in from SQLite (calendar + topic, no muted promise)
with patch.object(routines, "NOW", return_value=t17 + 180):
    got_17 = registry.my_talk_queue()
ok(len(got_17) == 1 and "Dentist appointment at 10:30 AM" in got_17[0]["topic"]
   and "Call family" in got_17[0]["topic"] and "Wrap gifts" not in got_17[0]["topic"],
   "17b: after restart, delivered check-in keeps persisted calendar + active topic and omits muted promise")
ok(got_17[0]["untrusted"] == 1 and taint.is_tainted(t17 + 180),
   "17b: untrusted calendar flag survived restart and tainted on delivery")
by_id_17 = {x["id"]: x for x in fu.list_followups(now=t17 + 200)}
ok(by_id_17[p_17["id"]]["raised_count"] == 0 and by_id_17[t_17["id"]]["raised_count"] == 1,
   "17b: post-restart delivery counted only delivered topic (1), not muted promise (0)")


# =============================================================================
print("18. \"Forget about X\" also counts for what she brings up (phone routes, her own tool, restarts)")
# =============================================================================
from _life import Life  # noqa: E402

add = lambda text, **more: ["tap", "followups", dict(action="add", text=text, **more)]  # noqa: E731
QUEUE = ["tool", "my_talk_queue"]
told = lambda answer: sorted(r["topic"] for r in answer["result"])  # noqa: E731
KILN_TOPIC, KILN_PROMISE, CHOIR = "Ask how the kiln is going", "Order shelves for the kiln", "Choir on Sunday"
KILN_LINE, KILN_MAIL, SCARF = "It reached 900 degrees", "Priya wrote about the kiln shelves", "Your scarf pattern is ready"

# 18a. already waiting in the queue: topics, a promise, and lines other parts of her put there
life = Life(False)
*_, queued, before, forget = life.sit(
    add(KILN_TOPIC, every_days=3), add(CHOIR), add(KILN_PROMISE, kind="promise", due_date="2026-12-14"),
    ["queue", KILN_LINE, "Kiln watch", "routine", "n1"], ["queue", SCARF, "research you asked for finished", "routine", "n2"],
    ["queue", KILN_MAIL, "trigger: mail", "reminder", "trigger:1"], ["phone", {}], ["minute"], ["turn", "A", "How warm is it?"],
    ["turn", "A", "Forget about the kiln."], clock="2026-12-14 13:00")
ok(len(queued) == 3 and before["talk"]["waiting"] == 6, "18a: three from his list and three other lines wait")
ok(forget["talk"]["waiting"] == 2, "18a: from the reply to his forget on, only the two that have nothing to do with it count")
said, _, minute, turn, page = life.sit(QUEUE, ["phone", {}], ["minute"], ["turn", "B", "And now?"], ["page", "followups"],
                                       clock="2026-12-14 13:10")
ok(told(said) == sorted([CHOIR, SCARF]), "18a: after a restart she tells only those two: %r" % told(said))
ok(minute == [] and turn["talk"] == {"waiting": 0, "held": 0, "mode": "wait"}, "18a: and nothing more is brought up")
ok({i["text"]: (i["status"], i["raised_count"]) for i in page["items"]} == {
    KILN_TOPIC: ("active", 0), KILN_PROMISE: ("active", 0), CHOIR: ("active", 1)}, "18a: his list is as it was: nothing deleted, closed or counted")
back, said, page = life.sit(["turn", "A", "Remember the kiln, I do want to fire it."], QUEUE, ["page", "followups"], clock="2026-12-14 15:00")
ok(back["talk"]["waiting"] == 4 and told(said) == sorted([KILN_TOPIC, KILN_PROMISE, KILN_LINE, KILN_MAIL]),
   "18a: his remember brings all of it back: %r" % told(said))
ok({i["text"]: i["raised_count"] for i in page["items"]} == {KILN_TOPIC: 1, KILN_PROMISE: 1, CHOIR: 1}, "18a: and only now it counts as raised")

# 18b. due, but not in the queue yet: the per-minute timer leaves it alone, and it takes none of the day's four
life = Life(False)
life.sit(*[add("Kiln shelf %d" % n) for n in range(4)], add(CHOIR), ["turn", "A", "Forget about the kiln."], clock="2026-12-14 13:00")
_, minute, _, later = life.sit(["phone", {}], ["minute"], add("Kiln: ask me about the glaze"), ["minute"], clock="2026-12-14 13:10")
ok(minute == [CHOIR], "18b: after a restart only the other one is brought up: %r" % minute)
ok(later == ["Kiln: ask me about the glaze"], "18b: what he puts on the list after he asked isn't covered by it: %r" % later)
_, _, minute = life.sit(["turn", "A", "Remember the kiln."], ["phone", {}], ["minute"], clock="2026-12-14 14:00")
ok(minute == ["Kiln shelf 0", "Kiln shelf 1"], "18b: remembered: they come, up to the day's four: %r" % minute)

# 18c. the morning check-in is put together without it
life = Life(False)
life.sit(add(KILN_TOPIC), add(CHOIR), add(KILN_PROMISE, kind="promise", due_date="2026-12-15"), clock="2026-12-14 20:00")
_, _, turn = life.sit(["turn", "A", "Forget about the kiln."], ["phone", {"app_open": True}], ["turn", "A", "Good morning"], clock="2026-12-15 09:10")
said, = life.sit(QUEUE, clock="2026-12-15 09:12")
ok(turn["talk"]["waiting"] == 1 and told(said) == ["Morning check-in: Topic: %s" % CHOIR], "18c: the check-in has the rest: %r" % told(said))
life = Life(False)
life.sit(add(KILN_TOPIC), clock="2026-12-14 20:00")
_, _, turn, said = life.sit(["turn", "A", "Forget about the kiln."], ["phone", {"app_open": True}], ["turn", "A", "Good morning"], QUEUE,
                            clock="2026-12-15 09:10")
_, _, minute = life.sit(["turn", "A", "Remember the kiln."], ["phone", {}], ["minute"], clock="2026-12-15 09:20")
ok(turn["talk"]["waiting"] == 0 and told(said) == [] and minute == [KILN_TOPIC], "18c: nothing else to say: no check-in, and it's not lost")

# 18d. the calendar's part of a check-in too
reset()
import rivia_memory as memory  # noqa: E402
t18 = at(2026, 12, 26, 9, 10)
fu.add("topic", "Call family", due_at="2026-12-26", now=t18 - 3600)
with patch.object(toggles, "runs", side_effect=lambda sw: True), \
        patch.object(registry, "call_tool_guarded", side_effect=_fake_call_tool_guarded):
    present(t18, app_open=True)
    ok(fu.wait_background(timeout=5.0), "18d: check-in queued with calendar")
con18 = memory.today_open()
con18.execute("insert into events(at, day, kind, chat_id, message_id, text, text_hash, meta, logged_at) values "
              "(?,'2026-12-26','message','A','f18','Forget about the dentist.','x','{}',?)", (t18 + 30, t18 + 30))
with patch.object(routines, "NOW", return_value=t18 + 60):
    got_18 = registry.my_talk_queue()
ok([g["topic"] for g in got_18] == ["Morning check-in: Topic: Call family"], "18d: without the dentist: %r" % got_18)
con18.execute("delete from events where message_id='f18'")
con18.close()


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
