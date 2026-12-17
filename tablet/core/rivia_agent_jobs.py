"""Server-owned agent jobs and the routines.db worker interface."""
import json
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import PurePosixPath
from zoneinfo import ZoneInfo

import rivia_agent_pause
import rivia_routines as rt
import rivia_rules
import rivia_taint
import rivia_toggles

SWITCH = "agent.jobs.on"
AGENTS = ("claude", "codex", "antigravity")
LIMITS = {"code": 1800, "test": 900, "read": 900}
_ANSWER_LOCK = threading.Lock()
SCHEMA = """
create table if not exists agent_jobs(
    id integer primary key, created real not null, by text not null,
    agent text not null, kind text not null, goal text not null,
    targets_json text not null, capabilities_json text not null,
    route text, risk_json text, status text not null,
    claimed_by text, started_at real, finished_at real, branch text,
    pr_url text, exit_code integer, answer text, usage_json text,
    jordan_verdict text, verdict_at real
);
"""


def _rows(query, args=()):
    db = rt._open_ro()
    if db is None:
        return []
    with closing(db):
        if not db.execute("select 1 from sqlite_master where type='table' and name='agent_jobs'").fetchone():
            return []
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(query, args)]


def save_switch(on, save):
    """Serialize the settings write and worker mirror with job transitions."""
    with closing(rt._open_rw()) as db, db:
        db.execute("begin immediate")
        db.execute("insert or replace into meta(key,value) values('agent_jobs_on',?)",
                   ("1" if on else "0",))
        save()


def _enabled(db):
    row = db.execute("select value from meta where key='agent_jobs_on'").fetchone()
    return bool(row and row[0] == "1" and rivia_toggles.runs(SWITCH))


def reconcile_switch():
    """Repair the worker mirror after an interrupted settings write."""
    saved = rt._read_db_meta("agent_jobs_on")
    expected = "1" if rivia_toggles.runs(SWITCH) else "0"
    if saved == expected or (saved is None and expected == "0"):
        return
    with closing(rt._open_rw()) as db, db:
        db.execute("begin immediate")
        db.execute("insert or replace into meta(key,value) values('agent_jobs_on',?)",
                   ("1" if rivia_toggles.runs(SWITCH) else "0",))


def _risk(job):
    try:
        from rivia_agent_risk import check_agent_job
    except ModuleNotFoundError as exc:
        if exc.name != "rivia_agent_risk":
            raise
        return {"route": "jordan", "why": ["risk check not installed"]}
    with rivia_rules.origin_context("agent"):
        risk = check_agent_job(job)
    if not isinstance(risk, dict) or risk.get("route") not in ("auto", "jordan"):
        return {"route": "jordan", "why": ["risk check returned an invalid route"]}
    return risk


def _relative_path(target):
    path = PurePosixPath(target)
    return bool(target.strip() and "\x00" not in target and not path.is_absolute() and ".." not in path.parts)


def request_agent_job(agent, kind, goal, targets, capabilities):
    if rivia_taint.is_tainted():
        return {"ok": False, "code": "after_untrusted"}
    if not rivia_toggles.runs(SWITCH):
        return {"ok": False, "code": "disabled"}
    if (agent not in AGENTS or not isinstance(kind, str) or kind not in LIMITS
            or not isinstance(goal, str) or not goal.strip() or len(goal) > 1000
            or not isinstance(targets, list) or len(targets) > 20
            or any(not isinstance(t, str) or not _relative_path(t) for t in targets)
            or not isinstance(capabilities, list)
            or any(not isinstance(c, str) or not c.strip() for c in capabilities)):
        return {"ok": False, "code": "bad_job"}

    with closing(rt._open_rw()) as db, db:
        db.execute("begin immediate")
        if not _enabled(db):
            return {"ok": False, "code": "disabled"}
        now = time.time()
        start = datetime.fromtimestamp(now, ZoneInfo("America/New_York")).replace(
            hour=0, minute=0, second=0, microsecond=0)
        db.execute(SCHEMA)
        count = db.execute("select count(*) from agent_jobs where by='rivia' and created>=? and created<?",
                           (start.timestamp(), (start + timedelta(days=1)).timestamp())).fetchone()[0]
        if count >= 5:
            return {"ok": False, "code": "daily_limit"}
        targets_json, capabilities_json = json.dumps(targets), json.dumps(capabilities)
        job_id = db.execute(
            "insert into agent_jobs(created,by,agent,kind,goal,targets_json,capabilities_json,status) "
            "values(?,'rivia',?,?,?,?,?,'proposed')",
            (now, agent, kind, goal, targets_json, capabilities_json)).lastrowid
        job = dict(id=job_id, created=now, by="rivia", agent=agent, kind=kind, goal=goal,
                   targets=targets, capabilities=capabilities, targets_json=targets_json,
                   capabilities_json=capabilities_json, status="proposed")
        risk = _risk(job)
        route = risk["route"]
        status = "queued" if route == "auto" else "waiting_jordan"
        if rivia_taint.is_tainted():
            db.rollback()
            return {"ok": False, "code": "after_untrusted"}
        db.execute("update agent_jobs set route=?,risk_json=?,status=? where id=?",
                   (route, json.dumps(risk), status, job_id))
    return {"ok": True, "id": job_id, "route": route, "status": status}


