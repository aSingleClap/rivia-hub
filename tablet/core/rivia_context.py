"""Private, short-lived context from tablet time and phone presence."""
from contextlib import closing
from datetime import datetime, time
from os.path import isfile
from threading import Lock

import rivia_routines as routines
import rivia_speak as speak
import rivia_store as store
import rivia_time as rtime
import rivia_toggles as toggles

_DB = "context/context"
_SCHEMA = """
create table if not exists events(at real not null, signal text not null, value integer not null);
create index if not exists events_signal_at on events(signal, at);
create index if not exists events_at on events(at);
"""
_SETTINGS = {"keep_days": (30, 90), "trigger_level": (1, 3)}
_DOOR = "app_button"
_LOCK = Lock()
_PRESENCE_WRITE_LOCK = Lock()
_accepted = None
_LABELS = {
    "dnd": "his phone is on Do Not Disturb",
    "headphones": "he has headphones on",
    "in_call": "he is on a call",
    "ringer_silent": "his ringer is silent",
    "quiet_place": "he is somewhere quiet",
    "app_open": "the app is open",
    "live_open": "the live screen is open",
    "live": "a live session is active",
    "audio_on": "audio is on",
}
# The flags worth saying in her situation line (Claude Code, Dec 19); the rest are history only.
_LINE_SIGNALS = ("dnd", "headphones", "in_call", "ringer_silent", "quiet_place")
_PARTS = (
    (0, "late night"), (5, "early morning"), (8, "morning"),
    (12, "afternoon"), (17, "evening"), (21, "night"),
)


def _runs(switch):
    try:
        return toggles.runs(switch)
    except toggles.ToggleError:
        return False


def _settings(db):
    return {key: int(store.get_meta(db, key, default))
            for key, (default, _) in _SETTINGS.items()}


def _prune(db, now, keep_days):
    db.execute("delete from events where at < ?", (now - keep_days * 86400,))


def trigger_level() -> int:
    """The trigger ladder level for the tablet's own use (rivia_triggers); 1 on any problem. Read only."""
    try:
        with closing(store.connect(_DB, _SCHEMA)) as db:
            value = _settings(db)["trigger_level"]
        return value if value in (1, 2, 3) else 1
    except Exception:  # noqa: BLE001
        return 1


def get_settings(*, door):
    if door != _DOOR:
        raise PermissionError("only Jordan's app can read context settings")
    with closing(store.connect(_DB, _SCHEMA)) as db:
        return _settings(db)


def update_settings(changes, *, door):
    if door != _DOOR:
        raise PermissionError("only Jordan's app can change context settings")
    if not isinstance(changes, dict) or changes.keys() - _SETTINGS.keys():
        raise ValueError("send keep_days and trigger_level only")
    for key, value in changes.items():
        _, maximum = _SETTINGS[key]
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError(f"{key} must be an integer from 1 to {maximum}")
    with closing(store.connect(_DB, _SCHEMA)) as db, db:
        db.execute("begin immediate")
        for key, value in changes.items():
            store.set_meta(db, key, value)
        settings = _settings(db)
        if "keep_days" in changes:
            _prune(db, routines._now(), settings["keep_days"])
        return settings


