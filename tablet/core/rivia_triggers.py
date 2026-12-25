# rivia_triggers.py (core): Jordan's triggers, with a 3-level ladder (context awareness, Phase A2).
#
# Spec: coord/specs/context-awareness.md ("Safety limits" S1-S7 and "A2"). Jordan, Dec 19 2026 (decision 60):
# triggers come on an adjustable ladder, level 1, then 2, then 3.
#
# What a trigger is: "when X happens, bring up Y". When is a time of day ("time") or a change in a phone
# state flag ("change", like headphones on for 5 minutes). Then is only ever a talk topic.
#
# Safety rules kept here (each has a test in tests/test_triggers.py):
#   S1  Nothing here reads or stores a raw signal. A trigger sees only the labelled snapshot from rivia_context.
#   S2  triggers.db lives in ~/rivia/context/ next to context.db and is never copied anywhere (not Drive, not
#       install safety copies, not rivia-talk staging, not exports). Nothing in this file copies it.
#   S3  evaluate() does nothing while the ctx or triggers switch is off. An unknown switch id counts as off.
#   S4  A firing can only put a topic in her talk queue (rivia_speak.enqueue), which then goes through the
#       existing speaking-up rules (quiet hours, presence, cooldown). Cooldown default 6 h, at least 10 min.
#       At most 3 firings a day per trigger and 12 a day in all.
#   S5  While Jordan is driving, a firing waits until he stops, unless it would be spoken (headphones or car audio).
#   S6  The ladder (trigger_level) is moved only by Jordan, from the app (rivia_triggers_app, door app_button).
#       Nothing Rivia can call changes it. Level 3 lets her add simple triggers herself: talk only, no place
#       triggers, the default cooldown or longer, shown as "added by Rivia", and she must say so in the same reply.
#   Nothing in here touches Rivia's mood, her switches, her skill levels or her memories.
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
from datetime import datetime, timedelta

import rivia_store as store
import rivia_time as rtime

DB_NAME = os.path.join("context", "triggers")

