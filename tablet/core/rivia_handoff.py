"""T167: Jordan hands Rivia several jobs in one breath during a call; she starts them on the tablet right away.

The one opening this module makes in the goal approval rule: because Jordan asked for the job himself, a job made
only of reading and reasoning steps starts without the phone approval. Everything else keeps its approval:
  - a job she thought of herself still goes through rivia_jobs.suggest() and waits (this module never touches it);
  - a job with an acting step starts too, does its reading steps, and stops at the Confirm card: the action itself
    never runs without his tap. An expired card puts the job on hold (he may have hung up); resuming it makes a
    fresh card for the same step. A declined card ends the job;
  - nothing starts after outside text, while agents are paused, from a routine/goal/proactive/agent origin, in
    practice mode, or when Jordan is not here (no live call, app open or recent message).
The jobs run in background threads on the tablet, so hanging up changes nothing; rivia_jobs.tick() (once a minute)
picks up anything a thread did not finish, after a restart too. Standard library plus the rivia_* modules named here.
"""
import json
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime

import rivia_jobs as jobs
import rivia_routines as rt
import rivia_time as rtime

MAX_JOBS = 5               # per hand_off call
NAME_MAX = 60
DAILY_CAP = 15             # handed-off jobs a day (his day, New York time)
TOLD_TOGETHER_S = 300      # jobs finishing within this long of each other share one talk item
TOPIC_MAX = 120
KEEP_S = 7 * 86400         # finished results stay readable this long
REQUIRE_PRESENCE = True    # Jordan must be here: live call, app open or a message in the last 5 minutes
RATE_WAIT_S = 2.0          # a worker waits this long when a job's rate guard says hold off

_LOCK = threading.Lock()
_THREADS = []
_STOP = threading.Event()
_SLEEP = time.sleep        # tests replace this
SAY = ("Tell Jordan what you started as if you are doing it yourself. Only say a job is done once my_handoffs "
       "shows it finished. Jobs listed under needs_his_tap will stop at a Confirm card on his phone for the action.")


def _refuse(code, say):
    return {"ok": False, "code": code, "say": say}


