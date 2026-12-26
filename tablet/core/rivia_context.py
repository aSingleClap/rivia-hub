"""Private, short-lived context from tablet time and phone readings."""
import sqlite3
from contextlib import closing
from datetime import datetime, time
from math import asin, cos, radians, sin, sqrt
from os.path import isfile
from sys import float_info
from threading import Lock

import rivia_routines as routines
import rivia_speak as speak
import rivia_store as store
import rivia_time as rtime
import rivia_toggles as toggles

_DB = "context/context"
_SCHEMA = """
create table if not exists events(at real not null, signal text not null, value text);
create index if not exists events_signal_at on events(signal, at);
create index if not exists events_at on events(at);
create table if not exists location(
    at real not null, lat real not null, lon real not null, accuracy_m real not null, speed_mps real
);
create index if not exists location_at on location(at);
create table if not exists wifi_names(ssid text primary key, name text not null);
create table if not exists places(
    id integer primary key autoincrement, name text not null, lat real not null, lon real not null,
    radius_m real not null, created_at real not null
);
create table if not exists sense_latest(
    kind text primary key, at real not null, ssid text, place_id integer, transition text
);
"""
_SWITCHES = {"location": "ctx.location", "wifi": "ctx.wifi", "activity": "ctx.motion",
             "geofence": "ctx.location"}
_ACTIVITIES = ("still", "walking", "running", "cycling", "in_vehicle", "unknown")
_SETTINGS = {"keep_days": (30, 90), "trigger_level": (1, 3)}
WALK_MAX_M = 1500            # farther from home than this he drives, whatever he is doing right now
WALK_M_PER_MIN = 5000 / 60
DRIVE_M_PER_MIN = 45000 / 60
ROAD_DETOUR = 1.3            # the road against the straight line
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


def _open():
    db = store.connect(_DB, _SCHEMA)
    try:
        def needs_migration():
            return any(col[1] == "value" and col[2].upper() != "TEXT"
                       for col in db.execute("pragma table_info(events)"))

        if needs_migration():
            with db:
                db.execute("begin immediate")
                if needs_migration():
                    db.execute("alter table events rename to events_phase_a")
                    db.execute("create table events(at real not null, signal text not null, value text)")
                    db.execute("insert into events(rowid, at, signal, value) "
                               "select rowid, at, signal, cast(value as text) from events_phase_a")
                    db.execute("drop table events_phase_a")
                    db.execute("create index events_signal_at on events(signal, at)")
                    db.execute("create index events_at on events(at)")
        return db
    except BaseException:
        db.close()
        raise


def _prune(db, now, keep_days):
    cutoff = now - keep_days * 86400
    db.execute("delete from events where at < ?", (cutoff,))
    db.execute("delete from location where at < ?", (cutoff,))
    db.execute("delete from sense_latest where at < ?", (cutoff,))


def trigger_level() -> int:
    """The trigger ladder level for the tablet's own use (rivia_triggers); 1 on any problem. Read only."""
    try:
        with closing(_open()) as db:
            value = _settings(db)["trigger_level"]
        return value if value in (1, 2, 3) else 1
    except Exception:  # noqa: BLE001
        return 1


def get_settings(*, door):
    if door != _DOOR:
        raise PermissionError("only Jordan's app can read context settings")
    with closing(_open()) as db:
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
    with closing(_open()) as db, db:
        db.execute("begin immediate")
        for key, value in changes.items():
            store.set_meta(db, key, value)
        settings = _settings(db)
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
                    with closing(_open()) as db, db:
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
            app_open_seen = False
            with closing(_open()) as db, db:
                db.execute("begin immediate")
                _prune(db, ts, _settings(db)["keep_days"])
                for signal, value in flags.items():
                    last = _last_event(db, signal)
                    if last is not None and ts < last[0]:
                        continue
                    if signal == "app_open" and value is True:
                        app_open_seen = True
                    if last is not None and str(int(value)) == last[1]:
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
        _publish(events, ts, app_open=app_open_seen)
    except Exception:
        # Context must never interfere with the presence endpoint.
        pass


