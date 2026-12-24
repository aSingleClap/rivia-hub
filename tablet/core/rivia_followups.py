"""Topics Jordan wants Rivia to bring up, tracked promises, morning check-in, and mutes (wishlist 5+29).

Stored in routines.db (`followups`, `followup_firings`, `followup_daily_counts`, `followup_checkins`, and `meta`).
No schema change to talk_queue: every firing uses source='reminder' and source_id='followup:<id>'.
Morning check-ins are built at delivery time (not at queueing time), and raises are counted at delivery so dropping
a waiting item loses nothing. Every firing and delivery respects rivia_speak's switches and mutes.
Nothing here touches Rivia's mood, switches, skill levels, or memories.
"""
import math
import re
import sqlite3
import sys
import threading
import time as _time
from contextlib import closing
from datetime import date, datetime, time, timedelta

import rivia_routines as routines
import rivia_rules as rules
import rivia_speak as speak
import rivia_store as store
import rivia_taint as taint
import rivia_time as rtime
import rivia_toggles as toggles

KINDS = ("topic", "promise", "checkin")
USER_KINDS = ("topic", "promise")
AUTHORS = ("jordan", "rivia")
STATUSES = ("active", "done", "dropped")
CLOSE_HOW = {"done": "done", "drop": "dropped"}

TEXT_MAX = 120
WHY_MAX = 200
EVERY_DAYS_MIN = 1
EVERY_DAYS_MAX = 30
PROMISE_INTERVAL_DAYS = 3
PROMISE_MAX_RAISES = 3
DAILY_FIRING_CAP = 4
MAX_RIVIA_ADDS_PER_DAY = 10
MAX_FOLLOWUPS = 200
MY_FOLLOWUPS_MAX = 50
FIRING_KEEP_DAYS = 30
TICK_DB_TIMEOUT_S = 1.0

MUTE_ALWAYS = -1.0
_MUTE_DURATIONS = {
    "1d": 86400,
    "1_day": 86400,
    "day": 86400,
    "1 day": 86400,
    "1w": 7 * 86400,
    "1_week": 7 * 86400,
    "week": 7 * 86400,
    "1 week": 7 * 86400,
    "always": -1,
    "forever": -1,
}

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?$")
_MAX_EPOCH = 4102444800.0  # 2100-01-01T00:00:00Z

_META_CHECKIN_ON = "followups_checkin_on"
_META_CHECKIN_LAST_DAY = "followups_checkin_last_day"
_META_RIVIA_ADDS_DAY = "followups_rivia_adds_day"
_META_RIVIA_ADDS_COUNT = "followups_rivia_adds_count"
_META_MUTE_PREFIX = "followups_mute_kind_"

_CHECKIN_PLACEHOLDER_TOPIC = "Morning check-in"
_CHECKIN_PLACEHOLDER_WHY = "morning check-in"

AFTER_UNTRUSTED_SAY = (
    "I just read outside text (an email or notification), so I won't do that for a few minutes. "
    "You can do it yourself, or ask again in 10 minutes."
)

_SCHEMA_STATEMENTS = (
    """
    create table if not exists followups(
        id integer primary key,
        kind text not null check(kind in ('topic','promise','checkin')),
        text text not null check(length(text) between 1 and 120),
        due_at real,
        every_days integer check(every_days is null or (every_days between 1 and 30)),
        author text not null check(author in ('jordan','rivia')),
        status text not null default 'active' check(status in ('active','done','dropped')),
        muted_until real,
        last_raised real,
        raised_count integer not null default 0 check(raised_count >= 0),
        created_at real not null,
        done_at real
    )
    """,
    "create index if not exists followups_status_kind on followups(status, kind)",
    """
    create table if not exists followup_firings(
        id integer primary key,
        followup_id integer not null,
        kind text not null check(kind in ('topic','promise','checkin')),
        at real not null,
        day text not null
    )
    """,
    "create index if not exists followup_firings_day on followup_firings(day)",
    """
    create table if not exists followup_daily_counts(
        day text not null,
        kind text not null,
        count integer not null default 0 check(count >= 0),
        primary key (day, kind)
    )
    """,
    """
    create table if not exists followup_checkins(
        day text primary key,
        followup_id integer not null unique,
        cal_label text,
        cal_untrusted integer not null default 0,
        created_at real not null
    )
    """,
)

SCHEMA = ";\n".join(stmt.strip() for stmt in _SCHEMA_STATEMENTS) + ";\n"

_COLUMNS = (
    "id, kind, text, due_at, every_days, author, status, muted_until, "
    "last_raised, raised_count, created_at, done_at"
)
_LOCK = threading.RLock()
_BG_LOCK = threading.Lock()
_CHECKIN_IN_FLIGHT = set()
_BG_THREADS = set()


class FollowupError(ValueError):
    """A request that cannot be filed. .code is a short machine word, str(e) is plain words for Jordan."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _log(msg):
    print("rivia followups: %s" % msg, file=sys.stderr)


# ---------- database helpers ----------

def _has_table(db, name):
    return db.execute(
        "select 1 from sqlite_master where type='table' and name=?",
        (name,),
    ).fetchone() is not None


def _ensure_tables(db):
    """Ensure follow-up tables exist on an already-open RW connection without implicit COMMIT."""
    for stmt in _SCHEMA_STATEMENTS:
        db.execute(stmt)


def _open_ro(timeout: float | None = None):
    return routines._open_ro() if timeout is None else routines._open_ro(timeout=timeout)


def _open_rw(timeout: float | None = None):
    db = routines._open_rw() if timeout is None else routines._open_rw(timeout=timeout)
    try:
        db.executescript(SCHEMA)
        return db
    except BaseException:
        db.close()
        raise


def _row(r):
    keys = (
        "id", "kind", "text", "due_at", "every_days", "author", "status",
        "muted_until", "last_raised", "raised_count", "created_at", "done_at",
    )
    return dict(zip(keys, r))


def _get(db, fid):
    r = db.execute(f"select {_COLUMNS} from followups where id=?", (fid,)).fetchone()
    return _row(r) if r else None


def _rows(db, where="", args=()):
    return [_row(r) for r in db.execute(f"select {_COLUMNS} from followups {where} order by id", args)]


def _source_id(fid):
    return "followup:%d" % fid


def _parse_followup_source_id(source_id):
    if not isinstance(source_id, str) or not source_id.startswith("followup:"):
        return None
    tail = source_id[len("followup:"):]
    if not tail.isdigit():
        return None
    fid = int(tail)
    return fid if 0 < fid < 2**63 else None


def wait_background(timeout: float = 5.0) -> bool:
    """Wait for any in-flight background morning check-in threads. Returns True when all finish."""
    deadline = _time.monotonic() + timeout
    while True:
        with _BG_LOCK:
            threads = [t for t in _BG_THREADS if t.is_alive()]
        if not threads:
            return True
        remaining = deadline - _time.monotonic()
        if remaining <= 0:
            return False
        threads[0].join(timeout=remaining)


def _is_checkin_in_flight(day):
    key = (routines.db_path(), day)
    with _BG_LOCK:
        return key in _CHECKIN_IN_FLIGHT


# ---------- validation ----------

def _clean_text(value):
    if not isinstance(value, str) or not value.strip():
        raise FollowupError("bad_request", "text is required")
    cleaned = " ".join(value.split())
    if not cleaned or not cleaned.isprintable():
        raise FollowupError("bad_request", "text must be printable plain words")
    if len(cleaned) > TEXT_MAX:
        raise FollowupError("bad_request", "text must be %d characters or fewer" % TEXT_MAX)
    return cleaned


def _clean_id(value):
    if type(value) is not int or not (0 < value < 2**63):
        raise FollowupError("bad_request", "id must be a positive whole number")
    return value


def _clean_every_days(value, kind):
    if value is None:
        return None
    if kind != "topic":
        raise FollowupError("bad_request", "only topics can repeat with every_days")
    if type(value) is not int or not (EVERY_DAYS_MIN <= value <= EVERY_DAYS_MAX):
        raise FollowupError("bad_request", "every_days must be a whole number from 1 to 30")
    return value


def _parse_due(value):
    """Parse due_at / due_date -> float epoch seconds or None. Rejects malformed values."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise FollowupError("bad_request", "due date must be a date or timestamp, not a boolean")
    if isinstance(value, (int, float)):
        fval = float(value)
        if not math.isfinite(fval) or fval < 0 or fval > _MAX_EPOCH:
            raise FollowupError("bad_request", "due_at is out of range")
        return fval
    if isinstance(value, str):
        s = value.strip()
        if not s:
            raise FollowupError("bad_request", "due date cannot be blank whitespace")
        if _DATE_RE.match(s):
            try:
                d = date.fromisoformat(s)
            except ValueError:
                raise FollowupError("bad_request", "due_date is not a valid calendar date") from None
            return float(datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=rtime.TZ).timestamp())
        if _DT_RE.match(s):
            try:
                dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            except ValueError:
                raise FollowupError("bad_request", "due_date is not a valid date/time") from None
            if dt.tzinfo is None:
                slot = dt.replace(tzinfo=rtime.TZ)
                ts_val = slot.timestamp()
                # Nonexistent DST spring-forward wall minute: advance to the first valid local minute.
                while rtime.dt(ts_val).replace(tzinfo=None) != slot.replace(tzinfo=None):
                    slot += timedelta(minutes=1)
                    ts_val = slot.timestamp()
                return float(ts_val)
            return float(dt.timestamp())
        raise FollowupError("bad_request", "due_date must be YYYY-MM-DD or YYYY-MM-DDTHH:MM")
    raise FollowupError("bad_request", "due_at must be a date string or timestamp")