def _clean_jobs(raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_JOBS:
        raise ValueError("send 1 to %d jobs" % MAX_JOBS)
    out = []
    for i, item in enumerate(raw, 1):
        if not isinstance(item, dict) or set(item) - {"name", "steps", "thinking_only"}:
            raise ValueError("job %d: send name, steps, and optional thinking_only only" % i)
        name = item.get("name")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > NAME_MAX:
            raise ValueError("job %d: name must be 1 to %d characters" % (i, NAME_MAX))
        try:
            steps = jobs._steps(item.get("steps"))
        except ValueError as exc:
            raise ValueError("job %d: %s" % (i, exc)) from exc
        if not any("tool" in st for st in steps) and not bool(item.get("thinking_only")):
            raise ValueError("job %d: include at least one reading tool step, or set thinking_only=true if it is only thinking" % i)
        out.append((name.strip(), steps))
    return out


def _acts(steps):
    import rivia_registry as registry
    for step in steps:
        if "tool" in step:
            entry = registry.entry_by_name(step["tool"])
            if entry is None or entry.kind != "reads":
                return True
    return False


def _refusal(now):
    """Why a hand-off may not start right now, or None."""
    import rivia_agent_pause
    import rivia_progress_settings as progress
    import rivia_rules
    import rivia_taint
    if rt.in_practice_mode():
        return _refuse("practice", "That was only practice, nothing was started.")
    if rivia_rules.current_origin() != "chat":
        return _refuse("not_asked", "Jobs only start when Jordan asks for them himself.")
    if rivia_agent_pause.is_paused(now):
        return _refuse("agent_pause", rivia_agent_pause.SAY)
    if REQUIRE_PRESENCE and not rt.active(now):
        return _refuse("not_here", "I can only start jobs while Jordan is here asking.")
    try:
        import rivia_trust
        if rivia_trust.kill_state()["killed"]:
            return _refuse("switched_off", "My actions are switched off.")
    except ImportError:
        pass
    if not progress.goal_switch_and_tries("question")[0]:
        return _refuse("switched_off", "Goals are switched off in the app.")
    return None


def _day_start(now):
    return datetime.fromtimestamp(now, rtime.TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def hand_off(jobs_list, *, now=None):
    """Start 1 to 5 jobs Jordan just asked for. Answers at once, so the call goes on."""
    ts = rt._now(now)
    refused = _refusal(ts)
    if refused:
        return refused
    import rivia_taint
    # T247 A: after outside text every job is filed as waiting for his OK, also a read-only one; none starts.
    waits = rivia_taint.is_tainted(now)
    try:
        clean = _clean_jobs(jobs_list)
    except ValueError as exc:
        return {"ok": False, "code": "bad_job", "error": str(exc)}
    if _used_today(ts) + len(clean) > DAILY_CAP:
        return _refuse("daily_cap", "That is more than the %d jobs I take on in a day." % DAILY_CAP)
    batch = "h%d" % int(ts * 1000)
    made = []
    for name, steps in clean:
        acting = _acts(steps)
        body = dict(name=name, steps=steps, speak=False)
        try:
            if waits:
                res = jobs._add(dict(body, why=rivia_taint.AFTER_MARK + " Handed off; waits for your OK."),
                                suggested=True, handoff=(batch, DAILY_CAP), steps=steps)
            else:
                res = jobs._add(body, handoff=(batch, DAILY_CAP), steps=steps)
        except jobs.DailyCap:
            made.append(dict(name=name, state="not_started", code="daily_cap"))
            break
        except ValueError as exc:
            made.append(dict(name=name, state="not_started", error=str(exc)))
            continue
        if waits:
            made.append(dict(id=res["id"], name=name, state="waiting_for_his_ok", needs_his_tap=True))
        else:
            made.append(dict(id=res["id"], name=name, state="started", needs_his_tap=acting))
    if not waits:
        kick()
    started = [m for m in made if m["state"] == "started"]
    if waits:
        waiting = [m for m in made if m["state"] == "waiting_for_his_ok"]
        return {"ok": bool(made) and len(waiting) == len(made), "jobs": made, "started": [],
                "waiting_for_his_ok": [m["name"] for m in waiting], "after_outside_text": True,
                "say": "I just read something from outside, so none of these jobs starts by itself. Each one is filed "
                       "%s under Activity, Approvals and waits for your OK. Tell Jordan that plainly." % rivia_taint.AFTER_MARK}
    return {"ok": bool(made) and all(m["state"] != "not_started" for m in made), "jobs": made,
            "started": [m["name"] for m in started],
            "needs_his_tap": [m["name"] for m in started if m["needs_his_tap"]],
            "waiting_for_a_slot": max(0, len(started) - jobs.HANDOFF_PARALLEL), "say": SAY}


def _used_today(ts):
    db = rt._open_ro()
    if db is None:
        return 0
    with closing(db):
        try:
            return db.execute("select count(*) from handoffs where created>=?", (_day_start(ts),)).fetchone()[0]
        except sqlite3.OperationalError:
            return 0


# ---------- the runner ----------

def _worker():
    while not _STOP.is_set():
        try:
            event = jobs.run_handoff_step()
        except Exception as exc:  # noqa: BLE001
            rt._log("hand-off step failed (%s)" % type(exc).__name__)
            return
        if event is None:
            return
        try:
            sweep()
        except Exception as exc:  # noqa: BLE001
            rt._log("hand-off follow-up failed (%s)" % type(exc).__name__)
        if event.get("reason") == "rate_guard":
            _SLEEP(RATE_WAIT_S)


def kick():
    """Make sure up to HANDOFF_PARALLEL workers are going. Each takes the next ready job until none are left."""
    if _STOP.is_set():
        return
    with _LOCK:
        _THREADS[:] = [t for t in _THREADS if t.is_alive()]
        while len(_THREADS) < jobs.HANDOFF_PARALLEL:
            thread = threading.Thread(target=_worker, name="rivia-handoff", daemon=True)
            _THREADS.append(thread)
            thread.start()


def join(timeout=30.0):
    """Wait for every worker (tests, and a clean shutdown). True when none is left running."""
    end = time.monotonic() + timeout
    while True:
        with _LOCK:
            alive = [t for t in _THREADS if t.is_alive()]
        if not alive:
            return True
        for thread in alive:
            thread.join(max(0.0, end - time.monotonic()))
        if time.monotonic() >= end:
            return False


def stop():
    """Ask the workers to stop after their current step."""
    _STOP.set()


def resume():
    _STOP.clear()


def after_tick(now=None):
    """Called by rivia_jobs.tick: tell about what finished, and start workers for jobs left ready (after a restart)."""
    sweep(now)
    db = rt._open_ro()
    if db is None:
        return
    with closing(db):
        try:
            ready = db.execute("select 1 from jobs j join handoffs h on h.job_id=j.id "
                               "where j.status='ready' and j.approved_at is not null limit 1").fetchone()
        except sqlite3.OperationalError:
            return
    if ready:
        kick()


# ---------- telling Jordan ----------

def _cut(text, limit):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:max(0, limit - 3)].rstrip() + "..."


WHY = {
    "budget": "I've used my share of the day's thinking",
    "caution": "I paused to be careful",
    "disabled": "goals are switched off",
    "missing_key": "I couldn't reach my thinking service",
    "after_untrusted": "outside text blocked an action",
    "waiting_ok": "waiting for your OK",
    "declined": "the action wasn't approved on the phone",
    "expired": "the Confirm card timed out",
    "interrupted": "Rivia restarted in the middle of an action, and I never repeat an action",
}


def _line(name, outcome, why, answer, outside=False):
    if outcome == "done":
        if outside:  # outside words never go into what she says; my_handoffs carries them, marked
            return "I finished %s. Want to hear it?" % _cut(name, NAME_MAX)
        found = _cut(answer, 200) or "done"
        return "%s: %s" % (_cut(name, NAME_MAX), found)
    from_policy = jobs.policy.WHY_WORDS.get(why)
    reason = WHY.get(why) or from_policy or "it didn't work out"
    if outcome == "paused":
        return "%s is on hold: %s" % (_cut(name, NAME_MAX), reason)
    return "I couldn't finish %s: %s" % (_cut(name, NAME_MAX), reason)


def _topic(lines):
    if len(lines) == 1:
        return _cut(lines[0], TOPIC_MAX)
    head = "%d jobs: " % len(lines)
    per = (TOPIC_MAX - len(head) - 2 * (len(lines) - 1)) // len(lines)
    return head + "; ".join(_cut(line, per) for line in lines)


def sweep(now=None):
    """One talk item for each job that has finished (or stopped, or is on hold), never before it has.
    Jobs finishing within 5 minutes of a still-waiting item join it."""
    import rivia_speak
    ts = rt._now(now)
    if not _used_ever():
        return 0
    told = 0
    with closing(rt._open_rw()) as db:
        db.row_factory = sqlite3.Row
        db.execute("begin immediate")
        try:
            rows = db.execute(
                "select h.*, j.name, j.status from handoffs h join jobs j on j.id=h.job_id "
                "where (j.status in ('done','stopped') and h.announced<2) or (j.status='paused' and h.announced=0) "
                "order by h.job_id").fetchall()
            for row in rows:
                final = row["status"] in ("done", "stopped")
                outcome = "done" if row["status"] == "done" else ("stopped" if final else "paused")
                line = _line(row["name"], outcome, row["why"], row["answer"], bool(row["untrusted"]))
                item = None
                near = db.execute(
                    "select t.id from talk_queue t where t.source='goal' and t.status='waiting' and t.ignored_at is null "
                    "and t.created>=? and exists(select 1 from handoffs x where x.talk_id=t.id) "
                    "order by t.id desc limit 1", (ts - TOLD_TOGETHER_S,)).fetchone() if _has_talk(db) else None
                if near:
                    lines = [r[0] for r in db.execute("select line from handoffs where talk_id=? order by job_id",
                                                      (near["id"],))] + [line]
                    unt = bool(row["untrusted"]) or bool(db.execute(
                        "select 1 from handoffs where talk_id=? and untrusted=1", (near["id"],)).fetchone())
                    if db.execute("update talk_queue set topic=?, untrusted=? where id=? and status='waiting'",
                                  (_topic(lines), int(unt), near["id"])).rowcount:
                        item = near["id"]
                if item is None:
                    item = rivia_speak.enqueue(_topic([line]), "a job Jordan handed me", "goal",
                                               "handoff-%d" % row["job_id"], now=ts, con=db,
                                               untrusted=bool(row["untrusted"]))
                db.execute("update handoffs set talk_id=?, line=?, announced=? where job_id=?",
                           (item, line, 2 if final else 1, row["job_id"]))
                told += 1
            db.execute("delete from handoffs where created<? and announced=2 and finished is not null "
                       "and job_id in (select id from jobs where status in ('done','stopped','declined'))",
                       (ts - KEEP_S,))
            db.commit()
        except Exception:
            db.rollback()
            raise
    return told


def _has_talk(db):
    return bool(db.execute("select 1 from sqlite_master where name='talk_queue'").fetchone())


def _used_ever():
    db = rt._open_ro()
    if db is None:
        return False
    with closing(db):
        try:
            return bool(db.execute("select 1 from handoffs limit 1").fetchone())
        except sqlite3.OperationalError:
            return False


# ---------- reading results ----------

def my_handoffs(*, now=None):
    """Read-only. Jobs Jordan handed over: where each stands, and the full result once it has finished.
    Result text can contain outside text; it is marked, and reading it starts the 10-minute outside-text rule."""
    db = rt._open_ro()
    if db is None:
        return []
    out = []
    with closing(db):
        db.row_factory = sqlite3.Row
        try:
            rows = db.execute(
                "select h.job_id,h.created,h.finished,h.result,h.untrusted,h.why,j.name,j.status,j.position,"
                "j.steps_json from handoffs h join jobs j on j.id=h.job_id order by h.job_id desc limit 20"
            ).fetchall()
        except sqlite3.OperationalError:
            return []
    for row in rows:
        state = {"done": "finished", "stopped": "stopped", "declined": "declined", "pending": "waiting for his OK",
                 "paused": "on hold"}.get(row["status"], "working on it")
        item = dict(id=row["job_id"], name=row["name"], state=state,
                    steps="%d of %d" % (row["position"], len(json.loads(row["steps_json"]))))
        if row["status"] == "done":
            item["result"] = rt.fence(row["result"], bool(row["untrusted"]))
            item["untrusted"] = bool(row["untrusted"])
        elif row["why"]:
            item["why"] = row["why"]
        out.append(item)
    if any(item.get("untrusted") for item in out):
        import rivia_taint
        rivia_taint.mark("handoff_result", now=rt._taint_now(now))
    return out