def _publish(events, now, *, app_open=False):
    followup_event = None
    for event in events:
        try:
            import rivia_triggers

            rivia_triggers.on_event(event, now)
        except Exception:
            pass
        if (followup_event is None and isinstance(event, dict)
                and event.get("signal") == "app_open" and event.get("value") is True):
            followup_event = event
    if followup_event is None and app_open:
        followup_event = {"at": now, "signal": "app_open", "value": True}
    if followup_event is not None:
        try:
            import rivia_followups

            rivia_followups.on_event(followup_event, now)
        except Exception:
            pass


def _number(value, field, minimum, maximum):
    if type(value) not in (int, float) or not minimum <= value <= maximum:
        raise ValueError(f"invalid {field}")
    return value


def _coordinates(body):
    return (_number(body.get("lat"), "lat", -90, 90),
            _number(body.get("lon"), "lon", -180, 180))


def _place_id(value):
    if type(value) is not int or not 0 < value <= 2**63 - 1:
        raise ValueError("invalid place id")
    return value


def _ssid(value):
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError("invalid ssid")
    _utf8(value)
    return value


def _utf8(value):
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise ValueError("invalid Unicode") from None


def _name(value):
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise ValueError("invalid name")
    _utf8(value)
    return value.strip()


def _reading(body, now):
    kind = body.get("kind") if isinstance(body, dict) else None
    if not isinstance(kind, str) or kind not in _SWITCHES:
        raise ValueError("invalid reading kind")
    at = _number(body.get("at"), "at", now - 86400, now + 300)
    if kind == "location":
        lat, lon = _coordinates(body)
        accuracy = _number(body.get("accuracy_m"), "accuracy_m", 0, 5000)
        if "speed_mps" not in body:
            raise ValueError("missing speed_mps")
        speed = body["speed_mps"]
        if speed is not None:
            speed = float(_number(speed, "speed_mps", -float_info.max, float_info.max))
        return kind, at, (lat, lon, accuracy, speed)
    if kind == "wifi":
        if "ssid" not in body:
            raise ValueError("missing ssid")
        return kind, at, None if body["ssid"] is None else _ssid(body["ssid"])
    transition = body.get("transition")
    if kind == "activity":
        activity = body.get("type")
        if activity not in _ACTIVITIES or transition not in ("enter", "exit"):
            raise ValueError("invalid activity")
        return kind, at, (activity, transition)
    if transition not in ("enter", "exit", "dwell"):
        raise ValueError("invalid geofence transition")
    return kind, at, (_place_id(body.get("place_id")), transition)


def _last_event(db, signal):
    return db.execute(
        "select at, value from events where signal=? order by at desc, rowid desc limit 1",
        (signal,),
    ).fetchone()


def _change(db, at, signal, value, events):
    last = _last_event(db, signal)
    old = last[1] if last else None
    if value == old or (last and at < last[0]):
        return
    db.execute("insert into events(at, signal, value) values (?, ?, ?)", (at, signal, value))
    # Every event carries its time and the value before it (contract change, Dec 19): triggers tell stays apart by
    # "at" and fire departures only from "previous", never from a guess.
    if signal == "place":
        prev = int(old) if old is not None else None
        if old is not None:
            events.append({"signal": signal, "value": None if value is None else int(value), "transition": "leave",
                           "previous": prev, "at": at})
        if value is not None:
            events.append({"signal": signal, "value": int(value), "transition": "arrive", "previous": prev, "at": at})
    else:
        events.append({"signal": signal, "value": value, "previous": old, "at": at})


def _wifi_name(db, ssid):
    if ssid is None:
        return None
    row = db.execute("select name from wifi_names where ssid=?", (ssid,)).fetchone()
    return row[0] if row else ""


def _meters(lat, lon, other_lat, other_lon):
    a = (sin(radians(other_lat - lat) / 2)**2
         + cos(radians(lat)) * cos(radians(other_lat)) * sin(radians(other_lon - lon) / 2)**2)
    return 2 * 6371000 * asin(sqrt(min(1, a)))


