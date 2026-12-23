"""rivia_health_data.py (body): Jordan's private daily health totals from Health Connect.

Stored only in ~/rivia/context/health.db (never backed up, never copied, kept 90 days,
deleted on request). Off by default behind the app-only switch "health.data.on".

Strict isolation:
  - Never feeds Rivia's mood, stress, body signals, mood reading, or talk queue.
  - Never logs health numbers anywhere.
  - Leaves the tablet only as:
      1) at most one plain context line when notable (main sleep >=2 h and >=90 m from
         14-day median, steps far from usual after 6 PM, or a finished workout in the
         last 3 hours; never in a private chat; at least 7 days needed before anything
         is called usual);
      2) the read-only my_health(days up to 30) tool when Jordan asks.
"""
from contextlib import closing
from datetime import date, datetime, timedelta
import json
import math
import os
import re
import sqlite3
import statistics
import threading
import time

import rivia_store as store
import rivia_time as rtime
import rivia_toggles as toggles

SWITCH_ID = "health.data.on"
DOOR = "app_button"
_DB = "context/health"

KEEP_DAYS = 90
MAX_DAYS_PER_CALL = 31
MAX_TOOL_DAYS = 30
SCREEN_DAYS = 14
MEDIAN_WINDOW_DAYS = 14
MIN_BASELINE_DAYS = 7

MAIN_SLEEP_MIN = 120
SLEEP_DIFF_MIN = 90
STEPS_AFTER_HOUR = 18
STEPS_RATIO_LOW = 0.5
STEPS_RATIO_HIGH = 1.5
STEPS_MIN_DIFF = 2000
WORKOUT_RECENT_S = 3 * 3600

MIN_YEAR = 2020
MAX_YEAR = 2100
MAX_FUTURE_SKEW_S = 120
MAX_STEPS = 200_000
MIN_SLEEP_MIN = 1
MAX_SLEEP_MIN = 1440
MAX_SLEEP_SESSIONS_PER_DAY = 12
MIN_HR = 25
MAX_RESTING_HR = 220
MAX_AVG_HR = 240
MAX_EXERCISES_PER_DAY = 24
MAX_EXERCISE_MIN = 1440
MAX_EXERCISE_TYPE_LEN = 64

_MIN_EPOCH_S = int(datetime(MIN_YEAR, 1, 1, 0, 0, 0, tzinfo=rtime.TZ).timestamp())
_MAX_EPOCH_S = int(datetime(MAX_YEAR, 1, 1, 0, 0, 0, tzinfo=rtime.TZ).timestamp())

_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FORBIDDEN_WORDS = ("fear", "afraid", "scared")

_DAY_KEYS = frozenset({"day", "steps", "sleep", "resting_hr", "avg_hr", "exercises"})
_SLEEP_KEYS = frozenset({"start", "end", "minutes", "stages", "sessions"})
_SLEEP_SESSION_KEYS = frozenset({"start", "end", "minutes", "stages"})
_STAGE_KEYS = frozenset({"awake", "light", "deep", "rem", "sleeping", "out_of_bed", "unknown"})
_ASLEEP_STAGE_KEYS = frozenset({"light", "deep", "rem", "sleeping"})
_EXERCISE_KEYS = frozenset({"type", "start", "minutes"})

# Fixed Health Connect ExerciseSessionRecord names (canonical stored values).
# Anything outside this list is stored and shown as "workout".
HEALTH_CONNECT_EXERCISES = frozenset({
    "badminton", "baseball", "basketball", "biking", "biking_stationary", "boot_camp",
    "boxing", "calisthenics", "cricket", "dancing", "elliptical", "exercise_class",
    "fencing", "football_american", "football_australian", "frisbee_disc", "golf",
    "guided_breathing", "gymnastics", "handball", "high_intensity_interval_training",
    "hiking", "ice_hockey", "ice_skating", "martial_arts", "paddling", "paragliding",
    "pilates", "racquetball", "rock_climbing", "roller_hockey", "rowing", "rowing_machine",
    "rugby", "running", "running_treadmill", "sailing", "scuba_diving", "skating",
    "skiing", "snowboarding", "snowshoeing", "soccer", "softball", "squash",
    "stair_climbing", "stair_climbing_machine", "strength_training", "stretching",
    "surfing", "swimming_open_water", "swimming_pool", "table_tennis", "tennis",
    "volleyball", "walking", "water_polo", "weightlifting", "wheelchair", "yoga",
})

_EXERCISE_ALIASES = {
    "cycling": "biking",
    "hiit": "high_intensity_interval_training",
    "jogging": "running",
    "swimming": "swimming_pool",
    "other_workout": "workout",
    "workout": "workout",
}

_EXERCISE_DISPLAY = {
    "high_intensity_interval_training": "HIIT",
}

LINE_INSTRUCTIONS = (
    "Let this shape your answer quietly (shorter, gentler, a lighter plan) and mention it only when it's useful "
    "or he asks. Never diagnose, never comment on weight, never nag, never call a number normal or abnormal: "
    "compare only with his own usual. For worrying numbers he asks about, say what they are and that a doctor "
    "can tell him what they mean."
)

TOOL_DESCRIPTION = (
    "Read-only. Reads Jordan's recent daily health totals (steps, sleep, resting and average heart rate, "
    "and exercise sessions) for up to 30 days (default 7), plus his 14-day usual medians when at least 7 days "
    "exist. Use when he asks about his sleep, steps, heart rate or workouts. "
    + LINE_INSTRUCTIONS
)

