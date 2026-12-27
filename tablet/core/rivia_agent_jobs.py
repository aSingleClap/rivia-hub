"""Server-owned agent jobs and the routines.db worker interface."""
import hashlib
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
AGENTS = ("claude", "codex", "antigravity")   # antigravity stays valid for old rows; it can no longer take jobs
OFFERED = ("claude", "codex")                 # the only agents she may pick or offer
_NOT_FINISHED = "('proposed','planning','waiting_jordan','approved','queued','plan_ready')"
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


# Code jobs get a plan Jordan approves first (item 22, decision 69). Columns added to older databases in place.
PLAN_MAX = 1500
PLAN_MINUTES = 10
PLAN_TRIES = 2
EDIT_LIMIT = 1
PLAN_COLUMNS = (("plan", "text"), ("plan_hash", "text"), ("plan_claimed_by", "text"), ("plan_started_at", "real"),
                ("plan_attempts", "integer not null default 0"), ("plan_ready_at", "real"),
                ("approved_plan", "text"), ("approved_hash", "text"), ("approved_at", "real"),
                ("approved_door", "text"), ("goal_edits", "integer not null default 0"))
# The database itself refuses a code job that is queued or running without the approved plan, and refuses any change
# to the plan or goal after approval, so a bug elsewhere (or an old worker) cannot skip the step.
PLAN_TRIGGERS = """
create trigger if not exists agent_code_plan_status before update of status on agent_jobs
when new.kind='code' and new.status in ('queued','running') and (new.approved_plan is null or new.plan is null
    or new.approved_plan is not new.plan or new.approved_hash is null or new.approved_door is not 'app_button')
begin select raise(abort,'a code job needs an approved plan'); end;
create trigger if not exists agent_plan_frozen before update of plan, plan_hash, approved_plan, approved_hash, goal on agent_jobs
when old.approved_plan is not null and (new.plan is not old.plan or new.plan_hash is not old.plan_hash
    or new.approved_plan is not old.approved_plan or new.approved_hash is not old.approved_hash
    or new.goal is not old.goal)
begin select raise(abort,'the approved plan and goal are fixed'); end;
create trigger if not exists agent_plan_once before update of approved_plan on agent_jobs
when old.approved_plan is not null and new.approved_plan is not old.approved_plan
begin select raise(abort,'the approved plan is fixed'); end;
create trigger if not exists agent_code_done_proof before update of status on agent_jobs
when new.kind='code' and new.status='done' and (new.pr_url is null or new.pr_url=''
    or coalesce(json_extract(new.usage_json,'$.tests_passed'),0) != 1 or new.approved_plan is null)
begin select raise(abort,'a code job is done only with a PR and a passing test run'); end;
"""
_SCHEMA_DONE = set()


def plan_hash(job_id, text):
    """What Jordan approves: this job and this exact plan text."""
    return hashlib.sha256(("job:%d\n%s" % (job_id, text)).encode("utf-8")).hexdigest()


def agent_with_room(now=None):
    """Claude Code or Codex, whichever has room (usage under the warning level); Claude Code when it is a tie or
    nothing can be read."""
    try:
        import rivia_agent_usage as usage
        levels = usage.tool_levels(usage.estimate(now=now), now=now)
        rank = {"ok": 0, "unknown": 1, "high": 2}
        return min(OFFERED, key=lambda a: rank.get(levels.get(a, {}).get("level"), 1))
    except Exception:  # noqa: BLE001
        return OFFERED[0]


def reroute_antigravity(db, now=None):
    """Antigravity can't take agent jobs: any job of his that has not finished goes to Claude Code or Codex."""
    if db.execute("select 1 from agent_jobs where agent='antigravity' and status in " + _NOT_FINISHED + " limit 1").fetchone():
        db.execute("update agent_jobs set agent=? where agent='antigravity' and status in " + _NOT_FINISHED,
                   (agent_with_room(now),))