def _location_place(db, at, reading):
    lat, lon, accuracy, _ = reading
    fence = db.execute(
        "select place_id, transition from sense_latest join places on places.id=sense_latest.place_id "
        "where kind='geofence' and at>? and at<=?", (at - 3600, at),
    ).fetchone()
    excluded = None
    if fence:
        excluded, transition = fence
        if transition != "exit":
            # A fence enter wins, unless this location is clearly outside that place (a lost exit): then the
            # location decides (review of PR #148, Dec 19).
            row = db.execute("select lat, lon, radius_m from places where id=?", (excluded,)).fetchone()
            if row is None or _meters(lat, lon, row[0], row[1]) <= row[2] + 50 + min(accuracy, 100):
                return str(excluded)
    last = _last_event(db, "place")
    current_id = last[1] if last else None
    nearby = []
    for place_id, place_lat, place_lon, radius in db.execute("select id, lat, lon, radius_m from places"):
        if place_id == excluded:
            continue
        distance = _meters(lat, lon, place_lat, place_lon)
        if str(place_id) == current_id:
            if distance <= radius + 50:
                return current_id
        elif distance <= radius + min(accuracy, 100):
            nearby.append((distance, place_id))
    return str(min(nearby)[1]) if nearby else None


def _latest(db):
    return dict(db.execute("select kind, at from sense_latest"))


def _apply_reading(db, kind, at, reading, latest, events):
    if kind == "location":
        db.execute("insert into location values (?, ?, ?, ?, ?)", (at, *reading))
    if at < latest.get(kind, float("-inf")):
        return
    place_id, transition = reading if kind == "geofence" else (None, None)
    if place_id is not None and not db.execute("select 1 from places where id=?", (place_id,)).fetchone():
        return
    latest[kind] = at
    db.execute("insert or replace into sense_latest values (?, ?, ?, ?, ?)",
               (kind, at, reading if kind == "wifi" else None, place_id, transition))
    if kind == "activity":
        activity, transition = reading
        if transition == "exit":
            last = _last_event(db, "motion")
            if last is None or last[1] != activity:
                return
            activity = "unknown"
        _change(db, at, "motion", activity, events)
    elif kind == "wifi":
        _change(db, at, "wifi", _wifi_name(db, reading), events)
    elif kind == "geofence":
        if transition == "exit":
            last = _last_event(db, "place")
            if last is not None and last[1] == str(place_id):
                _change(db, at, "place", None, events)
        else:
            _change(db, at, "place", str(place_id), events)
    elif at > latest.get("geofence", float("-inf")):
        _change(db, at, "place", _location_place(db, at, reading), events)


def _sense_switches():
    master = _runs("ctx")
    return {switch: master and _runs(switch) for switch in dict.fromkeys(_SWITCHES.values())}


def record_sense(body, *, door, now=None):
    if door != _DOOR:
        raise PermissionError("app only")
    readings = body.get("readings") if isinstance(body, dict) else None
    if not isinstance(readings, list) or len(readings) > 50:
        raise ValueError("send up to 50 readings")
    ts = routines._now(now)
    batch = [_reading(reading, ts) for reading in readings]
    switches = _sense_switches()
    enabled = [row for row in batch if switches[_SWITCHES[row[0]]]]
    events = []
    if enabled or isfile(store.db_path(_DB)):
        with closing(_open()) as db, db:
            db.execute("begin immediate")
            _prune(db, ts, _settings(db)["keep_days"])
            latest = _latest(db)
            # Apply fences before matching fixes and activity enters before matching exits.
            def order(row):
                kind, at, reading = row
                priority = kind != "geofence" and not (kind == "activity" and reading[1] == "enter")
                return at, priority

            for kind, at, reading in sorted(enabled, key=order):
                _apply_reading(db, kind, at, reading, latest, events)
    _publish(events, ts)
    return {"ok": True, "stored": len(enabled), "dropped": len(batch) - len(enabled)}


def _location(db):
    return db.execute(
        "select at, lat, lon from location order by at desc, rowid desc limit 1"
    ).fetchone()


