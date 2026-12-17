"""Tablet heat detector: read temperature via body_signals (pure file reads), expose is_hot(), and warn at >= 45 C.

- Detect and tell Jordan only (Decision 31): never skips, pauses, delays, or throttles any work.
- Reads battery temperature and/or /sys/class/thermal zones the same way body_collect / body_signals does.
- No subprocesses: plain sysfs file reads only.
- When temperature >= HOT_TEMP_C (45 C), enqueues one talk topic (source "reminder") at most once every 3 hours.
- Designed to run cheaply from the routine runner's minute tick (at most once per minute).
"""
import math
import threading

import rivia_body_signals as body

HOT_TEMP_C = 45.0
WARN_COOLDOWN_S = 10800
MIN_CHECK_INTERVAL_S = 60
META_WARNED_KEY = "heat.warned_at"

_TICK_LOCK = threading.Lock()
_LAST_TICK_BY_DB: dict[str, float] = {}


def read_temperature(*, power=None, thermal=None, reader=None) -> dict:
    """Read tablet temperature via body_signals.temperature() (pure file reads, never raises).
    Uses battery temperature when readable (the primary Termux sensor), falling back to the hottest
    readable /sys/class/thermal zone when battery temp is absent."""
    try:
        if reader is not None:
            raw = reader()
        else:
            raw = body.temperature(
                power=body.POWER if power is None else power,
                thermal=body.THERMAL if thermal is None else thermal,
            )
    except Exception:  # noqa: BLE001
        raw = None

    batt = None
    hottest = None
    if isinstance(raw, dict):
        b = raw.get("temperature")
        h = raw.get("hottest_zone_c")
        if not isinstance(b, bool) and isinstance(b, (int, float)) and math.isfinite(b):
            batt = round(float(b), 1)
        if not isinstance(h, bool) and isinstance(h, (int, float)) and math.isfinite(h):
            hottest = round(float(h), 1)
    elif not isinstance(raw, bool) and isinstance(raw, (int, float)) and math.isfinite(raw):
        batt = round(float(raw), 1)

    temp_c = batt if batt is not None else hottest
    return {
        "temperature_c": temp_c,
        "battery_c": batt,
        "hottest_zone_c": hottest,
    }


def is_hot(now=None, *, power=None, thermal=None, reader=None) -> bool:
    """True when the tablet temperature is >= HOT_TEMP_C (45 C). Read-only, informational only, never raises."""
    del now  # accepted for a uniform (now) call signature
    reading = read_temperature(power=power, thermal=thermal, reader=reader)
    temp_c = reading["temperature_c"]
    return bool(temp_c is not None and temp_c >= HOT_TEMP_C)


def _maybe_enqueue_hot_warning(temp_c: float, now_ts: float) -> bool:
    """Enqueue ONE hot-tablet reminder talk topic at most once every 3 hours. Returns True if enqueued."""
    import rivia_routines as routines
    import rivia_speak as speak

    temp_int = int(round(temp_c))
    topic = "The tablet is hot (%d \u00b0C). Just letting you know." % temp_int

    con = routines._open_rw()
    try:
        con.execute(speak.SCHEMA)
        con.execute("begin immediate")
        try:
            row = con.execute("select value from meta where key = ?", (META_WARNED_KEY,)).fetchone()
            if row is not None:
                try:
                    last_at = float(row[0])
                except (TypeError, ValueError):
                    last_at = None
                if last_at is not None and (now_ts - last_at) < WARN_COOLDOWN_S:
                    con.execute("commit")
                    return False
            speak.enqueue(
                topic,
                "tablet heat",
                "reminder",
                "heat:%d" % int(now_ts),
                now=now_ts,
                con=con,
            )
            con.execute(
                "insert into meta(key, value) values (?, ?) "
                "on conflict(key) do update set value = excluded.value",
                (META_WARNED_KEY, str(now_ts)),
            )
            con.execute("commit")
            return True
        except Exception:
            con.execute("rollback")
            raise
    finally:
        con.close()


def check(now=None, *, power=None, thermal=None, reader=None) -> dict:
    """Read temperature; if >= HOT_TEMP_C, enqueue a reminder (at most once every 3 hours).
    Never creates routines.db when below threshold or unreadable; never skips or delays work."""
    import rivia_routines as routines

    now_ts = routines._now(now)
    reading = read_temperature(power=power, thermal=thermal, reader=reader)
    temp_c = reading["temperature_c"]
    hot = bool(temp_c is not None and temp_c >= HOT_TEMP_C)
    warned = False
    if hot and temp_c is not None:
        warned = _maybe_enqueue_hot_warning(temp_c, now_ts)
    return {
        "temperature_c": temp_c,
        "battery_c": reading["battery_c"],
        "hottest_zone_c": reading["hottest_zone_c"],
        "threshold_c": HOT_TEMP_C,
        "hot": hot,
        "warned": warned,
    }


def tick_check(now=None, *, power=None, thermal=None, reader=None) -> dict | None:
    """Rate-limited check for the routine runner's minute tick (runs at most once per 60 s)."""
    import rivia_routines as routines

    if routines.in_practice_mode():
        return None
    now_ts = routines._now(now)
    key = routines.db_path()
    with _TICK_LOCK:
        prev = _LAST_TICK_BY_DB.get(key)
        if prev is not None and 0 <= (now_ts - prev) < MIN_CHECK_INTERVAL_S:
            return None
        _LAST_TICK_BY_DB[key] = now_ts
    return check(now=now_ts, power=power, thermal=thermal, reader=reader)


def reset_state() -> None:
    """Clear in-memory tick throttle cache (tests)."""
    with _TICK_LOCK:
        _LAST_TICK_BY_DB.clear()


def status(*, power=None, thermal=None, reader=None) -> dict:
    """Read-only heat summary (numbers and bool only) for the Hub status 'agents' section."""
    reading = read_temperature(power=power, thermal=thermal, reader=reader)
    temp_c = reading["temperature_c"]
    return {
        "temperature_c": temp_c,
        "hot": bool(temp_c is not None and temp_c >= HOT_TEMP_C),
        "threshold_c": HOT_TEMP_C,
    }