def settings(body, *, door):
    if door != "app_button" or not isinstance(body, dict):
        raise ValueError("use Jordan's app button")
    job_id, action, verdict = body.get("id"), body.get("action"), body.get("verdict")
    if (type(job_id) is not int or not 0 < job_id < 2**63
            or action not in ("approve", "decline", "verdict")
            or (action == "verdict" and verdict not in ("approved", "rejected"))
            or (action != "verdict" and "verdict" in body)
            or set(body) - {"id", "action", "verdict"}):
        raise ValueError("invalid agent job decision")
    if not _rows("select id from agent_jobs where id=?", (job_id,)):
        raise ValueError("unknown agent job")

    with closing(rt._open_rw()) as db, db:
        db.execute("begin immediate")
        status = db.execute("select status from agent_jobs where id=?", (job_id,)).fetchone()[0]
        if action == "verdict" and status == "done":
            db.execute("update agent_jobs set jordan_verdict=?, verdict_at=? where id=?",
                       (verdict, time.time(), job_id))
        elif status == "waiting_jordan" and action in ("approve", "decline"):
            if action == "approve":
                if not _enabled(db):
                    raise ValueError("agent jobs are switched off")
                db.execute("update agent_jobs set status='approved' where id=?", (job_id,))
            status = "queued" if action == "approve" else "declined"
            db.execute("update agent_jobs set status=? where id=?", (status, job_id))
        else:
            raise ValueError("invalid agent job transition")
    return {"ok": True, "id": job_id, "status": status}


def claim(job_id, worker_id, now=None):
    """Mirror the worker's conditional update. A false result means no claim."""
    if not _rows("select id from agent_jobs where id=?", (job_id,)):
        return False
    with closing(rt._open_rw()) as db, db:
        db.execute("begin immediate")
        if not _enabled(db):
            return False
        updated = db.execute(
            "update agent_jobs set status='running',claimed_by=?,started_at=? where id=? and status='queued'",
            (worker_id, time.time() if now is None else now, job_id))
        return updated.rowcount == 1


def sweep(now=None):
    """Fail overdue claims while preserving completed jobs."""
    if not _rows("select 1 from agent_jobs where status='running' limit 1"):
        return 0
    now = time.time() if now is None else now
    with closing(rt._open_rw()) as db, db:
        return db.execute(
            "update agent_jobs set status='failed',finished_at=? where status='running' "
            "and started_at < ? - 600 - case kind when 'code' then ? when 'test' then ? else ? end",
            (now, now, LIMITS["code"], LIMITS["test"], LIMITS["read"])).rowcount


def waiting(count_only=False):
    query = " from agent_jobs where status='waiting_jordan'"
    if count_only:
        rows = _rows("select count(*) as total" + query)
        return rows[0]["total"] if rows else 0
    rows = _rows("select id,created,agent,kind,goal,risk_json,status" + query + " order by id desc")
    for row in rows:
        row["risk"] = json.loads(row.pop("risk_json"))
    return rows


def screen():
    return {"ok": True, "jobs": _rows(
        "select id,created,by,agent,kind,goal,status,started_at,finished_at,branch,pr_url,"
        "exit_code,substr(answer,1,4000) as answer,jordan_verdict,verdict_at from agent_jobs order by id desc")}


def agent_scores():
    scores = {agent: {"approved": 0, "rejected": 0} for agent in AGENTS}
    for row in _rows("select agent,jordan_verdict,count(*) as total from agent_jobs where status='done' "
                     "and jordan_verdict in ('approved','rejected') group by agent,jordan_verdict"):
        scores[row["agent"]][row["jordan_verdict"]] = row["total"]
    return scores


def my_agent_jobs():
    rows = _rows("select id,agent,kind,goal,status,answer from agent_jobs "
                 "where by='rivia' order by id desc")
    for row in rows:
        answer = row["answer"]
        row["answer"] = None
        if row["status"] == "done" and answer:
            key = "agent_answer_seen:%s" % row["id"]
            with _ANSWER_LOCK:
                with closing(rt._open_ro()) as db:
                    seen = db.execute("select 1 from meta where key=?", (key,)).fetchone()
                if not seen:
                    rivia_agent_pause.note_agent_answer()
                    with closing(rt._open_rw()) as db:
                        db.execute("insert or ignore into meta(key,value) values(?,'1')", (key,))
            rivia_taint.mark("agent_answer")
            row["answer"] = rt.fence(answer[:4000], True)
    return rows