def _ensure_schema():
    path = rt.db_path()
    if path in _SCHEMA_DONE:
        return
    with closing(rt._open_rw()) as db:
        db.execute(SCHEMA)
        have = {r[1] for r in db.execute("pragma table_info(agent_jobs)")}
        for name, decl in PLAN_COLUMNS:
            if name not in have:
                db.execute("alter table agent_jobs add column %s %s" % (name, decl))
        # Code jobs queued before plans existed go back to the plan step; none runs without one.
        db.execute("update agent_jobs set status='planning' where kind='code' and approved_plan is null "
                   "and status in ('queued','approved')")
        db.executescript(PLAN_TRIGGERS)
        reroute_antigravity(db)
    _SCHEMA_DONE.add(path)


def _rows(query, args=()):
    db = rt._open_ro()
    if db is None:
        return []
    with closing(db):
        if not db.execute("select 1 from sqlite_master where type='table' and name='agent_jobs'").fetchone():
            return []
    try:
        _ensure_schema()
    except sqlite3.Error:
        pass
    db = rt._open_ro()
    with closing(db):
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


_MAIL_HEADER = re.compile(r"(?im)^\s*(?:from|to|cc|bcc|subject|date|reply-to|message-id)\s*:.+$")


def _looks_like_email(text):
    """Pasted email (headers or a forwarded-message marker) never goes into a code job's goal."""
    return (len(_MAIL_HEADER.findall(text)) >= 2
            or bool(re.search(r"(?i)-{3,}\s*(?:original|forwarded) message|^>+\s*on .+ wrote:", text, re.M)))


def parse_plan(text):
    """The paths under the plan's "Files:" heading (one per line or comma separated, up to the next heading), or None
    when the plan has no usable file list. At least one path must be a test file (its name contains "test")."""
    if not isinstance(text, str):
        return None
    paths, inside = [], False
    for line in text.split("\n"):
        head = re.match(r"(?i)^\s*files\s*:\s*(.*)$", line)
        if head:
            inside, line = True, head.group(1)
        elif inside and re.match(r"^\s*[A-Za-z][A-Za-z ]{1,30}:\s*", line):
            inside = False
        if inside:
            for item in re.split(r"[,\n]", line):
                item = re.sub(r"^[\s\-*]+|[\s`]+$", "", item).strip("`").strip()
                if item and _relative_path(item) and not item.endswith("/"):
                    paths.append(item)
    if not paths or not any("test" in path.rsplit("/", 1)[-1].lower() for path in paths):
        return None
    return paths


def plan_folders(text):
    """The folders the approved plan allows: the folder of every path in its Files list (exact folder, not below)."""
    return {path.rsplit("/", 1)[0] if "/" in path else "" for path in parse_plan(text) or ()}


def outside_plan(text, changed):
    """Changed paths (relative to the clone) whose folder the approved plan does not list."""
    allowed = plan_folders(text)
    return [path for path in changed
            if (path.rsplit("/", 1)[0] if "/" in path else "") not in allowed]


def _clean_plan(text):
    if not isinstance(text, str):
        return None
    text = "".join(c for c in text.replace("\r\n", "\n") if c == "\n" or c == "\t" or ord(c) >= 32).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text if 1 <= len(text) <= PLAN_MAX and not _looks_like_email(text) else None


def _relative_path(target):
    return (bool(target) and target == target.strip() and not target.startswith(("~", "/"))
            and not any(char in target for char in "\n\r\x00\\")
            and not any(part in (".", "..") for part in target.split("/")))


