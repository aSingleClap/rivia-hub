"""Server-side talk queue. Only the phone renders notifications and audio."""
import sqlite3
from contextlib import closing, nullcontext
from datetime import datetime, time

import rivia_routines as routines
import rivia_rules as rules
import rivia_time as rtime
import rivia_toggles as toggles
import rivia_trust as trust

# Jordan's New York quiet hours, including midnight.
QUIET_START = time(23, 30)
QUIET_END = time(9)
RETRY_SECONDS = 30 * 60
NEVER_WITHOUT_JORDAN = {
    "send_as_jordan": "Sending as Jordan",
    "spend_money": "Spending money",
    "delete_data": "Deleting his data",
    "calendar_change": "Calendar changes before level-up",
    "edit_code": "Changing her code",
    "edit_settings": "Changing her settings",
    "edit_rules": "Changing her rules",
    "edit_mood": "Changing her mood",
}

SCHEMA = """
create table if not exists talk_queue(
    id integer primary key,
    created real not null,
    topic text not null check(length(topic) between 1 and 120),
    why text not null check(length(why) <= 200),
    source text not null check(source in ('routine','goal','checkin','reminder')),
    source_id text not null,
    status text not null default 'waiting' check(status in ('waiting','told','dropped')),
    told_at real,
    ignored_at real,
    retried integer not null default 0,
    untrusted integer not null default 0
)
"""


def enqueue(topic, why, source, source_id, *, now=None, con=None, untrusted=False):
    """Join the note writer's transaction when present."""
    if source not in ("routine", "goal", "checkin", "reminder"):
        raise ValueError("invalid talk source")
    if type(source_id) not in (str, int) or not str(source_id).strip():
        raise ValueError("a source and source id are required")
    if not isinstance(topic, str) or not topic.strip() or not isinstance(why, str):
        raise ValueError("invalid topic or reason")
    with nullcontext(con) if con is not None else closing(routines._open_rw()) as db:
        db.execute(SCHEMA)
        return db.execute(
            "insert into talk_queue(created,topic,why,source,source_id,untrusted) values(?,?,?,?,?,?)",
            (routines._now(now), topic.strip()[:120], why[:200], source, source_id, untrusted),
        ).lastrowid


def _summary():
    db = routines._open_ro()
    if db is None:
        return 0, None, False
    with closing(db):
        if not db.execute("select 1 from sqlite_master where type='table' and name='talk_queue'").fetchone():
            return 0, None, False
        return db.execute("select count(*), max(ignored_at), max(retried) from talk_queue where status='waiting'").fetchone()


def acknowledge(action, ids, *, now=None):
    if action not in ("ignored", "asked", "told") or not isinstance(ids, list) or not ids or any(
        type(i) is not int or not 0 < i < 2**63 for i in ids
    ):
        raise ValueError("invalid action or ids")
    if not _summary()[0]:
        return 0
    change = "ignored_at=?, retried=0" if action == "ignored" else "status='told', told_at=?"
    placeholders = ",".join("?" for _ in ids)
    with closing(routines._open_rw()) as db:
        return db.execute(
            f"update talk_queue set {change} where status='waiting' and id in ({placeholders})",
            (routines._now(now), *ids),
        ).rowcount


def read_waiting(*, now=None):
    if routines.in_practice_mode() or rules.current_origin() != "chat" or not _summary()[0]:
        return []
    with closing(routines._open_rw()) as db, db:
        db.execute("begin immediate")
        db.row_factory = sqlite3.Row
        rows = [dict(row) for row in db.execute(
            "select id,created,topic,why,source,source_id,untrusted from talk_queue where status='waiting' order by id"
        )]
        if any(row["untrusted"] for row in rows):
            import rivia_taint
            rivia_taint.mark("routine_note", now=routines._taint_now(now))
        db.execute("update talk_queue set status='told', told_at=? where status='waiting'", (routines._now(now),))
        return rows


def may_speak(now=None, *, action="my_talk_queue", preview=False):
    """One permission for the entire waiting batch. Preview never consumes a retry."""
    if action in NEVER_WITHOUT_JORDAN:
        return {"mode": "wait", "why": NEVER_WITHOUT_JORDAN[action] + " requires Jordan"}
    if action != "my_talk_queue":
        return {"mode": "wait", "why": "unknown action"}
    if not toggles.runs("speak.on_own") or trust.kill_state()["killed"]:
        return {"mode": "wait", "why": "switched off"}
    ts = routines._now(now)
    local = datetime.fromtimestamp(ts, rtime.TZ).time()
    if local >= QUIET_START or local < QUIET_END:
        return {"mode": "wait", "why": "quiet hours"}
    p = routines.get_presence(now=ts)
    if not p or p.get("in_call") or p.get("dnd"):
        return {"mode": "wait", "why": "unavailable"}
    try:
        result = rules.evaluate([{"tool": action}], now=ts, origin="proactive")
    except Exception:
        return {"mode": "wait", "why": "rules unavailable"}
    if not result["allowed"] or result.get("needs_confirm"):
        return {"mode": "wait", "why": "hard rule"}
    if p.get("quiet_place"):
        return {"mode": "notify", "why": "quiet place"}
    if not p.get("headphones") or p.get("ringer_silent"):
        return {"mode": "notify", "why": "silent or no headphones"}
    _, ignored, retried = _summary()
    if ignored is not None:
        if retried or ts - ignored < RETRY_SECONDS or not (p.get("app_open") or p.get("live_open")):
            return {"mode": "notify", "why": "ignored"}
        if not preview:
            with closing(routines._open_rw()) as db:
                claimed = db.execute(
                    "update talk_queue set retried=1 where status='waiting' and ignored_at is not null "
                    "and not exists (select 1 from talk_queue where status='waiting' and (retried or ignored_at>?))",
                    (ts - RETRY_SECONDS,),
                ).rowcount
            if not claimed:
                return {"mode": "notify", "why": "retry unavailable"}
    return {"mode": "speak", "why": "headphones"}


def context(*, preview=False, now=None):
    waiting = _summary()[0]
    mode = may_speak(now, preview=preview)["mode"] if waiting else "wait"
    return {"waiting": waiting, "mode": mode}