_SCHEMA = """
create table if not exists daily_health(
    day text primary key,
    steps integer,
    sleep_start text,
    sleep_end text,
    sleep_start_ts integer,
    sleep_end_ts integer,
    sleep_minutes integer,
    main_sleep_minutes integer,
    sleep_stages text,
    resting_hr real,
    avg_hr real,
    updated_at real not null
);
create table if not exists exercise_sessions(
    id integer primary key autoincrement,
    day text not null,
    kind text not null,
    start text not null,
    start_ts integer not null,
    minutes integer not null
);
create index if not exists exercise_sessions_day on exercise_sessions(day);
create index if not exists exercise_sessions_start_ts on exercise_sessions(start_ts);
create table if not exists health_told(
    day text primary key,
    summary text not null,
    line text not null,
    at real not null
);
"""

_LOCK = threading.Lock()
_DELETE_GEN = 0


class HealthValidationError(ValueError):
    """Validation error with fixed, value-free text safe for HTTP 400 replies."""


def db_path() -> str:
    """Path to ~/rivia/context/health.db (under RIVIA_DIR)."""
    return store.db_path(_DB)


def is_on() -> bool:
    """True only when the health.data.on switch is explicitly running (fails closed)."""
    try:
        return bool(toggles.runs(SWITCH_ID))
    except Exception:  # noqa: BLE001
        return False


def _delete_gen() -> int:
    with _LOCK:
        return _DELETE_GEN


def _now_ts(now=None) -> float:
    if now is None:
        return time.time()
    if isinstance(now, datetime):
        d = now if now.tzinfo is not None else now.replace(tzinfo=rtime.TZ)
        return d.timestamp()
    if type(now) in (int, float):
        if type(now) is float and not math.isfinite(now):
            raise HealthValidationError("invalid time")
        try:
            return float(now)
        except OverflowError:
            raise HealthValidationError("invalid time") from None
    raise HealthValidationError("invalid time")


def _today_date(ts: float) -> date:
    return datetime.fromtimestamp(ts, rtime.TZ).date()


def _retention_cutoff(today: date) -> str:
    # Keep KEEP_DAYS calendar days inclusive: today and the previous KEEP_DAYS - 1 days.
    return (today - timedelta(days=KEEP_DAYS - 1)).isoformat()


def _require_app_door(door) -> None:
    if door != DOOR:
        raise PermissionError("only Jordan's app can access health settings")


def _remove_db_files() -> bool:
    path = db_path()
    removed = False
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = path + suffix
        try:
            os.remove(candidate)
            if suffix == "":
                removed = True
        except FileNotFoundError:
            pass
    return removed


def _ensure_main_sleep_column(con: sqlite3.Connection) -> None:
    cols = {row[1] for row in con.execute("pragma table_info(daily_health)")}
    if "main_sleep_minutes" not in cols:
        con.execute("alter table daily_health add column main_sleep_minutes integer")
        con.execute(
            "update daily_health set main_sleep_minutes = sleep_minutes "
            "where sleep_minutes is not null and sleep_minutes >= ?",
            (MAIN_SLEEP_MIN,),
        )


def _open_rw() -> sqlite3.Connection:
    path = db_path()
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
        try:
            os.chmod(folder, 0o700)
        except OSError:
            pass
    con = store.connect(_DB, _SCHEMA)
    try:
        _ensure_main_sleep_column(con)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return con
    except BaseException:
        con.close()
        raise


def _open_ro() -> sqlite3.Connection | None:
    path = db_path()
    if not os.path.isfile(path):
        return None
    return sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=5)


def _prune_con(con: sqlite3.Connection, today: date) -> int:
    cutoff = _retention_cutoff(today)
    cur = con.execute("delete from daily_health where day < ?", (cutoff,))
    con.execute("delete from exercise_sessions where day < ?", (cutoff,))
    con.execute("delete from health_told where day < ?", (cutoff,))
    return cur.rowcount


def prune(now=None) -> int:
    """Delete rows older than 90 days if health.db exists. Safe for nightly maintenance."""
    ts = _now_ts(now)
    today = _today_date(ts)
    with _LOCK:
        if not os.path.isfile(db_path()):
            return 0
        with closing(_open_rw()) as con:
            con.execute("begin immediate")
            try:
                removed = _prune_con(con, today)
                con.execute("commit")
                return removed
            except BaseException:
                if con.in_transaction:
                    con.execute("rollback")
                raise


# ---------- strict input parsing and validation (fixed messages only; never echoes values) ----------

def _parse_day(raw, ts: float) -> date:
    if not isinstance(raw, str) or not _DAY_RE.match(raw):
        raise HealthValidationError("day must be YYYY-MM-DD")
    try:
        d = date.fromisoformat(raw)
    except ValueError:
        raise HealthValidationError("day is not a valid calendar date") from None
    if d.year < MIN_YEAR or d.year > MAX_YEAR:
        raise HealthValidationError("day is out of range")
    # A day is never accepted before it begins in New York.
    if d > _today_date(ts):
        raise HealthValidationError("day cannot be in the future")
    return d