def request_agent_job(agent, kind, goal, targets, capabilities):
    # T247 A: after outside text the job is still filed, and it always waits for his OK in Approvals.
    if not rivia_toggles.runs(SWITCH):
        return {"ok": False, "code": "disabled"}
    if agent == "antigravity":
        agent = agent_with_room()   # she never picks it; a stray request goes to whichever of the others has room
    if (agent not in OFFERED or not isinstance(kind, str) or kind not in LIMITS
            or not isinstance(goal, str) or not 1 <= len(goal.strip()) <= 1000
            or not isinstance(targets, list) or len(targets) > 20
            or any(not isinstance(t, str) or not _relative_path(t) for t in targets)
            or not isinstance(capabilities, list)
            or any(not isinstance(c, str) or not c.strip() for c in capabilities)):
        return {"ok": False, "code": "bad_job"}

    goal = goal.strip()
    if kind == "code" and (_looks_like_email(goal) or any("mail" in c.lower() for c in capabilities)):
        return {"ok": False, "code": "bad_job"}  # a coding agent never gets raw email text
    _ensure_schema()
    with closing(rt._open_rw()) as db, db:
        db.execute("begin immediate")
        if not _enabled(db):
            return {"ok": False, "code": "disabled"}
        now = time.time()
        start = datetime.fromtimestamp(now, ZoneInfo("America/New_York")).replace(
            hour=0, minute=0, second=0, microsecond=0)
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
    after_outside = rivia_taint.is_tainted()
    try:
        risk = _risk(job)
    except Exception as exc:
        risk = {"why": [f"risk check failed: {type(exc).__name__}"]}
        refusal = "risk_failed"
    route = risk.get("route")
    if kind == "code":
        route = "jordan"  # a code job never routes auto: it gets a plan, and Jordan approves the plan
    risk_json = json.dumps(dict(risk, write_up=_job_write_up(job, risk)))
    after_outside = after_outside or rivia_taint.is_tainted()

    with closing(rt._open_rw()) as db, db:
        db.execute("begin immediate")
        if refusal is None:
            if not _enabled(db):
                refusal = "disabled"
        status = "queued" if route == "auto" else "waiting_jordan"
        if kind == "code":
            status = "planning"
        if after_outside and not refusal:
            # T247 A: filed after outside text: always waits for his OK, whatever its risk; a code job does not
            # start its plan by itself either. The mark goes on the stored risk, which Approvals shows.
            status = "waiting_jordan"
            stored = json.loads(risk_json)
            stored["after_outside_text"] = True
            stored["after_outside_text_note"] = rivia_taint.AFTER_MARK
            risk_json = json.dumps(stored)
        if refusal:
            status = "cancelled"
        updated = db.execute(
            "update agent_jobs set route=?,risk_json=?,status=? where id=? and status='proposed'",
            (route, risk_json, status, job_id))
        if updated.rowcount == 0:
            return {"ok": False, "code": "changed"}
    if refusal:
        return {"ok": False, "code": refusal}
    out = {"ok": True, "id": job_id, "route": route, "status": status}
    if after_outside:
        out["after_outside_text"] = True
        out["say"] = ("Filed %s. It waits for your OK under Activity, Approvals; nothing starts before you tap it."
                      % rivia_taint.AFTER_MARK)
    return out


