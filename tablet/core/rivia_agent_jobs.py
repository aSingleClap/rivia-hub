"""Server-owned agent jobs and the routines.db worker interface."""
import json
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import rivia_agent_pause
import rivia_routines as rt
import rivia_rules
import rivia_taint
import rivia_toggles

SWITCH = "agent.jobs.on"
AGENTS = ("claude", "codex", "antigravity")
LIMITS = {"code": 1800, "test": 900, "read": 900}
_WRITE_UP_KEYS = ("changes", "could_break", "best_case", "worst_case", "expect")
_ANSWER_LOCK = threading.Lock()
_ANSWER_TTL_S = 24 * 60 * 60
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
    # The risk check takes exactly its strict schema (rivia_agent_risk.JOB_KEYS); any other field makes it refuse
    # the job as "unsupported scope", so only the scope is passed, never the stored row.
    scope = {key: job[key] for key in ("goal", "targets", "capabilities", "kind")}
    with rivia_rules.origin_context("agent"):
        risk = check_agent_job(scope)
    if not isinstance(risk, dict) or risk.get("route") not in ("auto", "jordan"):
        return {"route": "jordan", "why": ["risk check returned an invalid route"]}
    return risk


def _plain_write_up(value):
    value = value if isinstance(value, dict) else {}
    result = {}
    for key in _WRITE_UP_KEYS:
        text = value.get(key)
        if isinstance(text, str):
            text = re.sub(r"!?\[([^\]\n]+)\]\([^\n)]*\)", r"\1", text)
            text = re.sub(r"<(?:https?://|mailto:)[^>]+>|\b(?:https?://|www\.|mailto:)\S+", "", text,
                          flags=re.IGNORECASE)
            text = re.sub(r"(?m)^\s*(?:#{1,6}\s+|>\s*|[-+*]\s+|\d+[.)]\s+)", "", text)
            text = re.sub(r"`+|\*+|~~+|(?<!\w)_+|_+(?!\w)", "", text)
            text = " ".join(text.split())[:600].rstrip()
        result[key] = text if isinstance(text, str) and text else "Not available."
    return result


def _job_write_up(job, risk):
    try:
        from rivia_agent_risk import write_up

        scope = {key: job[key] for key in ("goal", "targets", "capabilities", "kind")}
        with rivia_rules.origin_context("agent"):
            return _plain_write_up(write_up(dict(scope, risk=risk)))
    except Exception:
        return _plain_write_up(None)


def _relative_path(target):
    return (bool(target) and target == target.strip() and not target.startswith(("~", "/"))
            and not any(char in target for char in "\n\r\x00\\")
            and not any(part in (".", "..") for part in target.split("/")))


def request_agent_job(agent, kind, goal, targets, capabilities):
    if rivia_taint.is_tainted():
        return {"ok": False, "code": "after_untrusted"}
    if not rivia_toggles.runs(SWITCH):
        return {"ok": False, "code": "disabled"}
    if (agent not in AGENTS or not isinstance(kind, str) or kind not in LIMITS
            or not isinstance(goal, str) or not 1 <= len(goal.strip()) <= 1000
            or not isinstance(targets, list) or len(targets) > 20
            or any(not isinstance(t, str) or not _relative_path(t) for t in targets)
            or not isinstance(capabilities, list)
            or any(not isinstance(c, str) or not c.strip() for c in capabilities)):
        return {"ok": False, "code": "bad_job"}

    goal = goal.strip()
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
            "insert into agent_jobs(created,by,agent,kind,goal,targets_json,capabilities_json,risk_json,status) "
            "values(?,'rivia',?,?,?,?,?,?,'proposed')",
            (now, agent, kind, goal, targets_json, capabilities_json,
             json.dumps({"write_up": _plain_write_up(None)}))).lastrowid
    job = dict(id=job_id, created=now, by="rivia", agent=agent, kind=kind, goal=goal,
               targets=targets, capabilities=capabilities, targets_json=targets_json,
               capabilities_json=capabilities_json, status="proposed")
    refusal = None
    try:
        risk = _risk(job)
    except Exception as exc:
        risk = {"why": [f"risk check failed: {type(exc).__name__}"]}
        refusal = "risk_failed"
    route = risk.get("route")
    risk_json = json.dumps(dict(risk, write_up=_job_write_up(job, risk)))

    with closing(rt._open_rw()) as db, db:
        db.execute("begin immediate")
        if refusal is None:
            if not _enabled(db):
                refusal = "disabled"
            elif rivia_taint.is_tainted():
                refusal = "after_untrusted"
        status = "queued" if route == "auto" else "waiting_jordan"
        if refusal:
            status = "cancelled"
        updated = db.execute(
            "update agent_jobs set route=?,risk_json=?,status=? where id=? and status='proposed'",
            (route, risk_json, status, job_id))
        if updated.rowcount == 0:
            return {"ok": False, "code": "changed"}
    if refusal:
        return {"ok": False, "code": refusal}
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
        row = db.execute("select status from agent_jobs where id=?", (job_id,)).fetchone()
        if row is None:
            raise ValueError("unknown agent job")
        status = row[0]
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