def _parse_timestamp(raw, field: str) -> tuple[int, datetime]:
    if type(raw) is bool or raw is None or raw == "":
        raise HealthValidationError("%s is required" % field)
    if type(raw) is int:
        if raw < 0 or raw > _MAX_EPOCH_S * 1000:
            raise HealthValidationError("%s is out of range" % field)
        epoch = raw // 1000 if raw > 100_000_000_000 else raw
        if not (_MIN_EPOCH_S <= epoch <= _MAX_EPOCH_S):
            raise HealthValidationError("%s is out of range" % field)
        try:
            dt_local = datetime.fromtimestamp(epoch, rtime.TZ)
        except (ValueError, OverflowError, OSError):
            raise HealthValidationError("%s is out of range" % field) from None
    elif type(raw) is float:
        if not math.isfinite(raw) or raw < 0.0 or raw > float(_MAX_EPOCH_S) * 1000.0:
            raise HealthValidationError("%s is out of range" % field)
        n = raw / 1000.0 if raw > 1e11 else raw
        epoch = int(round(n))
        if not (_MIN_EPOCH_S <= epoch <= _MAX_EPOCH_S):
            raise HealthValidationError("%s is out of range" % field)
        try:
            dt_local = datetime.fromtimestamp(epoch, rtime.TZ)
        except (ValueError, OverflowError, OSError):
            raise HealthValidationError("%s is out of range" % field) from None
    elif isinstance(raw, str):
        text = raw.strip()
        if not text or len(text) > 64 or ":" not in text or ("T" not in text and "t" not in text and " " not in text):
            raise HealthValidationError("%s is not a valid timestamp" % field)
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            raise HealthValidationError("%s is not a valid timestamp" % field) from None
        if parsed.tzinfo is None:
            raise HealthValidationError("%s must include a timezone offset or UTC" % field)
        if parsed.year < MIN_YEAR or parsed.year > MAX_YEAR:
            raise HealthValidationError("%s is out of range" % field)
        try:
            epoch = int(round(parsed.timestamp()))
            if not (_MIN_EPOCH_S <= epoch <= _MAX_EPOCH_S):
                raise HealthValidationError("%s is out of range" % field)
            dt_local = datetime.fromtimestamp(epoch, rtime.TZ)
        except (ValueError, OverflowError, OSError):
            raise HealthValidationError("%s is out of range" % field) from None
    else:
        raise HealthValidationError("%s is not a valid timestamp" % field)
    if dt_local.year < MIN_YEAR or dt_local.year > MAX_YEAR:
        raise HealthValidationError("%s is out of range" % field)
    return epoch, dt_local


def _parse_steps(raw):
    if raw is None:
        return None
    if type(raw) is not int or not (0 <= raw <= MAX_STEPS):
        raise HealthValidationError("steps must be a whole number from 0 to %d" % MAX_STEPS)
    return raw


def _parse_hr(raw, field: str, maximum: int):
    if raw is None:
        return None
    if type(raw) is int:
        if not (MIN_HR <= raw <= maximum):
            raise HealthValidationError("%s is out of range" % field)
        return float(raw)
    if type(raw) is float:
        if not math.isfinite(raw) or not (float(MIN_HR) <= raw <= float(maximum)):
            raise HealthValidationError("%s is out of range" % field)
        return round(raw, 1)
    raise HealthValidationError("%s must be a number" % field)


def _parse_stages(raw, sleep_minutes: int, elapsed_min: float | None):
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise HealthValidationError("sleep stages must be an object")
    if raw.keys() - _STAGE_KEYS:
        raise HealthValidationError("unsupported sleep stage")
    if not raw:
        return None
    cleaned = {}
    for key, val in raw.items():
        if type(val) is not int or not (0 <= val <= MAX_SLEEP_MIN):
            raise HealthValidationError("sleep stage minutes must be a whole number from 0 to %d" % MAX_SLEEP_MIN)
        cleaned[key] = val
    asleep_sum = sum(v for k, v in cleaned.items() if k in _ASLEEP_STAGE_KEYS)
    total_sum = sum(cleaned.values())
    if asleep_sum > sleep_minutes + 5:
        raise HealthValidationError("sleep stage minutes exceed sleep total")
    if total_sum > MAX_SLEEP_MIN:
        raise HealthValidationError("sleep stage minutes are out of range")
    if elapsed_min is not None and total_sum > elapsed_min + 5:
        raise HealthValidationError("sleep stage minutes exceed sleep window")
    return cleaned


def _parse_sleep_window(raw_start, raw_end, minutes: int, d: date, ts: float):
    start_ts, start_dt = _parse_timestamp(raw_start, "sleep.start")
    end_ts, end_dt = _parse_timestamp(raw_end, "sleep.end")
    if end_ts <= start_ts:
        raise HealthValidationError("sleep end must be after sleep start")
    if end_ts > ts + MAX_FUTURE_SKEW_S:
        raise HealthValidationError("sleep end cannot be in the future")
    elapsed_s = end_ts - start_ts
    if elapsed_s > MAX_SLEEP_MIN * 60:
        raise HealthValidationError("sleep window is out of range")
    elapsed_min = elapsed_s / 60.0
    if minutes > elapsed_min + 1.0:
        raise HealthValidationError("sleep minutes exceed elapsed sleep window")
    # A sleep belongs to the day it ends; one ending exactly at midnight belongs to the new day.
    start_day = start_dt.date()
    end_day = end_dt.date()
    if end_day != d or start_day not in (d - timedelta(days=1), d):
        raise HealthValidationError("sleep timestamps do not match day")
    return (
        start_dt.isoformat(timespec="seconds"),
        end_dt.isoformat(timespec="seconds"),
        start_ts,
        end_ts,
        elapsed_min,
    )