def settings(body, *, door):
    if door != "app_button" or not isinstance(body, dict):
        raise ValueError("use Jordan's app button")
    job_id, action, verdict = body.get("id"), body.get("action"), body.get("verdict")
    if (type(job_id) is not int or not 0 < job_id < 2**63
            or action not in ("approve", "decline", "verdict", "edit_goal")
            or (action == "verdict" and verdict not in ("approved", "rejected"))
            or (action != "verdict" and "verdict" in body)
            or ("plan_hash" in body and (action != "approve" or not isinstance(body["plan_hash"], str)))
            or ("goal" in body and (action != "edit_goal" or not isinstance(body["goal"], str)))
            or (action == "edit_goal" and "goal" not in body)
            or set(body) - {"id", "action", "verdict", "plan_hash", "goal"}):
        raise ValueError("invalid agent job decision")
    if not _rows("select id from agent_jobs where id=?", (job_id,)):
        raise ValueError("unknown agent job")

    with closing(rt._open_rw()) as db, db:
        db.execute("begin immediate")
        row = db.execute("select status,kind,plan,plan_hash,goal_edits from agent_jobs where id=?",
                         (job_id,)).fetchone()
        if row is None:
            raise ValueError("unknown agent job")
        status, kind, plan, stored_hash, edits = row
        if action == "verdict" and status == "done":
            db.execute("update agent_jobs set jordan_verdict=?, verdict_at=? where id=?",
                       (verdict, time.time(), job_id))
        elif kind == "code" and action == "approve" and status == "plan_ready":
            # One approval, for this job and exactly this plan text; anything else asks again.
            if not _enabled(db):
                raise ValueError("agent jobs are switched off")
            if body.get("plan_hash") != stored_hash or not plan or stored_hash != plan_hash(job_id, plan):
                raise ValueError("the plan changed; look at it again")
            now = time.time()
            changed = db.execute(
                "update agent_jobs set approved_plan=plan, approved_hash=plan_hash, approved_at=?, "
                "approved_door='app_button', status='queued' where id=? and status='plan_ready' and plan_hash=?",
                (now, job_id, stored_hash)).rowcount
            if changed != 1:
                raise ValueError("the plan changed; look at it again")
            status = "queued"
        elif kind == "code" and action == "approve" and status == "waiting_jordan":
            # Asked for before plans existed: his yes starts the plan step, never the build.
            if not _enabled(db):
                raise ValueError("agent jobs are switched off")
            db.execute("update agent_jobs set status='planning' where id=? and status='waiting_jordan'", (job_id,))
            status = "planning"
        elif kind == "code" and action == "decline" and status in ("planning", "plan_ready", "waiting_jordan"):
            db.execute("update agent_jobs set status='declined',finished_at=? where id=?", (time.time(), job_id))
            status = "declined"
        elif kind == "code" and action == "edit_goal" and status == "plan_ready":
            if edits >= EDIT_LIMIT:
                raise ValueError("the goal can be edited once")
            goal = body["goal"].strip()
            if not 1 <= len(goal) <= 1000 or _looks_like_email(goal):
                raise ValueError("invalid goal")
            db.execute("update agent_jobs set goal=?, goal_edits=goal_edits+1, status='planning', plan=null, "
                       "plan_hash=null, plan_claimed_by=null, plan_started_at=null, plan_attempts=0, "
                       "plan_ready_at=null where id=? and status='plan_ready'", (goal, job_id))
            status = "planning"
        elif kind != "code" and status == "waiting_jordan" and action in ("approve", "decline"):
            if "plan_hash" in body:
                raise ValueError("invalid agent job decision")
            if action == "approve":
                if not _enabled(db):
                    raise ValueError("agent jobs are switched off")
                db.execute("update agent_jobs set status='approved' where id=?", (job_id,))
            status = "queued" if action == "approve" else "declined"
            db.execute("update agent_jobs set status=? where id=?", (status, job_id))
        else:
            raise ValueError("invalid agent job transition")
    return {"ok": True, "id": job_id, "status": status}


def plan_claim(job_id, worker_id, now=None):
    """The worker takes a job in `planning` to write its plan. False means no claim."""
    if not _rows("select id from agent_jobs where id=?", (job_id,)):
        return False
    with closing(rt._open_rw()) as db, db:
        db.execute("begin immediate")
        if not _enabled(db):
            return False
        return db.execute(
            "update agent_jobs set plan_claimed_by=?, plan_started_at=?, plan_attempts=plan_attempts+1 "
            "where id=? and kind='code' and status='planning' and plan_claimed_by is null",
            (worker_id, time.time() if now is None else now, job_id)).rowcount == 1


def plan_submit(job_id, worker_id, text, now=None):
    """The worker hands in the plan: planning -> plan_ready. Only the claiming worker, only once."""
    plan = _clean_plan(text)
    if plan is None or parse_plan(plan) is None:
        return {"ok": False, "code": "bad_plan"}
    with closing(rt._open_rw()) as db, db:
        db.execute("begin immediate")
        changed = db.execute(
            "update agent_jobs set status='plan_ready', plan=?, plan_hash=?, plan_ready_at=?, plan_claimed_by=null "
            "where id=? and kind='code' and status='planning' and plan_claimed_by=?",
            (plan, plan_hash(job_id, plan), time.time() if now is None else now, job_id, worker_id)).rowcount
    if changed != 1:
        return {"ok": False, "code": "not_yours"}
    _announce_quietly()
    return {"ok": True, "id": job_id, "status": "plan_ready"}