PRESENCE_FLAGS = (
    "app_open", "live_open", "headphones", "in_call", "dnd", "ringer_silent", "quiet_place", "live", "audio_on",
)
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_NAMES = dict(zip(DAYS, ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")))
PLACE_KINDS = ("arrive", "leave")
WHEN_KINDS = ("time", "change", "arrive", "leave", "wifi", "motion", "email", "webhook")
# Kinds whose moment is chosen by someone else (a stranger's email, whoever holds a secret address): what they start
# counts as outside text.
OUTSIDE_KINDS = ("email", "webhook")
# New in Phase C: each is valid only while its own switch is on (ctx.location, ctx.wifi, ctx.motion).
KIND_SWITCH = {"arrive": "ctx.location", "leave": "ctx.location", "wifi": "ctx.wifi", "motion": "ctx.motion",
               "email": "connector.gmail"}   # email (T161): fed by core/rivia_mail_watch.py, never by the tick
MOTION_TYPES = ("still", "walking", "running", "cycling", "in_vehicle")
WIFI_NAME_MAX = 64
STATUSES = ("active", "suggested", "off", "declined")
AUTHORS = ("jordan", "rivia")

DEFAULT_COOLDOWN_S = 6 * 3600
MIN_COOLDOWN_S = 600
MAX_COOLDOWN_S = 7 * 86400
PER_TRIGGER_DAILY_CAP = 3
GLOBAL_DAILY_CAP = 12
TIME_GRACE_S = 600           # a time trigger still fires up to 10 minutes late (a missed minute), never hours late
NAME_MAX = 60
THEN_TEXT_MAX = 120   # the talk queue keeps topics to 120 characters
FOR_MIN_MAX = 120
LEVELS = (1, 2, 3)
DEFAULT_LEVEL = 1

# Spam guards for Rivia's own tools (not in the spec; she can fill the list but not bury Jordan).
MAX_TRIGGERS = 50
MAX_WAITING = 10
MAX_RIVIA_ADDS_PER_DAY = 3
MY_TRIGGERS_MAX = 30
FIRING_KEEP_DAYS = 7

DOOR = "app_button"

_TRIGGERS_DDL = """
create table if not exists triggers(
    id integer primary key,
    name text not null check(length(name) between 1 and 60),
    when_kind text not null check(when_kind in ('time','change','arrive','leave','wifi','motion','email','webhook')),
    "when" text not null,
    then_kind text not null default 'talk' check(then_kind in ('talk')),
    then_text text not null check(length(then_text) between 1 and 200),
    author text not null check(author in ('jordan','rivia')),
    status text not null check(status in ('active','suggested','off','declined')),
    cooldown_s integer not null check(cooldown_s >= 600),
    last_fired real,
    fired_today integer not null default 0,
    fired_day text,
    created_at real not null,
    armed_at real not null
);
"""
SCHEMA = _TRIGGERS_DDL + """
create table if not exists firings(
    id integer primary key,
    trigger_id integer not null,
    at real not null,
    day text not null
);
create index if not exists firings_day on firings(day);
create table if not exists email_fired(
    key text not null,
    trigger_id integer not null,
    at real not null,
    primary key(key, trigger_id)
);
create table if not exists hooks(
    trigger_id integer primary key,
    digest text not null,
    created real not null
);
"""

_COLUMNS = ("id, name, when_kind, \"when\", then_kind, then_text, author, status, cooldown_s, last_fired, "
            "fired_today, fired_day, created_at, armed_at")
_LOCK = threading.RLock()
_CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")


class TriggerError(ValueError):
    """A request that cannot be filed. .code is a short machine word, str(e) is plain words for Jordan."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _log(msg):
    print("rivia triggers: %s" % msg, file=sys.stderr)


# ---------- time and storage ----------

def _ts(now=None):
    try:
        import rivia_routines as routines
        return float(routines._now(now))
    except Exception:  # noqa: BLE001
        import time
        if now is None:
            return float(time.time())
        if isinstance(now, datetime):
            d = now if now.tzinfo is not None else now.replace(tzinfo=rtime.TZ)
            return float(d.timestamp())
        return float(now)


def db_path():
    return store.db_path(DB_NAME)


def _ensure_marks(con):
    """T247 A: which triggers were filed after outside text, so Approvals can show "(after reading outside text)"."""
    con.execute("create table if not exists trigger_outside_text(trigger_id integer primary key)")


def _mark_outside(con, tid):
    _ensure_marks(con)
    con.execute("insert or ignore into trigger_outside_text(trigger_id) values(?)", (tid,))


def _outside_marked(con):
    try:
        return {r[0] for r in con.execute("select trigger_id from trigger_outside_text")}
    except Exception:  # noqa: BLE001  (no such table yet: nothing was filed after outside text)
        return set()


def _migrate(con):
    """A triggers.db made before Phase C (or before the email kind, T161) has a CHECK that lacks a kind. SQLite
    can't alter a CHECK, so rebuild the table once, keeping every row."""
    row = con.execute("select sql from sqlite_master where type='table' and name='triggers'").fetchone()
    if not row or "'webhook'" in (row[0] or ""):
        return
    con.execute("begin immediate")
    try:
        row = con.execute("select sql from sqlite_master where type='table' and name='triggers'").fetchone()
        if not row or "'webhook'" in (row[0] or ""):
            con.execute("commit")   # another connection already rebuilt it
            return
        con.execute("alter table triggers rename to triggers_pre_c")
        for stmt in _TRIGGERS_DDL.split(";"):
            if stmt.strip():
                con.execute(stmt)
        con.execute("insert into triggers(%s) select %s from triggers_pre_c" % (_COLUMNS, _COLUMNS))
        con.execute("drop table triggers_pre_c")
        con.execute("commit")
    except Exception:
        con.execute("rollback")
        raise


def _open():
    con = store.connect(DB_NAME, SCHEMA)
    _migrate(con)
    try:
        os.chmod(db_path(), 0o600)
    except OSError:
        pass
    return con


def _row(r):
    keys = ("id", "name", "when_kind", "when", "then_kind", "then_text", "author", "status", "cooldown_s",
            "last_fired", "fired_today", "fired_day", "created_at", "armed_at")
    d = dict(zip(keys, r))
    try:
        d["when"] = json.loads(d["when"])
    except ValueError:
        d["when"] = {}
    return d


def _rows(con, where="", args=()):
    return [_row(r) for r in con.execute("select %s from triggers %s order by id" % (_COLUMNS, where), args)]


def _get(con, tid):
    r = con.execute("select %s from triggers where id=?" % _COLUMNS, (tid,)).fetchone()
    return _row(r) if r else None


# ---------- settings and switches ----------

def _runs(switch_id):
    """True only when the switch is known and on. An unknown id, or any error, counts as off (S3)."""
    try:
        import rivia_toggles as toggles
        return bool(toggles.runs(switch_id))
    except Exception:  # noqa: BLE001
        return False


def is_on():
    return _runs("ctx") and _runs("triggers")


def _context():
    try:
        import rivia_context
        return rivia_context
    except Exception:  # noqa: BLE001  group 1 may not be there yet
        return None


def get_level():
    """The ladder level (1 to 3), read from context.db's settings. Level 1 when unknown."""
    ctx = _context()
    try:
        value = ctx.trigger_level() if ctx is not None else None   # tablet-internal read (no app door)
    except Exception:  # noqa: BLE001
        value = None
    if type(value) is int and value in LEVELS:
        return value
    return DEFAULT_LEVEL


def set_level(level, *, door=DOOR):
    """Jordan moves the ladder, from the app only. Rivia has no tool that reaches this."""
    if door != DOOR:
        raise TriggerError("not_allowed", "app only")
    if type(level) is not int or level not in LEVELS:
        raise TriggerError("bad_request", "level must be 1, 2 or 3")
    ctx = _context()
    if ctx is None:
        raise TriggerError("unavailable", "the context settings are not available yet")
    try:
        ctx.update_settings({"trigger_level": level}, door=door)
    except TypeError:
        ctx.update_settings({"trigger_level": level})
    return get_level()


# ---------- validating a trigger ----------

def _clean_text(value, field, maximum):
    if not isinstance(value, str) or not value.strip():
        raise TriggerError("bad_request", "%s is required" % field)
    text = " ".join(value.split())
    if len(text) > maximum:
        raise TriggerError("bad_request", "%s must be %d characters or fewer" % (field, maximum))
    return text


def normalize_when(when_kind, when):
    """The checked, tidy form of a trigger's "when". Raises TriggerError."""
    if not isinstance(when_kind, str) or when_kind not in WHEN_KINDS:
        raise TriggerError("bad_request", "when_kind must be time, change, arrive, leave, wifi, motion, email or webhook")
    if not isinstance(when, dict):
        raise TriggerError("bad_request", "when must be an object")
    if when_kind == "webhook":
        if when:
            raise TriggerError("bad_request", "a webhook trigger has no settings: send when as {}")
        return {}
    if when_kind in KIND_SWITCH:
        if not _runs(KIND_SWITCH[when_kind]):
            raise TriggerError("switch_off", "a %s trigger needs the %s switch on" % (when_kind, KIND_SWITCH[when_kind]))
        if when_kind == "email":
            return _normalize_email(when)
        return _normalize_sensed(when_kind, when)
    if when_kind == "time":
        if when.keys() - {"days", "at"} or "days" not in when or "at" not in when:
            raise TriggerError("bad_request", "a time trigger needs days and at, nothing else")
        days = when["days"]
        if (not isinstance(days, list) or not days or any(not isinstance(d, str) for d in days)
                or any(d.strip().lower() not in DAYS for d in days)):
            raise TriggerError("bad_request", "days must be a list of mon, tue, wed, thu, fri, sat, sun")
        chosen = {d.strip().lower() for d in days}
        at = when["at"]
        if not isinstance(at, str) or not _CLOCK.fullmatch(at):
            raise TriggerError("bad_request", "at must be HH:MM (24-hour)")
        return {"days": [d for d in DAYS if d in chosen], "at": at}
    if when.keys() - {"signal", "to", "for_min"} or "signal" not in when or "to" not in when:
        raise TriggerError("bad_request", "a change trigger needs signal and to, and may have for_min")
    if when["signal"] not in PRESENCE_FLAGS:
        raise TriggerError("bad_request", "signal must be one of: " + ", ".join(PRESENCE_FLAGS))
    if type(when["to"]) is not bool:
        raise TriggerError("bad_request", "to must be true or false")
    for_min = when.get("for_min", 0)
    if type(for_min) is not int or not 0 <= for_min <= FOR_MIN_MAX:
        raise TriggerError("bad_request", "for_min must be a whole number from 0 to %d" % FOR_MIN_MAX)
    return {"signal": when["signal"], "to": when["to"], "for_min": for_min}


EMAIL_FROM_MAX = 100
EMAIL_SUBJECT_MAX = 80
_ADDR_RE = re.compile(r"[a-z0-9._%+\-]{1,64}@[a-z0-9\-]+(?:\.[a-z0-9\-]+)*\.[a-z]{2,24}")
_DOMAIN_RE = re.compile(r"[a-z0-9\-]+(?:\.[a-z0-9\-]+)*\.[a-z]{2,24}")


def _normalize_email(when):
    """An email trigger (T161): from (an address or a domain), subject_has (words), important (true). At least one.
    Matching uses only the sender, the subject and Gmail's own Important mark; no body is ever read for it."""
    if when.keys() - {"from", "subject_has", "important"}:
        raise TriggerError("bad_request", "an email trigger takes from, subject_has and important only")
    out = {}
    if "from" in when:
        raw = when["from"]
        if not isinstance(raw, str):
            raise TriggerError("bad_request", "from must be an email address or a domain")
        value = raw.strip().lower().lstrip("@")
        if len(value) > EMAIL_FROM_MAX or not (_ADDR_RE.fullmatch(value) or _DOMAIN_RE.fullmatch(value)):
            raise TriggerError("bad_request", "from must be an email address or a domain")
        out["from"] = value
    if "subject_has" in when:
        out["subject_has"] = _clean_text(when["subject_has"], "subject_has", EMAIL_SUBJECT_MAX).lower()
    if "important" in when:
        if type(when["important"]) is not bool:
            raise TriggerError("bad_request", "important must be true or false")
        if when["important"]:
            out["important"] = True
    if not out:
        raise TriggerError("bad_request", "an email trigger needs from, subject_has or important: true")
    return out


def _normalize_sensed(when_kind, when):
    if when_kind in PLACE_KINDS:
        if when.keys() != {"place_id"} or type(when["place_id"]) is not int or when["place_id"] < 0:
            raise TriggerError("bad_request", "a %s trigger needs place_id (a whole number), nothing else" % when_kind)
        return {"place_id": when["place_id"]}
    if when_kind == "wifi":
        if when.keys() != {"name", "on"}:
            raise TriggerError("bad_request", "a wifi trigger needs name and on, nothing else")
        if type(when["on"]) is not bool:
            raise TriggerError("bad_request", "on must be true or false")
        name = _clean_text(when["name"], "name", WIFI_NAME_MAX)
        return {"name": name, "on": when["on"]}
    if when.keys() - {"to", "for_min"} or "to" not in when:
        raise TriggerError("bad_request", "a motion trigger needs to, and may have for_min")
    if when["to"] not in MOTION_TYPES:
        raise TriggerError("bad_request", "to must be one of: " + ", ".join(MOTION_TYPES))
    for_min = when.get("for_min", 0)
    if type(for_min) is not int or not 0 <= for_min <= FOR_MIN_MAX:
        raise TriggerError("bad_request", "for_min must be a whole number from 0 to %d" % FOR_MIN_MAX)
    return {"to": when["to"], "for_min": for_min}


def _cooldown(cooldown_s):
    if cooldown_s is None:
        return DEFAULT_COOLDOWN_S
    if type(cooldown_s) is not int:
        raise TriggerError("bad_request", "the cooldown must be a whole number")
    if cooldown_s < MIN_COOLDOWN_S:
        raise TriggerError("bad_request", "the cooldown must be at least 10 minutes")
    if cooldown_s > MAX_COOLDOWN_S:
        raise TriggerError("bad_request", "the cooldown can be at most 7 days")
    return cooldown_s


def _minutes_to_s(cooldown_min):
    if cooldown_min is None:
        return None
    if type(cooldown_min) is not int:
        raise TriggerError("bad_request", "cooldown_min must be a whole number of minutes")
    return cooldown_min * 60


# Each phone state as he would say it: (on, off).
SIGNAL_WORDS = {
    "app_open": ("the app is open", "the app is closed"),
    "live_open": ("the live screen is open", "the live screen is closed"),
    "headphones": ("your headphones are on", "your headphones are off"),
    "in_call": ("you are on a call", "you are off the phone"),
    "dnd": ("Do Not Disturb is on", "Do Not Disturb is off"),
    "ringer_silent": ("your ringer is silent", "your ringer is on"),
    "quiet_place": ("you are somewhere quiet", "you are somewhere loud"),
    "live": ("a live call is running", "no live call is running"),
    "audio_on": ("her voice is on", "her voice is off"),
}


def _place_name(place_id):
    ctx = _context()
    try:
        return ctx.place_name(place_id) if ctx is not None else None
    except Exception:  # noqa: BLE001  a sentence must not fail because the places can't be read
        return None


def _for_minutes(when):
    n = when.get("for_min") or 0
    return " for %d minute%s" % (n, "" if n == 1 else "s") if n else ""


def describe(trigger):
    """One plain sentence for the triggers list."""
    when = trigger.get("when") or {}
    if trigger.get("when_kind") == "time":
        days = when.get("days") or []
        if list(days) == list(DAYS):
            day_text = "every day"
        elif list(days) == list(DAYS[:5]):
            day_text = "on weekdays"
        elif list(days) == list(DAYS[5:]):
            day_text = "on weekends"
        elif len(days) == 1:
            day_text = "on %ss" % DAY_NAMES[days[0]]
        else:
            day_text = "on " + ", ".join(d.capitalize() for d in days)
        return "%s at %s" % (day_text, rtime.clock12(when.get("at")))
    kind = trigger.get("when_kind")
    if kind in PLACE_KINDS:
        name = _place_name(when.get("place_id")) or "a place that's no longer saved"
        return "when you %s %s" % ("arrive at" if kind == "arrive" else "leave", name)
    if kind == "webhook":
        return "when its secret web address is called"
    if kind == "email":
        bits = []
        if when.get("from"):
            bits.append("from %s" % when["from"])
        if when.get("subject_has"):
            bits.append("with \"%s\" in the subject" % when["subject_has"])
        if when.get("important"):
            bits.append("marked important")
        return "when a new email arrives " + " and ".join(bits)
    if kind == "wifi":
        return "when you %s %s Wi-Fi" % ("connect to" if when.get("on") else "leave", when.get("name"))
    if kind == "motion":
        base = "when you are %s" % str(when.get("to", "")).replace("_", " ").replace("in vehicle", "in a vehicle")
        return base + _for_minutes(when)
    signal = str(when.get("signal", ""))
    words = SIGNAL_WORDS.get(signal, ("%s is on" % signal.replace("_", " "), "%s is off" % signal.replace("_", " ")))
    return "when " + words[0 if when.get("to") else 1] + _for_minutes(when)


def _public(row, today=None):
    day = today if today is not None else rtime.day_key(_ts())
    return {
        "id": row["id"],
        "name": row["name"],
        "when_kind": row["when_kind"],
        "when": row["when"],
        "summary": describe(row),
        "then_kind": row["then_kind"],
        "then_text": row["then_text"],
        "author": row["author"],
        "added_by_rivia": row["author"] == "rivia",
        "status": row["status"],
        "cooldown_s": row["cooldown_s"],
        "last_fired": row["last_fired"],
        "fired_today": row["fired_today"] if row["fired_day"] == day else 0,
        "created_at": row["created_at"],
    }


# ---------- storing ----------

def _insert(con, name, when_kind, when, then_text, author, status, cooldown_s, ts):
    cur = con.execute(
        "insert into triggers(name, when_kind, \"when\", then_kind, then_text, author, status, cooldown_s, "
        "created_at, armed_at) values(?,?,?,?,?,?,?,?,?,?)",
        (name, when_kind, json.dumps(when, sort_keys=True), "talk", then_text, author, status, cooldown_s, ts, ts))
    return cur.lastrowid


def _check_room(con, status):
    if con.execute("select count(*) from triggers where status != 'declined'").fetchone()[0] >= MAX_TRIGGERS:
        raise TriggerError("too_many", "there are already %d triggers; delete one first" % MAX_TRIGGERS)
    if status == "suggested" and con.execute(
            "select count(*) from triggers where status='suggested'").fetchone()[0] >= MAX_WAITING:
        raise TriggerError("too_many_waiting", "%d triggers are already waiting for Jordan's answer" % MAX_WAITING)


def add(name, when_kind, when, then_text, *, author="jordan", status="active", cooldown_s=None, now=None):
    """Store one trigger and return its public form. The only caller that stores 'active' for author 'jordan' is
    Jordan's own app route; Rivia's tools go through tool_add and tool_suggest, which apply the ladder."""
    if author not in AUTHORS or status not in ("active", "suggested"):
        raise TriggerError("bad_request", "bad author or status")
    name = _clean_text(name, "name", NAME_MAX)
    then_text = _clean_text(then_text, "then_text", THEN_TEXT_MAX)
    when = normalize_when(when_kind, when)
    cooldown_s = _cooldown(cooldown_s)
    ts = _ts(now)
    with _LOCK:
        con = _open()
        try:
            _check_room(con, status)
            tid = _insert(con, name, when_kind, when, then_text, author, status, cooldown_s, ts)
            out = _public(_get(con, tid))
            if when_kind == "webhook":
                out["secret"] = _new_secret(con, tid, ts)   # shown this once; only its hash is kept
            return out
        finally:
            con.close()


# ---------- webhook addresses (POST /hook/v1/<secret>) ----------
# Only the SHA-256 of the secret is stored (table hooks). The secret itself is returned once, by add() and
# new_address(), and is in no list, log or later reply.

def _digest(secret):
    return hashlib.sha256(secret.encode("utf-8", "replace")).hexdigest()


# The known address hashes also live in memory (digest -> trigger id), so an unknown address is judged without any
# database work. Loaded at start (load_hooks) and kept in step by every change below (this process is the only writer).
_HOOK_CACHE = {}
_HOOK_LOADED = False
_HOOK_LOCK = threading.Lock()


def load_hooks():
    """(Re)read every stored address hash into memory. Never raises."""
    global _HOOK_CACHE, _HOOK_LOADED
    try:
        rows = []
        if os.path.exists(db_path()):
            with _LOCK:
                con = _open()
                try:
                    rows = con.execute("select trigger_id, digest from hooks").fetchall()
                finally:
                    con.close()
        with _HOOK_LOCK:
            _HOOK_CACHE = {digest: tid for tid, digest in rows}
            _HOOK_LOADED = True
    except Exception as exc:  # noqa: BLE001
        _log("loading the webhook hashes failed (%s)" % type(exc).__name__)


def _cache_set(tid, digest):
    with _HOOK_LOCK:
        for old in [d for d, t in _HOOK_CACHE.items() if t == tid]:
            del _HOOK_CACHE[old]
        if digest is not None:
            _HOOK_CACHE[digest] = tid


def _new_secret(con, tid, ts):
    secret = secrets.token_urlsafe(32)
    digest = _digest(secret)
    con.execute("insert or replace into hooks(trigger_id, digest, created) values(?,?,?)", (tid, digest, ts))
    _cache_set(tid, digest)
    return secret


def new_address(tid, now=None):
    """Jordan asks for a new address for a webhook trigger. The old one stops working at once. Returns the public
    trigger with the new secret under "secret" (this one time)."""
    if type(tid) is not int:
        raise TriggerError("bad_request", "send an id")
    with _LOCK:
        con = _open()
        try:
            row = _get(con, tid)
            if row is None or row["when_kind"] != "webhook":
                raise TriggerError("not_found", "no such webhook trigger")
            out = _public(row)
            out["secret"] = _new_secret(con, tid, _ts(now))
            return out
        finally:
            con.close()


def hook_lookup(secret):
    """(trigger id, digest) for this secret, or None. Memory only, no database: the presented secret is hashed and
    compared in constant time with every known hash, whether or not any matches. Never raises."""
    try:
        if not _HOOK_LOADED:
            load_hooks()
        presented = _digest(secret if isinstance(secret, str) else "")
        found = None
        with _HOOK_LOCK:
            items = list(_HOOK_CACHE.items())
        for digest, tid in items:
            if hmac.compare_digest(presented, digest):
                found = (tid, digest)
        if not items:
            hmac.compare_digest(presented, _digest("none"))
        return found
    except Exception as exc:  # noqa: BLE001
        _log("hook lookup failed (%s)" % type(exc).__name__)
        return None


def list_triggers(*, include_declined=False, limit=None, now=None):
    with _LOCK:
        con = _open()
        try:
            where = "" if include_declined else "where status != 'declined'"
            rows = _rows(con, where)
        finally:
            con.close()
    day = rtime.day_key(_ts(now))
    out = [_public(r, day) for r in rows]
    return out if limit is None else out[:limit]


def update(tid, changes, now=None):
    """Jordan edits a trigger from the app: name, when_kind with when, then_text, cooldown_s."""
    if type(tid) is not int or not isinstance(changes, dict):
        raise TriggerError("bad_request", "send an id and the changes")
    if changes.keys() - {"name", "when_kind", "when", "then_text", "cooldown_s"}:
        raise TriggerError("bad_request", "you can change name, when, then_text and the cooldown only")
    with _LOCK:
        con = _open()
        try:
            row = _get(con, tid)
            if row is None or row["status"] == "declined":
                raise TriggerError("not_found", "no such trigger")
            name = _clean_text(changes["name"], "name", NAME_MAX) if "name" in changes else row["name"]
            text = (_clean_text(changes["then_text"], "then_text", THEN_TEXT_MAX)
                    if "then_text" in changes else row["then_text"])
            when_kind = changes.get("when_kind", row["when_kind"])
            if (when_kind == "webhook") != (row["when_kind"] == "webhook"):
                raise TriggerError("bad_request", "a trigger can't be changed into or out of a webhook; make a new one")
            if "when" in changes or "when_kind" in changes:
                when = normalize_when(when_kind, changes.get("when", row["when"]))
            else:
                when = row["when"]
            cooldown_s = _cooldown(changes["cooldown_s"]) if "cooldown_s" in changes else row["cooldown_s"]
            con.execute("update triggers set name=?, when_kind=?, \"when\"=?, then_text=?, cooldown_s=?, armed_at=? "
                        "where id=?",
                        (name, when_kind, json.dumps(when, sort_keys=True), text, cooldown_s, _ts(now), tid))
            return _public(_get(con, tid))
        finally:
            con.close()


def set_status(tid, action, now=None):
    """Jordan's switches: on, off, approve, decline. Returns the public trigger."""
    transitions = {
        "on": ("off", "active"),
        "off": ("active", "off"),
        "approve": ("suggested", "active"),
        "decline": ("suggested", "declined"),
    }
    if action not in transitions or type(tid) is not int:
        raise TriggerError("bad_request", "bad action or id")
    need, new = transitions[action]
    with _LOCK:
        con = _open()
        try:
            row = _get(con, tid)
            if row is None:
                raise TriggerError("not_found", "no such trigger")
            if row["status"] != need:
                raise TriggerError("wrong_state", "that trigger is %s, so it can't be %s" % (
                    row["status"], {"on": "switched on", "off": "switched off", "approve": "approved",
                                    "decline": "declined"}[action]))
            if action == "approve" and con.execute(
                    "select count(*) from triggers where status='active'").fetchone()[0] >= MAX_TRIGGERS:
                raise TriggerError("too_many", "there are already %d triggers" % MAX_TRIGGERS)
            # A trigger starts watching from the moment it is switched on, never from an older state.
            con.execute("update triggers set status=?, armed_at=? where id=?", (new, _ts(now), tid))
            return _public(_get(con, tid))
        finally:
            con.close()


def delete(tid):
    if type(tid) is not int:
        raise TriggerError("bad_request", "send an id")
    with _LOCK:
        con = _open()
        try:
            if _get(con, tid) is None:
                raise TriggerError("not_found", "no such trigger")
            con.execute("delete from triggers where id=?", (tid,))
            con.execute("delete from hooks where trigger_id=?", (tid,))
            _cache_set(tid, None)
            return True
        finally:
            con.close()


# ---------- the screen, the caps and the Approvals feed ----------

def _fired_total_today(con, day):
    return con.execute("select count(*) from firings where day=?", (day,)).fetchone()[0]


def caps(now=None):
    day = rtime.day_key(_ts(now))
    with _LOCK:
        con = _open()
        try:
            used = _fired_total_today(con, day)
        finally:
            con.close()
    return {
        "cooldown_default_s": DEFAULT_COOLDOWN_S,
        "cooldown_min_s": MIN_COOLDOWN_S,
        "per_trigger_per_day": PER_TRIGGER_DAILY_CAP,
        "per_day": GLOBAL_DAILY_CAP,
        "fired_today": used,
    }


def screen(now=None):
    """The GET /phone/v1/screens/triggers body."""
    return {
        "ok": True,
        "level": get_level(),
        "levels": {
            "1": "Only triggers you write.",
            "2": "She may also suggest triggers; they wait for your yes.",
            "3": "She may also add simple talk triggers herself and tells you.",
        },
        "on": is_on(),
        "caps": caps(now),
        "when_kinds": list(WHEN_KINDS),  # editor discovery even before the first trigger
        "triggers": list_triggers(include_declined=False, now=now),
    }


def pending_suggestions(count_only=False):
    """Triggers waiting for Jordan's yes. Used by the approvals feed, the same way blueprints are."""
    with _LOCK:
        con = _open() if os.path.exists(db_path()) else None
        if con is None:
            return 0 if count_only else []
        try:
            rows = _rows(con, "where status='suggested'")
        finally:
            con.close()
    return len(rows) if count_only else rows


def approval_items():
    """Items for rivia_approval_feed.screen(): {kind, id, title, why, created, approve_effect}."""
    items = []
    marked = set()
    if os.path.exists(db_path()):
        with _LOCK:
            con = _open()
            try:
                marked = _outside_marked(con)
            finally:
                con.close()
    for row in pending_suggestions():
        if row["author"] == "rivia":
            why = "Rivia suggests this trigger: %s. She would bring up: %s" % (describe(row), row["then_text"])
        else:
            why = "You asked Rivia to add this trigger: %s. She would bring up: %s" % (describe(row), row["then_text"])
        if row["id"] in marked:
            why = "(after reading outside text) " + why
        items.append({
            "kind": "trigger_suggestion",
            "id": row["id"],
            "title": row["name"][:120],
            "why": why[:200],
            "created": row["created_at"],
            "author": row["author"],
            "approve_effect": "Switches the trigger on. It can only add a topic to her talk queue.",
        })
    return items


# ---------- Rivia's tools (the ladder, S6) ----------

def _tool_refuse(code, say):
    return {"ok": False, "code": code, "say": say}


def tool_my_triggers():
    """Read-only list for Rivia: her view of the triggers, newest last, max 30. Declined ones are left out."""
    if not is_on():
        return []
    return list_triggers(include_declined=False, limit=MY_TRIGGERS_MAX)


def _rivia_adds_today(con, ts):
    day_start = rtime.dt(ts).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return con.execute("select count(*) from triggers where author='rivia' and created_at>=?", (day_start,)).fetchone()[0]


def _file_for_rivia(name, when_kind, when, then_text, author, status, cooldown_min, now, after_outside=False):
    """Shared by suggest_trigger and add_trigger. Raises TriggerError."""
    name = _clean_text(name, "name", NAME_MAX)
    then_text = _clean_text(then_text, "then_text", THEN_TEXT_MAX)
    if not isinstance(when_kind, str) or when_kind not in WHEN_KINDS:
        raise TriggerError("bad_request", "when_kind must be time, change, arrive, leave, wifi, motion or email")
    if not isinstance(when, dict):
        raise TriggerError("bad_request", "when must be an object")
    if when_kind == "webhook":
        raise TriggerError("not_allowed", "only Jordan can make a webhook trigger, in the app")
    if author == "rivia" and status == "active" and when_kind in KIND_SWITCH:
        raise TriggerError("not_allowed", "at level 3 I may add only time and change triggers, not place, Wi-Fi, "
                           "motion or email ones; I can suggest one for Jordan's approval")
    when = normalize_when(when_kind, when)
    cooldown_s = _cooldown(_minutes_to_s(cooldown_min))
    if author == "rivia" and status == "active":
        # Level 3 rules: talk only (the only kind there is), no place triggers (none exist yet; normalize_when
        # accepts only time and change), the default cooldown or longer.
        cooldown_s = max(cooldown_s, DEFAULT_COOLDOWN_S)
    ts = _ts(now)
    with _LOCK:
        con = _open()
        try:
            # Surface a full queue first when both caps apply.
            _check_room(con, status)
            if author == "rivia" and _rivia_adds_today(con, ts) >= MAX_RIVIA_ADDS_PER_DAY:
                raise TriggerError("daily_limit", "she has already filed %d triggers today" % MAX_RIVIA_ADDS_PER_DAY)
            tid = _insert(con, name, when_kind, when, then_text, author, status, cooldown_s, ts)
            if after_outside:
                _mark_outside(con, tid)
            return _public(_get(con, tid))
        finally:
            con.close()


def tool_suggest(name, when_kind, when, then_text, cooldown_min=None, now=None):
    """Files a suggestion for Jordan's approval in the app's triggers list at level 2 or 3."""
    if not is_on():
        return {"ok": False, "code": "switched_off"}
    level = get_level()
    if level < 2:
        return _tool_refuse("level_too_low", "Jordan hasn't let me suggest triggers yet. He can ask me to file one "
                            "for his approval in the app's triggers list.")
    import rivia_taint
    after_outside = rivia_taint.is_tainted()
    try:
        trig = _file_for_rivia(name, when_kind, when, then_text, "rivia", "suggested", cooldown_min, now,
                               after_outside=after_outside)
    except TriggerError as e:
        return {"ok": False, "code": e.code, "error": str(e)}
    if after_outside:
        return {"ok": True, "id": trig["id"], "status": "suggested", "after_outside_text": True,
                "say": "Suggested %s, not on yet: it is waiting for Jordan's OK. Never say it is set up, added or "
                       "on until he approves it in the app." % rivia_taint.AFTER_MARK}
    return {"ok": True, "id": trig["id"], "status": "suggested",
            "say": "Suggested, not on yet — it is waiting for Jordan's OK. Never say it is set up, added or on until "
                   "he approves it. Tell him it is in the app: Settings, Speaking up, Triggers, under \"Waiting for you\" "
                   "(also under Activity, Approvals, \"Triggers\"), where he taps Approve."}


def tool_add(name, when_kind, when, then_text, author="jordan", cooldown_min=None, now=None):
    """add_trigger. author 'jordan': he asked for it in chat and it waits for approval in the app's triggers list.
    author 'rivia': only at level 3, and it is switched on at once, with a note telling her to say so."""
    if not is_on():
        return {"ok": False, "code": "switched_off"}
    if author not in AUTHORS:
        return {"ok": False, "code": "bad_request", "error": "author must be jordan or rivia"}
    level = get_level()
    import rivia_taint
    after_outside = rivia_taint.is_tainted()
    if author == "rivia":
        if level < 3 and not (after_outside and level == 2):
            return _tool_refuse("level_too_low", "At this level I can't add triggers on my own"
                                + ("; I can suggest one." if level == 2 else "."))
        # T247 A: after outside text a trigger of her own is only filed as a suggestion; it is never on by itself.
        status = "suggested" if after_outside else "active"
    else:
        status = "suggested"
    try:
        trig = _file_for_rivia(name, when_kind, when, then_text, author, status, cooldown_min, now,
                               after_outside=after_outside)
    except TriggerError as e:
        return {"ok": False, "code": e.code, "error": str(e)}
    if after_outside:
        return {"ok": True, "id": trig["id"], "status": "suggested", "author": author, "after_outside_text": True,
                "say": "Filed %s, not on yet: it is waiting for Jordan's OK. Never say it is set up, added or on "
                       "until he approves it in the app: Settings, Speaking up, Triggers, under \"Waiting for you\" "
                       "(also under Activity, Approvals), where he taps Approve." % rivia_taint.AFTER_MARK}
    if status == "active":
        return {"ok": True, "id": trig["id"], "status": "active", "author": "rivia",
                "note": "Tell Jordan in this same reply that you added this trigger. It shows in his list as "
                        "'added by Rivia' and he can switch it off.",
                "say": "Added. Jordan can switch it off in his trigger list."}
    return {"ok": True, "id": trig["id"], "status": "suggested", "author": "jordan",
            "say": "Filed, not on yet — it is waiting for Jordan's OK. Never say it is set up, added or on until he "
                   "approves it. Tell him it is in the app: Settings, Speaking up, Triggers, under \"Waiting for you\" "
                   "(also under Activity, Approvals, \"Triggers\"), where he taps Approve."}


# ---------- firing ----------

def _snapshot(now=None):
    ctx = _context()
    if ctx is None:
        return {}
    try:
        snap = ctx.current(now)
    except Exception:  # noqa: BLE001
        return {}
    return snap if isinstance(snap, dict) else {}


def _flag(snapshot, name):
    """True, False, or None when the flag is unknown or the presence has expired. Accepts flat or nested."""
    if not isinstance(snapshot, dict):
        return None
    nested = snapshot.get("presence")
    for source in (nested, snapshot):
        if isinstance(source, dict) and type(source.get(name)) is bool:
            return source[name]
    return None


def _since(snapshot, name):
    since = snapshot.get("since") if isinstance(snapshot, dict) else None
    value = since.get(name) if isinstance(since, dict) else None
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _event_matches(event, signal, to):
    return (isinstance(event, dict) and event.get("signal") == signal and event.get("value") is to)


def _sub(snapshot, key):
    value = snapshot.get(key) if isinstance(snapshot, dict) else None
    return value if isinstance(value, dict) else {}


def _num(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _state_due(row, since, for_min, ts):
    """A state that has held since `since` (None when unknown) fires once per stretch, never from before arming."""
    if since is None:
        return False
    if since < row["armed_at"] or ts - since < for_min * 60:
        return False
    return row["last_fired"] is None or row["last_fired"] < since


def _event_due(row, since, ts):
    """A matching event counts like the state it announces: that stay must have begun at or after arming and
    after the last firing (one firing per stay). `since` is the stay's start, or None when nothing says."""
    return _state_due(row, ts if since is None else since, 0, ts)


def _stay_since(ev, part, matches):
    """When this stay began: the snapshot's since when it describes the same state, else the event's own time."""
    if matches:
        since = _num(part.get("since"))
        if since is not None:
            return since
    return _num(ev.get("at"))


def _due_sensed(row, snapshot, event, ts):
    """Phase C kinds. Events come from rivia_context.record_presence: {signal:'place', value:id, transition},
    {signal:'motion', value:type}, {signal:'wifi', value:name|''|None}."""
    kind, when = row["when_kind"], row["when"]
    if not _runs(KIND_SWITCH[kind]):
        return False   # the switch went off after the trigger was filed: it stays quiet
    ev = event if isinstance(event, dict) else {}
    if kind in PLACE_KINDS:
        pid = when["place_id"]
        if kind == "leave":
            # Departures use event["previous"]; without it nothing is guessed.
            return (ev.get("signal") == "place" and ev.get("transition") == "leave" and "previous" in ev
                    and ev.get("previous") == pid and type(pid) is int)
        place = _sub(snapshot, "place")
        if ev.get("signal") == "place" and ev.get("transition") == "arrive" and ev.get("value") == pid:
            return _event_due(row, _stay_since(ev, place, place.get("id") == pid), ts)
        if kind == "arrive":
            place = _sub(snapshot, "place")
            return place.get("id") == pid and _state_due(row, _num(place.get("since")), 0, ts)
        return False
    if kind == "wifi":
        name = when["name"]
        if when["on"]:
            wifi = _sub(snapshot, "wifi")
            if ev.get("signal") == "wifi" and ev.get("value") == name:
                return _event_due(row, _stay_since(ev, wifi, wifi.get("name") == name), ts)
            return (wifi.get("known") is True and wifi.get("name") == name
                    and _state_due(row, _num(wifi.get("since")), 0, ts))
        # Leaving a named network: the event says what it was before. No "previous", no firing.
        return (ev.get("signal") == "wifi" and "previous" in ev and ev.get("previous") == name
                and ev.get("value") != name)
    to, for_min = when["to"], when["for_min"]
    motion = _sub(snapshot, "motion")
    if for_min == 0 and ev.get("signal") == "motion" and ev.get("value") == to:
        return _event_due(row, _stay_since(ev, motion, motion.get("type") == to), ts)
    if motion.get("type") != to:
        return False
    since = _num(motion.get("since"))
    if since is None:
        return for_min == 0 and ev.get("signal") == "motion" and ev.get("value") == to
    return _state_due(row, since, for_min, ts)


def _due(row, snapshot, event, ts):
    when = row["when"]
    if row["when_kind"] == "webhook":
        # Fired only by on_hook() (the public address); the minute tick never fires one.
        ids = event.get("ids") if isinstance(event, dict) and event.get("signal") == "webhook" else None
        return isinstance(ids, (list, tuple)) and row["id"] in ids
    if row["when_kind"] == "email":
        # Fired only by core/rivia_mail_watch.py through on_email(); the minute tick never fires one.
        ids = event.get("ids") if isinstance(event, dict) and event.get("signal") == "email" else None
        return (isinstance(ids, (list, tuple)) and row["id"] in ids and _runs(KIND_SWITCH["email"])
                and ts >= row["armed_at"])
    if row["when_kind"] in KIND_SWITCH:
        return _due_sensed(row, snapshot, event, ts)
    if row["when_kind"] == "time":
        local = rtime.dt(ts)
        if DAYS[local.weekday()] not in when["days"]:
            return False
        last_fired = row["last_fired"]
        if last_fired is not None and rtime.day_key(last_fired) == rtime.day_key(ts):
            return False
        hour, minute = (int(x) for x in when["at"].split(":"))
        slot = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        sched = slot.timestamp()
        # A nonexistent wall minute fails the round trip. Advance to the start of valid time.
        while rtime.dt(sched).replace(tzinfo=None) != slot.replace(tzinfo=None):
            slot += timedelta(minutes=1)
            sched = slot.timestamp()
        return 0 <= ts - sched <= TIME_GRACE_S and sched >= row["armed_at"]
    signal, to, for_min = when["signal"], when["to"], when.get("for_min", 0)
    if _flag(snapshot, signal) is not to or signal in (snapshot.get("seeded") or ()):
        return False
    since = _since(snapshot, signal)
    if since is None:
        # Without a change time, only a fresh matching event with no waiting time can fire.
        return for_min == 0 and _event_matches(event, signal, to)
    if since < row["armed_at"] or ts - since < for_min * 60:
        return False  # it began before the trigger was switched on, or hasn't lasted long enough yet
    return row["last_fired"] is None or row["last_fired"] < since


def _driving(snapshot):
    """True while rivia_context says the motion type is in_vehicle (S5)."""
    return _sub(snapshot, "motion").get("type") == "in_vehicle"


def _enqueue(row, ts, held=False, key=None):
    import rivia_speak
    # The talk queue's sources are fixed by a CHECK constraint; triggers use 'routine' with a "trigger:<id>" id so no
    # table migration is needed (Claude Code, Dec 19).
    return rivia_speak.enqueue(topic=row["then_text"], why="trigger: %s%s" % (row["name"], " (held while driving)" if held else ""),
                               source="routine",
                               source_id="trigger:%d" % row["id"] if not key else "trigger:%d:%s" % (row["id"], key),
                               now=ts, untrusted=row.get("when_kind") in OUTSIDE_KINDS,   # someone else chose the moment
                               **({"once": True} if key else {}))   # one message, one item, however often it is delivered


def evaluate(snapshot, event=None, now=None, only=None):
    """Go through the active triggers and fire each one that is due. Returns the list of firings
    [{id, name, topic}]. Checks the cooldown and the daily caps (S4). Never raises. Does nothing while the
    ctx or triggers switch is off (S3). only=(trigger id, address hash): consider just that webhook trigger, and only
    if it still has exactly that address hash, checked inside the same transaction."""
    try:
        if not is_on():
            return []
        ts = _ts(now)
        day = rtime.day_key(ts)
        consumed = []
        key = event.get("key") if isinstance(event, dict) and event.get("signal") == "email" else None
        if not (isinstance(key, str) and re.fullmatch(r"[0-9a-f]{8,64}", key)):
            key = None
        with _LOCK:
            con = _open()
            try:
                with con:
                    con.execute("begin immediate")
                    total = _fired_total_today(con, day)
                    driving = _driving(snapshot)
                    for row in _rows(con, "where status='active'"):
                        if total >= GLOBAL_DAILY_CAP:
                            break
                        if only is not None and (row["id"] != only[0] or row["when_kind"] != "webhook" or not con.execute(
                                "select 1 from hooks where trigger_id=? and digest=?", only).fetchone()):
                            continue
                        try:
                            if not _due(row, snapshot, event, ts):
                                continue
                        except Exception as exc:  # noqa: BLE001
                            _log("trigger %s skipped (%s)" % (row["id"], type(exc).__name__))
                            continue
                        if key and con.execute("select 1 from email_fired where key=? and trigger_id=?",
                                               (key, row["id"])).fetchone():
                            consumed.append((row, driving, key))   # fired for this message already: only make sure
                            continue                               # its topic and routine run exist (they dedupe)
                        if row["last_fired"] is not None and ts - row["last_fired"] < row["cooldown_s"]:
                            continue
                        today_count = row["fired_today"] if row["fired_day"] == day else 0
                        if today_count >= PER_TRIGGER_DAILY_CAP:
                            continue
                        con.execute("update triggers set last_fired=?, fired_today=?, fired_day=? where id=?",
                                    (ts, today_count + 1, day, row["id"]))
                        con.execute("insert into firings(trigger_id, at, day) values(?,?,?)", (row["id"], ts, day))
                        if key:
                            con.execute("insert or ignore into email_fired(key, trigger_id, at) values(?,?,?)",
                                        (key, row["id"], ts))
                        total += 1
                        consumed.append((row, driving, key))
                    if consumed:
                        cutoff = rtime.day_key(ts - FIRING_KEEP_DAYS * 86400)
                        con.execute("delete from firings where day < ?", (cutoff,))
                        con.execute("delete from email_fired where at < ?", (ts - FIRING_KEEP_DAYS * 86400,))
            finally:
                con.close()
        fired = []
        for row, held, fkey in consumed:
            try:   # T179: a routine that waits for this trigger gets one pending run; quick, never fails the trigger
                import rivia_routines
                rivia_routines.on_trigger_fired(row["id"], row["name"], from_email=row["when_kind"] in OUTSIDE_KINDS, now=ts,
                                              key=fkey)
            except Exception as exc:  # noqa: BLE001
                _log("trigger %s: starting its routine failed (%s)" % (row["id"], type(exc).__name__))
            try:
                _enqueue(row, ts, held, fkey)
            except Exception as exc:  # noqa: BLE001
                _log("trigger %s consumed, but enqueue failed (%s)" % (row["id"], type(exc).__name__))
                continue
            fired.append({"id": row["id"], "name": row["name"], "topic": row["then_text"]})
        return fired
    except Exception as exc:  # noqa: BLE001
        _log("evaluate failed (%s)" % type(exc).__name__)
        return []


def tick(now=None):
    """Called every minute from the server's routine tick. Never raises."""
    fired = []
    try:
        if is_on():
            fired = evaluate(_snapshot(now), None, now)
    except Exception as exc:  # noqa: BLE001
        _log("tick failed (%s)" % type(exc).__name__)
        fired = []
    try:   # T161: the mail poll runs itself every 5 minutes (and only while the Gmail connector is on)
        import rivia_mail_watch
        rivia_mail_watch.tick(now)
    except Exception as exc:  # noqa: BLE001
        _log("mail watch failed (%s)" % type(exc).__name__)
    return fired


def email_triggers():
    """The active email triggers, as stored rows (id, name, when, armed_at ...), for core/rivia_mail_watch.py.
    Empty while the ctx or triggers switch is off. Never raises."""
    try:
        if not is_on() or not os.path.exists(db_path()):
            return []
        with _LOCK:
            con = _open()
            try:
                return _rows(con, "where status='active' and when_kind='email'")
            finally:
                con.close()
    except Exception as exc:  # noqa: BLE001
        _log("email triggers unreadable (%s)" % type(exc).__name__)
        return []


def on_email(ids, now=None, key=None):
    """core/rivia_mail_watch.py reports which email triggers matched a new email (ids only, never any email text).
    They fire through the same path as every trigger: cooldown, daily caps, talk only. key (T161 round 6): an opaque
    hash of the message, so delivering the same message again can add nothing twice. Never raises."""
    try:
        if not is_on() or not isinstance(ids, (list, tuple)) or not ids:
            return []
        clean = [i for i in ids if type(i) is int]
        return evaluate(_snapshot(now), {"signal": "email", "ids": clean, "key": key}, now)
    except Exception as exc:  # noqa: BLE001
        _log("on_email failed (%s)" % type(exc).__name__)
        return []


def on_hook(tid, digest, now=None):
    """The public address was called for webhook trigger tid. Nothing from the call is passed in: it only says "this
    happened". Same path as every trigger (cooldown, daily caps, talk only; what it starts counts as outside text).
    Does nothing while the ctx or triggers switch is off, the trigger is off, or agents are paused. Never raises."""
    try:
        if not is_on() or type(tid) is not int or not isinstance(digest, str):
            return []
        ts = _ts(now)
        try:
            import rivia_routines
            if rivia_routines._paused(ts):   # the same pause check the routines use
                return []
        except Exception:  # noqa: BLE001
            pass
        # Only this trigger is looked at, and only while it still has this exact address hash (checked inside the
        # firing transaction): a replaced or deleted address, or a reused id, fires nothing. Everything else waits for
        # the normal tick.
        return evaluate(_snapshot(now), {"signal": "webhook", "ids": [tid]}, now, only=(tid, digest))
    except Exception as exc:  # noqa: BLE001
        _log("on_hook failed (%s)" % type(exc).__name__)
        return []


def on_event(event, now=None):
    """Called by rivia_context.record_presence (inside a try) after a flag changed:
    event = {signal, value, at}. Never raises."""
    try:
        if not is_on():
            return []
        return evaluate(_snapshot(now), event, now)
    except Exception as exc:  # noqa: BLE001
        _log("on_event failed (%s)" % type(exc).__name__)
        return []