def _merge_sleep_sessions(parsed):
    """Two trackers (a watch and a phone) can record the same night: overlapping sessions become one, and the time
    in the overlap is counted once (minutes never exceed the merged window)."""
    parsed = sorted(parsed, key=lambda s: (s["start_ts"], s["end_ts"]))
    groups = []
    for item in parsed:
        if groups and item["start_ts"] < groups[-1][-1]["_end"]:
            groups[-1].append(dict(item, _end=max(item["end_ts"], groups[-1][-1]["_end"])))
        else:
            groups.append([dict(item, _end=item["end_ts"])])
    merged = []
    for grp in groups:
        if len(grp) == 1:
            one = dict(grp[0])
            one.pop("_end", None)
            merged.append(one)
            continue
        start = min(g["start_ts"] for g in grp)
        end = max(g["end_ts"] for g in grp)
        biggest = max(grp, key=lambda g: (g["minutes"], g["end_ts"]))
        span_min = int((end - start) // 60)
        minutes = max(biggest["minutes"], min(sum(g["minutes"] for g in grp), span_min))
        minutes = min(max(minutes, MIN_SLEEP_MIN), MAX_SLEEP_MIN)
        first = min(grp, key=lambda g: g["start_ts"])
        last = max(grp, key=lambda g: g["end_ts"])
        merged.append({"start": first["start"], "end": last["end"], "start_ts": start, "end_ts": end,
                       "minutes": minutes, "stages": biggest["stages"]})
    return merged


def _parse_sleep_sessions(raw_sessions, total_minutes: int, d: date, ts: float, drops=None):
    if not isinstance(raw_sessions, list) or not raw_sessions or len(raw_sessions) > MAX_SLEEP_SESSIONS_PER_DAY:
        raise HealthValidationError("sleep sessions must be a list of 1 to %d sessions" % MAX_SLEEP_SESSIONS_PER_DAY)
    parsed = []
    for item in raw_sessions:
        if not isinstance(item, dict):
            raise HealthValidationError("each sleep session must be an object")
        if item.keys() - _SLEEP_SESSION_KEYS:
            raise HealthValidationError("unsupported sleep session field")
        try:
            mins = item.get("minutes")
            if type(mins) is not int or not (MIN_SLEEP_MIN <= mins <= MAX_SLEEP_MIN):
                raise HealthValidationError("sleep minutes must be a whole number from %d to %d" % (MIN_SLEEP_MIN, MAX_SLEEP_MIN))
            s_iso, e_iso, s_ts, e_ts, elapsed_min = _parse_sleep_window(item.get("start"), item.get("end"), mins, d, ts)
            try:
                stages = _parse_stages(item.get("stages"), mins, elapsed_min)
            except HealthValidationError:
                stages = None   # impossible stage numbers: keep the session, drop only its stages
                if drops is not None:
                    drops.append("stages")
        except HealthValidationError:
            if drops is not None:
                drops.append("sleep session")   # this one session is impossible: drop it, keep the rest
            continue
        parsed.append({
            "start": s_iso,
            "end": e_iso,
            "start_ts": s_ts,
            "end_ts": e_ts,
            "minutes": mins,
            "stages": stages,
        })
    return _merge_sleep_sessions(parsed)


def _parse_sleep(raw, d: date, ts: float, drops=None):
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise HealthValidationError("sleep must be an object")
    if raw.keys() - _SLEEP_KEYS:
        raise HealthValidationError("unsupported sleep field")
    minutes = raw.get("minutes")
    if type(minutes) is not int or not (MIN_SLEEP_MIN <= minutes <= MAX_SLEEP_MIN):
        raise HealthValidationError("sleep minutes must be a whole number from %d to %d" % (MIN_SLEEP_MIN, MAX_SLEEP_MIN))

    has_start = raw.get("start") is not None
    has_end = raw.get("end") is not None
    if has_start != has_end:
        raise HealthValidationError("sleep start and end must both be provided")

    sessions = None
    if raw.get("sessions") is not None:
        sessions = _parse_sleep_sessions(raw["sessions"], minutes, d, ts, drops)
        if not sessions:
            return None   # every session was impossible
        # With sessions, the night is judged by the sessions (overlaps merged); the day's total follows from them.
        minutes = min(sum(x["minutes"] for x in sessions), MAX_SLEEP_MIN)

    start_iso = end_iso = None
    start_ts = end_ts = None
    elapsed_min = None
    if has_start:
        try:
            start_iso, end_iso, start_ts, end_ts, elapsed_min = _parse_sleep_window(
                raw["start"], raw["end"], minutes, d, ts
            )
        except HealthValidationError:
            if sessions is None and drops is None:
                raise
            if drops is not None:
                drops.append("sleep window")   # a window over 24 hours or out of line: drop the window, keep the rest
            start_iso = end_iso = start_ts = end_ts = elapsed_min = None

    if sessions is not None:
        longest = max(sessions, key=lambda s: (s["minutes"], s["end_ts"]))
        main_minutes = longest["minutes"] if longest["minutes"] >= MAIN_SLEEP_MIN else None
        if start_iso is None:
            start_iso, end_iso = longest["start"], longest["end"]
            start_ts, end_ts = longest["start_ts"], longest["end_ts"]
    else:
        main_minutes = minutes if minutes >= MAIN_SLEEP_MIN else None

    try:
        stages = _parse_stages(raw.get("stages"), minutes, elapsed_min)
    except HealthValidationError:
        if drops is None:
            raise
        drops.append("stages")
        stages = None
    return {
        "start": start_iso,
        "end": end_iso,
        "start_ts": start_ts,
        "end_ts": end_ts,
        "minutes": minutes,
        "main_minutes": main_minutes,
        "stages": stages,
    }


def _canonical_exercise_type(raw) -> str:
    if not isinstance(raw, str):
        raise HealthValidationError("exercise type is required")
    stripped = raw.strip()
    if not stripped or len(stripped) > MAX_EXERCISE_TYPE_LEN:
        raise HealthValidationError("invalid exercise type")
    norm = re.sub(r"[\s-]+", "_", stripped.lower())
    if norm.startswith("exercise_type_"):
        norm = norm[len("exercise_type_"):]
    norm = _EXERCISE_ALIASES.get(norm, norm)
    if norm in HEALTH_CONNECT_EXERCISES:
        return norm
    return "workout"


def _parse_exercises(raw, d: date, ts: float, drops=None) -> list[dict]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_EXERCISES_PER_DAY:
        raise HealthValidationError("exercises must be a list of at most %d sessions" % MAX_EXERCISES_PER_DAY)
    found = []
    seen = set()
    midnight = datetime.combine(d, datetime.min.time(), tzinfo=rtime.TZ).timestamp()
    for item in raw:
        if not isinstance(item, dict):
            raise HealthValidationError("each exercise session must be an object")
        if item.keys() - _EXERCISE_KEYS:
            raise HealthValidationError("unsupported exercise field")
        kind = _canonical_exercise_type(item.get("type"))
        try:
            minutes = item.get("minutes")
            if type(minutes) is not int or not (1 <= minutes <= MAX_EXERCISE_MIN):
                raise HealthValidationError("exercise minutes must be a whole number from 1 to %d" % MAX_EXERCISE_MIN)
            start_ts, start_dt = _parse_timestamp(item.get("start"), "exercise.start")
            if start_ts > ts + MAX_FUTURE_SKEW_S:
                raise HealthValidationError("exercise start cannot be in the future")
            end_ts = start_ts + minutes * 60
            if end_ts > ts + MAX_FUTURE_SKEW_S:
                raise HealthValidationError("exercise end cannot be in the future")
            try:
                end_dt = datetime.fromtimestamp(end_ts, rtime.TZ)
            except (ValueError, OverflowError, OSError):
                raise HealthValidationError("exercise end is out of range") from None
            start_day = start_dt.date()
            end_day = end_dt.date()
            valid_day = (start_day == d) or (start_day == d - timedelta(days=1) and end_day == d)
            # The app rounds minutes: a session that ends up to 30 seconds short of midnight really crossed it and
            # belongs to the day it was sent for.
            if not valid_day and start_day == d - timedelta(days=1) and end_ts >= midnight - 30:
                valid_day = True
            if not valid_day:
                raise HealthValidationError("exercise start does not match day")
        except HealthValidationError:
            if drops is None:
                raise
            drops.append("exercise")
            continue
        dedup_key = (kind, start_ts, minutes)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        found.append({"type": kind, "start": start_dt.isoformat(timespec="seconds"), "start_ts": start_ts,
                      "minutes": minutes, "_end": start_ts + minutes * 60})
    # Overlapping sessions (two trackers): the time is counted once.
    found.sort(key=lambda e: (e["start_ts"], e["type"], e["minutes"]))
    merged = []
    for e in found:
        if merged and e["start_ts"] < merged[-1]["_end"]:
            last = merged[-1]
            end = max(last["_end"], e["_end"])
            span = int(round((end - last["start_ts"]) / 60.0))
            last["minutes"] = max(last["minutes"], e["minutes"], min(last["minutes"] + e["minutes"], span))
            last["_end"] = max(end, last["start_ts"] + last["minutes"] * 60)
        else:
            merged.append(dict(e))
    out = []
    total_minutes = 0
    for e in merged:
        room = MAX_EXERCISE_MIN - total_minutes
        if room <= 0:
            if drops is not None:
                drops.append("exercise")
            continue
        mins = min(e["minutes"], room)   # the day's total never goes over the day
        total_minutes += mins
        out.append({"type": e["type"], "start": e["start"], "start_ts": e["start_ts"], "minutes": mins})
    return out


def _validate_day(raw, ts: float, drops=None) -> dict:
    if not isinstance(raw, dict):
        raise HealthValidationError("each day entry must be an object")
    if raw.keys() - _DAY_KEYS:
        raise HealthValidationError("unsupported health field")
    d = _parse_day(raw.get("day"), ts)
    steps = _parse_steps(raw.get("steps"))
    sleep = _parse_sleep(raw.get("sleep"), d, ts, drops)
    resting_hr = _parse_hr(raw.get("resting_hr"), "resting_hr", MAX_RESTING_HR)
    avg_hr = _parse_hr(raw.get("avg_hr"), "avg_hr", MAX_AVG_HR)
    exercises = _parse_exercises(raw.get("exercises"), d, ts, drops)
    return {
        "day": d.isoformat(),
        "steps": steps,
        "sleep": sleep,
        "resting_hr": resting_hr,
        "avg_hr": avg_hr,
        "exercises": exercises,
    }


class _Validated(list):
    """The days that passed, plus how many pieces (days, sleep or exercise parts) were dropped as impossible."""
    dropped = 0


def _validate_days_batch(days, ts: float) -> list[dict]:
    if not isinstance(days, list):
        raise HealthValidationError("days must be a list")
    if len(days) > MAX_DAYS_PER_CALL:
        raise HealthValidationError("send at most %d days per call" % MAX_DAYS_PER_CALL)
    # Deduplicate same day within one batch: later entry wins (same semantics as sending again).
    by_day: dict[str, dict] = {}
    dropped = 0
    for entry in days:
        drops: list = []
        try:
            clean = _validate_day(entry, ts, drops)
        except HealthValidationError:
            dropped += 1   # one odd day never throws away the whole sync
            continue
        dropped += len(drops)
        by_day[clean["day"]] = clean
    out = _Validated(by_day[k] for k in sorted(by_day))
    out.dropped = dropped
    return out


# ---------- writes (app_button only) ----------

def _dropped_sync(count: int) -> dict:
    return {"ok": True, "on": is_on(), "stored": 0, "dropped": count, "pruned": 0, "last_day": None}


def ingest_days(days, *, door, now=None) -> dict:
    """Validate and store up to 31 daily totals (app only). Same day replaces previous row."""
    _require_app_door(door)
    start_gen = _delete_gen()
    ts = _now_ts(now)
    validated = _validate_days_batch(days, ts)
    if not is_on() or _delete_gen() != start_gen:
        return _dropped_sync(len(days))
    today = _today_date(ts)
    cutoff = _retention_cutoff(today)
    kept = [d for d in validated if d["day"] >= cutoff]
    expired_in_batch = len(validated) - len(kept) + getattr(validated, "dropped", 0)

    with _LOCK:
        if not is_on() or _DELETE_GEN != start_gen:
            return _dropped_sync(len(days))
        existed_before = os.path.isfile(db_path())
        abort = False
        pruned = 0
        last_day = None
        with closing(_open_rw()) as con:
            con.execute("begin immediate")
            try:
                if not is_on() or _DELETE_GEN != start_gen:
                    con.execute("rollback")
                    abort = True
                else:
                    pruned = _prune_con(con, today)
                    for item in kept:
                        sl = item["sleep"]
                        stages_json = json.dumps(sl["stages"], sort_keys=True) if (sl and sl["stages"]) else None
                        con.execute(
                            "insert or replace into daily_health("
                            "day, steps, sleep_start, sleep_end, sleep_start_ts, sleep_end_ts, "
                            "sleep_minutes, main_sleep_minutes, sleep_stages, resting_hr, avg_hr, updated_at"
                            ") values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (
                                item["day"],
                                item["steps"],
                                sl["start"] if sl else None,
                                sl["end"] if sl else None,
                                sl["start_ts"] if sl else None,
                                sl["end_ts"] if sl else None,
                                sl["minutes"] if sl else None,
                                sl["main_minutes"] if sl else None,
                                stages_json,
                                item["resting_hr"],
                                item["avg_hr"],
                                ts,
                            ),
                        )
                        con.execute("delete from exercise_sessions where day = ?", (item["day"],))
                        for ex in item["exercises"]:
                            con.execute(
                                "insert into exercise_sessions(day, kind, start, start_ts, minutes) "
                                "values (?, ?, ?, ?, ?)",
                                (item["day"], ex["type"], ex["start"], ex["start_ts"], ex["minutes"]),
                            )
                    if kept:
                        store.set_meta(con, "last_received_at", str(int(ts)))
                    row = con.execute(
                        "select max(day) from daily_health where day >= ? and day <= ?",
                        (cutoff, today.isoformat()),
                    ).fetchone()
                    last_day = row[0] if row else None
                    # Re-check switch and delete counter inside the write transaction before committing.
                    if not is_on() or _DELETE_GEN != start_gen:
                        con.execute("rollback")
                        abort = True
                    else:
                        con.execute("commit")
            except BaseException:
                if con.in_transaction:
                    con.execute("rollback")
                raise
        if abort:
            if not existed_before:
                _remove_db_files()
            return _dropped_sync(len(days))
    return {
        "ok": True,
        "on": True,
        "stored": len(kept),
        "dropped": expired_in_batch,
        "pruned": pruned,
        "last_day": last_day,
    }