def plan_fail(job_id, worker_id, reason, now=None):
    """The worker could not make a plan: planning -> failed, with a short plain reason."""
    reason = " ".join(str(reason or "no plan").split())[:200]
    with closing(rt._open_rw()) as db, db:
        db.execute("begin immediate")
        changed = db.execute(
            "update agent_jobs set status='failed', finished_at=?, answer=? "
            "where id=? and kind='code' and status='planning' and plan_claimed_by=?",
            (time.time() if now is None else now, reason, job_id, worker_id)).rowcount
    if changed == 1:
        _announce_quietly()
    return changed == 1


def claim(job_id, worker_id, now=None):
    """Mirror the worker's conditional update. A false result means no claim."""
    if not _rows("select id from agent_jobs where id=?", (job_id,)):
        return False
    with closing(rt._open_rw()) as db, db:
        db.execute("begin immediate")
        if not _enabled(db):
            return False
        row = db.execute("select kind,approved_plan,approved_hash,plan from agent_jobs where id=?",
                         (job_id,)).fetchone()
        if row and row[0] == "code" and not (row[1] and row[1] == row[3] and row[2] == plan_hash(job_id, row[1])):
            return False
        try:
            updated = db.execute(
                "update agent_jobs set status='running',claimed_by=?,started_at=? where id=? and status='queued'",
                (worker_id, time.time() if now is None else now, job_id))
        except sqlite3.IntegrityError:
            return False
        return updated.rowcount == 1


def sweep(now=None):
    """Fail overdue claims while preserving completed jobs; release or fail stuck plan claims; speak up."""
    now = time.time() if now is None else now
    if _rows("select 1 from agent_jobs where status='planning' and plan_claimed_by is not null limit 1"):
        with closing(rt._open_rw()) as db, db:
            late = now - PLAN_MINUTES * 60 - 120
            db.execute("update agent_jobs set status='failed',finished_at=?,answer='The plan was not finished.' "
                       "where status='planning' and plan_claimed_by is not null and plan_started_at < ? "
                       "and plan_attempts>=?", (now, late, PLAN_TRIES))
            db.execute("update agent_jobs set plan_claimed_by=null,plan_started_at=null "
                       "where status='planning' and plan_claimed_by is not null and plan_started_at < ?", (late,))
    _announce_quietly()
    if _rows("select 1 from agent_jobs where agent='antigravity' and status in " + _NOT_FINISHED + " limit 1"):
        with closing(rt._open_rw()) as db, db:
            reroute_antigravity(db, now)
    if not _rows("select 1 from agent_jobs where status='running' limit 1"):
        return 0
    with closing(rt._open_rw()) as db, db:
        return db.execute(
            "update agent_jobs set status='failed',finished_at=? where status='running' "
            "and started_at < ? - 600 - case kind when 'code' then ? when 'test' then ? else ? end",
            (now, now, LIMITS["code"], LIMITS["test"], LIMITS["read"])).rowcount


_TELL = {
    "plan_ready": ("plan", "I worked out a plan for the change you asked for. It's waiting for your okay.",
                   "A plan is ready for Jordan to approve."),
    "done": ("done", "The change you asked for is built and tested. It's ready for you to look at.",
             "A code change finished with passing tests."),
    "failed": ("failed", "I couldn't finish the change you asked for.", "A code job failed."),
    "timed_out": ("failed", "I couldn't finish the change you asked for.", "A code job ran out of time."),
}


def _announce_quietly():
    try:
        announce()
    except Exception:
        pass