def _parse_mute_delta(duration):
    if duration is True or duration is False:
        raise FollowupError("bad_request", "duration must be 1d, 1w or always")
    if duration == -1:
        return -1
    if isinstance(duration, str):
        key = " ".join(duration.strip().lower().split())
        if key in _MUTE_DURATIONS:
            return _MUTE_DURATIONS[key]
    raise FollowupError("bad_request", "duration must be 1d, 1w or always")


def _parse_mute_duration(duration, ts):
    delta = _parse_mute_delta(duration)
    return MUTE_ALWAYS if delta == -1 else float(ts + delta)


# ---------- settings, mutes and per-date counters ----------

def _is_muted_value(muted_until, ts):
    if muted_until is None:
        return False
    if muted_until == MUTE_ALWAYS:
        return True
    return ts < muted_until


def _parse_meta_mute(raw):
    if raw is None or raw == "":
        return None
    try:
        val = float(raw)
    except ValueError:
        return None
    if val == MUTE_ALWAYS:
        return MUTE_ALWAYS
    return val if math.isfinite(val) else None


def _latest_checkin_day(db, legacy_day=None):
    best = legacy_day if isinstance(legacy_day, str) and legacy_day else None
    if db is not None and _has_table(db, "followup_checkins"):
        row = db.execute("select max(day) from followup_checkins").fetchone()
        if row and row[0]:
            if best is None or row[0] > best:
                best = row[0]
    return best


def _has_checkin_for_day(db, day):
    if db is None:
        return False
    if _has_table(db, "followup_checkins"):
        if db.execute("select 1 from followup_checkins where day=?", (day,)).fetchone() is not None:
            return True
    if _has_table(db, "meta"):
        row = db.execute("select value from meta where key=?", (_META_CHECKIN_LAST_DAY,)).fetchone()
        if row and row[0] == day:
            return True
    return False


def _read_settings_and_mutes(db, ts):
    """Read checkin_on, kind mutes, and latest checkin day. Works on RO or RW connections."""
    if db is None or not _has_table(db, "meta"):
        return True, {k: None for k in KINDS}, _latest_checkin_day(db)
    keys = (
        _META_CHECKIN_ON,
        _META_CHECKIN_LAST_DAY,
        _META_MUTE_PREFIX + "topic",
        _META_MUTE_PREFIX + "promise",
        _META_MUTE_PREFIX + "checkin",
    )
    placeholders = ",".join("?" for _ in keys)
    vals = dict(db.execute(f"select key, value from meta where key in ({placeholders})", keys))
    checkin_on = vals.get(_META_CHECKIN_ON, "True") == "True"
    last_checkin_day = _latest_checkin_day(db, vals.get(_META_CHECKIN_LAST_DAY) or None)
    raw_mutes = {k: _parse_meta_mute(vals.get(_META_MUTE_PREFIX + k)) for k in KINDS}
    active_mutes = {
        k: (v if _is_muted_value(v, ts) else None)
        for k, v in raw_mutes.items()
    }
    return checkin_on, active_mutes, last_checkin_day


def _fired_total_today(db, day):
    """Delivered firings for day plus still-waiting follow-up talk items queued on day."""
    if db is None:
        return 0
    total = 0
    if _has_table(db, "followup_firings"):
        total += db.execute("select count(*) from followup_firings where day=?", (day,)).fetchone()[0]
    if _has_table(db, "talk_queue"):
        for (created,) in db.execute(
            "select created from talk_queue "
            "where status='waiting' and source='reminder' and source_id like 'followup:%'"
        ):
            if isinstance(created, (int, float)) and rtime.day_key(created) == day:
                total += 1
    return total


def _rivia_adds_today(db, day):
    """Per-date count of promises Rivia added on day (one row per date; legacy meta fallback)."""
    if db is None:
        return 0
    if _has_table(db, "followup_daily_counts"):
        row = db.execute(
            "select count from followup_daily_counts where day=? and kind='rivia_adds'",
            (day,),
        ).fetchone()
        if row is not None:
            return max(0, int(row[0]))
    if not _has_table(db, "meta"):
        return 0
    vals = dict(db.execute(
        "select key, value from meta where key in (?, ?)",
        (_META_RIVIA_ADDS_DAY, _META_RIVIA_ADDS_COUNT),
    ))
    if vals.get(_META_RIVIA_ADDS_DAY) != day:
        return 0
    try:
        return max(0, int(vals.get(_META_RIVIA_ADDS_COUNT, "0")))
    except ValueError:
        return 0


def _bump_rivia_adds_today(db, day):
    """Increment the per-date row for day inside an active write transaction."""
    row = db.execute(
        "select count from followup_daily_counts where day=? and kind='rivia_adds'",
        (day,),
    ).fetchone()
    if row is None:
        base = _rivia_adds_today(db, day)
        new_val = base + 1
        db.execute(
            "insert into followup_daily_counts(day, kind, count) values(?, 'rivia_adds', ?)",
            (day, new_val),
        )
        return new_val
    new_val = max(0, int(row[0])) + 1
    db.execute(
        "update followup_daily_counts set count=? where day=? and kind='rivia_adds'",
        (new_val, day),
    )
    return new_val


def _public(row, ts, kind_mutes):
    own_muted = _is_muted_value(row["muted_until"], ts)
    kind_muted = _is_muted_value(kind_mutes.get(row["kind"]), ts)
    return {
        "id": row["id"],
        "kind": row["kind"],
        "text": row["text"],
        "due_at": row["due_at"],
        "due_date": rtime.day_key(row["due_at"]) if row["due_at"] is not None else None,
        "every_days": row["every_days"],
        "author": row["author"],
        "added_by_rivia": row["author"] == "rivia",
        "status": row["status"],
        "muted_until": row["muted_until"] if own_muted else None,
        "muted": own_muted or kind_muted,
        "item_muted": own_muted,
        "last_raised": row["last_raised"],
        "raised_count": row["raised_count"],
        "created_at": row["created_at"],
        "done_at": row["done_at"],
    }