def delete_all(*, door) -> dict:
    """Remove ~/rivia/context/health.db and any SQLite sidecars (app only). Works whether switch is on or off."""
    global _DELETE_GEN
    _require_app_door(door)
    with _LOCK:
        _DELETE_GEN += 1
        removed = _remove_db_files()
        has_data = os.path.isfile(db_path())
    return {"ok": True, "deleted": removed, "has_data": has_data}


# ---------- row formatting & baselines ----------

def _format_day_row(row, exercises: list[dict]) -> dict:
    (day_str, steps, sleep_start, sleep_end, _s_ts, _e_ts,
     sleep_minutes, sleep_stages, resting_hr, avg_hr) = row
    sleep = None
    if sleep_minutes is not None:
        sleep = {"minutes": sleep_minutes}
        if sleep_start is not None and sleep_end is not None:
            sleep["start"] = sleep_start
            sleep["end"] = sleep_end
        if sleep_stages:
            try:
                parsed_stages = json.loads(sleep_stages)
                if isinstance(parsed_stages, dict) and parsed_stages:
                    sleep["stages"] = parsed_stages
            except ValueError:
                pass
    return {
        "day": day_str,
        "steps": steps,
        "sleep": sleep,
        "resting_hr": resting_hr,
        "avg_hr": avg_hr,
        "exercises": exercises,
    }