def update_places(body, *, door, now=None):
    if door != _DOOR:
        raise PermissionError("app only")
    action = body.get("action") if isinstance(body, dict) else None
    if action not in ("add", "add_here", "update", "delete"):
        raise ValueError("invalid place action")
    place_id = _place_id(body.get("id")) if action in ("update", "delete") else None
    if action != "delete":
        name = _name(body.get("name"))
        radius = _number(body.get("radius_m"), "radius_m", 50, 2000)
        if action != "add_here":
            lat, lon = _coordinates(body)
    ts = routines._now(now)
    with closing(_open()) as db, db:
        db.execute("begin immediate")
        _prune(db, ts, _settings(db)["keep_days"])
        if action == "add_here":
            location = _location(db) if _sense_switches()["ctx.location"] else None
            if location is None or ts - location[0] >= 600:
                raise ValueError("a recent location is required")
            _, lat, lon = location
        if action == "delete":
            changed = db.execute("delete from places where id=?", (place_id,))
            db.execute("delete from sense_latest where place_id=?", (place_id,))
            last = _last_event(db, "place")
            if last is not None and last[1] == str(place_id):
                _change(db, max(ts, last[0]), "place", None, [])
        elif action == "update":
            changed = db.execute("update places set name=?, lat=?, lon=?, radius_m=? where id=?",
                                 (name, lat, lon, radius, place_id))
        else:
            db.execute("insert into places(name, lat, lon, radius_m, created_at) values (?, ?, ?, ?, ?)",
                       (name, lat, lon, radius, ts))
            return
        if changed.rowcount == 0:
            raise ValueError("unknown place id")


def update_wifi(body, *, door, now=None):
    if door != _DOOR:
        raise PermissionError("app only")
    action = body.get("action") if isinstance(body, dict) else None
    if action not in ("name", "forget"):
        raise ValueError("invalid Wi-Fi action")
    ssid = _ssid(body.get("ssid"))
    name = _name(body.get("name")) if action == "name" else ""
    ts = routines._now(now)
    with closing(_open()) as db, db:
        db.execute("begin immediate")
        _prune(db, ts, _settings(db)["keep_days"])
        if action == "name":
            db.execute("insert or replace into wifi_names values (?, ?)", (ssid, name))
        else:
            db.execute("delete from wifi_names where ssid=?", (ssid,))
        current_wifi = db.execute("select ssid from sense_latest where kind='wifi'").fetchone()
        if current_wifi == (ssid,):
            last = _last_event(db, "wifi")
            # Updating a label changes the display without synthesizing a Wi-Fi reading.
            if last is not None and last[1] is not None:
                _change(db, max(ts, last[0]), "wifi", name, [])


def _inferences(db, ts, switches, latest):
    picture = dict.fromkeys(("place", "motion", "wifi", "distance"))
    if switches["ctx.motion"] and ts - latest.get("activity", float("-inf")) < 1800:
        motion = _last_event(db, "motion")
        if motion is not None:
            picture["motion"] = {"type": motion[1], "since": motion[0]}
    if switches["ctx.wifi"] and ts - max(latest.values(), default=float("-inf")) < 3600:
        wifi = _last_event(db, "wifi")
        if wifi is not None and wifi[1] is not None:
            picture["wifi"] = {"name": wifi[1] or "an unknown network", "known": bool(wifi[1]),
                               "since": wifi[0]}
    if not switches["ctx.location"]:
        return picture
    if ts - max(latest.get("location", float("-inf")), latest.get("geofence", float("-inf"))) < 3600:
        place = _last_event(db, "place")
        if place is not None and place[1] is not None:
            named = db.execute("select id, name from places where id=?", (place[1],)).fetchone()
            if named:
                picture["place"] = {"id": named[0], "name": named[1], "since": place[0]}
    location = _location(db)
    if location and ts - location[0] < 1200:
        place = picture["place"]
        home = db.execute("select lat, lon, radius_m from places where lower(name)='home' order by id limit 1").fetchone()
        if home and (place is None or place["name"].lower() != "home"):
            # How he would get home: on foot only from close by. Someone walking around at work still drives home.
            meters = _meters(*location[1:], *home[:2])
            driving = meters > WALK_MAX_M or (picture["motion"] or {}).get("type") == "in_vehicle"
            minutes = round(meters * (ROAD_DETOUR / DRIVE_M_PER_MIN if driving else 1 / WALK_M_PER_MIN))
            if meters > home[2] and minutes < 120:   # inside home's circle he is home, also before the phone says "arrived"
                picture["distance"] = {"place": "home", "minutes": minutes, "by": "car" if driving else "foot"}
    return picture