def get_settings(*, now=None):
    ts = routines._now(now)
    db = _open_ro()
    if db is None:
        return {"checkin_on": True, "muted_kinds": {k: None for k in KINDS}}
    with closing(db):
        checkin_on, kind_mutes, _ = _read_settings_and_mutes(db, ts)
        return {"checkin_on": checkin_on, "muted_kinds": kind_mutes}


def update_settings(changes, *, now=None):
    if not isinstance(changes, dict) or not changes or changes.keys() - {"checkin_on"}:
        raise FollowupError("bad_request", "send checkin_on (true or false)")
    val = changes["checkin_on"]
    if type(val) is not bool:
        raise FollowupError("bad_request", "checkin_on must be true or false")
    with _LOCK, closing(_open_rw()) as db, db:
        db.execute("begin immediate")
        ts = routines._now(now)
        store.set_meta(db, _META_CHECKIN_ON, val)
        if not val:
            _drop_kind_waiting(db, "checkin", ts)
        checkin_on, kind_mutes, _ = _read_settings_and_mutes(db, ts)
        return {"checkin_on": checkin_on, "muted_kinds": kind_mutes}


def _drop_kind_waiting(db, kind, ts=None):
    ids = [_source_id(r[0]) for r in db.execute("select id from followups where kind=?", (kind,))]
    dropped = speak.drop_waiting(source="reminder", source_ids=ids, con=db) if ids else 0
    if kind == "checkin":
        db.execute(
            "update followups set status='dropped', done_at=? where kind='checkin' and status='active'",
            (ts if ts is not None else routines._now(),),
        )
    return dropped


# ---------- live check-in refresh & delivery ----------

def _waiting_own_ids(db):
    if db is None or not _has_table(db, "talk_queue"):
        return set()
    out = set()
    for (sid,) in db.execute(
        "select source_id from talk_queue where status='waiting' and source='reminder' and source_id like 'followup:%'"
    ):
        fid = _parse_followup_source_id(sid)
        if fid is not None:
            out.add(fid)
    return out


def _forgotten_ids(db, gone):
    """Topics and promises that carry something he asked her to forget after they were put on the list (rivia_speak.
    forgotten). They aren't brought up, and nothing about them changes."""
    return {r["id"] for r in _rows(db, "where status='active' and kind in ('topic','promise')")
            if gone.hides(r["text"], at=r["created_at"])}


def _checkin_meta_row(db, cid):
    if db is None or not _has_table(db, "followup_checkins"):
        return None
    r = db.execute(
        "select day, cal_label, cal_untrusted, created_at from followup_checkins where followup_id=?",
        (cid,),
    ).fetchone()
    if r is None:
        return None
    return {"day": r[0], "cal_label": r[1], "cal_untrusted": bool(r[2]), "created_at": r[3]}


def _build_checkin_live(db, cid, ts, *, exclude_ids=None, gone=None):
    """Build a waiting morning check-in from live DB state at ts.
    Returns (text, why, untrusted_bool, used_rows) or (None, None, False, []) if nothing is left."""
    checkin_on, kind_mutes, _ = _read_settings_and_mutes(db, ts)
    if not checkin_on or _is_muted_value(kind_mutes.get("checkin"), ts):
        return None, None, False, []
    frow = _get(db, cid)
    if frow is None or frow["kind"] != "checkin" or frow["status"] != "active":
        return None, None, False, []
    day = rtime.day_key(ts)
    meta = _checkin_meta_row(db, cid)
    if meta is not None:
        if meta["day"] != day:
            return None, None, False, []
        cal_label = meta["cal_label"] or None
        cal_untrusted = bool(meta["cal_untrusted"]) if cal_label else False
    else:
        if rtime.day_key(frow["created_at"]) != day:
            return None, None, False, []
        cal_label, cal_untrusted = None, False
    gone = speak.forgotten() if gone is None else gone
    if cal_label and gone.hides(cal_label):
        cal_label = None
    skip = _waiting_own_ids(db) | _forgotten_ids(db, gone)
    if exclude_ids:
        skip = skip | set(exclude_ids)
    rows = _rows(db, "where status='active' and kind in ('topic','promise')")
    due_promise = next(
        (
            r for r in rows
            if r["kind"] == "promise"
            and r["id"] not in skip
            and not _row_muted(r, kind_mutes, ts)
            and _promise_due(r, ts)
        ),
        None,
    )
    due_topic = next(
        (
            r for r in rows
            if r["kind"] == "topic"
            and r["id"] not in skip
            and not _row_muted(r, kind_mutes, ts)
            and _topic_due(r, ts)
        ),
        None,
    )
    text, why, used_rows = _build_checkin_text(cal_label, due_promise, due_topic)
    if not text:
        return None, None, False, []
    return text, why, bool(cal_label and cal_untrusted), used_rows


def _refresh_waiting_checkins(db, ts):
    """Drop any waiting morning check-in that now has nothing active, unmuted and due left."""
    if db is None or not _has_table(db, "talk_queue") or not _has_table(db, "followups"):
        return 0
    dropped = 0
    qrows = db.execute(
        "select id, source_id from talk_queue "
        "where status='waiting' and source='reminder' and source_id like 'followup:%'"
    ).fetchall()
    for qid, sid in qrows:
        cid = _parse_followup_source_id(sid)
        if cid is None:
            continue
        frow = _get(db, cid)
        if frow is None or frow["kind"] != "checkin":
            continue
        text, _, _, _ = _build_checkin_live(db, cid, ts)
        if not text:
            db.execute("update talk_queue set status='dropped' where id=?", (qid,))
            if frow["status"] == "active":
                db.execute("update followups set status='dropped', done_at=? where id=?", (ts, cid))
            dropped += 1
    return dropped


def waiting_deliverable(db, source_id, ts, gone):
    """Read-only delivery gate for a waiting talk_queue follow-up item at ts (used by rivia_speak). gone: what he asked her
    to forget."""
    if db is None or not _has_table(db, "followups"):
        return True
    fid = _parse_followup_source_id(source_id)
    if fid is None:
        return True
    frow = _get(db, fid)
    if frow is None or frow["status"] != "active":
        return False
    if frow["kind"] == "checkin":
        text, _, _, _ = _build_checkin_live(db, fid, ts, gone=gone)
        return bool(text)
    _, kind_mutes, _ = _read_settings_and_mutes(db, ts)
    if _row_muted(frow, kind_mutes, ts) or fid in _forgotten_ids(db, gone):
        return False
    return _topic_due(frow, ts) if frow["kind"] == "topic" else _promise_due(frow, ts)