def _load_exercises_by_day(con: sqlite3.Connection, days_list: list[str]) -> dict[str, list[dict]]:
    if not days_list:
        return {}
    placeholders = ",".join("?" * len(days_list))
    rows = con.execute(
        "select day, kind, start, minutes from exercise_sessions "
        "where day in (%s) order by start_ts asc, id asc" % placeholders,
        days_list,
    ).fetchall()
    grouped: dict[str, list[dict]] = {d: [] for d in days_list}
    for day_str, kind, start, minutes in rows:
        grouped.setdefault(day_str, []).append({"type": kind, "start": start, "minutes": minutes})
    return grouped


def _query_days(con: sqlite3.Connection, start_day: str, end_day: str, limit: int | None = None) -> list[dict]:
    sql = (
        "select day, steps, sleep_start, sleep_end, sleep_start_ts, sleep_end_ts, "
        "sleep_minutes, sleep_stages, resting_hr, avg_hr "
        "from daily_health where day >= ? and day <= ? order by day desc"
    )
    params: list = [start_day, end_day]
    if limit is not None:
        sql += " limit ?"
        params.append(int(limit))
    rows = con.execute(sql, params).fetchall()
    day_keys = [r[0] for r in rows]
    ex_map = _load_exercises_by_day(con, day_keys)
    return [_format_day_row(r, ex_map.get(r[0], [])) for r in rows]


def _has_main_sleep_column(con: sqlite3.Connection) -> bool:
    return any(row[1] == "main_sleep_minutes" for row in con.execute("pragma table_info(daily_health)"))


