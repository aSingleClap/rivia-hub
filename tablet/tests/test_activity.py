"""T160: the one activity view (core/rivia_activity.py, doors/rivia_activity_app.py).
    python test_activity.py
Everything runs on a throwaway RIVIA_DIR."""
import json
import os
import sqlite3
import sys
import tempfile
from datetime import datetime
from unittest.mock import patch

TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
os.environ.update(
    HOME=TMP,
    RIVIA_DIR=TMP,
    RIVIA_HOME=TMP,
    RIVIA_DOTDIR=DOT,
    RIVIA_DB=os.path.join(TMP, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(TMP, "admin.token"),
    RIVIA_TRUST_KILL="0",
)
os.environ.pop("RIVIA_CONNECTORS_DIR", None)
os.environ.pop("RIVIA_APPS_DIR", None)

import _paths  # noqa: E402  tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()

import rivia_activity as act  # noqa: E402
import rivia_activity_app as app  # noqa: E402
import rivia_agent_jobs as agent_jobs  # noqa: E402
import rivia_approval_feed as feed  # noqa: E402
import rivia_builder as builder  # noqa: E402
import rivia_connectors as connectors  # noqa: E402
import rivia_routines as rt  # noqa: E402
import rivia_store as store  # noqa: E402
import rivia_time as rtime  # noqa: E402
import rivia_triggers as trg  # noqa: E402

ALL_SOURCES = act._SOURCE_FUNCS
act._SOURCE_FUNCS = tuple(x for x in ALL_SOURCES if x[0] != "reminder")   # the reminder read has its own section (10)

FAILED = 0
CHECKS = 0
SECRET = "SECRET-PLANT-9f3a"   # planted in fields that must stay hidden
NAME = "NAME-SHOWN"            # planted in names the owner sees
DAY = 86400


def ok(cond, label):
    global FAILED, CHECKS
    CHECKS += 1
    if cond:
        print("  ok ·", label)
    else:
        print("FAIL ·", label)
        FAILED += 1


def ny(y, mo, d, h=0, mi=0, s=0):
    return datetime(y, mo, d, h, mi, s, tzinfo=rtime.TZ).timestamp()


NOW = ny(2026, 12, 22, 12, 0)
LIVE = {"on": True}


def files():
    return sorted(f for f in os.listdir(TMP) if f.endswith(".db") or f.endswith("-journal")) + \
        (sorted(os.listdir(os.path.join(TMP, "context"))) if os.path.isdir(os.path.join(TMP, "context")) else [])


def rm_all():
    for name in ("routines.db", "builder.db", "core.db", "auth.db"):
        path = os.path.join(TMP, name)
        if os.path.exists(path):
            os.remove(path)
    ctx = os.path.join(TMP, "context", "triggers.db")
    if os.path.exists(ctx):
        os.remove(ctx)


def fake_status(*recs):
    return patch.object(rt, "hub_status", lambda now=None: list(recs))


def fake_loaded(*recs):
    return patch.object(rt, "loaded_routines", lambda: [dict(name=n, label=l, summary="", connector=None, version=1)
                                                        for n, l in recs])


def seed_routines():
    con = rt._open_rw()
    con.executescript(agent_jobs.SCHEMA)
    return con


def seed_builder():
    con = builder._open_rw()
    return con


def add_request(con, status, at, decided=None, note=SECRET):
    con.execute("insert into requests(at, body_json, status, gate1_json, gate2_json, decided_at, note) "
                "values(?,?,?,?,?,?,?)", (at, json.dumps({"goal": NAME + " blueprint"}), status, json.dumps({"problems": [SECRET]}),
                                          "[]", decided, note))


def main():
    # ---- 1. every source empty: no files at all, nothing created ----
    rm_all()
    before = files()
    with patch.object(trg, "is_on", lambda: True), fake_status(), fake_loaded():
        v = act.view(NOW)
    ok(v["ok"] and v["waiting"] == [] and v["running"] == [] and v["scheduled"] == [] and v["done"] == [], "empty view")
    ok(v["unavailable"] == [] and v["counts"] == {"waiting": 0, "running": 0, "scheduled": 0, "done": 0, "badge": 0},
       "empty counts, nothing unavailable")
    ok(files() == before == [], "a missing database is not created: %s" % files())
    ok(not os.path.exists(os.path.join(TMP, "context")), "no context folder created")
    status, reply = app.handle_get(now=NOW)
    ok(status == 200 and reply["ok"], "handle_get 200")
    status, reply = app.handle_get(door="rivia", now=NOW)
    ok(status == 403 and reply["code"] == "not_allowed", "Rivia's door is refused (app only)")
    ok(files() == [], "still nothing created after the route")

    # ---- 2. full: one of everything ----
    rm_all()
    con = seed_builder()
    add_request(con, "checked", NOW - 500)
    add_request(con, "needs_jordan", NOW - 400)
    add_request(con, "approved", NOW - 300, NOW - 200)   # not waiting, not in the badge: under Running until it is built
    add_request(con, "declined", NOW - 300, NOW - 200)
    add_request(con, "imported", NOW - 300, NOW - 100)
    add_request(con, "done", NOW - 9 * 86400, NOW - 50)
    add_request(con, "done", NOW - 9 * 86400, NOW - 8 * 86400)   # built more than a week ago
    con.commit()
    con.close()
    con = seed_routines()
    ins = ("insert into jobs(kind,name,steps_json,limits_json,status,created,by,approved_at,why) "
           "values('goal',?,?,?,?,?,?,?,?)")
    rows = [("pending", NOW - 1000), ("paused", NOW - 900), ("running", NOW - 800), ("waiting", NOW - 700),
            ("ready", NOW - 600), ("done", NOW - 500), ("stopped", NOW - 400), ("declined", NOW - 300)]
    for st, at in rows:
        cur = con.execute(ins, (NAME + " goal " + st, "[]", "{}", st, at, "jordan", at, SECRET))
        con.execute("insert into job_runs(job_id,at,step,tool,status) values(?,?,?,?,?)",
                    (cur.lastrowid, at + 10, 0, SECRET, "ok"))
    con.execute("insert into jobs(kind,name,steps_json,limits_json,status,created,by) values"
                "('routine',?,'[]','{}','done',?,'jordan')", (SECRET, NOW - 100))
    aj = ("insert into agent_jobs(created,by,agent,kind,goal,targets_json,capabilities_json,status,started_at,finished_at) "
          "values(?,?,?,?,?,?,?,?,?,?)")
    for st, fin in (("waiting_jordan", None), ("running", None), ("queued", None), ("done", NOW - 200),
                    ("failed", NOW - 100), ("declined", None)):
        con.execute(aj, (NOW - 3000, "jordan" if st == "waiting_jordan" else "rivia", "codex", "code",
                         NAME + " job " + st + "\n" + SECRET, "[]", "[]", st,
                      NOW - 2900, fin))
    con.execute("update agent_jobs set answer=?, risk_json=?, usage_json=?", (SECRET, json.dumps({"x": SECRET}), SECRET))
    con.execute(aj, (NOW - 3000, "rivia", SECRET, SECRET, "", "[]", "[]", "waiting_jordan", None, None))
    con.execute("insert into runs(name,due_at,started,finished,status) values('daily_brief','a',?,?,'ok')",
                (NOW - 50, NOW - 40))
    con.execute("insert into runs(name,due_at,started,finished,status) values('daily_brief','b',?,?,'failed')",
                (NOW - 60, NOW - 30))
    con.execute("insert into runs(name,due_at,started,finished,status) values('daily_brief','c',?,?,'missed')",
                (NOW - 80, NOW - 70))
    con.execute("insert into runs(name,due_at,started,finished,status) values('daily_brief','old',?,?,'ok')",
                (NOW - 9 * DAY, NOW - 9 * DAY))
    con.execute("insert into notes(at,routine,text) values(?,?,?)", (NOW, "daily_brief", SECRET))
    con.close()
    con = store.connect("core", connectors.PENDING_SCHEMA)
    ins = ("insert into connector_pending(id,connector,tool,args_json,summary,created_at,expires_at,state) "
           "values(?,?,?,?,?,?,?,?)")
    con.execute(ins, ("p1", "gmail", "send", json.dumps({"body": SECRET}), SECRET, NOW - 300, NOW + 300, "pending"))
    con.execute(ins, ("p2", "gmail", "send", "{}", SECRET, NOW - 900, NOW - 10, "pending"))      # expired
    con.execute(ins, ("p3", "gmail", "send", "{}", SECRET, NOW - 900, NOW + 10, "confirmed"))    # decided
    con.execute(ins, ("p4", SECRET + " !", "send", "{}", SECRET, NOW - 200, NOW + 300, "pending"))  # bad connector name
    con.close()
    tcon = trg._open()
    tins = ("insert into triggers(name,when_kind,\"when\",then_text,author,status,cooldown_s,created_at,armed_at) "
            "values(?,?,?,?,?,?,?,?,?)")
    tcon.execute(tins, (NAME + " at home", "time", json.dumps({"days": list(trg.DAYS), "at": "09:00"}), SECRET,
                        "jordan", "active", 3600, NOW - 5000, NOW - 5000))
    tcon.execute(tins, (NAME + " trig2", "time", json.dumps({"days": list(trg.DAYS), "at": "09:00"}), SECRET, "rivia",
                        "suggested", 3600, NOW - 450, NOW - 450))
    tcon.execute(tins, (SECRET, "time", json.dumps({"days": list(trg.DAYS), "at": "09:00"}), SECRET, "jordan",
                        "off", 3600, NOW - 450, NOW - 450))
    tcon.execute(tins, (SECRET, "change", json.dumps({"signal": "headphones", "to": True}), SECRET, "jordan",
                        "active", 3600, NOW - 450, NOW - 450))
    tcon.close()
    nxt = ny(2026, 12, 22, 18, 0)
    iso = datetime.fromtimestamp(nxt, rtime.TZ).isoformat()
    recs = [dict(name="daily_brief", label="Daily brief", valid=True, on=True, next_due=iso),
            dict(name="off_one", label="Off one", valid=True, on=False, next_due=iso),
            dict(name="bad_one", label="Bad one", valid=False, on=True, next_due=iso)]
    runners = {"send": {"connector": "gmail", "summary": "send an email"}}
    with patch.object(trg, "is_on", lambda: True), fake_status(*recs), fake_loaded(("daily_brief", "Daily brief")), \
            patch.dict(connectors._TOOL_RUNNERS, runners):
        v = act.view(NOW)
    text = json.dumps(v)
    ok(SECRET not in text, "privacy: no planted secret in a hidden field (summary, args, notes, results, topic) appears")
    ok("NAME-SHOWN goal pending" in text and "NAME-SHOWN blueprint" in text
       and "NAME-SHOWN job waiting_jordan" in text and "NAME-SHOWN at home" in text and "Send an email" in text,
       "names show: goal, blueprint, agent job he wrote himself (first line), trigger, Confirm tool label")
    ok("NAME-SHOWN job running" not in text and "NAME-SHOWN job done" not in text and "Coding job #" in text,
       "a job Rivia filed is named by number, never by the first line of its goal")
    ok("NAME-SHOWN trig2" in text and "every day at 9:00 AM" in text, "trigger detail uses describe() in 12-hour time")
    ok(v["unavailable"] == [], "full: nothing unavailable: %s" % v["unavailable"])
    ids = lambda key: [i["id"] for i in v[key]]  # noqa: E731
    ok(ids("waiting") == ["confirm:p4", "confirm:p1", "blueprint:2", "trigger:2", "blueprint:1", "goal:2", "goal:1",
                          "agent_job:1", "agent_job:7"], "waiting, exact ids in order: %s" % ids("waiting"))
    ok(set(ids("waiting")) == {"confirm:p4", "confirm:p1", "blueprint:2", "blueprint:1", "trigger:2", "goal:1",
                               "goal:2", "agent_job:1", "agent_job:7"}, "waiting holds every kind that needs Jordan")
    ok(ids("waiting") == sorted(ids("waiting"), key=lambda i: -next(x["at"] for x in v["waiting"] if x["id"] == i)),
       "waiting is newest first")
    ok(set(ids("running")) == {"goal:3", "goal:4", "agent_job:2", "agent_job:3", "blueprint:3", "blueprint:5"}, "running: %s" % ids("running"))
    # Jordan, Dec 25: he approved a plan and it was nowhere any more ("where is it in the app").
    plans = {i["id"]: i for k in ("running", "done") for i in v[k]}
    ok("You said yes" in plans["blueprint:3"]["detail"] and "Claude Code" in plans["blueprint:3"]["detail"]
       and plans["blueprint:3"]["state"] == "approved" and plans["blueprint:3"]["at"] == int(NOW - 200),
       "an approved plan stays in sight until it is built: %s" % plans["blueprint:3"])
    ok("being built" in plans["blueprint:5"]["detail"], "then it says that it is being built: %s" % plans["blueprint:5"])
    ok("built" in plans["blueprint:6"]["detail"].lower() and "Connectors" in plans["blueprint:6"]["detail"]
       and plans["blueprint:6"]["open"] == "connectors", "and at last where he switches it on: %s" % plans["blueprint:6"])
    ok(ids("scheduled") == ["goal:5", "routine:daily_brief", "trigger:1"], "scheduled, exact ids: %s" % ids("scheduled"))
    ok(all(v["scheduled"][i]["at"] <= v["scheduled"][i + 1]["at"] for i in range(len(v["scheduled"]) - 1)),
       "scheduled is soonest first")
    sched = {i["id"]: i for i in v["scheduled"]}
    ok(sched["routine:daily_brief"]["at"] == int(nxt), "routine next run is its next_due")
    ok(sched["trigger:1"]["at"] == int(ny(2026, 12, 23, 9, 0)), "time trigger at 09:00 tomorrow (after 12:00 today)")
    ok(sched["trigger:1"]["detail"] == "Every day at 9:00 AM.",
       "scheduled trigger detail starts with a capital letter and 12-hour time: %r" % sched["trigger:1"]["detail"])
    ok(sched["goal:5"]["detail"] == "Approved; starting soon.",
       "ready goal detail is plain words: %r" % sched["goal:5"]["detail"])
    ok("routine:off_one" not in sched and "routine:bad_one" not in sched, "switched-off and invalid routines not scheduled")
    ok("trigger:4" not in sched and "trigger:3" not in sched, "off and sensed triggers are not scheduled")
    done_ids = ids("done")
    ok(set(done_ids) == {"goal:6", "goal:7", "agent_job:4", "agent_job:5", "routine:1", "routine:2", "routine:3", "blueprint:6"},
       "done: %s" % done_ids)
    ok(all(a["at"] >= b["at"] for a, b in zip(v["done"], v["done"][1:])), "done is newest first")
    states = {i["id"]: i["state"] for i in v["done"]}
    ok(states["routine:1"] == "ok" and states["routine:2"] == "failed" and states["agent_job:5"] == "failed",
       "done states are ok/failed")
    ok("Failed" in next(i for i in v["done"] if i["id"] == "routine:2")["detail"], "failed is said in plain words")
    missed_detail = next(i for i in v["done"] if i["id"] == "routine:3")["detail"]
    ok("Missed" in missed_detail and "tablet" not in missed_detail.lower(), "missed is said in plain words: %r" % missed_detail)
    ok("routine:4" not in done_ids, "a run older than 7 days is not done")
    ok(all(set(i) == {"id", "source", "title", "detail", "at", "state", "open"} for k in
           ("waiting", "running", "scheduled", "done") for i in v[k]), "every item has exactly the contract keys")
    ok(all(i["source"] in act.SOURCES and i["open"] in act.OPEN_SCREENS and len(i["title"]) <= 120
           and len(i["detail"]) <= 200 and isinstance(i["at"], int) for k in
           ("waiting", "running", "scheduled", "done") for i in v[k]), "sources, screens, lengths and types are in range")
    ok(v["counts"]["waiting"] == 9 and v["counts"]["done"] == 8, "counts follow the lists")
    ok(next(i for i in v["waiting"] if i["id"] == "confirm:p4")["title"] == "An action",
       "a bad connector name is not shown")
    ok(next(i for i in v["waiting"] if i["id"] == "confirm:p1")["title"] == "Send an email",
       "Confirm card titled by its tool's manifest label")

    # ---- 3. the badge agreement ----
    with patch.object(trg, "is_on", lambda: True):
        badge = feed.waiting_count()
    ok(v["counts"]["badge"] == badge, "badge kinds agree with the approvals badge (%s == %s)" % (v["counts"]["badge"], badge))
    ok(v["counts"]["waiting"] - v["counts"]["badge"] == 3,
       "difference: 2 Confirm cards (p1, p4) and 1 paused goal are waiting but not in the badge")
    ok(len(feed.screen()["items"]) + len(feed.screen()["agent_jobs"]) == badge, "feed screen agrees with its own badge")

    # ---- 4. the read left the data alone ----
    ok(sqlite3.connect(os.path.join(TMP, "core.db")).execute(
        "select count(*) from connector_pending where state='pending'").fetchone()[0] == 3,
       "the expired Confirm card was not marked expired (read-only)")

    # ---- 5. the tool ----
    with patch.object(trg, "is_on", lambda: True), fake_status(*recs), fake_loaded(("daily_brief", "Daily brief")), \
            patch.dict(connectors._TOOL_RUNNERS, runners):
        t = act.tool_my_activity(NOW)
    ok(t["ok"] and SECRET not in json.dumps(t) and all(len(t[k]) <= 10 for k in ("waiting", "running", "scheduled", "done")),
       "tool view is the same data, at most 10 a list, no secret")
    ok("NAME-SHOWN at home" in json.dumps(t), "tool uses the same names for trusted rows")

    # ---- 6. a broken source is named, the rest still shows ----
    with open(os.path.join(TMP, "builder.db"), "wb") as fh:
        fh.write(b"this is not a database" * 50)
    with patch.object(trg, "is_on", lambda: True), fake_status(*recs), fake_loaded(("daily_brief", "Daily brief")):
        v2 = act.view(NOW)
    ok(v2["ok"] and v2["unavailable"] == ["blueprints"], "broken builder.db: named in unavailable: %s" % v2["unavailable"])
    ok(not any(i["source"] == "blueprint" for i in v2["waiting"]) and any(i["source"] == "goal" for i in v2["waiting"]),
       "other sources still show")
    with patch.object(rt, "hub_status", side_effect=RuntimeError(SECRET)), fake_loaded():
        v3 = act.view(NOW)
    ok("routines" in v3["unavailable"] and SECRET not in json.dumps(v3), "a source that raises is named, its error text not shown")
    status, reply = app.handle_get(now=NOW)
    ok(status == 200, "route still answers 200 with a broken source")

    # ---- 7. caps and ordering ----
    rm_all()
    con = seed_routines()
    for n in range(80):
        con.execute("insert into runs(name,due_at,started,finished,status) values(?,?,?,?,'ok')",
                    ("r", "d%d" % n, NOW - 1000 - n, NOW - 1000 - n))
    con.close()
    recs40 = [dict(name="r%02d" % n, label="R%02d" % n, valid=True, on=True,
                   next_due=datetime.fromtimestamp(NOW + 100 * (40 - n), rtime.TZ).isoformat()) for n in range(40)]
    with patch.object(trg, "is_on", lambda: True), fake_status(*recs40), fake_loaded(("r", "R")):
        v = act.view(NOW)
    ok(len(v["done"]) == 50 and len(v["scheduled"]) == 30, "caps: done 50, scheduled 30")
    ok([i["at"] for i in v["scheduled"]] == sorted(i["at"] for i in v["scheduled"]), "the 30 are the soonest")
    ok(v["scheduled"][0]["at"] == int(NOW + 100), "soonest is first")
    ok(v["done"][0]["at"] > v["done"][-1]["at"], "done newest first")

    # ---- 8. DST and midnight ----
    rm_all()
    tcon = trg._open()
    tcon.execute("insert into triggers(name,when_kind,\"when\",then_text,author,status,cooldown_s,created_at,armed_at) "
                 "values('n','time',?,'t','jordan','active',3600,1,1)",
                 (json.dumps({"days": list(trg.DAYS), "at": "09:00"}),))
    tcon.execute("insert into triggers(name,when_kind,\"when\",then_text,author,status,cooldown_s,created_at,armed_at) "
                 "values('n','time',?,'t','jordan','active',3600,1,1)",
                 (json.dumps({"days": list(trg.DAYS), "at": "00:00"}),))
    tcon.close()
    # Spring forward: Sun Mar 8 2026 at 02:00 NY. From Sat 23:30, 09:00 on Sunday is only 8.5 h away in real time.
    now = ny(2026, 3, 7, 23, 30)
    with patch.object(trg, "is_on", lambda: True), fake_status(), fake_loaded():
        v = act.view(now)
    at = {i["id"]: i["at"] for i in v["scheduled"]}
    ok(at["trigger:1"] == int(ny(2026, 3, 8, 9, 0)) and at["trigger:1"] - int(now) == int(9.5 * 3600) - 3600,
       "DST spring-forward: 09:00 local, 8.5 real hours away")
    ok(at["trigger:2"] == int(ny(2026, 3, 8, 0, 0)), "midnight trigger is 00:00 on the next day")
    # Fall back: Sun Nov 1 2026 at 02:00 NY (25-hour day).
    now = ny(2026, 10, 31, 23, 30)
    with patch.object(trg, "is_on", lambda: True), fake_status(), fake_loaded():
        v = act.view(now)
    at = {i["id"]: i["at"] for i in v["scheduled"]}
    ok(at["trigger:1"] - int(now) == int(10.5 * 3600), "DST fall-back: 09:00 local, 10.5 real hours away")
    # Just before midnight: the 00:00 slot is the next minute, not tomorrow's.
    now = ny(2026, 12, 22, 23, 59, 30)
    with patch.object(trg, "is_on", lambda: True), fake_status(), fake_loaded():
        v = act.view(now)
    at = {i["id"]: i["at"] for i in v["scheduled"]}
    ok(at["trigger:2"] - int(now) == 30, "23:59:30 sees the 00:00 trigger 30 seconds away")
    with patch.object(trg, "is_on", lambda: False), fake_status(), fake_loaded():
        v = act.view(now)
    ok(v["scheduled"] == [], "with the triggers switch off, no trigger is scheduled")
    # done window is 7 x 24 hours back, across a DST change
    rm_all()
    con = seed_routines()
    edge = ny(2026, 3, 9, 12, 0)
    con.execute("insert into runs(name,due_at,started,finished,status) values('r','in',?,?,'ok')", (edge - 7 * DAY + 5,) * 2)
    con.execute("insert into runs(name,due_at,started,finished,status) values('r','out',?,?,'ok')", (edge - 7 * DAY - 5,) * 2)
    con.close()
    with patch.object(trg, "is_on", lambda: True), fake_status(), fake_loaded(("r", "R")):
        v = act.view(edge)
    ok(len(v["done"]) == 1 and v["done"][0]["at"] == int(edge - 7 * DAY + 5), "done window is exactly 7 days of real time")

    # ---- 8b. untrusted rows and sensing data ----
    rm_all()
    con = seed_builder()
    con.execute("insert into requests(at, body_json, status, gate1_json, gate2_json) values(?,?,?,?,?)",
                (NOW - 5, json.dumps({"goal": "OUTSIDE-WORDS add a thing", "after_outside_text": True}), "checked",
                 "{}", "[]"))
    con.execute("insert into requests(at, body_json, status, gate1_json, gate2_json) values(?,?,?,?,?)",
                (NOW - 6, json.dumps({"goal": "OWN-WORDS add a thing"}), "checked", "{}", "[]"))
    con.commit()
    con.close()
    con = seed_routines()
    con.execute("insert into jobs(kind,name,steps_json,limits_json,status,created,by,untrusted) values"
                "('goal','OUTSIDE-GOAL','[]','{}','running',?,'rivia-suggested',1)", (NOW - 9,))
    con.execute("insert into jobs(kind,name,steps_json,limits_json,status,created,by,untrusted) values"
                "('goal','OWN-GOAL','[]','{}','running',?,'jordan',0)", (NOW - 8,))
    con.close()
    tcon = trg._open()
    tcon.execute("insert into triggers(name,when_kind,\"when\",then_text,author,status,cooldown_s,created_at,armed_at) "
                 "values('Near the cafe','wifi',?,'t','jordan','suggested',3600,1,1)",
                 (json.dumps({"name": SECRET, "on": True}),))
    tcon.close()
    with patch.object(trg, "is_on", lambda: True), fake_status(), fake_loaded():
        v = act.view(NOW)
        t = act.tool_my_activity(NOW)
    titles = {i["id"]: i["title"] for k in ("waiting", "running") for i in v[k]}
    ok(titles["blueprint:1"] == "From outside text: OUTSIDE-WORDS add a thing", "screen: untrusted blueprint is prefixed")
    ok(titles["goal:1"] == "From outside text: OUTSIDE-GOAL", "screen: untrusted goal is prefixed")
    ok(titles["blueprint:2"] == "OWN-WORDS add a thing" and titles["goal:2"] == "OWN-GOAL", "screen: trusted rows are plain")
    ok(titles["trigger:1"] == "Near the cafe", "a trigger named after a place is shown (he named it)")
    ok(SECRET not in json.dumps(v), "a Wi-Fi network name is never shown")
    ttitles = {i["id"]: i["title"] for k in ("waiting", "running") for i in t[k]}
    ok(ttitles["blueprint:1"] == "A blueprint from outside text" and ttitles["goal:1"] == "A goal from outside text",
       "tool: untrusted rows are generic: %s" % ttitles)
    ok("OUTSIDE" not in json.dumps(t), "tool: outside words never appear")
    ok(ttitles["blueprint:2"] == "OWN-WORDS add a thing" and ttitles["goal:2"] == "OWN-GOAL", "tool: trusted rows keep names")
    ok(all("_u" not in i for k in ("waiting", "running") for i in v[k] + t[k]), "no internal marker leaks")

    # ---- 8c. wave 1 fixes: markers in every field the view reads, coordinates, done goals, follow-up schedule ----
    rm_all()
    COORD = "40.7128, -74.0060"
    con = seed_routines()
    ins = ("insert into jobs(kind,name,steps_json,limits_json,status,created,by,untrusted) values"
           "('goal',?,'[]','{}',?,?,?,?)")
    cur = con.execute(ins, ("DONE-OUTSIDE-GOAL " + COORD, "done", NOW - 500, "rivia-suggested", 1))
    con.execute("insert into job_runs(job_id,at,step,tool,status) values(?,?,?,?,?)", (cur.lastrowid, NOW - 400, 0, "x", "ok"))
    con.execute("insert into agent_jobs(created,by,agent,kind,goal,targets_json,capabilities_json,status,started_at) "
                "values(?,?,?,?,?,?,?,?,?)", (NOW - 300, "rivia", "codex", "code", "QUOTED-EMAIL-LINE\nmore", "[]", "[]",
                                               "running", NOW - 290))
    con.close()
    con = seed_builder()
    con.execute("insert into requests(at, body_json, status, gate1_json, gate2_json) values(?,?,?,?,?)",
                (NOW - 5, json.dumps({"goal": "BP-OUTSIDE " + COORD, "after_outside_text": True}), "checked", "{}", "[]"))
    con.commit()
    con.close()
    with patch.object(trg, "is_on", lambda: True), fake_status(), fake_loaded():
        v = act.view(NOW)
        t = act.tool_my_activity(NOW)
    dumped_v, dumped_t = json.dumps(v), json.dumps(t)
    ok("40.7128" not in dumped_v and "74.0060" not in dumped_v and "40.7128" not in dumped_t,
       "a coordinate pair is removed from every title and detail, on both surfaces")
    done_goal = [i for i in v["done"] if i["id"].startswith("goal:")][0]
    ok(done_goal["title"].startswith("From outside text: DONE-OUTSIDE-GOAL"), "a done goal keeps its outside-text mark on the phone")
    tdone = [i for i in t["done"] if i["id"].startswith("goal:")][0]
    ok(tdone["title"] == "A goal from outside text" and "DONE-OUTSIDE" not in dumped_t, "and Gemini sees only its kind")
    ok("BP-OUTSIDE" not in dumped_t and "QUOTED-EMAIL-LINE" not in dumped_v and "QUOTED-EMAIL-LINE" not in dumped_t,
       "no outside words, and no first line of a goal Rivia filed, on either surface")
    ok(any(i["title"] == "Coding job #%d" % int(i["id"].split(":")[1]) for i in v["running"] if i["source"] == "agent_job"),
       "a coding job Rivia filed is 'Coding job #n'")

    # follow-ups: scheduled only when the scheduler will really raise them (its own rules, New York days)
    import rivia_followups as fu
    rm_all()
    day0 = ny(2026, 12, 22, 12, 0)
    once = fu.add("topic", "Once topic", now=day0 - 3 * DAY)
    rep = fu.add("topic", "Every three days", every_days=3, now=day0 - 9 * DAY)
    never = fu.add("promise", "Dated promise", due_at="2026-12-24", now=day0 - DAY)
    muted = fu.add("topic", "Muted topic", now=day0 - 3 * DAY)
    fu.mute_item(muted["id"], "always", now=day0)
    con = rt._open_rw()
    con.execute("update followups set last_raised=?, raised_count=1 where id=?", (day0 - 2 * 3600, once["id"]))
    con.execute("update followups set last_raised=?, raised_count=2 where id=?", (ny(2026, 12, 21, 23, 50), rep["id"]))
    con.commit()
    con.close()
    with patch.object(trg, "is_on", lambda: True), fake_status(), fake_loaded():
        v = act.view(day0)
    sched = {i["id"]: i for i in v["scheduled"]}
    ok("followup:%d" % once["id"] not in sched, "a one-time topic already raised is not scheduled")
    ok("followup:%d" % muted["id"] not in sched, "a muted topic is not scheduled")
    ok(sched["followup:%d" % rep["id"]]["at"] == int(ny(2026, 12, 24, 0, 0)),
       "a repeating topic raised late at night comes back on the third New York day, not 72 hours later")
    ok(sched["followup:%d" % never["id"]]["at"] == int(fu._parse_due("2026-12-24")), "a dated promise is scheduled at its due time")
    near = fu.add("topic", "Walk to 40.7128, -74.0060 later", now=day0 - 3 * DAY)
    with patch.object(trg, "is_on", lambda: True), fake_status(), fake_loaded():
        v2, t2 = act.view(day0), act.tool_my_activity(day0)
    ok("40.7128" not in json.dumps(v2) and "40.7128" not in json.dumps(t2)
       and any(i["id"] == "followup:%d" % near["id"] for i in v2["scheduled"]),
       "a follow-up's text loses a coordinate pair on both surfaces but the item stays")

    # ---- 9. a partial database (a table missing) ----
    rm_all()
    c = sqlite3.connect(os.path.join(TMP, "routines.db"))
    c.execute("create table meta(key text primary key, value text)")
    c.commit()
    c.close()
    with patch.object(trg, "is_on", lambda: True), fake_status(), fake_loaded():
        v = act.view(NOW)
    ok(v["unavailable"] == [] and v["waiting"] == [], "a database without our tables counts as empty, not broken")

    # ---- 10. his reminders (T215): the calendar connector's own list, kept 5 minutes, never her tool use ----
    import time as _time
    import rivia_registry as registry
    import rivia_rules as rules
    import rivia_taint as taint
    act._SOURCE_FUNCS = ALL_SOURCES
    rm_all()

    def rem(i, mins, others=False):
        start = datetime.fromtimestamp(NOW + mins * 60, rtime.TZ).isoformat()
        return {"id": "ev%d" % i, "title": "Take pills %d" % i if not others else "Click my link", "when": "x",
                "start": start, "repeat": "none", "from_others": others}

    seen = {"calls": 0, "origin": None, "name": None}

    def fake_call(**kw):
        seen["calls"] += 1
        seen["origin"], seen["name"] = rules.current_origin(), "calendar_reminder_list"
        taint.mark("outside_text")   # what the connector does for a reminder somebody else made
        return {"ok": True, "reminders": [rem(1, 600), rem(2, 60), rem(3, 5000), rem(4, 120, others=True), rem(5, 300),
                                          rem(6, 700), rem(7, 20)]}

    class _Entry:
        fn = staticmethod(lambda **kw: None)
    _real_entry = registry.entry_by_name
    registry.entry_by_name = lambda name: _Entry
    taint.clear()
    act._REMINDER_CACHE["at"] = None
    with patch.object(trg, "is_on", lambda: True), fake_status(), fake_loaded(), \
            patch.object(registry, "_wrap_entry_fn", lambda *a, **k: fake_call):
        v = act.view(NOW)
        tainted_by_screen = taint.is_tainted()
        v_again, t_again = act.view(NOW), act.tool_my_activity(NOW)
    rows = [i for i in v["scheduled"] if i["source"] == "reminder"]
    ok(len(rows) == 5 and [r["id"] for r in rows] == ["reminder:ev7", "reminder:ev2", "reminder:ev4", "reminder:ev5",
                                                       "reminder:ev1"], "at most 5 reminders, soonest first: %s" % [r["id"] for r in rows])
    ok(all(r["open"] == "reminders" and r["state"] == "scheduled" and r["at"] > NOW for r in rows), "reminder rows carry time, state and screen")
    ok(seen["name"] == "calendar_reminder_list" and seen["origin"] == "proactive", "read as background work (origin proactive)")
    ok(not tainted_by_screen and v["unavailable"] == [], "the read never starts the ten-minute outside-text rule")
    ok(seen["calls"] == 1, "kept in memory: three screens, one read (%d)" % seen["calls"])
    ok(any(i["title"].startswith(act.OUTSIDE_PREFIX) for i in v["scheduled"]), "a reminder somebody else made is marked on the phone screen")
    ok("Click my link" not in json.dumps(t_again) and "reminder from outside text" in json.dumps(t_again),
       "and its words never reach her through my_activity")
    act._REMINDER_CACHE["at"] = _time.time() - act.REMINDER_CACHE_S - 1
    with patch.object(trg, "is_on", lambda: True), fake_status(), fake_loaded(), patch.object(registry, "_wrap_entry_fn", lambda *a, **k: fake_call):
        act.view(NOW)
    ok(seen["calls"] == 2, "read again after 5 minutes")

    def off(**kw):
        return {"ok": False, "code": "switched_off"}

    def slow(**kw):
        _time.sleep(1.5)
        return {"ok": True, "reminders": []}

    for label, fn in (("calendar off or no permission", off), ("Google slow", slow)):
        act._REMINDER_CACHE["at"] = None
        with patch.object(trg, "is_on", lambda: True), fake_status(), fake_loaded(), patch.object(registry, "_wrap_entry_fn", lambda *a, **k: fn), \
                patch.object(act, "REMINDER_WAIT_S", 0.3):
            t0 = _time.time()
            v = act.view(NOW)
        ok(v["unavailable"] == ["reminder"] and v["ok"] and _time.time() - t0 < 1.2,
           "%s: the screen comes at once, 'reminder' under unavailable" % label)
    # (b) another thread marks while a slow read runs: the mark stays; (c) an older mark keeps its own time
    import threading as _th

    def slow_mark(**kw):
        taint.mark("outside_text")     # the connector's own mark in the reading thread: ignored
        _time.sleep(0.8)
        return {"ok": True, "reminders": [rem(1, 30)]}

    taint.clear()
    act._REMINDER_CACHE["at"] = None
    with patch.object(trg, "is_on", lambda: True), fake_status(), fake_loaded(), \
            patch.object(registry, "_wrap_entry_fn", lambda *a, **k: slow_mark):
        worker = _th.Thread(target=lambda: act.view(NOW))
        worker.start()
        _time.sleep(0.3)
        _th.Thread(target=lambda: taint.mark("email")).start()
        worker.join()
    ok(taint.is_tainted() and taint.since()["source"] == "email", "a mark from another thread during the read still counts")
    taint.clear()
    old = _time.time() - 120
    taint.mark("email", now=old)
    act._REMINDER_CACHE["at"] = None
    with patch.object(trg, "is_on", lambda: True), fake_status(), fake_loaded(), \
            patch.object(registry, "_wrap_entry_fn", lambda *a, **k: slow_mark):
        act.view(NOW)
    ok(taint.since()["at"] == old and taint.since()["source"] == "email", "a mark from before keeps its own time and source")
    taint.clear()
    act._REMINDER_CACHE["at"] = None
    with patch.object(trg, "is_on", lambda: True), fake_status(), fake_loaded(), \
            patch.object(registry, "_wrap_entry_fn", lambda *a, **k: fake_call):
        act.view(NOW)
        ok(not taint.is_tainted(), "(a) an event from others in the screen read leaves the guard untouched")
        act.tool_my_activity(NOW)
        ok(taint.is_tainted(), "when SHE reads a reminder from others through my_activity, the outside-text rule starts")

    registry.entry_by_name = _real_entry
    act._REMINDER_CACHE["at"] = None
    act._SOURCE_FUNCS = tuple(x for x in ALL_SOURCES if x[0] != "reminder")

    print("\n%d checks, %d failed" % (CHECKS, FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