def deliver_waiting(db, raw_rows, ts, gone=None):
    """Validate, build live check-ins, drop stale/muted items, and count raises inside rivia_speak's transaction. A topic or
    promise that carries something he asked her to forget (gone) stays waiting."""
    if not raw_rows:
        return []
    gone = speak.forgotten() if gone is None else gone
    aside = _forgotten_ids(db, gone)
    day = rtime.day_key(ts)
    _, kind_mutes, _ = _read_settings_and_mutes(db, ts)
    other_rows = []
    regular_rows = []
    checkin_rows = []
    for qrow in raw_rows:
        if qrow["source"] == "reminder":
            fid = _parse_followup_source_id(qrow["source_id"])
            if fid is not None:
                frow = _get(db, fid)
                if frow is not None and frow["kind"] == "checkin":
                    checkin_rows.append((qrow, fid))
                else:
                    regular_rows.append((qrow, fid))
                continue
        other_rows.append(qrow)

    delivered_by_id = {}
    any_fired = False

    # 1. Ordinary non-followup rows
    for qrow in other_rows:
        db.execute("update talk_queue set status='told', told_at=? where id=?", (ts, qrow["id"]))
        delivered_by_id[qrow["id"]] = qrow

    # 2. Regular follow-up topics & promises (deliver before check-ins so check-ins don't duplicate them)
    for qrow, fid in regular_rows:
        if fid in aside:
            continue
        frow = _get(db, fid)
        deliverable = (
            frow is not None
            and frow["status"] == "active"
            and frow["kind"] in USER_KINDS
            and not _row_muted(frow, kind_mutes, ts)
            and (_topic_due(frow, ts) if frow["kind"] == "topic" else _promise_due(frow, ts))
        )
        if not deliverable:
            db.execute("update talk_queue set status='dropped' where id=?", (qrow["id"],))
            continue
        topic = frow["text"]
        if frow["kind"] == "topic":
            why = (
                "follow-up topic (every %d days)" % frow["every_days"]
                if frow["every_days"] is not None else "follow-up topic"
            )
        else:
            why = "tracked promise (%d of %d)" % (frow["raised_count"] + 1, PROMISE_MAX_RAISES)
        db.execute(
            "update talk_queue set topic=?, why=?, status='told', told_at=? where id=?",
            (topic, why, ts, qrow["id"]),
        )
        db.execute(
            "update followups set last_raised=?, raised_count=raised_count+1 where id=?",
            (ts, fid),
        )
        db.execute(
            "insert into followup_firings(followup_id, kind, at, day) values(?,?,?,?)",
            (fid, frow["kind"], ts, day),
        )
        delivered_by_id[qrow["id"]] = {**qrow, "topic": topic, "why": why}
        any_fired = True

    # 3. Morning check-ins: built live from what is still active, unmuted, and not already raised
    for qrow, cid in checkin_rows:
        frow = _get(db, cid)
        if frow is None or frow["status"] != "active":
            db.execute("update talk_queue set status='dropped' where id=?", (qrow["id"],))
            continue
        text, why, untrusted, used_rows = _build_checkin_live(db, cid, ts, gone=gone)
        if not text:
            db.execute("update talk_queue set status='dropped' where id=?", (qrow["id"],))
            db.execute("update followups set status='dropped', done_at=? where id=?", (ts, cid))
            continue
        untrusted_int = 1 if untrusted else 0
        db.execute(
            "update talk_queue set topic=?, why=?, untrusted=?, status='told', told_at=? where id=?",
            (text, why, untrusted_int, ts, qrow["id"]),
        )
        db.execute(
            "update followups set text=?, status='done', last_raised=?, raised_count=1, done_at=? where id=?",
            (text, ts, ts, cid),
        )
        for u in used_rows:
            db.execute(
                "update followups set last_raised=?, raised_count=raised_count+1 where id=?",
                (ts, u["id"]),
            )
        db.execute(
            "insert into followup_firings(followup_id, kind, at, day) values(?,'checkin',?,?)",
            (cid, ts, day),
        )
        delivered_by_id[qrow["id"]] = {**qrow, "topic": text, "why": why, "untrusted": untrusted_int}
        any_fired = True

    if any_fired:
        _prune_firings(db, ts)
    return [delivered_by_id[r["id"]] for r in raw_rows if r["id"] in delivered_by_id]


# ---------- CRUD and mutes ----------

def add(kind, text, *, due_at=None, every_days=None, author="jordan", now=None):
    """Add a topic or promise. Returns its public dict."""
    if not isinstance(kind, str) or kind not in USER_KINDS:
        raise FollowupError("bad_request", "kind must be topic or promise")
    if author not in AUTHORS:
        raise FollowupError("bad_request", "author must be jordan or rivia")
    cleaned = _clean_text(text)
    due = _parse_due(due_at)
    every = _clean_every_days(every_days, kind)
    with _LOCK, closing(_open_rw()) as db, db:
        db.execute("begin immediate")
        ts = routines._now(now)
        day = rtime.day_key(ts)
        if db.execute(
            "select count(*) from followups where kind in ('topic','promise') and status='active'"
        ).fetchone()[0] >= MAX_FOLLOWUPS:
            raise FollowupError("too_many", "there are already %d active follow-ups; close or delete one first" % MAX_FOLLOWUPS)
        if author == "rivia" and _rivia_adds_today(db, day) >= MAX_RIVIA_ADDS_PER_DAY:
            raise FollowupError("daily_limit", "she has already added %d promises today" % MAX_RIVIA_ADDS_PER_DAY)
        fid = db.execute(
            "insert into followups(kind, text, due_at, every_days, author, status, created_at) "
            "values(?,?,?,?,?,'active',?)",
            (kind, cleaned, due, every, author, ts),
        ).lastrowid
        if author == "rivia":
            _bump_rivia_adds_today(db, day)
            _prune_daily_counts(db, ts)
        _, kind_mutes, _ = _read_settings_and_mutes(db, ts)
        return _public(_get(db, fid), ts, kind_mutes)


def _has_db_table():
    ro = _open_ro()
    if ro is None:
        return False
    with closing(ro):
        return _has_table(ro, "followups")


def update(fid, changes, *, now=None):
    """Jordan edits an active topic or promise: text, due_at, every_days."""
    fid = _clean_id(fid)
    if not isinstance(changes, dict) or not changes:
        raise FollowupError("bad_request", "send at least one field to update")
    if changes.keys() - {"text", "due_at", "every_days"}:
        raise FollowupError("bad_request", "you can change text, due_at and every_days only")
    if not _has_db_table():
        raise FollowupError("not_found", "no such follow-up")
    with _LOCK, closing(_open_rw()) as db, db:
        db.execute("begin immediate")
        ts = routines._now(now)
        row = _get(db, fid)
        if row is None or row["kind"] not in USER_KINDS:
            raise FollowupError("not_found", "no such follow-up")
        if row["status"] != "active":
            raise FollowupError("wrong_state", "that follow-up is already %s" % row["status"])
        new_text = _clean_text(changes["text"]) if "text" in changes else row["text"]
        new_due = _parse_due(changes["due_at"]) if "due_at" in changes else row["due_at"]
        new_every = _clean_every_days(changes["every_days"], row["kind"]) if "every_days" in changes else row["every_days"]
        # Rescheduling a one-time topic to a new future due_at arms it to raise again at that time.
        reset_raise = (
            row["kind"] == "topic"
            and new_every is None
            and "due_at" in changes
            and new_due != row["due_at"]
            and new_due is not None
            and new_due > ts
        )
        if reset_raise:
            db.execute(
                "update followups set text=?, due_at=?, every_days=?, last_raised=null, raised_count=0 where id=?",
                (new_text, new_due, new_every, fid),
            )
        else:
            db.execute(
                "update followups set text=?, due_at=?, every_days=? where id=?",
                (new_text, new_due, new_every, fid),
            )
        updated = _get(db, fid)
        still_due = _topic_due(updated, ts) if updated["kind"] == "topic" else _promise_due(updated, ts)
        if not still_due:
            speak.drop_waiting(source="reminder", source_id=_source_id(fid), con=db)
        _refresh_waiting_checkins(db, ts)
        _, kind_mutes, _ = _read_settings_and_mutes(db, ts)
        return _public(updated, ts, kind_mutes)