def _usual_medians(con: sqlite3.Connection, today: date) -> dict:
    """14-day medians over prior calendar days [today - 14 .. today - 1], requiring >= 7 non-null days per metric."""
    win_start = (today - timedelta(days=MEDIAN_WINDOW_DAYS)).isoformat()
    win_end = (today - timedelta(days=1)).isoformat()
    cutoff = _retention_cutoff(today)
    start = max(win_start, cutoff)
    sleep_col = "main_sleep_minutes" if _has_main_sleep_column(con) else "sleep_minutes"
    rows = con.execute(
        "select steps, %s, resting_hr, avg_hr from daily_health where day >= ? and day <= ?" % sleep_col,
        (start, win_end),
    ).fetchall()
    steps_vals = [r[0] for r in rows if r[0] is not None]
    sleep_vals = [r[1] for r in rows if r[1] is not None and r[1] >= MAIN_SLEEP_MIN]
    rhr_vals = [r[2] for r in rows if r[2] is not None]
    ahr_vals = [r[3] for r in rows if r[3] is not None]

    def _med(vals, *, as_int=False):
        if len(vals) < MIN_BASELINE_DAYS:
            return None
        m = statistics.median(vals)
        return int(round(m)) if as_int else round(float(m), 1)

    return {
        "steps": _med(steps_vals, as_int=True),
        "sleep_minutes": _med(sleep_vals, as_int=False),
        "resting_hr": _med(rhr_vals, as_int=False),
        "avg_hr": _med(ahr_vals, as_int=False),
        "days_with_sleep": len(sleep_vals),
        "days_with_steps": len(steps_vals),
        "window_days": MEDIAN_WINDOW_DAYS,
        "min_days": MIN_BASELINE_DAYS,
    }


# ---------- the one turn context line ----------

def _fmt_dur(minutes: float) -> str:
    total = max(0, int(round(minutes)))
    h, m = divmod(total, 60)
    if h and m:
        return "%d h %d m" % (h, m)
    if h:
        return "%d h" % h
    return "%d m" % m


def _exercise_label(kind: str) -> str:
    if kind in _EXERCISE_DISPLAY:
        return _EXERCISE_DISPLAY[kind]
    if kind in HEALTH_CONNECT_EXERCISES:
        return kind.replace("_", " ")
    return "workout"


def _sleep_clause(con: sqlite3.Connection, today: date, usual: dict) -> str | None:
    med = usual.get("sleep_minutes")
    if med is None:
        return None
    sleep_col = "main_sleep_minutes" if _has_main_sleep_column(con) else "sleep_minutes"
    row = con.execute(
        "select %s from daily_health where day = ?" % sleep_col,
        (today.isoformat(),),
    ).fetchone()
    if not row or row[0] is None:
        return None
    slept = int(row[0])
    if slept < MAIN_SLEEP_MIN:
        return None
    if abs(slept - med) < SLEEP_DIFF_MIN:
        return None
    return "slept %s, usually %s" % (_fmt_dur(slept), _fmt_dur(med))


def _steps_clause(con: sqlite3.Connection, now_dt: datetime, today: date, usual: dict) -> str | None:
    if now_dt.hour < STEPS_AFTER_HOUR:
        return None
    med = usual.get("steps")
    if med is None:
        return None
    row = con.execute(
        "select steps from daily_health where day = ?",
        (today.isoformat(),),
    ).fetchone()
    if not row or row[0] is None:
        return None
    steps = int(row[0])
    if abs(steps - med) < STEPS_MIN_DIFF:
        return None
    if med > 0 and (med * STEPS_RATIO_LOW < steps < med * STEPS_RATIO_HIGH):
        return None
    return "%s steps today, usually %s" % (f"{steps:,}", f"{int(round(med)):,}")


def _workout_clause(con: sqlite3.Connection, ts: float, today: date) -> str | None:
    yesterday = (today - timedelta(days=1)).isoformat()
    cutoff = _retention_cutoff(today)
    rows = con.execute(
        "select kind, start_ts, minutes from exercise_sessions "
        "where day in (?, ?) and day >= ? order by start_ts desc, id desc",
        (yesterday, today.isoformat(), cutoff),
    ).fetchall()
    best = None
    for kind, start_ts, minutes in rows:
        end_ts = start_ts + minutes * 60
        # A workout must be finished (end_ts <= ts) and within the last 3 hours.
        age_s = ts - end_ts
        if age_s < 0 or age_s > WORKOUT_RECENT_S:
            continue
        if best is None or (end_ts, start_ts) > (best[0], best[1]):
            best = (end_ts, start_ts, kind, minutes, age_s)
    if best is None:
        return None
    _end_ts, _start_ts, kind, minutes, age_s = best
    label = _exercise_label(kind)
    dur = _fmt_dur(minutes)
    name = "workout" if label == "workout" else "%s workout" % label
    if age_s < 15 * 60:
        return "%s %s just finished" % (dur, name)
    return "%s %s %s ago" % (dur, name, _fmt_dur(age_s / 60.0))


def _record_told(today_str: str, summary: str, line: str, ts: float, start_gen: int) -> bool:
    try:
        with _LOCK:
            if not is_on() or _DELETE_GEN != start_gen or not os.path.isfile(db_path()):
                return False
            with closing(_open_rw()) as con:
                con.execute("begin immediate")
                try:
                    if not is_on() or _DELETE_GEN != start_gen:
                        con.execute("rollback")
                        return False
                    con.execute(
                        "insert or replace into health_told(day, summary, line, at) values (?, ?, ?, ?)",
                        (today_str, summary, line, ts),
                    )
                    if not is_on() or _DELETE_GEN != start_gen:
                        con.execute("rollback")
                        return False
                    con.execute("commit")
                    return True
                except BaseException:
                    if con.in_transaction:
                        con.execute("rollback")
                    raise
    except Exception:  # noqa: BLE001
        return False