def place_name(place_id):
    """The name he gave a saved place, or None when it isn't saved any more."""
    if type(place_id) is not int:
        return None
    with closing(_open()) as db:
        row = db.execute("select name from places where id=?", (place_id,)).fetchone()
    return row[0] if row else None


def places_screen(*, door, now=None):
    if door != _DOOR:
        raise PermissionError("app only")
    ts = routines._now(now)
    switches = _sense_switches()
    with closing(_open()) as db, db:
        db.execute("begin")
        db.row_factory = sqlite3.Row
        places = [dict(row) for row in db.execute("select * from places order by id")]
        wifi_names = [dict(row) for row in db.execute("select ssid, name from wifi_names order by name, ssid")]
        db.row_factory = None
        latest = _latest(db)
        return {"ok": True, "places": places, "wifi_names": wifi_names, "switches": switches,
                "current": _inferences(db, ts, switches, latest),
                "last_reading": {kind: latest.get(kind) for kind in _SWITCHES}}


def current(now=None) -> dict:
    """Return local time and switch-filtered context labels."""
    with _LOCK:
        accepted = _accepted
    ts = routines._now(now)
    picture = _snapshot(ts, accepted)
    switches = _sense_switches()
    picture.update(dict.fromkeys(("place", "motion", "wifi", "distance")))
    if any(switches.values()) and isfile(store.db_path(_DB)):
        with closing(_open()) as db, db:
            db.execute("begin")
            picture.update(_inferences(db, ts, switches, _latest(db)))
    return picture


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


def _since_label(at):
    return _clock_label(datetime.fromtimestamp(at, rtime.TZ))


# Coordinates never go to Gemini, so she can't see the town, with location on or off. Without this she says that she can't check the weather
# (his live call, Dec 24) although she can search the web. The memory block puts it behind the line below when there is room (rivia_memory_app).
TOWN_HINT = " For the weather or places nearby you need his town: use the one he told you or ask him, then look it up."


def situation_line(now=None) -> str:
    """Describe only the current picture, using fixed labels for phone flags."""
    try:
        if not _runs("ctx"):
            return ""
        snapshot = current(now)
        local = datetime.fromtimestamp(snapshot["at"], rtime.TZ)
        line = f"Right now: {snapshot['weekday']} {snapshot['part_of_day']}, {_clock_label(local)}"
        quiet = ("quiet hours are active" if snapshot["quiet_now"] else
                 "quiet hours start at " + rtime.clock12(snapshot["quiet_start"]))
        clauses = []
        if not _runs("ctx.location"):
            clauses.append(
                "location sensing is off, so you can't tell where he is (he can turn it on: Settings, What she can use, Sensing)"
            )
        place = snapshot["place"]
        if place:
            clauses.append(f"he's at {place['name']} (since {_since_label(place['since'])})")
        motion = snapshot["motion"]
        if motion and motion["type"] != "unknown":
            label = {"in_vehicle": "driving", "still": "stationary"}.get(motion["type"], motion["type"])
            clauses.append(f"{label} (since {_since_label(motion['since'])})")
        wifi = snapshot["wifi"]
        if wifi:
            clauses.append(f"on {wifi['name']} Wi-Fi" if wifi["known"] else "on an unknown Wi-Fi")
        distance = snapshot["distance"]
        if distance:
            minutes = max(1, int(distance["minutes"]))
            unit = "minute's" if minutes == 1 else "minutes'"
            clauses.append(f"about {minutes} {unit} {'drive' if distance['by'] == 'car' else 'walk'} from home")
        presence = snapshot["presence"] or {}
        for signal in _LINE_SIGNALS:
            if presence.get(signal):
                clauses.append(f"{_LABELS[signal]} (since {_since_label(snapshot['since'][signal])})")
        for clause in clauses:
            if "fear" in clause.lower() or "scared" in clause.lower():
                continue
            if len(line + f", {clause}, and {quiet}.") <= 240:
                line += f", {clause}"
        return f"{line}, and {quiet}."
    except Exception:
        return ""