def close(fid, how="done", *, now=None):
    """Close an active topic or promise as 'done' or 'drop' (status='dropped'). Drops/refreshes waiting talk items."""
    fid = _clean_id(fid)
    if not isinstance(how, str) or how not in CLOSE_HOW:
        raise FollowupError("bad_request", "how must be done or drop")
    new_status = CLOSE_HOW[how]
    if not _has_db_table():
        raise FollowupError("not_found", "no such follow-up")
    with _LOCK, closing(_open_rw()) as db, db:
        db.execute("begin immediate")
        ts = routines._now(now)
        row = _get(db, fid)
        if row is None or row["kind"] not in USER_KINDS:
            raise FollowupError("not_found", "no such follow-up")
        if row["status"] != "active":
            raise FollowupError("wrong_state", "that follow-up is already %s" % row["status"])
        db.execute(
            "update followups set status=?, done_at=? where id=?",
            (new_status, ts, fid),
        )
        speak.drop_waiting(source="reminder", source_id=_source_id(fid), con=db)
        _refresh_waiting_checkins(db, ts)
        _, kind_mutes, _ = _read_settings_and_mutes(db, ts)
        return _public(_get(db, fid), ts, kind_mutes)


def delete(fid, *, now=None):
    """Delete a topic or promise and drop/refresh any waiting talk item for it."""
    fid = _clean_id(fid)
    if not _has_db_table():
        raise FollowupError("not_found", "no such follow-up")
    with _LOCK, closing(_open_rw()) as db, db:
        db.execute("begin immediate")
        ts = routines._now(now)
        row = _get(db, fid)
        if row is None or row["kind"] not in USER_KINDS:
            raise FollowupError("not_found", "no such follow-up")
        db.execute("delete from followups where id=?", (fid,))
        speak.drop_waiting(source="reminder", source_id=_source_id(fid), con=db)
        _refresh_waiting_checkins(db, ts)
        return True


def mute_item(fid, duration, *, now=None):
    """Mute one item for 1d, 1w, or always (-1), dropping/refreshing waiting talk items."""
    fid = _clean_id(fid)
    delta = _parse_mute_delta(duration)
    if not _has_db_table():
        raise FollowupError("not_found", "no such follow-up")
    with _LOCK, closing(_open_rw()) as db, db:
        db.execute("begin immediate")
        ts = routines._now(now)
        until = MUTE_ALWAYS if delta == -1 else float(ts + delta)
        row = _get(db, fid)
        if row is None or row["kind"] not in USER_KINDS:
            raise FollowupError("not_found", "no such follow-up")
        db.execute("update followups set muted_until=? where id=?", (until, fid))
        speak.drop_waiting(source="reminder", source_id=_source_id(fid), con=db)
        _refresh_waiting_checkins(db, ts)
        _, kind_mutes, _ = _read_settings_and_mutes(db, ts)
        return _public(_get(db, fid), ts, kind_mutes)


def unmute_item(fid, *, now=None):
    """Unmute one item."""
    fid = _clean_id(fid)
    if not _has_db_table():
        raise FollowupError("not_found", "no such follow-up")
    with _LOCK, closing(_open_rw()) as db, db:
        db.execute("begin immediate")
        ts = routines._now(now)
        row = _get(db, fid)
        if row is None or row["kind"] not in USER_KINDS:
            raise FollowupError("not_found", "no such follow-up")
        db.execute("update followups set muted_until=null where id=?", (fid,))
        _, kind_mutes, _ = _read_settings_and_mutes(db, ts)
        return _public(_get(db, fid), ts, kind_mutes)


def mute_kind(kind, duration, *, now=None):
    """Mute an entire kind ('topic', 'promise', or 'checkin') and drop/refresh waiting talk items."""
    if not isinstance(kind, str) or kind not in KINDS:
        raise FollowupError("bad_request", "kind must be topic, promise or checkin")
    delta = _parse_mute_delta(duration)
    with _LOCK, closing(_open_rw()) as db, db:
        db.execute("begin immediate")
        ts = routines._now(now)
        until = MUTE_ALWAYS if delta == -1 else float(ts + delta)
        store.set_meta(db, _META_MUTE_PREFIX + kind, "-1" if until == MUTE_ALWAYS else repr(until))
        _drop_kind_waiting(db, kind, ts)
        if kind != "checkin":
            _refresh_waiting_checkins(db, ts)
        _, kind_mutes, _ = _read_settings_and_mutes(db, ts)
        return kind_mutes


def unmute_kind(kind, *, now=None):
    """Clear a kind-level mute."""
    if not isinstance(kind, str) or kind not in KINDS:
        raise FollowupError("bad_request", "kind must be topic, promise or checkin")
    with _LOCK, closing(_open_rw()) as db, db:
        db.execute("begin immediate")
        ts = routines._now(now)
        store.set_meta(db, _META_MUTE_PREFIX + kind, "")
        _, kind_mutes, _ = _read_settings_and_mutes(db, ts)
        return kind_mutes


def list_followups(*, include_closed=True, kind=None, limit=None, now=None):
    """Read-only list of topics and promises (never creates routines.db)."""
    ts = routines._now(now)
    db = _open_ro()
    if db is None:
        return []
    with closing(db):
        if not _has_table(db, "followups"):
            return []
        _, kind_mutes, _ = _read_settings_and_mutes(db, ts)
        clauses = ["kind in ('topic','promise')"]
        params = []
        if not include_closed:
            clauses.append("status='active'")
        if kind is not None:
            clauses.append("kind=?")
            params.append(kind)
        rows = _rows(db, "where " + " and ".join(clauses), params)
    out = [_public(r, ts, kind_mutes) for r in rows]
    return out if limit is None else out[:limit]


def screen(*, now=None):
    """GET /phone/v1/screens/followups payload. Read-only (never creates routines.db)."""
    ts = routines._now(now)
    day = rtime.day_key(ts)
    db = _open_ro()
    if db is None:
        checkin_on = True
        kind_mutes = {k: None for k in KINDS}
        last_checkin_day = None
        fired_today = 0
        rivia_added_today = 0
        items = []
    else:
        with closing(db):
            checkin_on, kind_mutes, last_checkin_day = _read_settings_and_mutes(db, ts)
            fired_today = _fired_total_today(db, day)
            rivia_added_today = _rivia_adds_today(db, day)
            if _has_table(db, "followups"):
                rows = _rows(db, "where kind in ('topic','promise')")
                items = [_public(r, ts, kind_mutes) for r in rows]
            else:
                items = []
    return {
        "ok": True,
        "checkin_on": checkin_on,
        "last_checkin_day": last_checkin_day,
        "muted_kinds": kind_mutes,
        "caps": {
            "firings_per_day": DAILY_FIRING_CAP,
            "fired_today": fired_today,
            "rivia_adds_per_day": MAX_RIVIA_ADDS_PER_DAY,
            "rivia_added_today": rivia_added_today,
            "promise_max_raises": PROMISE_MAX_RAISES,
            "promise_interval_days": PROMISE_INTERVAL_DAYS,
        },
        "topics": [x for x in items if x["kind"] == "topic"],
        "promises": [x for x in items if x["kind"] == "promise"],
        "items": items,
    }


# ---------- Rivia's three tools ----------

def tool_my_followups(*, now=None):
    """Read-only view for Rivia: active topics and promises, check-in setting, and kind mutes."""
    ts = routines._now(now)
    settings = get_settings(now=ts)
    items = list_followups(include_closed=False, limit=MY_FOLLOWUPS_MAX, now=ts)
    return {
        "ok": True,
        "checkin_on": settings["checkin_on"],
        "muted_kinds": settings["muted_kinds"],
        "items": items,
    }


def tool_track_promise(text, due_date="", *, now=None):
    """Record a promise Jordan clearly said he would do. Refused while tainted; max 10 new/day."""
    if taint.is_tainted(routines._taint_now(now)) and not taint.said_himself(text):
        # T247 A: after outside text only when he said it himself (two thirds of the longer words in his own message).
        return {"ok": False, "code": "after_untrusted", "say": taint.refused_say(routines._taint_now(now))}
    if due_date is not None and not isinstance(due_date, str):
        return {"ok": False, "code": "bad_request", "error": "due_date must be a YYYY-MM-DD string or empty"}
    try:
        item = add("promise", text, due_at=due_date, author="rivia", now=now)
    except FollowupError as exc:
        return {"ok": False, "code": exc.code, "error": str(exc)}
    return {
        "ok": True,
        "item": item,
        "say": "Added to your promises list. Tell Jordan plainly in this reply that you noted it.",
    }