def context_line(now=None, *, private, record=True) -> str:
    """At most ONE plain line for Rivia's turn context when notable, else "".

    Caller must pass private explicitly; None or any non-False value fails closed to private.
    Checks the switch and delete counter again just before recording and returning.
    Never raises, never logs health numbers.
    """
    if type(private) is not bool or private:
        return ""
    start_gen = _delete_gen()
    if not is_on():
        return ""
    try:
        ts = _now_ts(now)
        now_dt = datetime.fromtimestamp(ts, rtime.TZ)
        today = now_dt.date()
        con = _open_ro()
        if con is None:
            return ""
        try:
            usual = _usual_medians(con, today)
            clauses = []
            sleep_part = _sleep_clause(con, today, usual)
            if sleep_part:
                clauses.append(sleep_part)
            steps_part = _steps_clause(con, now_dt, today, usual)
            if steps_part:
                clauses.append(steps_part)
            workout_part = _workout_clause(con, ts, today)
            if workout_part:
                clauses.append(workout_part)
        finally:
            con.close()
        if not clauses:
            return ""
        summary = "Health: %s." % "; ".join(clauses)
        line = " ".join(("%s %s" % (summary, LINE_INSTRUCTIONS)).split())
        if any(bad in line.lower() for bad in _FORBIDDEN_WORDS):
            return ""
        if not is_on() or _delete_gen() != start_gen:
            return ""
        if record:
            if not _record_told(today.isoformat(), summary, line, ts, start_gen):
                return ""
        if not is_on() or _delete_gen() != start_gen:
            return ""
        return line
    except Exception:  # noqa: BLE001
        return ""


# ---------- read-only tool for Rivia's door ----------

def _empty_usual() -> dict:
    return {
        "steps": None,
        "sleep_minutes": None,
        "resting_hr": None,
        "avg_hr": None,
        "window_days": MEDIAN_WINDOW_DAYS,
        "min_days": MIN_BASELINE_DAYS,
    }


def _empty_tool_reply(days: int) -> dict:
    return {
        "ok": True,
        "requested_days": days,
        "days": [],
        "usual": _empty_usual(),
        "guidance": LINE_INSTRUCTIONS,
    }


def my_health(days: int = 7) -> dict:
    """Read-only tool for Rivia when Jordan asks about his health data (up to 30 days)."""
    start_gen = _delete_gen()
    if not is_on():
        return {"ok": False, "code": "switched_off", "say": "Health data is switched off right now."}
    if type(days) is not int or not (1 <= days <= MAX_TOOL_DAYS):
        return {
            "ok": False,
            "code": "bad_request",
            "error": "days must be a whole number from 1 to %d" % MAX_TOOL_DAYS,
        }
    ts = _now_ts(None)
    today = _today_date(ts)
    start_day = max((today - timedelta(days=days - 1)).isoformat(), _retention_cutoff(today))
    end_day = today.isoformat()
    con = _open_ro()
    if con is None:
        if not is_on():
            return {"ok": False, "code": "switched_off", "say": "Health data is switched off right now."}
        return _empty_tool_reply(days)
    try:
        items = _query_days(con, start_day, end_day)
        usual_full = _usual_medians(con, today)
    finally:
        con.close()
    if not is_on():
        return {"ok": False, "code": "switched_off", "say": "Health data is switched off right now."}
    if _delete_gen() != start_gen:
        return _empty_tool_reply(days)
    return {
        "ok": True,
        "requested_days": days,
        "days": items,
        "usual": {
            "steps": usual_full["steps"],
            "sleep_minutes": usual_full["sleep_minutes"],
            "resting_hr": usual_full["resting_hr"],
            "avg_hr": usual_full["avg_hr"],
            "window_days": usual_full["window_days"],
            "min_days": usual_full["min_days"],
        },
        "guidance": LINE_INSTRUCTIONS,
    }


# ---------- phone screen (GET /phone/v1/screens/health) ----------

def _empty_screen(on: bool, has_data: bool) -> dict:
    return {
        "ok": True,
        "switch": SWITCH_ID,
        "on": on,
        "has_data": has_data,
        "keep_days": KEEP_DAYS,
        "last_day": None,
        "last_received_at": None,
        "days": [],
        "usual": _empty_usual(),
        "told_today": None,
        "told_today_line": None,
        "told_today_at": None,
    }


def screen(*, door, now=None) -> dict:
    """Health screen payload (app only): switch state, last day received, last 14 days, what she was told today."""
    _require_app_door(door)
    start_gen = _delete_gen()
    ts = _now_ts(now)
    today = _today_date(ts)
    today_str = today.isoformat()
    on = is_on()
    has_data = os.path.isfile(db_path())
    if not on or not has_data:
        return _empty_screen(on, has_data)
    con = _open_ro()
    if con is None:
        return _empty_screen(is_on(), os.path.isfile(db_path()))
    try:
        cutoff = _retention_cutoff(today)
        last_row = con.execute(
            "select max(day) from daily_health where day >= ? and day <= ?",
            (cutoff, today_str),
        ).fetchone()
        last_day = last_row[0] if last_row else None
        raw_rx = store.get_meta(con, "last_received_at")
        last_received_at = int(float(raw_rx)) if raw_rx else None
        win_start = max((today - timedelta(days=SCREEN_DAYS)).isoformat(), cutoff)
        days_14 = _query_days(con, win_start, today_str, limit=SCREEN_DAYS)
        usual_full = _usual_medians(con, today)
        told_row = con.execute(
            "select summary, line, at from health_told where day = ?",
            (today_str,),
        ).fetchone()
    finally:
        con.close()
    # Re-check switch and delete counter just before returning.
    if not is_on() or _delete_gen() != start_gen:
        return _empty_screen(is_on(), os.path.isfile(db_path()))
    return {
        "ok": True,
        "switch": SWITCH_ID,
        "on": True,
        "has_data": True,
        "keep_days": KEEP_DAYS,
        "last_day": last_day,
        "last_received_at": last_received_at,
        "days": days_14,
        "usual": {
            "steps": usual_full["steps"],
            "sleep_minutes": usual_full["sleep_minutes"],
            "resting_hr": usual_full["resting_hr"],
            "avg_hr": usual_full["avg_hr"],
            "window_days": usual_full["window_days"],
            "min_days": usual_full["min_days"],
        },
        "told_today": told_row[0] if told_row else None,
        "told_today_line": told_row[1] if told_row else None,
        "told_today_at": int(told_row[2]) if told_row else None,
    }
