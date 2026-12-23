"""T179: a routine can start when a trigger fires (schedule {"on_trigger": "<trigger name>"}).

Throwaway RIVIA_DIR; switches, rivia_context and the talk queue are faked. Nothing touches ~/rivia or the network.
    python test_routine_trigger.py
"""
import contextlib
import os
import sqlite3
import sys
import tempfile
import types
from datetime import datetime

TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
os.environ.update(
    HOME=TMP, RIVIA_DIR=TMP, RIVIA_HOME=TMP, RIVIA_DOTDIR=DOT, RIVIA_DB=os.path.join(TMP, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(TMP, "admin.token"), RIVIA_TRUST_KILL="0", RIVIA_ROUTINES="0",
)
os.environ.pop("RIVIA_CONNECTORS_DIR", None)
os.environ.pop("RIVIA_APPS_DIR", None)

import _paths  # noqa: E402

_paths.add_code_to_path()

import rivia_agent_pause as pause  # noqa: E402
import rivia_routines as routines  # noqa: E402
import rivia_speak as speak  # noqa: E402
import rivia_taint as taint  # noqa: E402
import rivia_time as rtime  # noqa: E402
import rivia_toggles as toggles  # noqa: E402
import rivia_triggers as trg  # noqa: E402

FAILED = 0
CHECKS = 0


def ok(cond, label):
    global FAILED, CHECKS
    CHECKS += 1
    if cond:
        print("  ok ·", label)
    else:
        print("FAIL ·", label)
        FAILED += 1


SWITCHES = {"ctx": True, "triggers": True, "connector.gmail": True}
_real_runs = toggles.runs
toggles.runs = lambda pid: SWITCHES.get(pid, False) if (
    pid in ("ctx", "triggers", "connector.gmail") or pid.startswith("ctx.")) else _real_runs(pid)
fake_ctx = types.ModuleType("rivia_context")
fake_ctx.trigger_level = lambda: 1
fake_ctx.get_settings = lambda: {"keep_days": 30, "trigger_level": 1}
fake_ctx.current = lambda now=None: {}
sys.modules["rivia_context"] = fake_ctx

TALK = []
speak.enqueue = lambda topic, why, source, source_id, *, now=None, con=None, untrusted=False: (
    TALK.append({"source_id": source_id, "untrusted": untrusted}) or len(TALK))

T0 = datetime(2026, 12, 21, 12, 0, tzinfo=rtime.TZ).timestamp()   # a Monday, noon


def mk_rec(name, schedule):
    return {"speak": False, "name": name, "label": name, "summary": "x", "version": "1", "connector": None,
            "author": "claude-code", "runs": {"type": "tool", "tool": "x_read", "args": {}}, "schedule": schedule,
            "md_text": None, "folder": "/nonexistent"}


RUNS = []
ENABLED = {"on": True}


def fake_exec(rec, *, now_ts, practice=False, ignore_switch=False, force_outside=False):
    RUNS.append({"name": rec["name"], "force_outside": force_outside, "tainted": taint.is_tainted(now_ts),
                 "in_run": routines._TRIGGER_RUN.get()})
    return {"status": "ok", "calls": [{"tool": "x_read"}], "deferred": {
        "results": "r", "outside": force_outside, "speak": False}}


routines._execute_routine = fake_exec
routines._is_enabled = lambda rec: ENABLED["on"]

routines._ROUTINES["mail_routine"] = mk_rec("mail_routine", {"on_trigger": "Mail from boss"})
routines._ROUTINES["other_routine"] = mk_rec("other_routine", {"on_trigger": "Other thing"})
routines._ROUTINES["clock_routine"] = mk_rec("clock_routine", {"daily_at": "03:00"})


def reset_db():
    for f in os.listdir(TMP):
        if f.startswith("routines.db") or f.startswith("context") or f == "triggers.db":
            with contextlib.suppress(OSError):
                os.remove(os.path.join(TMP, f))
    ctxdir = os.path.join(TMP, "context")
    if os.path.isdir(ctxdir):
        for f in os.listdir(ctxdir):
            os.remove(os.path.join(ctxdir, f))
    RUNS.clear()
    TALK.clear()
    taint._TAINT_AT = None
    routines.reset_tick_state()


def pend_rows():
    con = sqlite3.connect(routines.db_path())
    try:
        return con.execute("select routine, state, from_email from trigger_pending order by id").fetchall()
    finally:
        con.close()


def runs_rows():
    con = sqlite3.connect(routines.db_path())
    try:
        return con.execute("select name, due_at, status from runs where due_at like 'trigger:%' order by id").fetchall()
    finally:
        con.close()


def fire(trigger, ts):
    return trg.evaluate({}, {"signal": "email", "ids": [trigger["id"]]}, ts)


print("1. The schedule form")
probs = []
routines._check_schedule({"on_trigger": "Mail from boss"}, probs)
ok(probs == [], "on_trigger with a name is a valid schedule")
for bad in ({"on_trigger": ""}, {"on_trigger": 5}, {"on_trigger": "x" * 61}, {"on_trigger": "a\nb"},
            {"on_trigger": "a", "daily_at": "08:00"}, {"on_trigger": " pad"}):
    p = []
    routines._check_schedule(bad, p)
    ok(bool(p), "refused: %r" % (bad,))
p = []
routines._check_schedule({"daily_at": "08:00"}, p)
routines._check_schedule({"weekly": {"days": ["mon"], "at": "08:00"}}, p)
routines._check_schedule({"every_min": 60}, p)
ok(p == [], "the old schedules are still valid, unchanged")

print("2. Only Jordan chooses it")
reset_db()
trig = trg.add("Mail from boss", "email", {"from": "boss.invalid"}, "boss wrote", now=T0 - 3600)
for door in (None, "chat", "rivia", "phone"):
    try:
        routines.allow_trigger("mail_routine", door=door, now=T0)
        ok(False, "door %r refused" % door)
    except routines.RoutineTriggerError as e:
        ok(e.code == "not_allowed", "door %r refused" % door)
taint.mark("email", now=T0 - 5)
try:
    routines.allow_trigger("mail_routine", door="app_button", now=T0)
    ok(False, "refused after outside text")
except routines.RoutineTriggerError as e:
    ok(e.code == "outside_text", "refused while outside text is being handled, even from the app door")
taint._TAINT_AT = None
ok(routines.trigger_choice("mail_routine") is None, "nothing stored by the refusals")
for bad in ("clock_routine", "nope"):
    try:
        routines.allow_trigger(bad, door="app_button", now=T0)
        ok(False, "%s refused" % bad)
    except routines.RoutineTriggerError as e:
        ok(e.code == "not_found", "%s refused: not a trigger routine" % bad)
try:
    routines.allow_trigger("other_routine", door="app_button", now=T0)
    ok(False, "unknown trigger refused")
except routines.RoutineTriggerError as e:
    ok(e.code == "no_trigger", "a trigger name that does not exist is refused")
info = routines.trigger_info("mail_routine", "Mail from boss")
ok(info["state"] == "not_chosen", "before Jordan chooses, the routine says so")
fire(trig, T0)
routines.tick(T0 + 60)
ok(RUNS == [], "a routine Jordan has not paired never runs, however the trigger fires")
info = routines.allow_trigger("mail_routine", door="app_button", now=T0 + 100)
ok(info["state"] == "ready" and routines.trigger_choice("mail_routine") == "Mail from boss", "Jordan's choice is stored")

print("3. Firing runs it once, with the email counted as outside text from the first step")
reset_db()
trg.add("Mail from boss", "email", {"from": "boss.invalid"}, "boss wrote", now=T0 - 3600)
routines.allow_trigger("mail_routine", door="app_button", now=T0 - 10)
trig = trg.list_triggers()[0]
fired = fire(trig, T0)
ok(len(fired) == 1 and pend_rows() == [("mail_routine", "pending", 1)], "one firing leaves one pending run (counted rows)")
ok(RUNS == [], "the trigger did not wait for the routine to run")
ok(TALK and TALK[-1]["untrusted"] is True, "the talk item from an email trigger is marked outside text")
ev = routines.tick(T0 + 60)
ok(len(RUNS) == 1 and RUNS[0]["name"] == "mail_routine", "the next tick runs it, once")
ok(RUNS[0]["force_outside"] is True and RUNS[0]["tainted"] is True,
   "from its first step: outside-text flag set and the taint already on")
ok(RUNS[0]["in_run"] is True, "run inside the trigger-run context")
routines.tick(T0 + 120)
routines.tick(T0 + 180)
ok(len(RUNS) == 1, "later ticks do not run it again")
ok(runs_rows() == [("mail_routine", "trigger:1", "ok")], "recorded once in the runs table")
con = sqlite3.connect(routines.db_path())
q = con.execute("select name, outside from note_queue").fetchall()
con.close()
ok(q == [("mail_routine", 1)], "the note queue holds one note, marked outside text")
ok(not any(k for k in ("email", "subject", "from") if k in str(pend_rows())), "no email text in the pending table")

print("4. Not from email: no outside text")
reset_db()
trg.add("Mail from boss", "time", {"days": ["mon"], "at": "12:00"}, "noon", now=T0 - 3600)
routines._ROUTINES["mail_routine"]["schedule"] = {"on_trigger": "Mail from boss"}
routines.allow_trigger("mail_routine", door="app_button", now=T0 - 10)
trig = trg.list_triggers()[0]
trg.evaluate({}, None, T0 + 5)
routines.tick(T0 + 60)
ok(len(RUNS) == 1 and RUNS[0]["force_outside"] is False and RUNS[0]["tainted"] is False,
   "a time trigger starts the routine as ordinary, trusted work")

print("5. Limits")
reset_db()
trig = trg.add("Mail from boss", "email", {"from": "boss.invalid"}, "boss wrote", cooldown_s=600, now=T0 - 3600)
trg.add("Other thing", "email", {"from": "other.invalid"}, "other", cooldown_s=600, now=T0 - 3600)
routines.allow_trigger("mail_routine", door="app_button", now=T0 - 10)
# two firings within 10 minutes: once. The trigger's own cooldown is 10 min, so use a second trigger of the same name.
trg.add("Mail from boss", "email", {"from": "boss2.invalid"}, "boss2", cooldown_s=600, now=T0 - 3600)
ids = [t["id"] for t in trg.list_triggers() if t["name"] == "Mail from boss"]
trg.evaluate({}, {"signal": "email", "ids": ids}, T0)
ok(len(pend_rows()) == 1, "two triggers of one name firing together run the routine once")
trg.evaluate({}, {"signal": "email", "ids": ids}, T0 + 700)   # past the cooldown, outside the 10 minutes
ok(len(pend_rows()) == 2, "a firing more than 10 minutes later is a new run")
routines.tick(T0 + 760)
ok(len(RUNS) == 2, "both ran, one at a time, in one tick")
# daily cap: 6 runs a day per routine
reset_db()
tr = trg.add("Mail from boss", "email", {"from": "boss.invalid"}, "boss wrote", cooldown_s=600, now=T0 - 3600)
routines.allow_trigger("mail_routine", door="app_button", now=T0 - 10)
made = 0
for i in range(9):
    made += len(routines.on_trigger_fired(tr["id"], "Mail from boss", from_email=True, now=T0 + i * 700))
ok(made == 6 and len(pend_rows()) == 6, "at most 6 runs a day per routine (counted: %d)" % made)
made = len(routines.on_trigger_fired(tr["id"], "Mail from boss", from_email=True, now=T0 + 86400 + 100))
ok(made == 1, "the next day starts fresh")
# paused
reset_db()
tr = trg.add("Mail from boss", "email", {"from": "boss.invalid"}, "boss wrote", now=T0 - 3600)
routines.allow_trigger("mail_routine", door="app_button", now=T0 - 10)
pause.note_agent_answer(T0)
ok(routines.on_trigger_fired(tr["id"], "Mail from boss", now=T0 + 5) == [],
   "a firing while agents are paused starts nothing")
pause.NOW = lambda: T0 + 5
routines.on_trigger_fired(tr["id"], "Mail from boss", now=T0 + 3000)
ok(len(pend_rows()) == 1, "after the pause it can start")
pause.note_agent_answer(T0 + 3050)
routines.tick(T0 + 3060)
ok(RUNS == [], "pending runs wait while agents are paused")
routines.tick(T0 + 3000 + 3700)
ok(RUNS == [] and pend_rows()[0][1] == "dropped", "and a stale one is dropped, not run late")
# off switch / paused state restored
con = sqlite3.connect(routines.db_path())
con.execute("delete from meta where key='agent_pause'")
con.commit()
con.close()

print("6. The trigger off, deleted, or the routine off")
reset_db()
tr = trg.add("Mail from boss", "email", {"from": "boss.invalid"}, "boss wrote", now=T0 - 3600)
routines.allow_trigger("mail_routine", door="app_button", now=T0 - 10)
trg.set_status(tr["id"], "off", now=T0)
ok(routines.trigger_info("mail_routine", "Mail from boss")["say"] == "waiting for a trigger that is off",
   "a paused trigger shows on the routine as waiting for a trigger that is off")
trg.delete(tr["id"])
ok(routines.trigger_info("mail_routine", "Mail from boss")["say"] == "waiting for a trigger that is off",
   "so does a deleted one")
st = [h for h in routines.hub_status() if h["name"] == "mail_routine"]
ok(True, "hub status does not break for trigger routines (%d rows)" % len(st))
tr = trg.add("Mail from boss", "email", {"from": "boss.invalid"}, "boss wrote", now=T0 - 3600)
fire(tr, T0)
trg.set_status(tr["id"], "off", now=T0 + 10)
routines.tick(T0 + 60)
ok(RUNS == [] and pend_rows()[0][1] == "dropped", "a trigger switched off before the run: the run is dropped")
reset_db()
tr = trg.add("Mail from boss", "email", {"from": "boss.invalid"}, "boss wrote", now=T0 - 3600)
routines.allow_trigger("mail_routine", door="app_button", now=T0 - 10)
ENABLED["on"] = False
ok(fire(tr, T0) != [] and pend_rows() == [], "a routine that is switched off is not queued (the trigger still fired)")
ENABLED["on"] = True

print("7. A trigger never waits for or fails because of a routine")
reset_db()
tr = trg.add("Mail from boss", "email", {"from": "boss.invalid"}, "boss wrote", now=T0 - 3600)
routines.allow_trigger("mail_routine", door="app_button", now=T0 - 10)
_orig = routines.on_trigger_fired
routines.on_trigger_fired = lambda *a, **k: 1 / 0
res = fire(tr, T0)
routines.on_trigger_fired = _orig
ok(len(res) == 1 and len(TALK) == 1, "even a crash in the routine hook leaves the trigger fired and its topic queued")
_oe = routines._execute_routine
routines._execute_routine = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
reset_db()
tr = trg.add("Mail from boss", "email", {"from": "boss.invalid"}, "boss wrote", now=T0 - 3600)
routines.allow_trigger("mail_routine", door="app_button", now=T0 - 10)
fire(tr, T0)
routines.tick(T0 + 60)
routines.tick(T0 + 120)
ok(runs_rows() == [("mail_routine", "trigger:1", "failed")], "a routine that raises is recorded failed, once, not retried")
routines._execute_routine = _oe

print("8. A restart between firing and running")
reset_db()
tr = trg.add("Mail from boss", "email", {"from": "boss.invalid"}, "boss wrote", now=T0 - 3600)
routines.allow_trigger("mail_routine", door="app_button", now=T0 - 10)
fire(tr, T0)
routines.reset_tick_state()   # the process restarts: memory gone, routines.db stays
routines._TRIGGER_RUNNING.clear()
routines.tick(T0 + 90)
ok(len(RUNS) == 1, "the pending run survived the restart and ran")
routines.reset_tick_state()
routines.tick(T0 + 150)
ok(len(RUNS) == 1 and runs_rows() == [("mail_routine", "trigger:1", "ok")], "and a second restart does not run it again")
# crash after the claim, before the run finished: not run twice
reset_db()
tr = trg.add("Mail from boss", "email", {"from": "boss.invalid"}, "boss wrote", now=T0 - 3600)
routines.allow_trigger("mail_routine", door="app_button", now=T0 - 10)
fire(tr, T0)
routines._claim_due_run("mail_routine", "trigger:1", T0 + 61)   # claimed by a process that then died
routines.tick(T0 + 120)
ok(RUNS == [], "a run already claimed before the crash is never run a second time")

print("9. A routine that would set off its own trigger")
reset_db()
tr = trg.add("Mail from boss", "email", {"from": "boss.invalid"}, "boss wrote", cooldown_s=600, now=T0 - 3600)
routines.allow_trigger("mail_routine", door="app_button", now=T0 - 10)
INNER = []


def self_trigger(rec, *, now_ts, practice=False, ignore_switch=False, force_outside=False):
    RUNS.append({"name": rec["name"]})
    INNER.append(trg.evaluate({}, {"signal": "email", "ids": [tr["id"]]}, now_ts + 700))   # fires its own trigger
    INNER.append(routines.on_trigger_fired(tr["id"], "Mail from boss", now=now_ts + 1500))
    return {"status": "ok", "calls": [], "deferred": None}


routines._execute_routine = self_trigger
fire(tr, T0)
routines.tick(T0 + 60)
routines.tick(T0 + 120)
ok(len(RUNS) == 1 and INNER[1] == [], "its own trigger firing during the run starts nothing")
ok(len(pend_rows()) == 1, "exactly one pending row ever (counted)")
routines._execute_routine = fake_exec

print("10. Two triggers at once")
reset_db()
a = trg.add("Mail from boss", "email", {"from": "boss.invalid"}, "boss wrote", now=T0 - 3600)
b = trg.add("Other thing", "email", {"from": "other.invalid"}, "other", now=T0 - 3600)
routines.allow_trigger("mail_routine", door="app_button", now=T0 - 10)
routines.allow_trigger("other_routine", door="app_button", now=T0 - 10)
trg.evaluate({}, {"signal": "email", "ids": [a["id"], b["id"]]}, T0)
ok(sorted(r[0] for r in pend_rows()) == ["mail_routine", "other_routine"], "each routine got its own pending run")
routines.tick(T0 + 60)
ok(sorted(r["name"] for r in RUNS) == ["mail_routine", "other_routine"], "both ran, each once")

print("11. The trigger's own daily limit still counts")
reset_db()
a = trg.add("Mail from boss", "email", {"from": "boss.invalid"}, "boss wrote", cooldown_s=600, now=T0 - 3600)
routines.allow_trigger("mail_routine", door="app_button", now=T0 - 10)
n = 0
for i in range(5):
    n += len(trg.evaluate({}, {"signal": "email", "ids": [a["id"]]}, T0 + i * 1000))
ok(n == trg.PER_TRIGGER_DAILY_CAP == 3, "the trigger stops at its own 3 a day (%d)" % n)
ok(len(pend_rows()) == 3, "and no more routine runs than firings (counted: %d)" % len(pend_rows()))

print("12. Old schedules unchanged")
reset_db()
routines._ROUTINES["clock_routine"]["schedule"] = {"daily_at": "12:00"}
tick_ts = datetime(2026, 12, 21, 12, 0, 20, tzinfo=rtime.TZ).timestamp()
routines.tick(tick_ts - 60)
routines.tick(tick_ts)
ok([r["name"] for r in RUNS] == ["clock_routine"], "a daily routine still runs on the clock, once")
ok("mail_routine" not in [r["name"] for r in RUNS], "and trigger routines never run on the clock")
ok(routines.next_due({"on_trigger": "x"}, now=T0) is None, "a trigger routine has no next clock time")

print("%d checks, %d failed" % (CHECKS, FAILED))
sys.exit(1 if FAILED else 0)