def item_text(fid):
    """The text of one topic or promise, or None. Read-only (T247 A: checks whether he said it himself)."""
    try:
        fid = _clean_id(fid)
    except FollowupError:
        return None
    if not _has_db_table():
        return None
    with closing(_open_rw()) as db:
        row = _get(db, fid)
    return row["text"] if row is not None else None


def tool_close_followup(fid, how="done", *, now=None):
    """Close an active topic or promise when Jordan says it is done or to drop it. While tainted, only when he said
    it himself (T247 A)."""
    if taint.is_tainted(routines._taint_now(now)) and not taint.said_himself(item_text(fid)):
        return {"ok": False, "code": "after_untrusted", "say": taint.refused_say(routines._taint_now(now))}
    try:
        item = close(fid, how, now=now)
    except FollowupError as exc:
        return {"ok": False, "code": exc.code, "error": str(exc)}
    return {
        "ok": True,
        "item": item,
        "say": "Closed as %s. Tell Jordan plainly that it is off your follow-up list." % item["status"],
    }


# ---------- due-time rules and speaking gate ----------

def _presence_sensing_on():
    try:
        return bool(toggles.runs("ctx") and toggles.runs("ctx.presence"))
    except toggles.ToggleError:
        return False


def _may_speak_now(ts):
    try:
        decision = speak.may_speak(ts)
        return isinstance(decision, dict) and decision.get("mode") in ("speak", "notify")
    except Exception:  # noqa: BLE001
        return False


def _can_start_checkin_gate(ts, *, from_turn=False):
    if not speak.speaking_enabled():
        return False
    if from_turn:
        try:
            result = rules.evaluate([{"tool": "my_talk_queue"}], now=ts, origin="proactive")
            return bool(result["allowed"] and not result.get("needs_confirm"))
        except Exception:  # noqa: BLE001
            return False
    return _may_speak_now(ts)


def _in_morning_window(ts, *, db=None):
    """True after quiet hours end and before 12:00 PM America/New_York."""
    local = rtime.dt(ts).time()
    if local >= time(12, 0):
        return False
    try:
        settings = speak._settings(db) if (db is not None and _has_table(db, "meta")) else speak.get_settings()
    except Exception:  # noqa: BLE001
        settings = speak.DEFAULT_SETTINGS
    start = time.fromisoformat(settings["quiet_start"])
    end = time.fromisoformat(settings["quiet_end"])
    quiet = start <= local < end if start <= end else local >= start or local < end
    if quiet:
        return False
    if start > end:
        return local >= end
    if start < end and end <= time(12, 0):
        return local >= end
    return True


def _row_muted(row, kind_mutes, ts):
    return _is_muted_value(row["muted_until"], ts) or _is_muted_value(kind_mutes.get(row["kind"]), ts)


def _topic_due(row, ts):
    """Once or every N NY calendar days (DST-safe)."""
    if row["status"] != "active" or row["kind"] != "topic":
        return False
    every = row["every_days"]
    due_at = row["due_at"]
    if every is None:
        if row["raised_count"] > 0 or row["last_raised"] is not None:
            return False
        return ts >= due_at if due_at is not None else ts >= row["created_at"]
    if row["last_raised"] is None:
        return ts >= due_at if due_at is not None else ts >= row["created_at"]
    local = rtime.dt(ts)
    next_day = rtime.dt(row["last_raised"]).date() + timedelta(days=every)
    if local.date() < next_day:
        return False
    if local.date() > next_day:
        return True
    if due_at is not None:
        due_local = rtime.dt(due_at)
        return (local.hour, local.minute) >= (due_local.hour, due_local.minute)
    return True


def _promise_due(row, ts):
    """Raised once on due day (after quiet hours) or after 3 days if undated; then every 3 days, max 3 times."""
    if row["status"] != "active" or row["kind"] != "promise":
        return False
    if row["raised_count"] >= PROMISE_MAX_RAISES:
        return False
    today = rtime.dt(ts).date()
    if row["raised_count"] == 0:
        if row["due_at"] is not None:
            due_day = rtime.dt(row["due_at"]).date()
            if today < due_day:
                return False
            if today == due_day and ts < row["due_at"]:
                return False
            return True
        created_day = rtime.dt(row["created_at"]).date()
        return (today - created_day).days >= PROMISE_INTERVAL_DAYS
    anchor = row["last_raised"] if row["last_raised"] is not None else row["created_at"]
    last_day = rtime.dt(anchor).date()
    return (today - last_day).days >= PROMISE_INTERVAL_DAYS


# ---------- calendar connector read for morning check-in ----------

def _format_calendar_event(ev):
    if not isinstance(ev, dict):
        return None
    title = " ".join(str(ev.get("title") or "").split())
    if not title:
        title = "Calendar event"
    if ev.get("all_day"):
        return "%s (all day)" % title
    raw_start = ev.get("start")
    if isinstance(raw_start, str) and raw_start.strip():
        try:
            dt = datetime.fromisoformat(raw_start.strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=rtime.TZ)
            else:
                dt = dt.astimezone(rtime.TZ)
            t_lbl = "%d:%02d %s" % (dt.hour % 12 or 12, dt.minute, "AM" if dt.hour < 12 else "PM")
            return "%s at %s" % (title, t_lbl)
        except ValueError:
            pass
    return title


def _calendar_connector_on():
    try:
        return bool(toggles.runs("connector.calendar"))
    except Exception:  # noqa: BLE001
        return False


def _first_calendar_item(day_str):
    """Read today's first calendar event from the calendar connector if switched on.
    Returns (label_str, untrusted_bool) or (None, False). Never raises."""
    if not _calendar_connector_on():
        return None, False
    try:
        import rivia_registry as registry
        with rules.origin_context("proactive"):
            res = registry.call_tool_guarded(
                "calendar_list_events",
                {"start_date": day_str, "end_date": day_str, "calendar": "all"},
            )
    except Exception as exc:  # noqa: BLE001
        _log("calendar read for morning check-in failed (%s)" % type(exc).__name__)
        return None, False
    if not isinstance(res, dict) or not res.get("ok"):
        return None, False
    events = res.get("events")
    if not isinstance(events, list) or not events:
        return None, False
    first = next((e for e in events if isinstance(e, dict)), None)
    if first is None:
        return None, False
    label = _format_calendar_event(first)
    if not label:
        return None, False
    untrusted = bool(first.get("from_others") or res.get("untrusted"))
    return label, untrusted


def _build_checkin_text(cal_label, promise_row, topic_row):
    """Compose a concise single-line morning check-in (<=120 chars) and track which rows were included."""
    parts = []
    reasons = []
    used_rows = []
    if cal_label:
        parts.append("First up: %s" % cal_label)
        reasons.append("calendar")
    if promise_row is not None:
        parts.append("Promise: %s" % promise_row["text"])
        reasons.append("promise")
        used_rows.append(promise_row)
    if topic_row is not None:
        parts.append("Topic: %s" % topic_row["text"])
        reasons.append("topic")
        used_rows.append(topic_row)
    if not parts:
        return None, None, []
    prefix = "Morning check-in: "
    text = prefix + "; ".join(parts)
    if len(text) > TEXT_MAX:
        # Keep the highest-priority parts that fit cleanly; truncate the first if needed.
        kept = []
        kept_reasons = []
        kept_rows = []
        row_for_reason = {"promise": promise_row, "topic": topic_row}
        for part, reason in zip(parts, reasons):
            candidate = prefix + "; ".join(kept + [part])
            if len(candidate) <= TEXT_MAX:
                kept.append(part)
                kept_reasons.append(reason)
                if reason in row_for_reason and row_for_reason[reason] is not None:
                    kept_rows.append(row_for_reason[reason])
            elif not kept:
                kept.append(part[: TEXT_MAX - len(prefix) - 3].rstrip() + "...")
                kept_reasons.append(reason)
                if reason in row_for_reason and row_for_reason[reason] is not None:
                    kept_rows.append(row_for_reason[reason])
                break
        text = prefix + "; ".join(kept)
        reasons = kept_reasons
        used_rows = kept_rows
    why = ("morning check-in (%s)" % ", ".join(reasons))[:WHY_MAX]
    return text[:TEXT_MAX], why, used_rows