def _add_scope_and_risk(rows):
    for row in rows:
        row["targets"] = json.loads(row.pop("targets_json"))
        row["capabilities"] = json.loads(row.pop("capabilities_json"))
        risk = json.loads(row.pop("risk_json") or "{}")
        risk["write_up"] = _plain_write_up(risk.get("write_up"))
        row["risk"] = risk
    return rows


def waiting(count_only=False):
    query = " from agent_jobs where status='waiting_jordan'"
    if count_only:
        rows = _rows("select count(*) as total" + query)
        return rows[0]["total"] if rows else 0
    return _add_scope_and_risk(_rows(
        "select id,created,agent,kind,goal,targets_json,capabilities_json,risk_json,status"
        + query + " order by id desc"))


def screen():
    return {"ok": True, "jobs": _add_scope_and_risk(_rows(
        "select id,created,by,agent,kind,goal,targets_json,capabilities_json,risk_json,"
        "status,started_at,finished_at,branch,pr_url,exit_code,substr(answer,1,4000) as answer,"
        "jordan_verdict,verdict_at from agent_jobs order by id desc"))}


def agent_scores():
    scores = {agent: {"approved": 0, "rejected": 0} for agent in AGENTS}
    for row in _rows("select agent,jordan_verdict,count(*) as total from agent_jobs where status='done' "
                     "and jordan_verdict in ('approved','rejected') group by agent,jordan_verdict"):
        if row["agent"] in scores:
            scores[row["agent"]][row["jordan_verdict"]] = row["total"]
    return scores


def _answer_first_read(job_id, now):
    key = "agent_answer_seen:%s" % job_id
    with _ANSWER_LOCK:
        seen = rt._read_db_meta(key)
        if seen is None:
            # The pause API owns its connection. Only the reader that
            # persisted the marker can apply the pause.
            with closing(rt._open_rw()) as db:
                inserted = db.execute(
                    "insert or ignore into meta(key,value) values(?,?)", (key, str(now)))
                first_reader = inserted.rowcount == 1
            if first_reader:
                rivia_agent_pause.note_agent_answer()
                return now
            seen = rt._read_db_meta(key)
    try:
        return float(seen)
    except (TypeError, ValueError):
        return None


def my_agent_jobs():
    rows = _rows("select id,agent,kind,goal,status,pr_url,substr(answer,1,4000) as answer "
                 "from agent_jobs where by='rivia' order by id desc limit 20")
    now = time.time()
    for row in rows:
        answer = row["answer"]
        row["answer"] = None
        if row["status"] == "done" and answer:
            seen = _answer_first_read(row["id"], now)
            if seen is not None and now - seen < _ANSWER_TTL_S:
                row["answer"] = rt.fence(answer, True)
    if any(row["answer"] is not None for row in rows):
        rivia_taint.mark("agent_answer")
    return rows