def record_presence(rec: dict, now):
    """Record changed booleans and hand committed events to the trigger evaluator."""
    global _accepted
    try:
        ts = routines._now(now)
        # Serialize presence writers through commit and publication. Readers use only _LOCK.
        with _PRESENCE_WRITE_LOCK:
            if not (_runs("ctx") and _runs("ctx.presence")):
                with _LOCK:
                    _accepted = None
                if isfile(store.db_path(_DB)):
                    with closing(store.connect(_DB, _SCHEMA)) as db, db:
                        db.execute("begin immediate")
                        _prune(db, ts, _settings(db)["keep_days"])
                return
            flags = {key: rec[key] for key in _LABELS if type(rec.get(key)) is bool}
            with _LOCK:
                previous = _accepted
                if not flags or (previous is not None and ts < previous[0]):
                    return
            continuous = previous is not None and ts - previous[0] <= routines.PRESENCE_TTL_S
            events = []
            since = {}
            # First sightings carry a timestamp for display but do not start a change trigger.
            seeded = set()
            with closing(store.connect(_DB, _SCHEMA)) as db, db:
                db.execute("begin immediate")
                _prune(db, ts, _settings(db)["keep_days"])
                for signal, value in flags.items():
                    last = db.execute(
                        "select at, value from events where signal=? order by at desc, rowid desc limit 1",
                        (signal,),
                    ).fetchone()
                    if last is not None and ts < last[0]:
                        continue
                    if last is not None and value == last[1]:
                        if continuous and previous[1].get(signal) is value:
                            since[signal] = previous[2][signal]
                            if signal in previous[3]:
                                seeded.add(signal)
                        else:
                            since[signal] = ts
                        continue
                    db.execute("insert into events(at, signal, value) values (?, ?, ?)",
                               (ts, signal, value))
                    since[signal] = ts
                    if last is not None:
                        events.append({"at": ts, "signal": signal, "value": value})
                    else:
                        seeded.add(signal)
            accepted = ts, {key: flags[key] for key in since}, since, seeded
            with _LOCK:
                if _accepted is not None and ts < _accepted[0]:
                    return
                _accepted = accepted
        if events:
            snapshot = _snapshot(ts, accepted)
            for event in events:
                try:
                    import rivia_triggers

                    rivia_triggers.on_event(event, ts)
                except (ImportError, Exception):
                    pass
    except Exception:
        # Context must never interfere with the presence endpoint.
        pass


def current(now=None) -> dict:
    """Return local time, quiet hours and switch-filtered, unexpired presence."""
    with _LOCK:
        accepted = _accepted
    return _snapshot(routines._now(now), accepted)


def _snapshot(ts, accepted):
    local = datetime.fromtimestamp(ts, rtime.TZ)
    settings = speak.get_settings()
    start = time.fromisoformat(settings["quiet_start"])
    end = time.fromisoformat(settings["quiet_end"])
    clock = local.time()
    quiet = start <= clock < end if start <= end else clock >= start or clock < end
    part = next(label for hour, label in reversed(_PARTS) if local.hour >= hour)
    presence, since, seeded = None, {}, []
    if (_runs("ctx") and _runs("ctx.presence") and accepted is not None
            and accepted[0] <= ts < accepted[0] + routines.PRESENCE_TTL_S):
        presence, since = accepted[1].copy(), accepted[2].copy()
        seeded = sorted(accepted[3])
    return {
        "at": ts,
        "part_of_day": part,
        "weekday": local.strftime("%A"),
        "weekend": local.weekday() >= 5,
        "quiet_now": quiet,
        "quiet_start": settings["quiet_start"],
        "presence": presence,
        "since": since,
        "seeded": seeded,
    }


def _clock_label(clock):
    return clock.strftime("%I:%M %p").lstrip("0")


def situation_line(now=None) -> str:
    """Describe only the current picture, using fixed labels for phone flags."""
    try:
        if not _runs("ctx"):
            return ""
        snapshot = current(now)
        local = datetime.fromtimestamp(snapshot["at"], rtime.TZ)
        line = f"Right now: {snapshot['weekday']} {snapshot['part_of_day']}, {_clock_label(local)}"
        quiet = ("quiet hours are active" if snapshot["quiet_now"] else
                 "quiet hours start at " + _clock_label(time.fromisoformat(snapshot["quiet_start"])))
        presence = snapshot["presence"] or {}
        for signal, label in _LABELS.items():
            if signal not in _LINE_SIGNALS:   # app/live/audio state is recorded, but adds nothing for her
                continue
            if not presence.get(signal):
                continue
            changed = datetime.fromtimestamp(snapshot["since"][signal], rtime.TZ)
            clause = f", {label} (since {_clock_label(changed)})"
            if len(line + clause + f", and {quiet}.") <= 240:
                line += clause
        return f"{line}, and {quiet}."
    except Exception:
        return ""