# ---------- pruning ----------

def _prune_daily_counts(db, ts):
    if _has_table(db, "followup_daily_counts"):
        cutoff = rtime.day_key(ts - FIRING_KEEP_DAYS * 86400)
        db.execute("delete from followup_daily_counts where day < ?", (cutoff,))


def _prune_firings(db, ts):
    cutoff = rtime.day_key(ts - FIRING_KEEP_DAYS * 86400)
    if _has_table(db, "followup_firings"):
        db.execute("delete from followup_firings where day < ?", (cutoff,))
    _prune_daily_counts(db, ts)
    if _has_table(db, "followup_checkins"):
        db.execute(
            "delete from followup_checkins where day < ? "
            "and followup_id not in (select id from followups where kind='checkin' and status='active')",
            (cutoff,),
        )


# ---------- morning check-in queueing & background calendar read ----------

def _has_due_items_in_db(db, kind_mutes, ts):
    if db is None or not _has_table(db, "followups"):
        return False
    skip = _waiting_own_ids(db) | _forgotten_ids(db, speak.forgotten())
    rows = _rows(db, "where status='active' and kind in ('topic','promise')")
    return any(
        r["id"] not in skip
        and not _row_muted(r, kind_mutes, ts)
        and (_topic_due(r, ts) if r["kind"] == "topic" else _promise_due(r, ts))
        for r in rows
    )


def _has_due_items_ro(ts, *, timeout=TICK_DB_TIMEOUT_S):
    ro = _open_ro(timeout=timeout)
    if ro is None:
        return False
    with closing(ro):
        _, kind_mutes, _ = _read_settings_and_mutes(ro, ts)
        return _has_due_items_in_db(ro, kind_mutes, ts)


def _attach_calendar_to_checkin(cid, cal_day, cal_label, cal_untrusted, *, timeout=TICK_DB_TIMEOUT_S):
    if not cal_label:
        return
    if not _LOCK.acquire(timeout=timeout):
        return
    try:
        with closing(_open_rw(timeout=timeout)) as db, db:
            db.execute("begin immediate")
            frow = _get(db, cid)
            if frow is None or frow["kind"] != "checkin" or frow["status"] != "active":
                return
            db.execute(
                "update followup_checkins set cal_label=?, cal_untrusted=? where followup_id=? and day=?",
                (cal_label, 1 if cal_untrusted else 0, cid, cal_day),
            )
    except sqlite3.OperationalError:
        _log("calendar attach deferred (database busy)")
    finally:
        _LOCK.release()


def _queue_checkin_in_db(*, now, cal_label, cal_untrusted, cal_day, from_turn, timeout=TICK_DB_TIMEOUT_S, report_busy=False):
    if not _LOCK.acquire(timeout=timeout):
        return "busy" if report_busy else []
    try:
        with closing(_open_rw(timeout=timeout)) as db, db:
            db.execute("begin immediate")
            ts = routines._now(now)
            day = rtime.day_key(ts)
            if not speak.speaking_enabled() or not _in_morning_window(ts, db=db):
                return []
            checkin_on, kind_mutes, _ = _read_settings_and_mutes(db, ts)
            if not checkin_on or _is_muted_value(kind_mutes.get("checkin"), ts):
                return []
            if _has_checkin_for_day(db, day):
                return []
            if _fired_total_today(db, day) >= DAILY_FIRING_CAP:
                return []
            effective_cal = cal_label if (cal_label and (cal_day is None or cal_day == day)) else None
            effective_untrusted = bool(cal_untrusted) if effective_cal else False
            has_db_due = _has_due_items_in_db(db, kind_mutes, ts)
            if not effective_cal and not has_db_due:
                return []
            cid = db.execute(
                "insert into followups(kind, text, due_at, every_days, author, status, last_raised, "
                "raised_count, created_at, done_at) values('checkin',?,null,null,'rivia','active',null,0,?,null)",
                (_CHECKIN_PLACEHOLDER_TOPIC, ts),
            ).lastrowid
            db.execute(
                "insert into followup_checkins(day, followup_id, cal_label, cal_untrusted, created_at) "
                "values(?,?,?,?,?)",
                (day, cid, effective_cal, 1 if effective_untrusted else 0, ts),
            )
            sid = _source_id(cid)
            speak.enqueue(
                topic=_CHECKIN_PLACEHOLDER_TOPIC,
                why=_CHECKIN_PLACEHOLDER_WHY,
                source="reminder",
                source_id=sid,
                now=ts,
                con=db,
                untrusted=False,
            )
            _prune_firings(db, ts)
            return [{"id": cid, "kind": "checkin", "topic": _CHECKIN_PLACEHOLDER_TOPIC, "source_id": sid}]
    except sqlite3.OperationalError:
        _log("morning check-in deferred (database busy)")
        return "busy" if report_busy else []
    finally:
        _LOCK.release()


def _spawn_checkin_calendar(db_file, day_pre, now, *, from_turn, timeout=TICK_DB_TIMEOUT_S, attach_cid=None):
    key = (db_file, day_pre)
    with _BG_LOCK:
        if key in _CHECKIN_IN_FLIGHT:
            return False
        _CHECKIN_IN_FLIGHT.add(key)

    t_start = _time.monotonic()

    def _worker():
        try:
            cal_label, cal_untrusted = _first_calendar_item(day_pre)
            if routines.db_path() != db_file:
                return
            if attach_cid is not None:
                if cal_label:
                    _attach_calendar_to_checkin(attach_cid, day_pre, cal_label, cal_untrusted, timeout=timeout)
                return
            elapsed = max(0.0, _time.monotonic() - t_start)
            now_after = None if now is None else (routines._now(now) + elapsed)
            ts_after = routines._now(now_after)
            if not _in_morning_window(ts_after) or not _can_start_checkin_gate(ts_after, from_turn=from_turn):
                return
            if not cal_label and not _has_due_items_ro(ts_after, timeout=timeout):
                return
            _queue_checkin_in_db(
                now=now_after,
                cal_label=cal_label,
                cal_untrusted=cal_untrusted,
                cal_day=day_pre,
                from_turn=from_turn,
                timeout=timeout,
            )
        except Exception as exc:  # noqa: BLE001
            _log("background morning check-in failed (%s)" % type(exc).__name__)
        finally:
            with _BG_LOCK:
                _CHECKIN_IN_FLIGHT.discard(key)
                _BG_THREADS.discard(threading.current_thread())

    t = threading.Thread(target=_worker, name="rivia-checkin-cal", daemon=True)
    with _BG_LOCK:
        _BG_THREADS.add(t)
    t.start()
    return True