def announce():
    """Rivia tells Jordan, once per event, in her own words (talk queue): plan ready, done, or failed."""
    rows = _rows("select id,status from agent_jobs where kind='code' and status in ('plan_ready','done','failed',"
                 "'timed_out') order by id")
    if not rows:
        return 0
    import rivia_speak
    told = 0
    for item in rows:
        event, topic, why = _TELL[item["status"]]
        key = "agent_job_told:%s:%s" % (item["id"], event)
        with closing(rt._open_rw()) as db, db:
            db.execute("begin immediate")
            if db.execute("insert or ignore into meta(key,value) values(?,?)", (key, str(time.time()))).rowcount:
                rivia_speak.enqueue(topic, why, "checkin", "agent_job:%s:%s" % (item["id"], event), con=db)
                told += 1
    return told


_NOTES = {
    "planning": "I'm getting a plan ready. Nothing gets built until you approve it.",
    "plan_ready": "The plan is ready for your okay. Nothing gets built until you approve it.",
    "queued": "You approved the plan. I'll start building soon.",
    "running": "I'm working on it now.",
    "done": "Finished. Nothing is merged or installed until you and I say so.",
    "failed": "I couldn't finish this one.",
    "timed_out": "This one took too long and I stopped it.",
    "declined": "You said no, so I won't do it.",
}
PLAN_COLS = "plan,plan_hash,approved_plan,approved_at,goal_edits,plan_claimed_by"


def status_note(row):
    if row.get("kind") == "code":
        if row.get("status") == "planning" and not row.get("plan_claimed_by"):
            return "I'm waiting to start the plan. Nothing gets built until you approve one."
        return _NOTES.get(row.get("status"), "")
    return ""


def _add_scope_and_risk(rows):
    for row in rows:
        row["targets"] = json.loads(row.pop("targets_json"))
        row["capabilities"] = json.loads(row.pop("capabilities_json"))
        risk = json.loads(row.pop("risk_json") or "{}")
        risk["write_up"] = _plain_write_up(risk.get("write_up"))
        row["risk"] = risk
        row["status_note"] = status_note(row)
        if risk.get("after_outside_text"):
            row["after_outside_text"] = True
            row["status_note"] = (rivia_taint.AFTER_MARK + " " + (row["status_note"] or "")).strip()
        row["plan_started"] = bool(row.pop("plan_claimed_by", None))
        row["can_edit_goal"] = (row.get("kind") == "code" and row.get("status") == "plan_ready"
                                and (row.get("goal_edits") or 0) < EDIT_LIMIT)
    return rows


def waiting(count_only=False):
    query = " from agent_jobs where status in ('waiting_jordan','plan_ready')"
    if count_only:
        rows = _rows("select count(*) as total" + query)
        return rows[0]["total"] if rows else 0
    return _add_scope_and_risk(_rows(
        "select id,created,agent,kind,goal,targets_json,capabilities_json,risk_json,status," + PLAN_COLS
        + query + " order by id desc"))


def screen():
    return {"ok": True, "jobs": _add_scope_and_risk(_rows(
        "select id,created,by,agent,kind,goal,targets_json,capabilities_json,risk_json,"
        "status,started_at,finished_at,branch,pr_url,exit_code,substr(answer,1,4000) as answer,"
        "jordan_verdict,verdict_at," + PLAN_COLS + " from agent_jobs order by id desc"))}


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
    rows = _rows("select id,agent,kind,goal,status,pr_url,plan_claimed_by,substr(answer,1,4000) as answer "
                 "from agent_jobs where by='rivia' order by id desc limit 20")
    now = time.time()
    for row in rows:
        row["note"] = status_note(row)
        row.pop("plan_claimed_by", None)
        answer = row["answer"]
        row["answer"] = None
        if row["status"] == "done" and answer:
            seen = _answer_first_read(row["id"], now)
            if seen is not None and now - seen < _ANSWER_TTL_S:
                row["answer"] = rt.fence(answer, True)
    if any(row["answer"] is not None for row in rows):
        rivia_taint.mark("agent_answer")
    return rows