def _start_morning_checkin(*, now=None, from_turn=False, timeout=TICK_DB_TIMEOUT_S, report_busy=False):
    ts_pre = routines._now(now)
    day_pre = rtime.day_key(ts_pre)
    if not _in_morning_window(ts_pre):
        return []
    if not _can_start_checkin_gate(ts_pre, from_turn=from_turn):
        return []

    ro = _open_ro(timeout=timeout)
    has_db_due = False
    if ro is not None:
        with closing(ro):
            checkin_on, kind_mutes, _ = _read_settings_and_mutes(ro, ts_pre)
            if not checkin_on or _is_muted_value(kind_mutes.get("checkin"), ts_pre):
                return []
            if _has_checkin_for_day(ro, day_pre):
                return []
            if _fired_total_today(ro, day_pre) >= DAILY_FIRING_CAP:
                return []
            has_db_due = _has_due_items_in_db(ro, kind_mutes, ts_pre)

    cal_on = _calendar_connector_on()
    if not cal_on and not has_db_due:
        return []

    if not cal_on:
        return _queue_checkin_in_db(
            now=now,
            cal_label=None,
            cal_untrusted=False,
            cal_day=day_pre,
            from_turn=from_turn,
            timeout=timeout,
            report_busy=report_busy,
        )

    db_file = routines.db_path()
    if from_turn and has_db_due:
        queued = _queue_checkin_in_db(
            now=now,
            cal_label=None,
            cal_untrusted=False,
            cal_day=day_pre,
            from_turn=True,
            timeout=timeout,
            report_busy=report_busy,
        )
        if isinstance(queued, list) and queued:
            _spawn_checkin_calendar(db_file, day_pre, now, from_turn=True, timeout=timeout, attach_cid=queued[0]["id"])
        return queued

    # Calendar read runs in a background thread after the presence/turn reply is sent.
    _spawn_checkin_calendar(db_file, day_pre, now, from_turn=from_turn, timeout=timeout, attach_cid=None)
    return []


# ---------- per-minute tick and app-open hooks ----------

def _waiting_checkin_reserved_ids(db, ts, day):
    """IDs of topics/promises currently covered by a waiting or in-flight morning check-in, or that he asked her to
    forget."""
    aside = _forgotten_ids(db, speak.forgotten())
    reserved = set(aside)
    if _has_table(db, "talk_queue"):
        qrows = db.execute(
            "select source_id from talk_queue "
            "where status='waiting' and source='reminder' and source_id like 'followup:%'"
        ).fetchall()
        for (sid,) in qrows:
            cid = _parse_followup_source_id(sid)
            if cid is None:
                continue
            frow = _get(db, cid)
            if frow is None or frow["kind"] != "checkin" or frow["status"] != "active":
                continue
            _, _, _, used_rows = _build_checkin_live(db, cid, ts)
            for u in used_rows:
                reserved.add(u["id"])
    if _is_checkin_in_flight(day):
        _, kind_mutes, _ = _read_settings_and_mutes(db, ts)
        skip = _waiting_own_ids(db) | aside
        rows = _rows(db, "where status='active' and kind in ('topic','promise')")
        for kind, fn in (("promise", _promise_due), ("topic", _topic_due)):
            first = next(
                (r for r in rows if r["kind"] == kind and r["id"] not in skip
                 and not _row_muted(r, kind_mutes, ts) and fn(r, ts)),
                None,
            )
            if first is not None:
                reserved.add(first["id"])
    return reserved


def tick(now=None):
    """Per-minute check for due topics and promises. Never creates routines.db when empty.
    Uses a short 1-second database wait so lock contention defers to the next minute. Never raises."""
    try:
        ts = routines._now(now)
        # If the app was already open as quiet hours ended (and presence is fresh), start the morning check-in first.
        if _presence_sensing_on():
            p = routines.get_presence(now=ts)
            if p and p.get("app_open") is True and _in_morning_window(ts):
                res = _start_morning_checkin(now=now, from_turn=False, timeout=TICK_DB_TIMEOUT_S, report_busy=True)
                if res == "busy":
                    return []

        day = rtime.day_key(ts)
        ro = _open_ro(timeout=TICK_DB_TIMEOUT_S)
        if ro is None:
            return []
        with closing(ro):
            if not _has_table(ro, "followups"):
                return []
            if _fired_total_today(ro, day) >= DAILY_FIRING_CAP:
                return []
            _, kind_mutes, _ = _read_settings_and_mutes(ro, ts)
            skip = _waiting_own_ids(ro) | _forgotten_ids(ro, speak.forgotten())
            candidates = _rows(ro, "where status='active' and kind in ('topic','promise')")
            has_due = any(
                r["id"] not in skip
                and not _row_muted(r, kind_mutes, ts)
                and (_topic_due(r, ts) if r["kind"] == "topic" else _promise_due(r, ts))
                for r in candidates
            )
            if not has_due:
                return []
        if not _may_speak_now(ts):
            return []

        fired = []
        if not _LOCK.acquire(timeout=TICK_DB_TIMEOUT_S):
            _log("tick deferred (lock busy; will retry next minute)")
            return []
        try:
            with closing(_open_rw(timeout=TICK_DB_TIMEOUT_S)) as db, db:
                db.execute("begin immediate")
                ts = routines._now(now)
                day = rtime.day_key(ts)
                if not speak.speaking_enabled():
                    return []
                total = _fired_total_today(db, day)
                if total >= DAILY_FIRING_CAP:
                    return []
                _, kind_mutes, _ = _read_settings_and_mutes(db, ts)
                reserved = _waiting_checkin_reserved_ids(db, ts, day)
                rows = _rows(db, "where status='active' and kind in ('topic','promise')")
                for row in rows:
                    if total >= DAILY_FIRING_CAP:
                        break
                    if row["id"] in reserved:
                        continue
                    if _row_muted(row, kind_mutes, ts):
                        continue
                    due = _topic_due(row, ts) if row["kind"] == "topic" else _promise_due(row, ts)
                    if not due:
                        continue
                    sid = _source_id(row["id"])
                    if speak.has_waiting(source="reminder", source_id=sid, con=db):
                        continue
                    if row["kind"] == "topic":
                        why = (
                            "follow-up topic (every %d days)" % row["every_days"]
                            if row["every_days"] is not None else "follow-up topic"
                        )
                    else:
                        why = "tracked promise (%d of %d)" % (row["raised_count"] + 1, PROMISE_MAX_RAISES)
                    speak.enqueue(
                        topic=row["text"],
                        why=why,
                        source="reminder",
                        source_id=sid,
                        now=ts,
                        con=db,
                        untrusted=False,
                    )
                    total += 1
                    fired.append({"id": row["id"], "kind": row["kind"], "topic": row["text"], "source_id": sid})
        finally:
            _LOCK.release()
        return fired
    except sqlite3.OperationalError:
        _log("tick deferred (database busy; will retry next minute)")
        return []
    except Exception as exc:  # noqa: BLE001
        _log("tick failed (%s)" % type(exc).__name__)
        return []


def on_event(event, now=None):
    """Called from rivia_context's event hook on app_open=True. Never raises."""
    try:
        if not isinstance(event, dict) or event.get("signal") != "app_open" or event.get("value") is not True:
            return []
        effective_now = now if now is not None else event.get("at")
        return _start_morning_checkin(now=effective_now, from_turn=False, timeout=TICK_DB_TIMEOUT_S)
    except sqlite3.OperationalError:
        _log("on_event deferred (database busy)")
        return []
    except Exception as exc:  # noqa: BLE001
        _log("on_event failed (%s)" % type(exc).__name__)
        return []


def on_turn_open(now=None):
    """Fallback morning check-in trigger when presence sensing is off and an ordinary turn fetches context."""
    try:
        return _start_morning_checkin(now=now, from_turn=True, timeout=TICK_DB_TIMEOUT_S)
    except sqlite3.OperationalError:
        _log("on_turn_open deferred (database busy)")
        return []
    except Exception as exc:  # noqa: BLE001
        _log("on_turn_open failed (%s)" % type(exc).__name__)
        return []
